import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from pydantic import ValidationError

from app.schemas.module2 import DraftQuestion, DraftSubquestion, RubricQualityWarning


NUMBER = r"[0-9]+(?:\.[0-9]+)?"
QUESTION_HEADING = re.compile(r"^[ \t]*(?:question[ \t]+|q[ \t]*)([1-9][0-9]*)[ \t]*[.:|–—-][ \t]+(?!\([a-z]\))(.+)$", re.I | re.M)
SUBQUESTION_HEADING = re.compile(
    r"^[ \t]*(?:(?:question[ \t]+|q[ \t]*)([1-9][0-9]*)[ \t]*)?"
    r"\(([a-z])\)[ \t]*[:.]?[ \t]+(?!\([ivx]+\))(.+)$",
    re.I | re.M,
)
PAPER_TOTAL = re.compile(
    rf"(?:^|(?<=\|))[ \t]*(?:(?:(?:paper|exam(?:ination)?|assessment|overall|grand)[ \t]+)?total(?:[ \t]+marks)?|maximum[ \t]+marks)"
    rf"(?:[ \t]*[:=][ \t]*|[ \t]+)({NUMBER})(?:[ \t]*marks?)?[ \t]*\r?$", re.I | re.M,
)
HEADING_MARKS = re.compile(rf"(?:\(({NUMBER})\s*(?:marks?|m)\)|\[({NUMBER})(?:\s*marks?)?\])\s*$", re.I)
MARK_VALUE = re.compile(rf"\s*[\[(]?\s*({NUMBER})\s*(?:marks?|m)?\s*[\])]?\s*", re.I)
OPTIONAL_QUESTIONS = re.compile(r"\b(?:answer|attempt|choose)\s+(?:any\b|either\b|only\b|(?:one|two|three|four|[0-9]+)\s+of\b)", re.I)
PDF_PAGE_HEADER = re.compile(r"^(.+?[ \t]{2,}Page[ \t]+)[1-9][0-9]*[ \t]*$")


@dataclass(frozen=True)
class MarkedQuestion:
    number: str
    prompt: str
    max_marks: float
    model_answer: str
    parts: list[DraftSubquestion]


def normalize_draft_fields(item: dict) -> dict:
    number = item.get("number")
    if isinstance(number, str):
        match = re.fullmatch(r"\s*(?:question\s+|q\s*)?0*([1-9][0-9]*)\s*[.:]?\s*", number, re.I)
        if match:
            item["number"] = f"Q{match[1]}"

    def normalize_marks(value):
        if isinstance(value, str) and (match := MARK_VALUE.fullmatch(value)):
            return match[1]
        return value

    def normalize_group(group):
        if isinstance(group, dict) and "maxMarks" in group:
            group["maxMarks"] = normalize_marks(group["maxMarks"])

    normalize_group(item)
    for part in item.get("subquestions") or []:
        normalize_group(part)
    for criterion in item.get("criteria") or []:
        normalize_group(criterion)
        if not isinstance(criterion, dict):
            continue
        if isinstance(criterion.get("allowedPartialCredits"), list):
            criterion["allowedPartialCredits"] = [normalize_marks(value) for value in criterion["allowedPartialCredits"]]
        guide = criterion.get("scoringGuide")
        if not isinstance(guide, list):
            continue
        for score in guide:
            if isinstance(score, dict) and "marks" in score:
                score["marks"] = normalize_marks(score["marks"])
        if "allowedPartialCredits" not in criterion and all(
            isinstance(score, dict) and "marks" in score for score in guide
        ):
            criterion["allowedPartialCredits"] = [score["marks"] for score in guide]
    return item


class InsufficientRubricSource(ValueError):
    """The document has missing or inconsistent information needed for a draft."""


class RubricImportError(ValueError):
    def __init__(self, message: str, transcript: str | None = None):
        super().__init__(message)
        self.transcript = transcript


class RubricEvidenceMismatch(ValueError):
    def __init__(self, question_number: str, criterion_id: str, reason: str):
        super().__init__(
            f"{question_number}/{criterion_id} {reason}. For that criterion, copy a short, exact quote "
            "that supports the scoring criterion from its linked subquestion's original answer in the source. "
            "Use sourceLine and answerLines to cite whole source lines where possible. "
            "Check all evidence links for this question and restore any paraphrased original answers"
        )
        self.question_number = question_number


def resolve_evidence_lines(item: dict, lines: list[str], allowed: range) -> None:
    """Resolve model references to literal text before validating the public draft."""
    parts = {}
    for part in item.get("subquestions") or []:
        if not isinstance(part, dict):
            continue
        references = part.pop("answerLines", None)
        if isinstance(references, list) and references and all(
            type(n) is int and n in allowed and lines[n - 1].strip() for n in references
        ) and references == sorted(set(references)):
            part["originalAnswer"] = "\n".join(lines[n - 1].strip() for n in references)
        part_id = part.get("id")
        answer = part.get("originalAnswer")
        if isinstance(part_id, str) and isinstance(answer, str):
            parts[part_id] = " ".join(answer.split())

    for criterion in item.get("criteria") or []:
        if not isinstance(criterion, dict):
            continue
        reference = criterion.pop("sourceLine", None)
        if reference is None:
            continue
        line = lines[reference - 1].strip() if type(reference) is int and reference in allowed else ""
        part_id = criterion.get("subquestionId")
        answer = parts.get(part_id, "") if isinstance(part_id, str) else ""
        quote = criterion.get("sourceExcerpt")
        if line and " ".join(line.split()) in answer:
            excerpt = " ".join(quote.split()) if isinstance(quote, str) else ""
            if not excerpt or excerpt not in " ".join(line.split()):
                criterion["sourceExcerpt"] = line
        elif not isinstance(quote, str) or not quote.strip():
            raise RubricEvidenceMismatch(
                item.get("number", "?"), criterion.get("id", "?"),
                "cites a line outside its linked answer or source question",
            )


def decode_rubric_questions(content: str, transcript: str | None = None) -> list[DraftQuestion]:
    try:
        raw_questions = json.loads(content)["questions"]
        if not isinstance(raw_questions, list):
            raise ValueError("Expected a questions array.")
        lines = transcript.splitlines() if transcript is not None else []
        headings = [
            (f"Q{heading[1]}", number)
            for number, line in enumerate(lines, 1)
            if (heading := QUESTION_HEADING.match(line))
        ]
        all_lines = range(1, len(lines) + 1)
        section_lines = {
            label: range(start, end)
            for (label, start), (_, end) in zip(headings, headings[1:] + [("", all_lines.stop)])
        }
        questions = []
        for item in raw_questions:
            if isinstance(item, dict):
                normalize_draft_fields(item)
                number = item.get("number")
                if lines and isinstance(number, str):
                    resolve_evidence_lines(item, lines, section_lines.get(number, all_lines))
            questions.append(DraftQuestion.model_validate(item))
    except RubricEvidenceMismatch:
        raise
    except ValidationError as exc:
        issue = exc.errors(include_input=False, include_url=False)[0]
        field = '.'.join(str(part) for part in issue['loc'])
        raise ValueError(f"Invalid draft field {field}: {issue['msg']}.") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(
            "Return complete questions with subquestion answers or answerLines, criterion subquestionId and "
            "sourceExcerpt or sourceLine, alternatives and scoringGuide for every score."
        ) from exc
    if not questions:
        raise InsufficientRubricSource("Check that the source gives clear marks and a model answer or scoring criteria for each item.")
    return questions


def check_rubric_questions(questions: list[DraftQuestion]) -> None:
    if len({q.number for q in questions}) != len(questions):
        raise ValueError("The draft contains duplicate question numbers.")
    for question in questions:
        if not question.prompt.strip() or not re.fullmatch(r"Q[1-9][0-9]*", question.number):
            raise ValueError("A question number or prompt is missing.")
        if len({c.id for c in question.criteria}) != len(question.criteria):
            raise ValueError(f"Duplicate criterion IDs in {question.number}.")
        parts = {part.id: part for part in question.subquestions}
        if len(parts) != len(question.subquestions):
            raise ValueError(f"Duplicate subquestion IDs in {question.number}.")
        part_total = sum(part.maxMarks for part in question.subquestions)
        if abs(part_total - question.maxMarks) > 0.001:
            raise ValueError(f"{question.number} sub-parts sum to {part_total:g} but {question.number} is worth {question.maxMarks:g}.")
        for part in question.subquestions:
            points = [c for c in question.criteria if c.subquestionId == part.id]
            if not part.label.strip() or not part.prompt.strip() or not part.originalAnswer.strip() or not points or abs(sum(c.maxMarks for c in points) - part.maxMarks) > 0.001:
                raise ValueError(f"Provide original answer and correct mark breakdown for {part.label}.")
        for c in question.criteria:
            if c.subquestionId not in parts:
                raise ValueError(f"Unknown subquestion reference in {question.number}/{c.id}.")
            excerpt = " ".join(c.sourceExcerpt.split())
            if not excerpt or excerpt not in " ".join(parts[c.subquestionId].originalAnswer.split()):
                raise RubricEvidenceMismatch(question.number, c.id, "has a sourceExcerpt that does not match its originalAnswer")
            if not c.description.strip() or c.description.strip() == question.prompt.strip():
                raise ValueError(f"State the expected answer, not the question prompt, in {question.number}/{c.id}.")
            if not c.acceptedAlternatives or any(not alt.strip() for alt in c.acceptedAlternatives):
                raise ValueError(f"Provide specific valid alternative answers in {question.number}/{c.id}.")
            scores = c.allowedPartialCredits
            if not scores or len(set(scores)) != len(scores) or 0 not in scores or c.maxMarks not in scores:
                raise ValueError(f"Allowed scores must be unique and include 0 and the maximum in {question.number}/{c.id}.")
            if any(not 0 <= mark <= c.maxMarks for mark in scores):
                raise ValueError(f"Partial credit exceeds a criterion maximum in {question.number}/{c.id}.")
            guide_scores = [entry.marks for entry in c.scoringGuide]
            if len(set(guide_scores)) != len(guide_scores) or set(guide_scores) != set(scores) or any(not entry.description.strip() for entry in c.scoringGuide):
                raise ValueError(f"Explain exactly every allowed score in scoringGuide for {question.number}/{c.id}.")
        if abs(sum(c.maxMarks for c in question.criteria) - question.maxMarks) > 0.001:
            raise ValueError(f"Criterion marks do not total {question.maxMarks} in {question.number}.")


def parse_rubric_questions(content: str) -> list[DraftQuestion]:
    questions = decode_rubric_questions(content)
    check_rubric_questions(questions)
    return questions


def decode_marked_part(content: str, number: str, part: DraftSubquestion) -> list[DraftQuestion]:
    try:
        criteria = json.loads(content)["criteria"]
        if not isinstance(criteria, list) or not all(isinstance(point, dict) for point in criteria):
            raise ValueError("Expected an array of criteria.")
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"{part.label} must have a complete criteria array.") from exc
    lines = part.originalAnswer.splitlines()
    for index, point in enumerate(criteria, 1):
        criterion_id = f"C{index}"
        references = point.pop("sourceLines", None)
        if (
            not isinstance(references, list) or len(references) not in (1, 2)
            or not all(type(line) is int for line in references)
            or not 1 <= references[0] <= references[-1] <= len(lines)
        ):
            raise RubricEvidenceMismatch(
                number, f"{part.label}/{criterion_id}", "cites lines outside the part's original answer",
            )
        point.update(
            id=criterion_id, subquestionId=part.id,
            sourceExcerpt="\n".join(lines[references[0] - 1:references[-1]]).strip(),
        )
    question = {
        "number": number, "prompt": part.prompt, "maxMarks": part.maxMarks,
        "subquestions": [part.model_dump()], "criteria": criteria,
    }
    return decode_rubric_questions(json.dumps({"questions": [question]}), part.originalAnswer)


def source_question_headings(transcript: str) -> list[re.Match[str]]:
    return list(QUESTION_HEADING.finditer(transcript))


def stated_paper_total(transcript: str) -> Decimal | None:
    if OPTIONAL_QUESTIONS.search(transcript):
        return None
    totals = {Decimal(match[1]) for match in PAPER_TOTAL.finditer(transcript)}
    return totals.pop() if len(totals) == 1 else None


def heading_marks(heading: re.Match[str]) -> Decimal | None:
    return trailing_marks(heading[2])


def trailing_marks(text: str) -> Decimal | None:
    match = HEADING_MARKS.search(text)
    return Decimal(match[1] or match[2]) if match else None


def parse_explicitly_marked_parts(transcript: str) -> list[MarkedQuestion]:
    """Use local parsing when every numbered part has an explicit, reconciled mark allocation."""
    headings = source_question_headings(transcript)
    paper_total = stated_paper_total(transcript)
    question_marks = [heading_marks(heading) for heading in headings]
    if not headings or paper_total is None or any(not mark for mark in question_marks):
        return []
    if not re.search(r"\bmodel\s+answers?\b", transcript[:headings[0].start()], re.I):
        return []
    if sum(mark for mark in question_marks if mark is not None) != paper_total:
        return []

    page_header = PDF_PAGE_HEADER.fullmatch(transcript.splitlines()[0])
    questions = []
    for heading, end in zip(headings, [match.start() for match in headings[1:]] + [len(transcript)]):
        section = transcript[heading.end():end].strip()
        if page_header:
            section = re.sub(rf"\n{re.escape(page_header[1])}[1-9][0-9]*[ \t]*$", "", section)
        matches = list(SUBQUESTION_HEADING.finditer(section))
        if len(matches) < 2 or matches[0].start() != 0:
            return []
        parts = []
        part_total = Decimal(0)
        for index, match in enumerate(matches):
            letter = chr(ord("a") + index)
            if match[1] != heading[1] or match[2].lower() != letter:
                return []
            part_end = matches[index + 1].start() if index + 1 < len(matches) else len(section)
            lines = section[match.start(3):part_end].strip().splitlines()
            # PDF extraction may wrap a long question prompt before its allocation.
            prompt_end = next((i for i, line in enumerate(lines[:3]) if trailing_marks(line) is not None), None)
            if prompt_end is None or any(line.strip().lower().startswith("answer:") for line in lines[:prompt_end]):
                return []
            marks = trailing_marks(lines[prompt_end])
            prompt = HEADING_MARKS.sub("", " ".join(line.strip() for line in lines[:prompt_end + 1])).strip()
            answer = "\n".join(lines[prompt_end + 1:]).strip()
            answer = re.sub(r"^Answer:[ \t]*\n", "", answer, flags=re.I).strip()
            if not marks or not prompt or not answer:
                return []
            part_total += marks
            parts.append(DraftSubquestion(
                id=f"q{heading[1]}{letter}", label=f"Q{heading[1]}({letter})",
                prompt=prompt, originalAnswer=answer, maxMarks=float(marks),
            ))
        maximum = heading_marks(heading)
        if part_total != maximum:
            return []
        questions.append(MarkedQuestion(
            f"Q{heading[1]}", HEADING_MARKS.sub("", heading[2]).strip(), float(part_total), section.strip(), parts,
        ))
    return questions


def check_source_consistency(transcript: str) -> None:
    """Check explicit source labels and marks before a model can rewrite them."""
    headings = source_question_headings(transcript)
    counts = Counter(int(heading[1]) for heading in headings)
    issues = []
    for number, count in counts.items():
        if count > 1:
            issues.append(f"Duplicate question number Q{number} appears {count} times in the source.")
    numbers = sorted(counts)
    for left, right in zip(numbers, numbers[1:]):
        if right - left == 2:
            issues.append(f"Source numbering skips Q{left + 1} between Q{left} and Q{right}.")
        elif right - left > 2:
            issues.append(f"Source numbering skips Q{left + 1} through Q{right - 1} between Q{left} and Q{right}.")

    marks = [heading_marks(heading) for heading in headings]
    ends = [heading.start() for heading in headings[1:]] + [len(transcript)]
    for heading, maximum, end in zip(headings, marks, ends):
        if maximum is None:
            continue
        section = transcript[heading.end():end]
        if OPTIONAL_QUESTIONS.search(section):
            continue
        parts = [part for part in SUBQUESTION_HEADING.finditer(section) if part[1] in (None, heading[1])]
        if len(parts) < 2 or len({part[2].lower() for part in parts}) != len(parts):
            continue
        allocations = [trailing_marks(part[3]) for part in parts]
        if all(mark is not None for mark in allocations):
            part_total = sum(mark for mark in allocations if mark is not None)
            if part_total != maximum:
                issues.append(f"Q{heading[1]} sub-parts sum to {part_total:g} marks but Q{heading[1]} is worth {maximum:g} in the source.")

    paper_total = stated_paper_total(transcript)
    if paper_total is not None and marks and all(mark is not None for mark in marks):
        heading_total = sum(mark for mark in marks if mark is not None)
        if heading_total != paper_total:
            issues.append(f"Listed questions total {heading_total:g} marks but the paper states {paper_total:g} marks.")
    if issues:
        raise RubricImportError(
            "\n".join(["Correct the marking scheme before generating a rubric.", *issues]),
            transcript,
        )


def normalized_source_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def check_rubric_source(
    questions: list[DraftQuestion], transcript: str, *, complete_document: bool = True
) -> list[RubricQualityWarning]:
    headings = source_question_headings(transcript)
    expected_labels = [f"Q{heading[1]}" for heading in headings]
    numbers = [question.number for question in questions]
    if complete_document and len(headings) > 1 and [number for number in numbers if number in expected_labels] != expected_labels:
        raise ValueError(f"Source includes {', '.join(expected_labels)} in that order. Draft has {', '.join(numbers)}.")
    ordered_numbers = sorted(int(number[1:]) for number in numbers)
    if any(right - left > 1 for left, right in zip(ordered_numbers, ordered_numbers[1:])) and numbers != expected_labels:
        raise ValueError(f"Draft numbering has a gap in {', '.join(numbers)}. Check the missing questions against the source.")

    expected_total = stated_paper_total(transcript) if complete_document else None
    if expected_total is not None:
        actual_total = sum(Decimal(str(question.maxMarks)) for question in questions)
        if actual_total != expected_total:
            raise ValueError(
                f"Draft questions total {actual_total.normalize():f} marks but the paper states {expected_total.normalize():f} marks."
            )

    normalized_transcript = normalized_source_text(transcript)
    transcript_words = set(re.findall(r"\w+", normalized_transcript))
    source_marks = {f"Q{heading[1]}": heading_marks(heading) for heading in headings}
    source_sections = {
        f"Q{heading[1]}": normalized_source_text(transcript[heading.start():end])
        for heading, end in zip(headings, [heading.start() for heading in headings[1:]] + [len(transcript)])
    }
    warnings = []
    for question in questions:
        expected_marks = source_marks.get(question.number)
        if expected_marks is not None and Decimal(str(question.maxMarks)) != expected_marks:
            raise ValueError(f"{question.number} is worth {question.maxMarks:g} in the draft but the source states {expected_marks:g}.")
        section = source_sections.get(question.number)
        excerpts_outside_section = False
        for criterion in question.criteria:
            excerpt = normalized_source_text(criterion.sourceExcerpt)
            if excerpt not in normalized_transcript:
                raise RubricEvidenceMismatch(
                    question.number, criterion.id, "cites an excerpt that could not be found in the source"
                )
            if section is not None and excerpt not in section:
                excerpts_outside_section = True
        prompt_words = set(re.findall(r"\w+", normalized_source_text(question.prompt)))
        if prompt_words and len(prompt_words & transcript_words) / len(prompt_words) < 0.6:
            warnings.append(RubricQualityWarning(questionNumber=question.number, message="Check the question wording against the source."))
        if excerpts_outside_section:
            warnings.append(RubricQualityWarning(questionNumber=question.number, message="Some scoring evidence appears outside this question's section. Check that it belongs here."))
    return warnings

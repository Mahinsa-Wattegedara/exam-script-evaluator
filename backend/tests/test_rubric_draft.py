import asyncio
import copy
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException

from app.main import app
from app.schemas.auth import SessionUserSchema
from app.schemas.module2 import RubricDraftRequest
from app.services.auth.crypto_service import sign_session_jwt
from app.services.rubric.rubric_agent import create_rubric_draft, plan_chunks, preview_rubric_scan
from app.services.rubric.rubric_draft import RubricCandidate
from app.services.rubric.rubric_validation import (
    RubricEvidenceMismatch,
    check_rubric_source,
    check_source_consistency,
    decode_rubric_questions,
    parse_rubric_questions,
)


def _teacher_headers():
    user = SessionUserSchema(username="teacher-one", displayName="Teacher", role="TEACHER")
    return {"Authorization": "Bearer " + sign_session_jwt(user)}


async def _accept_active_user(user):
    return True, user, 200, None


def draft():
    return {"questions": [{
        "number": "Q1", "prompt": "Define encapsulation", "maxMarks": 2,
        "modelAnswerText": "Bundles data and methods; restricts access to state.",
        "subquestions": [{"id": "q1a", "label": "Q1(a)", "prompt": "Define encapsulation", "originalAnswer": "Bundles data and methods; restricts access to state.", "maxMarks": 2}],
        "criteria": [{
            "subquestionId": "q1a", "sourceExcerpt": "Bundles data and methods",
            "id": "C1", "description": "Bundles state and methods in a class and controls access.",
            "maxMarks": 2, "allowedPartialCredits": [0, 1, 2],
            "acceptedAlternatives": ["Combines object state with behaviour and hides internal state."],
            "scoringGuide": [
                {"marks": 0, "description": "Neither bundling nor access control is correct."},
                {"marks": 1, "description": "Correctly explains either bundling or access control."},
                {"marks": 2, "description": "Correctly explains both bundling and access control."},
            ],
        }],
    }]}


class RubricValidationTests(unittest.TestCase):
    def test_source_check_allows_optional_questions_and_nested_subparts(self):
        check_source_consistency(
            "Answer any one question.\nTotal marks: 4\n"
            "Q1. Encapsulation [4 marks]\n"
            "(a) Define encapsulation. [2 marks]\n"
            "(a)(i) State what is bundled. [2 marks]\n"
            "(b) Explain one benefit. [2 marks]\n"
            "Q2. Inheritance [4 marks]"
        )

    def test_total_and_excerpt_are_checked_against_the_source(self):
        questions = parse_rubric_questions(json.dumps(draft()))
        with self.assertRaisesRegex(ValueError, "total 2 marks but the paper states 4"):
            check_rubric_source(questions, "Total 4 marks\nBundles data and methods.")
        with self.assertRaisesRegex(ValueError, "Q1/C1 cites an excerpt"):
            check_rubric_source(questions, "Total 2 marks\nDefine encapsulation.")

    def test_normalizes_marks_notation_and_question_ids(self):
        data = draft()
        data["questions"][0].update(number="Question 01", maxMarks="[2]")
        data["questions"][0]["criteria"][0]["allowedPartialCredits"] = ["0m", "[1]", "2 marks"]
        question, = parse_rubric_questions(json.dumps(data))
        self.assertEqual(question.number, "Q1")
        self.assertEqual(question.maxMarks, 2)
        self.assertEqual(question.criteria[0].allowedPartialCredits, [0, 1, 2])

    def test_preserves_alternatives_and_score_evidence(self):
        questions = parse_rubric_questions(json.dumps(draft()))
        self.assertEqual(questions[0].criteria[0].scoringGuide[1].marks, 1)
        self.assertIn("hides internal state", questions[0].criteria[0].acceptedAlternatives[0])

    def test_derives_allowed_scores_from_the_guide_if_omitted(self):
        data = draft()
        point = data["questions"][0]["criteria"][0]
        del point["allowedPartialCredits"]
        point["scoringGuide"][1]["marks"] = "1 mark"
        question, = parse_rubric_questions(json.dumps(data))
        self.assertEqual(question.criteria[0].allowedPartialCredits, [0, 1, 2])

    def test_evidence_line_must_belong_to_the_linked_answer_and_question(self):
        source = (
            "Q1. Other question. [2 marks]\nAn answer to Q1.\n"
            "Q2. Define encapsulation. [2 marks]\nBundles data and methods.\nOther part’s answer."
        )
        data = draft()
        question = data["questions"][0]
        question["number"] = "Q2"
        question["subquestions"][0]["answerLines"] = [4]
        point = question["criteria"][0]
        del point["sourceExcerpt"]
        for reference in (2, 5, 6, True):
            with self.subTest(reference=reference):
                point["sourceLine"] = reference
                with self.assertRaises(RubricEvidenceMismatch):
                    decode_rubric_questions(json.dumps(data), source)

    def test_accepts_scoring_table_without_separate_model_answer(self):
        data = draft()
        question = data["questions"][0]
        title = "Section B: Poster layout"
        row = "Layout | Readable headings and consistent alignment | 2 marks"
        question.update(prompt=title, modelAnswerText="")
        question["subquestions"][0].update(label=title, prompt=title, originalAnswer=row)
        question["criteria"][0].update(
            sourceExcerpt="Readable headings and consistent alignment",
            description="Headings are legible and elements are consistently aligned.",
            acceptedAlternatives=["A clear heading hierarchy with a consistent alignment grid."],
            scoringGuide=[
                {"marks": 0, "description": "Neither layout requirement is met."},
                {"marks": 1, "description": "Only one layout requirement is met."},
                {"marks": 2, "description": "Both layout requirements are met."},
            ],
        )
        questions = parse_rubric_questions(json.dumps(data))
        self.assertEqual(questions[0].subquestions[0].originalAnswer, row)
        self.assertEqual(questions[0].modelAnswerText, "")

    def test_rejects_incomplete_or_inconsistent_marking_guides(self):
        changes = [
            {"acceptedAlternatives": []},
            {"acceptedAlternatives": [" "]},
            {"scoringGuide": []},
            {"scoringGuide": draft()["questions"][0]["criteria"][0]["scoringGuide"][:2]},
            {"allowedPartialCredits": [0, 2, 3]},
            {"allowedPartialCredits": [0, 1, 1, 2]},
            {"maxMarks": 3},
            {"description": "Define encapsulation"},
            {"subquestionId": "missing"},
            {"sourceExcerpt": "Invented answer content"},
        ]
        for change in changes:
            with self.subTest(change=change):
                data = copy.deepcopy(draft())
                data["questions"][0]["criteria"][0].update(change)
                with self.assertRaises(ValueError):
                    parse_rubric_questions(json.dumps(data))

    def test_rejects_ambiguous_duplicate_score_rules(self):
        data = draft()
        data["questions"][0]["criteria"][0]["scoringGuide"][1]["marks"] = 0
        with self.assertRaises(ValueError):
            parse_rubric_questions(json.dumps(data))

    def test_subquestion_totals_cannot_hide_behind_correct_main_total(self):
        data = draft()
        data["questions"][0]["maxMarks"] = 4
        part = data["questions"][0]["subquestions"][0]
        part["maxMarks"] = 1
        data["questions"][0]["subquestions"].append({**part, "id": "q1b", "label": "Q1(b)", "maxMarks": 3})
        point = data["questions"][0]["criteria"][0]
        data["questions"][0]["criteria"].append({**point, "id": "C2", "subquestionId": "q1b"})
        with self.assertRaisesRegex(ValueError, "correct mark breakdown"):
            parse_rubric_questions(json.dumps(data))


class RubricRepairTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def saved_source(payload, _username):
            return payload

        env_patcher = patch.dict(os.environ, {"AUTH_JWT_SECRET": "test-only-rubric-draft-secret-at-least-32-bytes"})
        env_patcher.start()
        self.addCleanup(env_patcher.stop)

        owner_patcher = patch("app.main.verify_assessment_ownership_if_exists", new_callable=AsyncMock, return_value=None)
        owner_patcher.start()
        self.addCleanup(owner_patcher.stop)

        patcher = patch("app.main.save_marking_scheme_source", side_effect=saved_source)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_failed_source_save_stops_drafting(self):
        payload = {"text": "Q1. Define encapsulation. [2 marks]", "assessmentId": "asm-rubric-test"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            with (
                patch("app.services.auth.supabase_auth.verify_active_session_user", side_effect=_accept_active_user),
                patch("app.main.review_configured", return_value=False),
                patch("app.main.save_marking_scheme_source", side_effect=HTTPException(503, "Source save failed")) as save,
                patch("app.main.create_rubric_draft") as generator,
            ):
                response = await client.post("/api/v1/module2/rubric/draft-from-script", json=payload, headers=_teacher_headers())
        self.assertEqual(response.status_code, 503)
        save.assert_awaited_once()
        generator.assert_not_called()

    async def test_marked_model_answer_parts_are_assembled_and_only_failed_part_is_retried(self):
        source = (
            "Objects | Sample model answer   Page 1\nTotal: 4 marks\n"
            "Q1. Classes (4 marks)\n"
            "Q1(a). Define encapsulation. (2 marks)\n"
            "Bundle state with methods.\nRestrict access to internal state.\n"
            "Q1(b). Define abstraction\nand give an example. (2 marks)\n"
            "Expose an operation through the public interface.\n"
            "Objects | Sample model answer   Page 2"
        )
        calls = []

        async def generate(transcript, error, _previous, *, marked_part, **_kwargs):
            calls.append((marked_part.label, error is not None))
            self.assertEqual(transcript, marked_part.originalAnswer)
            point = draft()["questions"][0]["criteria"][0]
            for field in ("id", "subquestionId", "sourceExcerpt"):
                del point[field]
            if marked_part.label == "Q1(a)":
                point["sourceLines"] = [1, 2]
            else:
                point["sourceLines"] = [1] if error else [2]
            return RubricCandidate(json.dumps({"criteria": [point]}), "test", "gemini", "test")

        with (
            patch.dict(os.environ, {"RUBRIC_MAX_ATTEMPTS": "2"}),
            patch("app.services.rubric.rubric_agent.generate_rubric_candidate", side_effect=generate),
        ):
            result = await create_rubric_draft(RubricDraftRequest(text=source))

        self.assertCountEqual(calls, [("Q1(a)", False), ("Q1(b)", False), ("Q1(b)", True)])
        question, = result.questions
        self.assertEqual(question.maxMarks, 4)
        self.assertEqual([part.id for part in question.subquestions], ["q1a", "q1b"])
        self.assertEqual(question.subquestions[1].prompt, "Define abstraction and give an example.")
        self.assertEqual(question.subquestions[1].originalAnswer, "Expose an operation through the public interface.")
        self.assertEqual([point.id for point in question.criteria], ["C1", "C2"])
        self.assertEqual([point.subquestionId for point in question.criteria], ["q1a", "q1b"])
        self.assertEqual(question.criteria[0].sourceExcerpt, "Bundle state with methods.\nRestrict access to internal state.")

    async def test_line_references_restore_exact_evidence_without_another_model_call(self):
        source = (
            "Q2. Define encapsulation. [2 marks]\n"
            "A class bundles “state” with behaviour.\n"
            "Private fields protect the object's data."
        )
        data = draft()
        question = data["questions"][0]
        question["number"] = "Q2"
        part = question["subquestions"][0]
        del part["originalAnswer"]
        part["answerLines"] = [2, 3]
        point = question["criteria"][0]
        point.update(sourceLine=2, sourceExcerpt='A class groups "state" with behavior.')
        candidate = RubricCandidate(json.dumps(data), "test", "gemini", "test")

        with patch("app.services.rubric.rubric_agent.generate_rubric_candidate", return_value=candidate) as generator:
            result = await create_rubric_draft(RubricDraftRequest(text=source))

        question, = result.questions
        self.assertEqual(question.criteria[0].sourceExcerpt, "A class bundles “state” with behaviour.")
        self.assertEqual(question.subquestions[0].originalAnswer, "\n".join(source.splitlines()[1:]))
        generator.assert_awaited_once()

    async def test_scan_preview_transcribes_pages_concurrently_in_page_order(self):
        payload = RubricDraftRequest(pages=[
            {"pageNumber": 2, "base64Data": "cGFnZTI="},
            {"pageNumber": 1, "base64Data": "cGFnZTE="},
        ])
        second_page_finished = asyncio.Event()

        async def transcribe(_client, _key, _model, parts, **_kwargs):
            if parts[1]["inlineData"]["data"] == "cGFnZTE=":
                await asyncio.wait_for(second_page_finished.wait(), timeout=1)
                return "ocr-test", {"text": "First question."}
            second_page_finished.set()
            return "ocr-test", {"text": "Second question."}

        with (
            patch("app.services.rubric.rubric_draft._resolve_gemini_api_key", return_value="test-key"),
            patch("app.services.rubric.rubric_draft._call_gemini_vision_json", side_effect=transcribe),
        ):
            self.assertEqual(await preview_rubric_scan(payload), "[Page 1]\nFirst question.\n\n[Page 2]\nSecond question.")

    async def test_scan_preview_never_drafts_even_when_ocr_returns_plausible_text(self):
        source = "Q1. Wave Properties and Calculations [15 marks]\nAn invented answer."
        payload = {
            "pages": [{"pageNumber": 1, "base64Data": "c2Nhbm5lZCBwYWdlIQ=="}],
            "previewOnly": True,
            "assessmentId": "asm-rubric-test",
        }
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            with (
                patch.dict(os.environ, {"AUTH_JWT_SECRET": "test-only-rubric-draft-secret-at-least-32-bytes"}),
                patch("app.main.review_configured", return_value=False),
                patch("app.services.auth.supabase_auth.verify_active_session_user", side_effect=_accept_active_user),
                patch("app.services.rubric.rubric_draft._resolve_gemini_api_key", return_value="test-key"),
                patch("app.services.rubric.rubric_draft._call_gemini_vision_json") as ocr,
                patch("app.services.rubric.rubric_agent.generate_rubric_candidate") as generator,
            ):
                ocr.side_effect = [
                    ("ocr-test", {"text": source, "unreadable": True}),
                    ("ocr-test", {"text": source, "unreadable": False}),
                ]
                path = "/api/v1/module2/rubric/draft-from-script"
                headers = _teacher_headers()
                unreadable = await client.post(path, json=payload, headers=headers)
                self.assertEqual(unreadable.status_code, 422)
                self.assertIn("Upload a clearer scan", unreadable.json()["detail"])
                preview = await client.post(path, json=payload, headers=headers)
                self.assertEqual(preview.status_code, 200, preview.text)
                self.assertEqual(preview.json(), {"transcript": f"[Page 1]\n{source}"})
                generator.assert_not_called()

    async def test_evidence_retry_names_criterion_and_includes_previous_draft(self):
        valid = draft()
        question = valid["questions"][0]
        question["number"] = "Q2"
        question["criteria"][0]["id"] = "C13"
        invalid = copy.deepcopy(valid)
        invalid["questions"][0]["criteria"][0]["sourceExcerpt"] = "Groups attributes with operations"
        client = AsyncMock()
        client.post.side_effect = [
            httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(candidate)}}]})
            for candidate in (invalid, valid)
        ]
        settings = {"RUBRIC_PROVIDER": "openrouter", "OPENROUTER_API_KEY": "test-key"}
        with (
            patch.dict("os.environ", {"RUBRIC_MAX_ATTEMPTS": "2"}),
            patch("app.services.rubric.rubric_draft._resolve_env_var", side_effect=lambda name, default="": settings.get(name, default)),
            patch("app.services.rubric.rubric_draft.httpx.AsyncClient") as factory,
        ):
            factory.return_value.__aenter__.return_value = client
            result = await create_rubric_draft(RubricDraftRequest(
                text="Q2. Define encapsulation. [2 marks]\nBundles data and methods; restricts access to state.",
            ))

        self.assertEqual(result.questions[0].criteria[0].sourceExcerpt, "Bundles data and methods")
        self.assertEqual(client.post.await_count, 2)
        messages = client.post.await_args.kwargs["json"]["messages"]
        self.assertEqual(messages[-2], {"role": "assistant", "content": json.dumps(invalid)})
        self.assertIn("Q2/C13", messages[-1]["content"])
        self.assertIn("copy a short, exact quote", messages[-1]["content"])

    async def test_unrepaired_evidence_error_returns_clear_message_and_ocr_text(self):
        source = "[Page 1]\nQ2. Define encapsulation. [2 marks]\nBundles data and methods; restricts access to state."
        invalid = draft()
        invalid["questions"][0]["number"] = "Q2"
        invalid["questions"][0]["criteria"][0].update(id="C13", sourceExcerpt="Groups attributes with operations")
        candidate = RubricCandidate(json.dumps(invalid), "test", "openrouter", "test")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            with (
                patch.dict(os.environ, {"RUBRIC_MAX_ATTEMPTS": "2", "AUTH_JWT_SECRET": "test-only-rubric-draft-secret-at-least-32-bytes"}),
                patch("app.services.auth.supabase_auth.verify_active_session_user", side_effect=_accept_active_user),
                patch("app.main.review_configured", return_value=False),
                patch("app.services.rubric.rubric_agent.read_rubric_source", return_value=(source, "gemini-ocr")) as ocr,
                patch("app.services.rubric.rubric_agent.generate_rubric_candidate", return_value=candidate) as generator,
            ):
                response = await client.post(
                    "/api/v1/module2/rubric/draft-from-script",
                    json={"pages": [{"pageNumber": 1, "base64Data": "c2Nhbm5lZCBwYWdlIQ=="}], "assessmentId": "asm-rubric-test"},
                    headers=_teacher_headers(),
                )

        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("Question 2: the draft could not match a scoring criterion", response.json()["detail"])
        self.assertNotIn("sourceExcerpt", response.json()["detail"])
        self.assertEqual(response.json()["transcript"], source)
        ocr.assert_awaited_once()
        self.assertEqual(generator.await_count, 2)

    async def test_invalid_uploaded_scheme_returns_all_source_errors_without_drafting(self):
        source = (
            "Marking scheme | Total marks: 25\n"
            "Q1. Encapsulation [10 marks]\n"
            "Q1(a) Define encapsulation. [4 marks]\n"
            "Q1(b) Explain a benefit. [4 marks]\n"
            "Q2. Inheritance [4 marks]\n"
            "Q2. Polymorphism [4 marks]\n"
            "Q4. Abstraction [6 marks]"
        )
        path = "/api/v1/module2/rubric/draft-from-script"
        requests = [
            {"text": source, "assessmentId": "asm-rubric-test"},
            {"pages": [{"pageNumber": 1, "base64Data": "c2Nhbm5lZCBwYWdlIQ=="}], "assessmentId": "asm-rubric-test"},
        ]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            with (
                patch.dict(os.environ, {"AUTH_JWT_SECRET": "test-only-rubric-draft-secret-at-least-32-bytes"}),
                patch("app.services.auth.supabase_auth.verify_active_session_user", side_effect=_accept_active_user),
                patch("app.main.review_configured", return_value=False),
                patch("app.services.rubric.rubric_agent.read_rubric_source", return_value=(source, "gemini-ocr")) as ocr,
                patch("app.services.rubric.rubric_agent.generate_rubric_candidate") as generator,
            ):
                headers = _teacher_headers()
                for payload in requests:
                    with self.subTest(payload=payload):
                        response = await client.post(path, json=payload, headers=headers)
                        self.assertEqual(response.status_code, 422, response.text)
                        error = response.json()
                        detail = error["detail"]
                        self.assertIn("Duplicate question number Q2", detail)
                        self.assertIn("Source numbering skips Q3", detail)
                        self.assertIn("Q1 sub-parts sum to 8 marks but Q1 is worth 10", detail)
                        self.assertIn("Listed questions total 24 marks but the paper states 25", detail)
                        if "pages" in payload:
                            self.assertEqual(error["transcript"], source)
                        else:
                            self.assertNotIn("transcript", error)
                ocr.assert_awaited_once()
                generator.assert_not_called()

                corrected = "Q1. Define encapsulation. [2 marks]\nBundles data and methods."
                generator.return_value = RubricCandidate(json.dumps(draft()), "test", "openrouter", "test")
                response = await client.post(path, json={"text": corrected, "pages": [], "assessmentId": "asm-rubric-test"}, headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["transcript"], corrected)
                self.assertEqual(generator.await_args.args[0], corrected)
                ocr.assert_awaited_once()

    async def test_long_numbered_paper_fans_out_and_merges_in_source_order(self):
        source = "Total 4 marks\nQ1. Define encapsulation. (2 marks)\nBundles data and methods.\nQ2. Define encapsulation. (2 marks)\nBundles data and methods."

        async def generate(transcript, *_args, **_kwargs):
            data = draft()
            if "Q2." in transcript:
                self.assertNotIn("Q1.", transcript)
                data["questions"][0]["number"] = "Q2"
            return RubricCandidate(json.dumps(data), "test", "openrouter", "test")

        with (
            patch("app.services.rubric.rubric_agent.CHUNK_THRESHOLD", 1),
            patch("app.services.rubric.rubric_agent.generate_rubric_candidate", side_effect=generate) as generator,
        ):
            result = await create_rubric_draft(RubricDraftRequest(text=source))
        self.assertEqual(generator.await_count, 2)
        self.assertEqual([question.number for question in result.questions], ["Q1", "Q2"])

    async def test_short_paper_drafts_numbered_questions_concurrently_with_full_context(self):
        questions_text = (
            "Q1. Define encapsulation. (2 marks)\nBundles data and methods.\n"
            "Q2. Define encapsulation with examples. (2 marks)\nBundles data and methods."
        )
        source = f"Total 4 marks\n{questions_text}"
        second_question_finished = asyncio.Event()

        async def generate(transcript, *_args, expected_questions, **_kwargs):
            self.assertEqual(transcript, source)
            number, = expected_questions
            data = draft()
            data["questions"][0]["number"] = number
            if number == "Q1":
                await asyncio.wait_for(second_question_finished.wait(), timeout=1)
            else:
                second_question_finished.set()
            return RubricCandidate(json.dumps(data), "test", "openrouter", "test")

        with patch("app.services.rubric.rubric_agent.generate_rubric_candidate", side_effect=generate) as generator:
            result = await create_rubric_draft(RubricDraftRequest(text=source))
        self.assertEqual(generator.await_count, 2)
        self.assertEqual([question.number for question in result.questions], ["Q1", "Q2"])
        self.assertEqual(sum(question.maxMarks for question in result.questions), 4)
        self.assertEqual(plan_chunks(questions_text), [(questions_text, [])])
        optional_source = f"Answer either question.\nTotal 2 marks\n{questions_text}"
        self.assertEqual(plan_chunks(optional_source), [(optional_source, [])])

    async def test_ocr_garbage_stops_before_drafting(self):
        payload = RubricDraftRequest(pages=[{"pageNumber": 1, "base64Data": "c2Nhbm5lZCBwYWdlIQ=="}])
        with (
            patch("app.services.rubric.rubric_agent.read_rubric_source", return_value=("[Page 1]\n\ufffd\ufffd\ufffdab", "gemini-ocr")),
            patch("app.services.rubric.rubric_agent.generate_rubric_candidate") as generator,
        ):
            with self.assertRaisesRegex(ValueError, "OCR could not read enough"):
                await create_rubric_draft(payload)
        generator.assert_not_called()

    async def test_paper_total_feedback_reaches_the_final_fallback_model(self):
        invalid = draft()
        valid = draft()
        question = valid["questions"][0]
        question["maxMarks"] = 3
        question["subquestions"][0]["maxMarks"] = 3
        criterion = question["criteria"][0]
        criterion["maxMarks"] = 3
        criterion["allowedPartialCredits"][-1] = 3
        criterion["scoringGuide"][-1]["marks"] = 3
        with (
            patch.dict("os.environ", {"RUBRIC_MAX_ATTEMPTS": "3", "RUBRIC_FALLBACK_MODEL": "stronger"}),
            patch("app.services.rubric.rubric_agent.generate_rubric_candidate") as generator,
        ):
            generator.side_effect = [
                RubricCandidate(json.dumps(data), "test", "openrouter", "test")
                for data in [invalid, invalid, valid]
            ]
            result = await create_rubric_draft(RubricDraftRequest(text="Total: 3 marks\nBundles data and methods."))
        self.assertEqual(result.questions[0].maxMarks, 3)
        self.assertIn("paper states 3", generator.await_args.args[1])
        self.assertEqual(generator.await_args.kwargs["fallback_model"], "stronger")

    async def test_scanned_upload_retries_draft_without_repeating_ocr(self):
        invalid = draft()
        invalid["questions"][0]["criteria"][0]["acceptedAlternatives"] = []
        path = "/api/v1/module2/rubric/draft-from-script"
        upload = {"pages": [{"pageNumber": 1, "base64Data": "c2Nhbm5lZCBwYWdlIQ=="}], "assessmentId": "asm-rubric-test"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            with (
                patch.dict(os.environ, {"AUTH_JWT_SECRET": "test-only-rubric-draft-secret-at-least-32-bytes"}),
                patch("app.services.auth.supabase_auth.verify_active_session_user", side_effect=_accept_active_user),
                patch("app.main.review_configured", return_value=False),
                patch("app.services.rubric.rubric_draft._resolve_env_var", return_value="gemini"),
                patch("app.services.rubric.rubric_draft._resolve_gemini_api_key", return_value="test-key"),
                patch("app.services.rubric.rubric_draft._resolve_gemini_model", return_value="gemini-test"),
                patch("app.services.rubric.rubric_draft._call_gemini_vision_json", new_callable=AsyncMock) as gemini,
            ):
                gemini.side_effect = [
                    ("gemini-ocr", {"text": "Q1. Define encapsulation. (2 marks)\nBundles data and methods."}),
                    ("gemini-draft", invalid),
                    ("gemini-draft", draft()),
                ]
                response = await client.post(path, json=upload, headers=_teacher_headers())

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["ocrModel"], "gemini-ocr")
        self.assertEqual(response.json()["rubricModel"], "gemini-draft")
        self.assertEqual(gemini.await_count, 3)
        initial_parts = gemini.await_args_list[1].args[3]
        correction_parts = gemini.await_args_list[2].args[3]
        self.assertIn("[L1] [Page 1]\n[L2] Q1. Define encapsulation.", initial_parts[0]["text"])
        self.assertIn("Provide specific valid alternative answers", correction_parts[0]["text"])

    async def test_insufficient_source_does_not_retry_generation(self):
        client = AsyncMock()
        client.post.return_value = httpx.Response(200, json={"choices": [{"message": {"content": '{"questions": []}'}}]})
        with patch("app.services.rubric.rubric_draft._resolve_env_var", return_value="test-value"), patch("app.services.rubric.rubric_draft.httpx.AsyncClient") as factory:
            factory.return_value.__aenter__.return_value = client
            with self.assertRaisesRegex(ValueError, "source gives clear marks"):
                await create_rubric_draft(RubricDraftRequest(text="Section B: Poster layout"))
        client.post.assert_awaited_once()

    async def test_repairs_incomplete_model_output_once(self):
        invalid = draft()
        invalid["questions"][0]["criteria"][0]["acceptedAlternatives"] = []
        def response(data):
            return httpx.Response(200, json={"model": "test-model", "choices": [{"message": {"content": json.dumps(data)}}]})
        client = AsyncMock()
        client.post.side_effect = [response(invalid), response(draft())]
        with patch("app.services.rubric.rubric_draft._resolve_env_var", side_effect=lambda name, default="": "test-key" if name == "OPENROUTER_API_KEY" else "test-model"), patch("app.services.rubric.rubric_draft.httpx.AsyncClient") as factory:
            factory.return_value.__aenter__.return_value = client
            result = await create_rubric_draft(RubricDraftRequest(text="Q1. Define encapsulation. (2 marks)\nBundles data and methods."))
        self.assertEqual(client.post.await_count, 2)
        self.assertTrue(result.questions[0].criteria[0].acceptedAlternatives)

    async def test_repeated_invalid_output_fails_after_one_repair(self):
        client = AsyncMock()
        client.post.return_value = httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
        with patch("app.services.rubric.rubric_draft._resolve_env_var", return_value="test-value"), patch("app.services.rubric.rubric_draft.httpx.AsyncClient") as factory:
            factory.return_value.__aenter__.return_value = client
            with self.assertRaisesRegex(ValueError, "after a correction attempt"):
                await create_rubric_draft(RubricDraftRequest(text="Teacher answer"))
        self.assertEqual(client.post.await_count, 2)


if __name__ == "__main__":
    unittest.main()

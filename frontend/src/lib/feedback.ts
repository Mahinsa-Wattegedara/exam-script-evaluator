import { activeVersion, latestApproved, versionText } from "./logic";
import type { ApprovedRubric } from "./approved-rubrics";
import type { Assessment, Question, RubricCriterion, State, TextSpan, TranscriptVersion } from "./types";

export type FeedbackCriterionStatus = "COVERED" | "PARTIAL" | "MISSING";

export type FeedbackCriterionInput = {
  criterion_id: string;
  description: string;
  max_marks: number;
  awarded_marks: number;
  status: FeedbackCriterionStatus;
  allowed_partial_marks: number[];
  evidence_span_ids: string[];
};

export type FeedbackCriteriaResult =
  | { ok: true; criteria: FeedbackCriterionInput[] }
  | { ok: false; error: string };

type CriterionStatusSelection = FeedbackCriterionStatus | "" | undefined;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isFeedbackCriterionStatus(value: unknown): value is FeedbackCriterionStatus {
  return value === "COVERED" || value === "PARTIAL" || value === "MISSING";
}

function getEligiblePartialMarks(criterion: RubricCriterion): number[] {
  return criterion.allowedPartialCredits.filter(
    (mark) => Number.isFinite(mark) && mark > 0 && mark < criterion.maxMarks,
  );
}

export function buildFeedbackCriteria(
  criteria: readonly RubricCriterion[],
  criterionStatuses: Readonly<Record<string, CriterionStatusSelection>>,
  partialMarks: Readonly<Record<string, number | undefined>>,
): FeedbackCriteriaResult {
  if (!Array.isArray(criteria) || criteria.length === 0) {
    return { ok: false, error: "A marking scheme must contain at least one criterion." };
  }
  if (!isRecord(criterionStatuses) || !isRecord(partialMarks)) {
    return { ok: false, error: "Criterion status and partial-mark selections must be records." };
  }

  const criterionIds = new Set<string>();
  for (const criterion of criteria) {
    if (!criterion || typeof criterion !== "object") {
      return { ok: false, error: "The marking scheme contains an invalid criterion." };
    }
    if (typeof criterion.id !== "string" || !criterion.id.trim()) {
      return { ok: false, error: "A rubric criterion has an empty criterion ID." };
    }
    if (criterion.id !== criterion.id.trim()) {
      return {
        ok: false,
        error: `Criterion ID "${criterion.id}" must not contain leading or trailing whitespace.`,
      };
    }
    if (criterionIds.has(criterion.id)) {
      return { ok: false, error: `Duplicate criterion ID detected: ${criterion.id}.` };
    }
    criterionIds.add(criterion.id);

    if (typeof criterion.description !== "string" || !criterion.description.trim()) {
      return { ok: false, error: `Criterion ${criterion.id} has an empty description.` };
    }
    if (!Number.isFinite(criterion.maxMarks) || criterion.maxMarks <= 0) {
      return { ok: false, error: `Criterion ${criterion.id} has invalid maximum marks.` };
    }
    if (!Array.isArray(criterion.allowedPartialCredits)) {
      return { ok: false, error: `Criterion ${criterion.id} has invalid approved credit values.` };
    }
    for (const mark of criterion.allowedPartialCredits) {
      if (!Number.isFinite(mark)) {
        return { ok: false, error: `Criterion ${criterion.id} has a non-finite approved credit value.` };
      }
      if (mark < 0 || mark > criterion.maxMarks) {
        return {
          ok: false,
          error: `Criterion ${criterion.id} has an approved credit value outside its maximum marks.`,
        };
      }
    }
  }

  for (const criterionId of Object.keys(criterionStatuses)) {
    if (!criterionIds.has(criterionId)) {
      return { ok: false, error: `Selection refers to unknown criterion ${criterionId}.` };
    }
  }
  for (const criterionId of Object.keys(partialMarks)) {
    if (!criterionIds.has(criterionId)) {
      return { ok: false, error: `Selection refers to unknown criterion ${criterionId}.` };
    }
  }

  const mappedCriteria: FeedbackCriterionInput[] = [];
  for (const criterion of criteria) {
    const status: unknown = criterionStatuses[criterion.id];
    if (status === undefined || status === "") {
      return { ok: false, error: `Criterion ${criterion.id} has no selected coverage status.` };
    }
    if (!isFeedbackCriterionStatus(status)) {
      return { ok: false, error: `Criterion ${criterion.id} has an unsupported coverage status.` };
    }

    let awardedMarks: number;
    if (status === "COVERED") {
      awardedMarks = criterion.maxMarks;
    } else if (status === "MISSING") {
      awardedMarks = 0;
    } else {
      const selectedMark: unknown = partialMarks[criterion.id];
      if (selectedMark === undefined) {
        return { ok: false, error: `Criterion ${criterion.id} has no selected partial mark.` };
      }
      if (typeof selectedMark !== "number" || !Number.isFinite(selectedMark)) {
        return { ok: false, error: `Criterion ${criterion.id} has an invalid partial mark.` };
      }
      if (selectedMark <= 0 || selectedMark >= criterion.maxMarks) {
        return {
          ok: false,
          error: `Criterion ${criterion.id} partial marks must be between zero and maximum marks.`,
        };
      }
      if (!getEligiblePartialMarks(criterion).includes(selectedMark)) {
        return { ok: false, error: `Criterion ${criterion.id} has a partial mark not allowed by the rubric.` };
      }
      awardedMarks = selectedMark;
    }

    mappedCriteria.push({
      criterion_id: criterion.id,
      description: criterion.description,
      max_marks: criterion.maxMarks,
      awarded_marks: awardedMarks,
      status,
      allowed_partial_marks: [...criterion.allowedPartialCredits],
      evidence_span_ids: [],
    });
  }

  return { ok: true, criteria: mappedCriteria };
}

export type FeedbackRubricBinding = {
  assessment_id: string;
  question_id: string;
  rubric_id: string;
  rubric_version: number;
};

export type FeedbackRubricBindingResult =
  | {
      ok: true;
      binding: FeedbackRubricBinding;
      criteria: FeedbackCriterionInput[];
    }
  | { ok: false; error: string };

export type FeedbackRubricLoadRequest = {
  assessmentId: string;
  questionId: string;
  version: number;
};

export type FeedbackApprovedRubricLoader = (
  request: FeedbackRubricLoadRequest,
) => Promise<ApprovedRubric | null>;

function validateDecisionTimeRubricBinding(
  assessment: { id: unknown; questions: unknown },
  question: { id: unknown; prompt: unknown },
  binding: FeedbackRubricBinding | null | undefined,
): string | null {
  if (!isRecord(assessment) || !isNonWhitespaceIdentifier(assessment.id)) {
    return "The selected assessment has an invalid ID.";
  }
  if (!isRecord(question) || !isNonWhitespaceIdentifier(question.id)) {
    return "The selected question has an invalid ID.";
  }
  if (!Array.isArray(assessment.questions)) {
    return "The selected assessment has no valid question collection.";
  }
  const selectedQuestions = assessment.questions.filter(
    (candidate) => isRecord(candidate) && candidate.id === question.id,
  );
  if (selectedQuestions.length !== 1 || selectedQuestions[0].prompt !== question.prompt) {
    return "The selected question does not uniquely belong to the selected assessment.";
  }
  if (!binding || !isRecord(binding)) {
    return "The decision-time approved-rubric binding is unavailable.";
  }
  if (
    !isNonWhitespaceIdentifier(binding.assessment_id) ||
    !isNonWhitespaceIdentifier(binding.question_id) ||
    !isNonWhitespaceIdentifier(binding.rubric_id)
  ) {
    return "The decision-time rubric binding contains an invalid identifier.";
  }
  if (!Number.isSafeInteger(binding.rubric_version) || binding.rubric_version < 1) {
    return "The decision-time rubric binding contains an invalid version.";
  }
  if (binding.assessment_id !== assessment.id || binding.question_id !== question.id) {
    return "The decision-time rubric binding does not match the selected assessment and question.";
  }
  return null;
}

/** Uses the binding captured with the teacher's marks, not a binding inferred from a snapshot. */
export function buildBoundFeedbackCriteria(
  assessment: Pick<Assessment, "id"> & {
    questions: readonly unknown[];
  },
  question: Pick<Question, "id" | "prompt">,
  decisionTimeBinding: FeedbackRubricBinding | null | undefined,
  approvedSnapshot: ApprovedRubric | null | undefined,
  criterionStatuses: Readonly<Record<string, CriterionStatusSelection>>,
  partialMarks: Readonly<Record<string, number | undefined>>,
): FeedbackRubricBindingResult {
  const bindingError = validateDecisionTimeRubricBinding(assessment, question, decisionTimeBinding);
  if (bindingError) return { ok: false, error: bindingError };
  if (!decisionTimeBinding) {
    return { ok: false, error: "The decision-time approved-rubric binding is unavailable." };
  }
  if (!approvedSnapshot || !isRecord(approvedSnapshot)) {
    return { ok: false, error: "The exact approved rubric snapshot is unavailable." };
  }
  if (
    !isNonWhitespaceIdentifier(approvedSnapshot.rubricId) ||
    !isNonWhitespaceIdentifier(approvedSnapshot.assessmentId) ||
    !isNonWhitespaceIdentifier(approvedSnapshot.questionId) ||
    !Number.isSafeInteger(approvedSnapshot.version) ||
    approvedSnapshot.version < 1 ||
    typeof approvedSnapshot.approvedAt !== "string" ||
    !Number.isFinite(Date.parse(approvedSnapshot.approvedAt)) ||
    !isNonWhitespaceIdentifier(approvedSnapshot.approvedBy)
  ) {
    return { ok: false, error: "The approved rubric snapshot has an invalid identity or approval record." };
  }
  if (
    ("approved" in approvedSnapshot && approvedSnapshot.approved !== true) ||
    ("approvalStatus" in approvedSnapshot && approvedSnapshot.approvalStatus !== "APPROVED")
  ) {
    return { ok: false, error: "The supplied rubric snapshot is not marked as approved." };
  }
  if (
    approvedSnapshot.assessmentId !== decisionTimeBinding.assessment_id ||
    approvedSnapshot.questionId !== decisionTimeBinding.question_id ||
    approvedSnapshot.rubricId !== decisionTimeBinding.rubric_id ||
    approvedSnapshot.version !== decisionTimeBinding.rubric_version
  ) {
    return { ok: false, error: "The approved rubric snapshot does not match the decision-time binding." };
  }
  if (
    !isRecord(approvedSnapshot.question) ||
    typeof approvedSnapshot.question.prompt !== "string" ||
    !approvedSnapshot.question.prompt.trim() ||
    approvedSnapshot.question.prompt !== question.prompt
  ) {
    return { ok: false, error: "The selected question text does not match the approved rubric snapshot." };
  }
  if (!Array.isArray(approvedSnapshot.question.criteria) || approvedSnapshot.question.criteria.length === 0) {
    return { ok: false, error: "The approved rubric snapshot has no criterion definitions." };
  }

  const mappedCriteria = buildFeedbackCriteria(
    approvedSnapshot.question.criteria,
    criterionStatuses,
    partialMarks,
  );
  if (!mappedCriteria.ok) return mappedCriteria;

  return {
    ok: true,
    binding: {
      assessment_id: decisionTimeBinding.assessment_id,
      question_id: decisionTimeBinding.question_id,
      rubric_id: decisionTimeBinding.rubric_id,
      rubric_version: decisionTimeBinding.rubric_version,
    },
    criteria: mappedCriteria.criteria,
  };
}

/**
 * Captures decision inputs before retrieval; this does not prove the result remains current
 * when later displayed or released. Requests the bound version only, with no latest fallback.
 */
export async function loadBoundFeedbackCriteria(
  assessment: Pick<Assessment, "id" | "questions">,
  question: Pick<Question, "id" | "prompt">,
  decisionTimeBinding: FeedbackRubricBinding | null | undefined,
  criterionStatuses: Readonly<Record<string, CriterionStatusSelection>>,
  partialMarks: Readonly<Record<string, number | undefined>>,
  loadExactApprovedRubric: FeedbackApprovedRubricLoader,
): Promise<FeedbackRubricBindingResult> {
  const bindingError = validateDecisionTimeRubricBinding(assessment, question, decisionTimeBinding);
  if (bindingError) return { ok: false, error: bindingError };
  if (!decisionTimeBinding) {
    return { ok: false, error: "The decision-time approved-rubric binding is unavailable." };
  }
  if (typeof loadExactApprovedRubric !== "function") {
    return { ok: false, error: "An exact-version approved-rubric loader is required." };
  }

  const capturedAssessment = {
    id: assessment.id,
    questions: assessment.questions.map((candidate) =>
      isRecord(candidate)
        ? { id: candidate.id, prompt: candidate.prompt }
        : candidate,
    ),
  };
  const capturedQuestion = { id: question.id, prompt: question.prompt };
  const capturedBinding = { ...decisionTimeBinding };
  const capturedCriterionStatuses = { ...criterionStatuses };
  const capturedPartialMarks = { ...partialMarks };
  const capturedBindingError = validateDecisionTimeRubricBinding(
    capturedAssessment,
    capturedQuestion,
    capturedBinding,
  );
  if (capturedBindingError) return { ok: false, error: capturedBindingError };

  let approvedSnapshot: ApprovedRubric | null;
  try {
    approvedSnapshot = await loadExactApprovedRubric(
      {
        assessmentId: capturedBinding.assessment_id,
        questionId: capturedBinding.question_id,
        version: capturedBinding.rubric_version,
      },
    );
  } catch {
    return { ok: false, error: "The exact approved rubric version could not be retrieved." };
  }

  return buildBoundFeedbackCriteria(
    capturedAssessment,
    capturedQuestion,
    capturedBinding,
    approvedSnapshot,
    capturedCriterionStatuses,
    capturedPartialMarks,
  );
}

export type FeedbackAnswerEvidenceStatus =
  | "approved_transcript"
  | "confirmed_blank"
  | "transcript_missing"
  | "ocr_failed"
  | "not_attempted"
  | "needs_review";

export type FeedbackEvidenceSpanInput = {
  span_id: string;
  text: string;
  region_id?: string;
  page_number?: number;
};

type FeedbackAnswerEvidenceIdentity = {
  assessment_id: string;
  question_id: string;
  answer_id: string;
  script_code: string;
};

type ApprovedTranscriptEvidence = FeedbackAnswerEvidenceIdentity & {
  answer_evidence_status: "approved_transcript";
  transcript_version: number;
  approved_transcript: string;
  evidence_spans: FeedbackEvidenceSpanInput[];
};

type ConfirmedBlankEvidence = FeedbackAnswerEvidenceIdentity & {
  answer_evidence_status: "confirmed_blank";
  transcript_version: number;
  approved_transcript: "";
  evidence_spans: [];
};

type UnavailableFeedbackAnswerEvidence = FeedbackAnswerEvidenceIdentity & {
  answer_evidence_status: Exclude<
    FeedbackAnswerEvidenceStatus,
    "approved_transcript" | "confirmed_blank"
  >;
  transcript_version: null;
  approved_transcript: "";
  evidence_spans: [];
};

export type FeedbackAnswerEvidenceInput =
  | ApprovedTranscriptEvidence
  | ConfirmedBlankEvidence
  | UnavailableFeedbackAnswerEvidence;

export type FeedbackAnswerEvidenceResult =
  | {
      ok: true;
      eligibleForGroundedFeedback: true;
      evidence: ApprovedTranscriptEvidence | ConfirmedBlankEvidence;
    }
  | {
      ok: true;
      eligibleForGroundedFeedback: false;
      evidence: UnavailableFeedbackAnswerEvidence;
    }
  | { ok: false; error: string };

export type FeedbackAnswerEvidenceState = Readonly<
  Pick<State, "assessment" | "identityMap" | "scripts" | "answers" | "regions">
>;

function isNonWhitespaceIdentifier(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value === value.trim();
}

function failedAnswerEvidence(error: string): FeedbackAnswerEvidenceResult {
  return { ok: false, error };
}

function unavailableAnswerEvidence(
  identity: FeedbackAnswerEvidenceIdentity,
  status: UnavailableFeedbackAnswerEvidence["answer_evidence_status"],
): FeedbackAnswerEvidenceResult {
  return {
    ok: true,
    eligibleForGroundedFeedback: false,
    evidence: {
      ...identity,
      answer_evidence_status: status,
      transcript_version: null,
      approved_transcript: "",
      evidence_spans: [],
    },
  };
}

function hasExplicitOcrFailure(version: TranscriptVersion | undefined): boolean {
  if (!version) return false;
  if (version.flags.some((flag) => flag.type === "EXTRACTION_FAILED")) return true;
  return version.extractionStatus === "FAILED" && !version.flags.some((flag) => flag.type === "MISSING_PAGE");
}

function hasNonWhitespaceAnswerText(text: string): boolean {
  return text.trim().length > 0;
}

function validateTranscriptVersions(answer: FeedbackAnswerEvidenceState["answers"][number]): string | null {
  if (!Array.isArray(answer.versions)) {
    return "The answer has an invalid transcript-version collection.";
  }
  if (!Number.isSafeInteger(answer.activeVersion) || answer.activeVersion < 1) {
    return "The answer has an invalid active transcript version.";
  }

  const versionNumbers = new Set<number>();
  let approvedCount = 0;
  for (const version of answer.versions) {
    if (!isRecord(version)) {
      return "The answer contains an invalid transcript-version record.";
    }
    if (!Number.isSafeInteger(version.version) || Number(version.version) < 1) {
      return "The answer contains an invalid transcript version number.";
    }
    const versionNumber = Number(version.version);
    if (versionNumbers.has(versionNumber)) {
      return "The answer contains duplicate transcript version numbers.";
    }
    versionNumbers.add(versionNumber);

    if (
      version.approvalStatus !== "PENDING" &&
      version.approvalStatus !== "APPROVED" &&
      version.approvalStatus !== "SUPERSEDED"
    ) {
      return "The answer contains an unsupported transcript approval status.";
    }
    if (version.approvalStatus === "APPROVED") approvedCount += 1;
    if (version.extractionStatus !== "EXTRACTED" && version.extractionStatus !== "FAILED") {
      return "The answer contains an unsupported transcript extraction status.";
    }
    if (!Array.isArray(version.spans) || !Array.isArray(version.flags)) {
      return "The answer contains an invalid transcript span or review-flag collection.";
    }
    if (
      version.flags.some(
        (flag) => !isRecord(flag) || typeof flag.type !== "string" || typeof flag.resolved !== "boolean",
      )
    ) {
      return "The answer contains an invalid transcript review flag.";
    }
  }

  if (approvedCount > 1) {
    return "The answer has multiple approved transcript versions.";
  }
  if (answer.versions.length > 0 && !versionNumbers.has(answer.activeVersion)) {
    return "The active transcript version is not present in the answer's version history.";
  }
  return null;
}

function mapApprovedEvidenceSpans(
  state: FeedbackAnswerEvidenceState,
  script: FeedbackAnswerEvidenceState["scripts"][number],
  answer: FeedbackAnswerEvidenceState["answers"][number],
  spans: readonly TextSpan[],
): { ok: true; evidenceSpans: FeedbackEvidenceSpanInput[] } | { ok: false; error: string } {
  if (!Array.isArray(state.regions) || !Array.isArray(state.scripts)) {
    return { ok: false, error: "Answer region or script data is unavailable." };
  }
  if (!Array.isArray(answer.regionIds)) {
    return { ok: false, error: "The answer has an invalid region-reference collection." };
  }

  const answerRegionIds = new Set<string>();
  for (const regionId of answer.regionIds) {
    if (!isNonWhitespaceIdentifier(regionId) || answerRegionIds.has(regionId)) {
      return { ok: false, error: "The answer contains an invalid or duplicate region reference." };
    }
    answerRegionIds.add(regionId);
  }

  const spanIds = new Set<string>();
  const evidenceSpans: FeedbackEvidenceSpanInput[] = [];
  for (const span of spans) {
    if (!isRecord(span)) {
      return { ok: false, error: "The approved transcript contains an invalid evidence span." };
    }
    if (!isNonWhitespaceIdentifier(span.id)) {
      return { ok: false, error: "The approved transcript contains a missing or invalid evidence-span ID." };
    }
    if (spanIds.has(span.id)) {
      return { ok: false, error: "The approved transcript contains duplicate evidence-span IDs." };
    }
    spanIds.add(span.id);

    if (typeof span.text !== "string" || !span.text.trim()) {
      return { ok: false, error: `Evidence span ${span.id} has no substantive text.` };
    }
    if (!Number.isSafeInteger(span.line) || Number(span.line) < 1) {
      return { ok: false, error: `Evidence span ${span.id} has an invalid line number.` };
    }
    if (!isNonWhitespaceIdentifier(span.regionId)) {
      return { ok: false, error: `Evidence span ${span.id} has an invalid region reference.` };
    }
    if (!answerRegionIds.has(span.regionId)) {
      return { ok: false, error: `Evidence span ${span.id} references a region not associated with this answer.` };
    }

    const matchingRegions = state.regions.filter(
      (region) => isRecord(region) && region.id === span.regionId,
    );
    if (matchingRegions.length > 1) {
      return { ok: false, error: `Evidence span ${span.id} has an ambiguous region reference.` };
    }

    const evidenceSpan: FeedbackEvidenceSpanInput = {
      span_id: span.id,
      text: span.text,
    };
    const region = matchingRegions[0];
    if (region) {
      if (region.scriptId !== script.id || region.questionId !== answer.questionId) {
        return { ok: false, error: `Evidence span ${span.id} resolves to a region from another script or question.` };
      }
      if (!isNonWhitespaceIdentifier(region.imageId)) {
        return { ok: false, error: `Evidence span ${span.id} resolves to a region with an invalid image reference.` };
      }
      evidenceSpan.region_id = region.id;

      const matchingImages = state.scripts.flatMap((candidateScript) =>
        Array.isArray(candidateScript.images)
          ? candidateScript.images
              .filter((image) => isRecord(image) && image.id === region.imageId)
              .map((image) => ({ scriptId: candidateScript.id, image }))
          : [],
      );
      if (matchingImages.length > 1) {
        return { ok: false, error: `Evidence span ${span.id} has an ambiguous page-image reference.` };
      }
      const imageMatch = matchingImages[0];
      if (imageMatch && imageMatch.scriptId !== script.id) {
        return { ok: false, error: `Evidence span ${span.id} resolves to an image from another script.` };
      }
      if (imageMatch) {
        const pageNumber = imageMatch.image.pageNumber;
        if (pageNumber !== undefined && pageNumber !== null) {
          if (!Number.isSafeInteger(pageNumber) || Number(pageNumber) < 1) {
            return { ok: false, error: `Evidence span ${span.id} resolves to an invalid page number.` };
          }
          evidenceSpan.page_number = Number(pageNumber);
        }
      }
    }

    evidenceSpans.push(evidenceSpan);
  }

  return { ok: true, evidenceSpans };
}

export function buildFeedbackAnswerEvidence(
  state: FeedbackAnswerEvidenceState,
  studentId: string,
  questionId: string,
): FeedbackAnswerEvidenceResult {
  if (!isNonWhitespaceIdentifier(studentId)) {
    return failedAnswerEvidence("A nonempty student ID without surrounding whitespace is required.");
  }
  if (!isNonWhitespaceIdentifier(questionId)) {
    return failedAnswerEvidence("A nonempty question ID without surrounding whitespace is required.");
  }
  if (!state || !isRecord(state) || !isRecord(state.assessment)) {
    return failedAnswerEvidence("The current assessment state is unavailable.");
  }

  const assessmentId = state.assessment.id;
  if (!isNonWhitespaceIdentifier(assessmentId)) {
    return failedAnswerEvidence("The current assessment has an invalid assessment ID.");
  }
  if (!Array.isArray(state.assessment.questions)) {
    return failedAnswerEvidence("The current assessment has no valid question collection.");
  }
  if (state.assessment.questions.some((question) => !isRecord(question) || typeof question.id !== "string")) {
    return failedAnswerEvidence("The current assessment contains an invalid question record.");
  }
  const matchingQuestions = state.assessment.questions.filter((question) => question.id === questionId);
  if (matchingQuestions.length === 0) {
    return failedAnswerEvidence("The selected question does not belong to the current assessment.");
  }
  if (matchingQuestions.length > 1) {
    return failedAnswerEvidence("The selected question ID is ambiguous within the current assessment.");
  }

  if (!Array.isArray(state.identityMap) || state.identityMap.some((entry) => !isRecord(entry))) {
    return failedAnswerEvidence("The existing student identity map is unavailable or invalid.");
  }
  const matchingIdentityEntries = state.identityMap.filter((entry) => entry.realStudentId === studentId);
  if (matchingIdentityEntries.length === 0) {
    return failedAnswerEvidence("No existing script mapping was found for the selected student.");
  }

  const scriptCodes = new Set<string>();
  for (const entry of matchingIdentityEntries) {
    if (!isNonWhitespaceIdentifier(entry.pseudonymousCode)) {
      return failedAnswerEvidence("The selected student's script mapping has an invalid pseudonymous code.");
    }
    scriptCodes.add(entry.pseudonymousCode);
  }
  if (scriptCodes.size > 1) {
    return failedAnswerEvidence("The selected student has conflicting pseudonymous script mappings.");
  }
  const scriptCode = matchingIdentityEntries[0].pseudonymousCode;
  if (
    state.identityMap.some(
      (entry) => entry.pseudonymousCode === scriptCode && entry.realStudentId !== studentId,
    )
  ) {
    return failedAnswerEvidence("The pseudonymous script code is mapped to more than one student.");
  }

  if (!Array.isArray(state.scripts) || state.scripts.some((script) => !isRecord(script))) {
    return failedAnswerEvidence("The existing script collection is unavailable or invalid.");
  }
  const matchingScripts = state.scripts.filter((script) => script.pseudonymousCode === scriptCode);
  if (matchingScripts.length === 0) {
    return failedAnswerEvidence("No existing script was found for the selected pseudonymous code.");
  }
  if (matchingScripts.length > 1) {
    return failedAnswerEvidence("The pseudonymous code matches multiple scripts and is ambiguous.");
  }
  const script = matchingScripts[0];
  if (!isNonWhitespaceIdentifier(script.id)) {
    return failedAnswerEvidence("The matched script has an invalid script ID.");
  }
  if (state.scripts.filter((candidate) => candidate.id === script.id).length !== 1) {
    return failedAnswerEvidence("The matched script ID is ambiguous.");
  }

  if (!Array.isArray(state.answers) || state.answers.some((answer) => !isRecord(answer))) {
    return failedAnswerEvidence("The existing answer collection is unavailable or invalid.");
  }
  const matchingAnswers = state.answers.filter(
    (answer) => answer.scriptId === script.id && answer.questionId === questionId,
  );
  if (matchingAnswers.length === 0) {
    return failedAnswerEvidence("No answer record was found for the matched script and selected question.");
  }
  if (matchingAnswers.length > 1) {
    return failedAnswerEvidence("Multiple answer records match the selected script and question.");
  }
  const answer = matchingAnswers[0];
  if (!isNonWhitespaceIdentifier(answer.id)) {
    return failedAnswerEvidence("The matched answer record has an invalid answer ID.");
  }
  if (state.answers.filter((candidate) => candidate.id === answer.id).length !== 1) {
    return failedAnswerEvidence("The matched answer ID is not unique.");
  }
  if (typeof answer.blankConfirmed !== "boolean" || typeof answer.blankDetected !== "boolean") {
    return failedAnswerEvidence("The matched answer has invalid blank-answer confirmation state.");
  }

  const versionError = validateTranscriptVersions(answer);
  if (versionError) return failedAnswerEvidence(versionError);

  const approvedVersions = answer.versions.filter((version) => version.approvalStatus === "APPROVED");
  if (approvedVersions.length > 1) {
    return failedAnswerEvidence("The answer has multiple approved transcript versions.");
  }
  const approvedVersion = latestApproved(answer);
  if (approvedVersions.length === 1 && approvedVersion !== approvedVersions[0]) {
    return failedAnswerEvidence("The approved transcript selection is inconsistent.");
  }
  const activeTranscript = activeVersion(answer);
  const identity: FeedbackAnswerEvidenceIdentity = {
    assessment_id: assessmentId,
    question_id: questionId,
    answer_id: answer.id,
    script_code: scriptCode,
  };

  if (answer.routingStatus === "NOT_ATTEMPTED") {
    if (answer.blankConfirmed) {
      return failedAnswerEvidence("The answer is marked both not attempted and teacher-confirmed blank.");
    }
    return unavailableAnswerEvidence(identity, "not_attempted");
  }
  if (answer.blankConfirmed && answer.routingStatus !== "READY_FOR_AI") {
    return unavailableAnswerEvidence(identity, "needs_review");
  }
  if (answer.routingStatus === "NOT_EXTRACTED") {
    return unavailableAnswerEvidence(
      identity,
      hasExplicitOcrFailure(activeTranscript) ? "ocr_failed" : "transcript_missing",
    );
  }
  if (answer.routingStatus === "MANUAL_MARKING") {
    return unavailableAnswerEvidence(identity, "needs_review");
  }
  if (answer.routingStatus === "NEEDS_REVIEW") {
    return unavailableAnswerEvidence(
      identity,
      hasExplicitOcrFailure(activeTranscript) ? "ocr_failed" : "needs_review",
    );
  }
  if (answer.routingStatus !== "READY_FOR_AI") {
    return failedAnswerEvidence("The answer has an unsupported routing status.");
  }
  if (!approvedVersion) {
    return unavailableAnswerEvidence(
      identity,
      hasExplicitOcrFailure(activeTranscript) ? "ocr_failed" : "needs_review",
    );
  }
  if (
    !activeTranscript ||
    activeTranscript.version !== approvedVersion.version ||
    activeTranscript.approvalStatus !== "APPROVED"
  ) {
    return failedAnswerEvidence("The ready answer's active version does not match its approved transcript.");
  }
  if (approvedVersion.extractionStatus !== "EXTRACTED") {
    return failedAnswerEvidence("The answer's approved transcript has a failed extraction status.");
  }
  if (
    approvedVersion.flags.some(
      (flag) => !isRecord(flag) || typeof flag.resolved !== "boolean",
    )
  ) {
    return failedAnswerEvidence("The approved transcript contains an invalid review flag.");
  }
  if (approvedVersion.flags.some((flag) => !flag.resolved)) {
    return unavailableAnswerEvidence(identity, "needs_review");
  }

  const mappedSpans = mapApprovedEvidenceSpans(state, script, answer, approvedVersion.spans);
  if (!mappedSpans.ok) return failedAnswerEvidence(mappedSpans.error);

  const approvedText = versionText(approvedVersion);
  if (answer.blankConfirmed) {
    if (hasNonWhitespaceAnswerText(approvedText)) {
      return failedAnswerEvidence("The confirmed-blank flag conflicts with substantive approved transcript text.");
    }
    return {
      ok: true,
      eligibleForGroundedFeedback: true,
      evidence: {
        ...identity,
        answer_evidence_status: "confirmed_blank",
        transcript_version: approvedVersion.version,
        approved_transcript: "",
        evidence_spans: [],
      },
    };
  }
  if (!hasNonWhitespaceAnswerText(approvedText)) {
    return unavailableAnswerEvidence(identity, "needs_review");
  }

  return {
    ok: true,
    eligibleForGroundedFeedback: true,
    evidence: {
      ...identity,
      answer_evidence_status: "approved_transcript",
      transcript_version: approvedVersion.version,
      approved_transcript: approvedText,
      evidence_spans: mappedSpans.evidenceSpans,
    },
  };
}

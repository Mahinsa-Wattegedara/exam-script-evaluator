import type {
  CapturedFeedbackOriginal, FeedbackAPICriterionSelection, FeedbackApprovedMaximums,
  FeedbackEditAPIRequest, FeedbackEditIssueCode, FeedbackEditOutcome, FeedbackEditResponse,
  FeedbackFailureReason, FeedbackGeneratedDraft, FeedbackGenerationAPIRequest, FeedbackGenerationOutcome,
  FeedbackGenerationResponse, FeedbackGenerationSource, FeedbackMarkSummary, FeedbackTransportFailure,
} from "./feedback-types";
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


// The HTTP contract intentionally contains snapshot identifiers and selections only.
const resourceKeys = ["assessment_id", "question_id", "answer_id", "script_code", "rubric_id"] as const;
const versionKeys = ["rubric_version", "transcript_version"] as const;
const generationKeys = [...resourceKeys, ...versionKeys, "criteria", "input_fingerprint"];
const editKeys = ["original_content_fingerprint", "edited_text", "criterion_ids", "evidence_span_ids"];
const maxReferences = 256;
const maxFeedbackTextBytes = 32 * 1024;

// Operational bounds on serialized bytes, independent of field-level schema limits.
export const feedbackRequestByteLimit = 1024 * 1024;
export const feedbackResponseByteLimit = 512 * 1024;

function hasOnlyKeys(value: unknown, keys: readonly string[]): value is Record<string, unknown> {
  return isRecord(value) && Object.keys(value).every((key) => keys.includes(key));
}

function resourceId(value: unknown): value is string {
  return typeof value === "string" && value === value.trim() && /^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$/.test(value);
}

function unicodeString(value: unknown): value is string {
  // With the Unicode flag this range matches lone surrogates, never a valid pair.
  return typeof value === "string" && !/[\uD800-\uDFFF]/u.test(value);
}

function identifier(value: unknown): value is string {
  return unicodeString(value) && value.length > 0 && value.length <= 512
    && value === value.trim() && [...value].length <= 256;
}

function positiveVersion(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0;
}

function fingerprint(value: unknown): value is string {
  return typeof value === "string" && value.length === 64 && /^[0-9a-f]+$/.test(value);
}

function referenceList(value: unknown): value is string[] {
  return Array.isArray(value) && value.length <= maxReferences && Array.from(value).every(identifier)
    && new Set(value).size === value.length;
}

function feedbackText(value: unknown): value is string {
  return unicodeString(value) && value.length <= maxFeedbackTextBytes
    && new TextEncoder().encode(value).byteLength <= maxFeedbackTextBytes;
}

function fixedMark(value: unknown): value is string {
  return typeof value === "string" && value.length <= 32 && value === value.trim()
    && /^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$/.test(value);
}

/** Bounded integers at a common scale support exact decimal comparison and summation. */
function decimalUnits(value: unknown): bigint | undefined {
  if (typeof value !== "string" || value.length > 96 || value !== value.trim()) return undefined;
  const match = /^([0-9]+)(?:\.([0-9]+))?(?:[Ee]([+-]?[0-9]{1,3}))?$/.exec(value);
  if (!match) return undefined;
  const fraction = match[2] ?? "";
  // The bounded exponent describes a scale, never a conversion of the mark value.
  const exponent = parseInt(match[3] ?? "0", 10);
  if (Math.abs(exponent) > 128) return undefined;
  const significant = (match[1] + fraction).replace(/^0+/, "");
  if (!significant) return 0n;
  const digits = significant.replace(/0+$/, "");
  const shift = exponent - fraction.length + significant.length - digits.length;
  if (shift < -32 || digits.length + Math.max(shift, 0) > 32) return undefined;
  return BigInt(digits) * 10n ** BigInt(32 + shift);
}

function parseSelection(value: unknown): FeedbackAPICriterionSelection | null {
  if (!hasOnlyKeys(value, ["criterion_id", "status", "awarded_marks", "evidence_span_ids"])) return null;
  const { criterion_id, status, awarded_marks } = value;
  const references = Object.hasOwn(value, "evidence_span_ids") ? value.evidence_span_ids : [];
  if (!identifier(criterion_id) || !isFeedbackCriterionStatus(status) || !fixedMark(awarded_marks)
      || !referenceList(references) || (decimalUnits(awarded_marks) === 0n) !== (status === "MISSING")) return null;
  return { criterion_id, status, awarded_marks, evidence_span_ids: [...references] };
}

function parseSnapshot(value: Record<string, unknown>): FeedbackGenerationAPIRequest | null {
  const { assessment_id, question_id, answer_id, script_code, rubric_id, rubric_version, transcript_version } = value;
  if (!(resourceId(assessment_id) && resourceId(question_id) && resourceId(answer_id)
      && resourceId(script_code) && resourceId(rubric_id)
      && positiveVersion(rubric_version) && positiveVersion(transcript_version))) return null;

  const binding = value.input_fingerprint;
  if (binding !== undefined && binding !== null && !fingerprint(binding)) return null;
  if (!Array.isArray(value.criteria) || value.criteria.length < 1 || value.criteria.length > maxReferences) return null;
  const criteria: FeedbackAPICriterionSelection[] = [];
  const criterionIds = new Set<string>();
  for (const raw of value.criteria) {
    const row = parseSelection(raw);
    if (!row || criterionIds.has(row.criterion_id)) return null;
    criteria.push(row);
    criterionIds.add(row.criterion_id);
  }
  return {
    assessment_id, question_id, answer_id, script_code, rubric_id, rubric_version, transcript_version, criteria,
    ...(binding === undefined ? {} : { input_fingerprint: binding }),
  };
}

/** Validate and detach the exact allowlisted outbound request. */
export function parseFeedbackGenerationRequest(value: unknown): FeedbackGenerationAPIRequest | null {
  return hasOnlyKeys(value, generationKeys) ? parseSnapshot(value) : null;
}

export function parseFeedbackEditRequest(value: unknown): FeedbackEditAPIRequest | null {
  if (!hasOnlyKeys(value, [...generationKeys, ...editKeys])) return null;
  const snapshot = parseSnapshot(value);
  const { input_fingerprint, original_content_fingerprint, edited_text, criterion_ids, evidence_span_ids } = value;
  if (!snapshot || !fingerprint(input_fingerprint) || !fingerprint(original_content_fingerprint)
      || !feedbackText(edited_text) || !referenceList(criterion_ids) || !referenceList(evidence_span_ids)) return null;
  return {
    ...snapshot, input_fingerprint, original_content_fingerprint, edited_text,
    criterion_ids: [...criterion_ids], evidence_span_ids: [...evidence_span_ids],
  };
}

type KnownExactCriterion = {
  max_marks: string;
  allowed_partial_marks: readonly string[];
  selected_partial_mark?: string;
};

export type FeedbackGenerationRequestInput = {
  state: FeedbackAnswerEvidenceState;
  studentId: string;
  question: Pick<Question, "id" | "prompt">;
  answer: { answer_id: string; script_code: string; transcript_version: number };
  rubricBinding: FeedbackRubricBinding;
  approvedRubric: ApprovedRubric;
  criterionStatuses: Readonly<Record<string, CriterionStatusSelection>>;
  partialMarks: Readonly<Record<string, number | undefined>>;
  exactCriteria: Readonly<Record<string, KnownExactCriterion>>;
  markingEvidence?: Readonly<Record<string, readonly string[]>>;
  inputFingerprint?: string | null;
};

function exactAward(row: FeedbackCriterionInput, criterion: KnownExactCriterion | undefined): string | null {
  if (!criterion || !fixedMark(criterion.max_marks) || !Array.isArray(criterion.allowed_partial_marks)
      || !criterion.allowed_partial_marks.every(fixedMark)) return null;
  const max = decimalUnits(criterion.max_marks);
  if (max === undefined || max !== decimalUnits(String(row.max_marks))) return null;
  const allowed = new Set(criterion.allowed_partial_marks.map(decimalUnits));
  const projected = new Set(row.allowed_partial_marks.map((mark) => decimalUnits(String(mark))));
  if (allowed.size !== projected.size || [...allowed].some((mark) => mark === undefined || !projected.has(mark))) return null;

  if (row.status === "COVERED") return criterion.max_marks;
  if (row.status === "MISSING") return "0";
  const selected = criterion.selected_partial_mark;
  if (!fixedMark(selected)) return null;
  const units = decimalUnits(selected);
  return units !== undefined && units > 0n && units < max && allowed.has(units)
      && units === decimalUnits(String(row.awarded_marks)) ? selected : null;
}

export type FeedbackGenerationRequestBuildResult =
  | { ok: true; request: FeedbackGenerationAPIRequest; maximums: FeedbackApprovedMaximums }
  | { ok: false; error: string };

/**
 * Exact values must come from an independently known decimal representation.
 * Checking agreement with the legacy numbers does not reconstruct lost digits.
 */
export function buildFeedbackGenerationRequest(input: FeedbackGenerationRequestInput): FeedbackGenerationRequestBuildResult {
  const localAnswer = buildFeedbackAnswerEvidence(input.state, input.studentId, input.question.id);
  if (!localAnswer.ok || !localAnswer.eligibleForGroundedFeedback) {
    return { ok: false, error: "The selected answer has no available approved evidence." };
  }
  const evidence = localAnswer.evidence;
  if (!input.answer || evidence.answer_id !== input.answer.answer_id || evidence.script_code !== input.answer.script_code
      || evidence.transcript_version !== input.answer.transcript_version) {
    return { ok: false, error: "The selected answer or transcript version has changed." };
  }
  const rubric = buildBoundFeedbackCriteria(
    input.state.assessment, input.question, input.rubricBinding, input.approvedRubric,
    input.criterionStatuses, input.partialMarks,
  );
  if (!rubric.ok || rubric.binding.assessment_id !== evidence.assessment_id
      || rubric.binding.question_id !== evidence.question_id) {
    return { ok: false, error: "The approved rubric or marking decisions do not match the selected answer." };
  }
  const selectedIds = new Set(rubric.criteria.map((row) => row.criterion_id));
  const spanIds = new Set(evidence.evidence_spans.map((span) => span.span_id));
  const associations = input.markingEvidence ?? {};
  if (!isRecord(input.exactCriteria) || !isRecord(associations)
      || [...Object.keys(input.exactCriteria), ...Object.keys(associations)].some((id) => !selectedIds.has(id))) {
    return { ok: false, error: "Exact marks or evidence do not match the approved rubric." };
  }
  const criteria: FeedbackAPICriterionSelection[] = [];
  const maximums: [string, string][] = [];
  for (const row of rubric.criteria) {
    const exact = Object.hasOwn(input.exactCriteria, row.criterion_id) ? input.exactCriteria[row.criterion_id] : undefined;
    const award = exactAward(row, exact);
    if (!exact || award === null) return { ok: false, error: "Exact approved decimal marks are unavailable or invalid." };
    const references = Object.hasOwn(associations, row.criterion_id) ? associations[row.criterion_id] : [];
    if (!referenceList(references) || references.some((span) => !spanIds.has(span))
        || (evidence.answer_evidence_status === "confirmed_blank" && row.status !== "MISSING")) {
      return { ok: false, error: "The marking evidence or blank-answer marks are invalid." };
    }
    criteria.push({ criterion_id: row.criterion_id, status: row.status, awarded_marks: award, evidence_span_ids: [...references] });
    maximums.push([row.criterion_id, exact.max_marks]);
  }
  const request = parseFeedbackGenerationRequest({
    ...rubric.binding, answer_id: evidence.answer_id, script_code: evidence.script_code,
    transcript_version: evidence.transcript_version, criteria, input_fingerprint: input.inputFingerprint,
  });
  if (!request) return { ok: false, error: "The public feedback inputs are invalid." };
  return { ok: true, request, maximums: Object.fromEntries(maximums) };
}


function sameReferences(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((value, i) => value === b[i]);
}

function sameSnapshot(a: FeedbackGenerationAPIRequest, b: FeedbackGenerationAPIRequest): boolean {
  return [...resourceKeys, ...versionKeys].every((key) => a[key] === b[key])
    && a.criteria.length === b.criteria.length && a.criteria.every((row, index) => {
      const other = b.criteria[index];
      return row.criterion_id === other.criterion_id && row.status === other.status
        && decimalUnits(row.awarded_marks) === decimalUnits(other.awarded_marks)
        && sameReferences(row.evidence_span_ids, other.evidence_span_ids);
    });
}

export function buildFeedbackEditRequest(
  original: CapturedFeedbackOriginal,
  revision: Pick<FeedbackEditAPIRequest, "edited_text" | "criterion_ids" | "evidence_span_ids">,
): FeedbackEditAPIRequest | null {
  const snapshot = captureOriginalContext(original);
  if (!snapshot) return null;
  return parseFeedbackEditRequest({
    ...snapshot.request, input_fingerprint: snapshot.input_fingerprint,
    original_content_fingerprint: snapshot.original_content_fingerprint,
    edited_text: revision.edited_text, criterion_ids: revision.criterion_ids, evidence_span_ids: revision.evidence_span_ids,
  });
}

function takeMaximums(maximums: unknown, request: FeedbackGenerationAPIRequest): FeedbackApprovedMaximums | null {
  if (!isRecord(maximums) || Object.keys(maximums).length !== request.criteria.length) return null;
  const pairs: [string, string][] = [];
  for (const { criterion_id } of request.criteria) {
    const mark = maximums[criterion_id];
    const units = decimalUnits(mark);
    if (!Object.hasOwn(maximums, criterion_id) || typeof mark !== "string" || units === undefined || units <= 0n) return null;
    pairs.push([criterion_id, mark]);
  }
  return Object.fromEntries(pairs);
}

function generationSource(value: unknown): value is FeedbackGenerationSource {
  return value === "template" || value === "llm_api";
}

/** Compare RFC 3339 instants without discarding the backend's microsecond precision. */
function timestampMicros(value: unknown): bigint | null {
  if (typeof value !== "string" || value !== value.trim()) return null;
  const match = /^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,6}))?(Z|([+-])([0-9]{2}):([0-9]{2}))$/.exec(value);
  if (!match || match[1].startsWith("0000")) return null;
  const time = Date.parse(match[1] + "Z");
  if (!Number.isFinite(time) || new Date(time).toISOString().slice(0, 19) !== match[1]) return null;
  const hours = parseInt(match[5] ?? "0", 10);
  const minutes = parseInt(match[6] ?? "0", 10);
  if (hours > 23 || minutes > 59) return null;
  const offset = (hours * 60 + minutes) * (match[4] === "-" ? -1 : 1);
  return BigInt(time / 1000 - offset * 60) * 1_000_000n + BigInt((match[2] ?? "").padEnd(6, "0"));
}

function captureOriginalContext(value: CapturedFeedbackOriginal): CapturedFeedbackOriginal | null {
  if (!isRecord(value)) return null;
  const request = parseFeedbackGenerationRequest(value.request);
  if (!request || !fingerprint(value.input_fingerprint) || !fingerprint(value.original_content_fingerprint)
      || !generationSource(value.generated_by) || timestampMicros(value.generated_at) === null
      || (request.input_fingerprint != null && request.input_fingerprint !== value.input_fingerprint)) return null;
  const maximums = takeMaximums(value.maximums, request);
  return maximums ? {
    request, maximums, input_fingerprint: value.input_fingerprint,
    original_content_fingerprint: value.original_content_fingerprint,
    generated_by: value.generated_by, generated_at: value.generated_at,
  } : null;
}

function editMatchesOriginal(request: FeedbackEditAPIRequest, original: CapturedFeedbackOriginal): boolean {
  return request.input_fingerprint === original.input_fingerprint
    && request.original_content_fingerprint === original.original_content_fingerprint
    && sameSnapshot(request, original.request);
}

function parseMarkSummary(
  value: unknown,
  request: FeedbackGenerationAPIRequest,
  maximums?: FeedbackApprovedMaximums,
): FeedbackMarkSummary | null {
  if (!hasOnlyKeys(value, ["criteria", "total_awarded", "total_maximum"]) || !Array.isArray(value.criteria)
      || value.criteria.length !== request.criteria.length) return null;
  const expected = new Map(request.criteria.map((row) => [row.criterion_id, row]));
  const criteria: FeedbackMarkSummary["criteria"] = [];
  let awarded = 0n;
  let maximum = 0n;
  for (const raw of value.criteria) {
    if (!hasOnlyKeys(raw, ["criterion_id", "status", "awarded_marks", "max_marks"])) return null;
    const { criterion_id, status, awarded_marks, max_marks } = raw;
    if (!identifier(criterion_id) || !isFeedbackCriterionStatus(status)
        || typeof awarded_marks !== "string" || typeof max_marks !== "string") return null;
    const selected = expected.get(criterion_id);
    const award = decimalUnits(awarded_marks);
    const max = decimalUnits(max_marks);
    if (!selected || selected.status !== status || award === undefined || max === undefined
        || max <= 0n || award > max || award !== decimalUnits(selected.awarded_marks)
        || (maximums && (!Object.hasOwn(maximums, criterion_id) || max !== decimalUnits(maximums[criterion_id])))
        || (status === "COVERED" && award !== max) || (status === "MISSING" && award !== 0n)
        || (status === "PARTIAL" && (award <= 0n || award >= max))) return null;
    expected.delete(criterion_id);
    criteria.push({ criterion_id, status, awarded_marks, max_marks });
    awarded += award;
    maximum += max;
  }
  const { total_awarded, total_maximum } = value;
  return typeof total_awarded === "string" && typeof total_maximum === "string"
    && decimalUnits(total_awarded) === awarded && decimalUnits(total_maximum) === maximum
    ? { criteria, total_awarded, total_maximum } : null;
}

const fallbackWarning = "The LLM candidate was unavailable or unsuitable. A validated template was used. Teacher review is required.";
const syntheticWarning = "Synthetic feedback candidate. Teacher review and approval are required before release.";
const safeGenerationMessages = {
  validated_candidate: "A feedback candidate passed automated checks. Teacher review is required.",
  validated_fallback: fallbackWarning,
  needs_teacher_review: "Suitable feedback could not be generated. Teacher review is required.",
};

const failureReasons = new Set<unknown>([
  "invalid_input", "ineligible_input", "snapshot_integrity_failure", "unsupported_mark_representation",
  "invalid_configuration", "provider_unavailable", "provider_rejected_request", "invalid_provider_response",
  "unrecognized_provider_failure", "candidate_validation_failed", "candidate_integrity_failure",
  "template_requires_review", "fallback_validation_failed",
]);

const safeEditIssues: Record<FeedbackEditIssueCode, string> = {
  empty_feedback: "Provide edited feedback.",
  invalid_feedback_text: "Edited feedback must be valid UTF-8.",
  oversized_feedback: "Edited feedback exceeds the byte limit.",
  word_count_out_of_range: "Edited feedback must contain 40 to 100 words.",
  actionable_improvement_not_detected: "Include a specific improvement the student can act on.",
  invalid_criterion_reference: "Use exact approved criterion identifiers.",
  duplicate_criterion_reference: "Criterion references must be unique.",
  unknown_criterion_reference: "Use only approved criterion references.",
  incomplete_criterion_coverage: "Include every approved criterion.",
  invalid_evidence_reference: "Use exact approved evidence identifiers.",
  duplicate_evidence_reference: "Evidence references must be unique.",
  unknown_evidence_reference: "Use only authorized evidence references.",
  unverified_edited_grading_claim: "Correct or remove unverified mark or criterion status declarations.",
};

const safety = { requires_teacher_review: true, real_publication_allowed: false } as const;
const safetyKeys = Object.keys(safety);

function hasSafety(value: Record<string, unknown>): boolean {
  return value.requires_teacher_review === true && value.real_publication_allowed === false;
}

function shortMessage(value: unknown): value is string {
  return unicodeString(value) && value.length > 0 && value.length <= 512;
}

function safeWarnings(value: unknown, allowed: string): string[] | null {
  if (!Array.isArray(value) || value.length > maxReferences || !Array.from(value).every(shortMessage)) return null;
  return value.includes(allowed) ? [allowed] : [];
}

function countFeedbackWords(text: string): number {
  // Match Python str.split() with no separator, including NEL and the
  // information separators. JavaScript \s also treats U+FEFF as whitespace.
  return text.match(/[^\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/gu)?.length ?? 0;
}

function usableFeedbackWordCount(count: number): boolean {
  return count >= 40 && count <= 100;
}

function coversSelectedCriteria(ids: readonly string[], request: FeedbackGenerationAPIRequest): boolean {
  const covered = new Set(ids);
  return covered.size === request.criteria.length && request.criteria.every((row) => covered.has(row.criterion_id));
}

function parseDraft(raw: unknown, request: FeedbackGenerationAPIRequest): FeedbackGeneratedDraft | null {
  if (!hasOnlyKeys(raw, ["feedback_text", "criterion_ids", "evidence_span_ids", "generated_by",
      "status", "warnings", "input_fingerprint", "generated_at"])) return null;
  const { feedback_text, criterion_ids, evidence_span_ids, generated_by, status, input_fingerprint, generated_at } = raw;
  const warnings = safeWarnings(raw.warnings, syntheticWarning);
  if (status !== "draft_ready" || !generationSource(generated_by) || !feedbackText(feedback_text)
      || !usableFeedbackWordCount(countFeedbackWords(feedback_text))
      || !referenceList(criterion_ids) || !coversSelectedCriteria(criterion_ids, request) || !referenceList(evidence_span_ids)
      || !fingerprint(input_fingerprint) || typeof generated_at !== "string" || timestampMicros(generated_at) === null
      || warnings === null) return null;
  return { feedback_text, criterion_ids: [...criterion_ids], evidence_span_ids: [...evidence_span_ids],
    generated_by, status, warnings, input_fingerprint, generated_at };
}

export function parseFeedbackGenerationResponse(
  value: unknown, request: FeedbackGenerationAPIRequest, maximums?: FeedbackApprovedMaximums,
): FeedbackGenerationResponse | null {
  if (!hasOnlyKeys(value, ["status", "requested_mode", "returned_source", "draft", "trusted_mark_summary",
      "input_fingerprint", "original_content_fingerprint", "failure_reason", "fallback_attempted", "message",
      "warnings", ...safetyKeys]) || !hasSafety(value)) return null;
  const { status, requested_mode, returned_source, input_fingerprint, original_content_fingerprint, fallback_attempted } = value;
  const reason = value.failure_reason ?? null;
  const warnings = safeWarnings(value.warnings, fallbackWarning);
  if (requested_mode !== "template" && requested_mode !== "llm") return null;
  if ((reason !== null && !failureReasons.has(reason)) || typeof fallback_attempted !== "boolean"
      || (requested_mode === "template" && fallback_attempted) || !shortMessage(value.message) || warnings === null) return null;
  if (warnings.length > 0 && status !== "validated_fallback") return null;
  const base = { ...safety, requested_mode, fallback_attempted, failure_reason: reason as FeedbackFailureReason | null, warnings } as const;
  if (status === "needs_teacher_review") {
    if ([value.draft, value.trusted_mark_summary, returned_source, input_fingerprint, original_content_fingerprint]
        .some((item) => item !== null && item !== undefined)) return null;
    return { ...base, status, message: safeGenerationMessages[status], draft: null, trusted_mark_summary: null,
      returned_source: null, input_fingerprint: null, original_content_fingerprint: null };
  }
  if (status === "validated_candidate") {
    if (fallback_attempted || reason !== null || returned_source !== (requested_mode === "template" ? "template" : "llm_api")) return null;
  } else if (status === "validated_fallback") {
    if (!fallback_attempted || requested_mode !== "llm" || returned_source !== "template" || reason === null) return null;
  } else {
    return null;
  }
  const draft = parseDraft(value.draft, request);
  const trusted_mark_summary = parseMarkSummary(value.trusted_mark_summary, request, maximums);
  if (!draft || !trusted_mark_summary || !generationSource(returned_source) || draft.generated_by !== returned_source
      || !fingerprint(input_fingerprint) || draft.input_fingerprint !== input_fingerprint
      || (request.input_fingerprint != null && request.input_fingerprint !== input_fingerprint)
      || !fingerprint(original_content_fingerprint)) return null;
  return { ...base, status, message: safeGenerationMessages[status], returned_source, draft,
    trusted_mark_summary, input_fingerprint, original_content_fingerprint };
}

export function parseFeedbackEditResponse(
  value: unknown, request: FeedbackEditAPIRequest, original?: CapturedFeedbackOriginal,
): FeedbackEditResponse | null {
  if (!hasOnlyKeys(value, ["status", "candidate", "trusted_mark_summary", "word_count", "issues", ...safetyKeys])
      || !hasSafety(value) || !Array.isArray(value.issues) || value.issues.length > maxReferences
      || (original && !editMatchesOriginal(request, original))) return null;
  const { status, candidate, word_count } = value;
  if (status === "failed_checks") {
    if (candidate !== null || value.trusted_mark_summary !== null || value.issues.length === 0
        || (word_count !== null && word_count !== 0 && !positiveVersion(word_count))) return null;
    const issues: { code: FeedbackEditIssueCode; message: string }[] = [];
    for (const raw of value.issues) {
      if (!hasOnlyKeys(raw, ["code", "message"]) || typeof raw.code !== "string"
          || !Object.hasOwn(safeEditIssues, raw.code) || !shortMessage(raw.message)) return null;
      const code = raw.code as FeedbackEditIssueCode;
      issues.push({ code, message: safeEditIssues[code] });
    }
    return { ...safety, status, candidate: null, trusted_mark_summary: null, word_count, issues };
  }
  if (status !== "checks_passed" || value.issues.length !== 0 || !positiveVersion(word_count)
      || !usableFeedbackWordCount(word_count)
      || !hasOnlyKeys(candidate, ["feedback_text", "criterion_ids", "evidence_span_ids", "original_generation_source",
        "original_generated_at", "input_fingerprint", "original_content_fingerprint", "edited_content_fingerprint"])) return null;
  const { feedback_text, criterion_ids, evidence_span_ids, original_generation_source, original_generated_at,
    input_fingerprint, original_content_fingerprint, edited_content_fingerprint } = candidate;
  const timestamp = timestampMicros(original_generated_at);
  const trusted_mark_summary = parseMarkSummary(value.trusted_mark_summary, request, original?.maximums);
  if (!trusted_mark_summary || !feedbackText(feedback_text) || feedback_text !== request.edited_text
      || countFeedbackWords(feedback_text) !== word_count
      || !referenceList(criterion_ids) || !coversSelectedCriteria(criterion_ids, request)
      || !sameReferences(criterion_ids, request.criterion_ids)
      || !referenceList(evidence_span_ids) || !sameReferences(evidence_span_ids, request.evidence_span_ids)
      || !generationSource(original_generation_source) || typeof original_generated_at !== "string" || timestamp === null
      || (original && (original_generation_source !== original.generated_by || timestamp !== timestampMicros(original.generated_at)))
      || !fingerprint(input_fingerprint) || input_fingerprint !== request.input_fingerprint
      || !fingerprint(original_content_fingerprint) || original_content_fingerprint !== request.original_content_fingerprint
      || !fingerprint(edited_content_fingerprint)) return null;

  return {
    ...safety, status, trusted_mark_summary, word_count, issues: [],
    candidate: { feedback_text, criterion_ids: [...criterion_ids], evidence_span_ids: [...evidence_span_ids],
      original_generation_source, original_generated_at, input_fingerprint, original_content_fingerprint, edited_content_fingerprint },
  };
}


const feedbackErrorMessages = new Map<number, string>([
  [401, "Your session is unavailable or has expired. Please sign in again."],
  [403, "You are not authorized to perform this operation."],
  [404, "The selected answer or feedback draft is unavailable."],
  [408, "The feedback request was cancelled."],
  [409, "The feedback source or marking decisions have changed."],
  [413, "The feedback request is too large."],
  [415, "Feedback requests must use application/json."],
  [422, "Check the selected marks and required feedback inputs."],
  [500, "The feedback service could not complete the request."],
  [502, "The feedback service returned an unusable response or could not be reached."],
  [503, "The feedback service is currently unavailable."],
  [504, "The feedback request exceeded its time limit."],
]);

export function safeFeedbackHttpError(status: number): { status: number; detail: string } {
  const normalized = feedbackErrorMessages.has(status) ? status : 502;
  return { status: normalized, detail: feedbackErrorMessages.get(normalized)! };
}

export class FeedbackBodyError extends Error {
  constructor(readonly kind: "type" | "size" | "malformed") {
    super("Invalid feedback JSON body.");
  }
}

export function cancelFeedbackBody(body: ReadableStream<Uint8Array> | null): void {
  if (body) void body.cancel().catch(() => {});
}

export async function readFeedbackJson(
  message: Pick<Request | Response, "body" | "headers">, limit: number, signal?: AbortSignal,
  parse: (source: string) => unknown = JSON.parse,
): Promise<unknown> {
  const media = message.headers.get("content-type")?.split(";", 1)[0].trim().toLowerCase();
  if (signal?.aborted || media !== "application/json") {
    cancelFeedbackBody(message.body);
    signal?.throwIfAborted();
    throw new FeedbackBodyError("type");
  }
  if (!message.body) throw new FeedbackBodyError("malformed");
  const reader = message.body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
  const chunks: string[] = [];
  let bytes = 0;
  let completed = false;
  const cancel = () => { void reader.cancel().catch(() => {}); };
  signal?.addEventListener("abort", cancel, { once: true });
  try {
    while (true) {
      signal?.throwIfAborted();
      const { done, value } = await reader.read();
      signal?.throwIfAborted();
      if (done) {
        completed = true;
        break;
      }
      bytes += value.byteLength;
      if (bytes > limit) throw new FeedbackBodyError("size");
      if (value.byteLength) chunks.push(decoder.decode(value, { stream: true }));
    }
    chunks.push(decoder.decode());
    return parse(chunks.join(""));
  } catch (error) {
    signal?.throwIfAborted();
    if (error instanceof FeedbackBodyError) throw error;
    throw new FeedbackBodyError("malformed");
  } finally {
    signal?.removeEventListener("abort", cancel);
    if (!completed) cancel();
    reader.releaseLock();
  }
}

const cancelled = (): FeedbackTransportFailure => ({ ok: false, kind: "cancelled" });
const invalidRequest = (): FeedbackTransportFailure =>
  ({ ok: false, kind: "invalid_request", message: "Check the selected marks and required feedback inputs." });
const invalidResponse = (): FeedbackTransportFailure =>
  ({ ok: false, kind: "invalid_response", message: "The feedback service returned an unusable response." });

async function sendFeedback(
  path: "/api/feedback/generate" | "/api/feedback/validate",
  request: FeedbackGenerationAPIRequest | FeedbackEditAPIRequest,
  signal?: AbortSignal,
): Promise<FeedbackTransportFailure | { ok: true; data: unknown }> {
  if (signal?.aborted) return cancelled();
  const body = JSON.stringify(request);
  if (new TextEncoder().encode(body).byteLength > feedbackRequestByteLimit) return invalidRequest();
  let response: Response;
  try {
    response = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" },
      credentials: "same-origin", cache: "no-store", redirect: "error", signal, body,
    });
  } catch {
    return signal?.aborted ? cancelled() : {
      ok: false, kind: "unavailable", message: "The feedback service could not be reached.",
    };
  }
  if (response.status !== 200 || response.redirected) {
    cancelFeedbackBody(response.body);
    if (signal?.aborted) return cancelled();
    const error = safeFeedbackHttpError(response.redirected ? 502 : response.status);
    return { ok: false, kind: "http_error", status: error.status, message: error.detail };
  }
  try {
    const data = await readFeedbackJson(response, feedbackResponseByteLimit, signal);
    return signal?.aborted ? cancelled() : { ok: true, data };
  } catch {
    return signal?.aborted ? cancelled() : invalidResponse();
  }
}

export async function requestFeedback(
  request: FeedbackGenerationAPIRequest, signal?: AbortSignal, approvedMaximums?: FeedbackApprovedMaximums,
): Promise<FeedbackGenerationOutcome> {
  if (signal?.aborted) return cancelled();
  const snapshot = parseFeedbackGenerationRequest(request);
  if (!snapshot) return invalidRequest();
  const maximums = approvedMaximums === undefined ? undefined : takeMaximums(approvedMaximums, snapshot);
  if (maximums === null) return invalidRequest();
  const result = await sendFeedback("/api/feedback/generate", snapshot, signal);
  if (!result.ok) return result;
  const response = parseFeedbackGenerationResponse(result.data, snapshot, maximums);
  if (!response) return invalidResponse();
  const original = response.status === "needs_teacher_review" ? null : {
    request: snapshot,
    input_fingerprint: response.input_fingerprint,
    original_content_fingerprint: response.original_content_fingerprint,
    generated_by: response.draft.generated_by,
    generated_at: response.draft.generated_at,
    maximums: Object.fromEntries(response.trusted_mark_summary.criteria.map((row) => [row.criterion_id, row.max_marks])),
  };
  return { ok: true, response, original };
}

export async function validateEditedFeedback(
  request: FeedbackEditAPIRequest, original: CapturedFeedbackOriginal, signal?: AbortSignal,
): Promise<FeedbackEditOutcome> {
  if (signal?.aborted) return cancelled();
  const snapshot = parseFeedbackEditRequest(request);
  const captured = captureOriginalContext(original);
  if (!snapshot || !captured || !editMatchesOriginal(snapshot, captured)) return invalidRequest();
  const result = await sendFeedback("/api/feedback/validate", snapshot, signal);
  if (!result.ok) return result;
  const response = parseFeedbackEditResponse(result.data, snapshot, captured);
  return response ? { ok: true, response } : invalidResponse();
}

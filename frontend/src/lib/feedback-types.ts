import type { FeedbackCriterionStatus } from "./feedback";

export type FeedbackAPICriterionSelection = {
  criterion_id: string;
  status: FeedbackCriterionStatus;
  awarded_marks: string;
  evidence_span_ids: string[];
};

export type FeedbackGenerationAPIRequest = {
  assessment_id: string;
  question_id: string;
  answer_id: string;
  script_code: string;
  rubric_id: string;
  rubric_version: number;
  transcript_version: number;
  criteria: FeedbackAPICriterionSelection[];
  input_fingerprint?: string | null;
};

export type FeedbackEditAPIRequest = FeedbackGenerationAPIRequest & {
  input_fingerprint: string;
  original_content_fingerprint: string;
  edited_text: string;
  criterion_ids: string[];
  evidence_span_ids: string[];
};

export type FeedbackGenerationSource = "template" | "llm_api";
export type FeedbackMode = "template" | "llm";
export type FeedbackFailureReason =
  | "invalid_input" | "ineligible_input" | "snapshot_integrity_failure"
  | "unsupported_mark_representation" | "invalid_configuration" | "provider_unavailable"
  | "provider_rejected_request" | "invalid_provider_response" | "unrecognized_provider_failure"
  | "candidate_validation_failed" | "candidate_integrity_failure" | "template_requires_review"
  | "fallback_validation_failed";

type FeedbackReferenceText = {
  feedback_text: string;
  criterion_ids: string[];
  evidence_span_ids: string[];
  input_fingerprint: string;
};

type FeedbackReviewOnly = {
  requires_teacher_review: true;
  real_publication_allowed: false;
};

export type FeedbackGeneratedDraft = FeedbackReferenceText & {
  generated_by: FeedbackGenerationSource;
  status: "draft_ready";
  warnings: string[];
  generated_at: string;
};

export type FeedbackMarkSummary = {
  criteria: {
    criterion_id: string;
    status: FeedbackCriterionStatus;
    awarded_marks: string;
    max_marks: string;
  }[];
  total_awarded: string;
  total_maximum: string;
};

type FeedbackGenerationResponseBase = FeedbackReviewOnly & {
  requested_mode: FeedbackMode;
  failure_reason: FeedbackFailureReason | null;
  fallback_attempted: boolean;
  message: string;
  warnings: string[];
};

export type FeedbackGenerationResponse = FeedbackGenerationResponseBase & (
  | {
      status: "validated_candidate" | "validated_fallback";
      returned_source: FeedbackGenerationSource;
      draft: FeedbackGeneratedDraft;
      trusted_mark_summary: FeedbackMarkSummary;
      input_fingerprint: string;
      original_content_fingerprint: string;
    }
  | {
      status: "needs_teacher_review";
      returned_source: null;
      draft: null;
      trusted_mark_summary: null;
      input_fingerprint: null;
      original_content_fingerprint: null;
    }
);

export type FeedbackEditedCandidate = FeedbackReferenceText & {
  original_generation_source: FeedbackGenerationSource;
  original_generated_at: string;
  original_content_fingerprint: string;
  edited_content_fingerprint: string;
};

export type FeedbackEditIssueCode =
  | "empty_feedback" | "invalid_feedback_text" | "oversized_feedback" | "word_count_out_of_range"
  | "actionable_improvement_not_detected" | "invalid_criterion_reference" | "duplicate_criterion_reference"
  | "unknown_criterion_reference" | "incomplete_criterion_coverage" | "invalid_evidence_reference"
  | "duplicate_evidence_reference" | "unknown_evidence_reference" | "unverified_edited_grading_claim";

export type FeedbackEditResponse = FeedbackReviewOnly & (
  | {
      status: "checks_passed";
      candidate: FeedbackEditedCandidate;
      trusted_mark_summary: FeedbackMarkSummary;
      word_count: number;
      issues: [];
    }
  | {
      status: "failed_checks";
      candidate: null;
      trusted_mark_summary: null;
      word_count: number | null;
      issues: { code: FeedbackEditIssueCode; message: string }[];
    }
);

export type FeedbackApprovedMaximums = Readonly<Record<string, string>>;

export type CapturedFeedbackOriginal = {
  request: FeedbackGenerationAPIRequest;
  input_fingerprint: string;
  original_content_fingerprint: string;
  generated_by: FeedbackGenerationSource;
  generated_at: string;
  maximums: FeedbackApprovedMaximums;
};

export type FeedbackTransportFailure =
  | { ok: false; kind: "cancelled" }
  | { ok: false; kind: "invalid_request" | "invalid_response" | "unavailable"; message: string }
  | { ok: false; kind: "http_error"; status: number; message: string };

export type FeedbackGenerationOutcome = FeedbackTransportFailure | {
  ok: true;
  response: FeedbackGenerationResponse;
  original: CapturedFeedbackOriginal | null;
};

export type FeedbackEditOutcome = FeedbackTransportFailure | {
  ok: true;
  response: FeedbackEditResponse;
};

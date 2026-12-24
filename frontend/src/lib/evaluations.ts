import type { AnswerReady } from "./types";

export type CriterionJudgment = {
  criterion_id: string;
  mark: string;
  coverage: "COVERED" | "PARTIAL" | "MISSING" | "UNCERTAIN";
  evidence_span_ids: string[];
  justification: string;
  uncertainty_flags: string[];
};

export type EvaluatorOutcome = {
  role: "A" | "B";
  attempts: { model_id: string }[];
  judgment: { total: string; criteria: CriterionJudgment[] } | null;
  failure_reason: string | null;
  revision_decision: "REVISED" | "RETAINED" | null;
  revision_reason: string | null;
};

export type EvaluationRun = {
  run_id: string;
  assessment_id: string;
  question_id: string;
  pseudonymous_script_code: string;
  transcript_version: number;
  rubric_id: string;
  rubric_version: number;
  status: "QUEUED" | "RUNNING" | "COMPLETED" | "FAILED";
  failure_reason: "EVALUATOR_FAILED" | "WORKER_INTERRUPTED" | "WORKER_ERROR" | "WORKER_TIMEOUT" | null;
  initial: [EvaluatorOutcome, EvaluatorOutcome] | null;
  revision_started: boolean;
  revision: [EvaluatorOutcome, EvaluatorOutcome] | null;
};

export type MarkIncrement = "0.5" | "1";

export type SimulationItem = {
  criterion_id: string;
  peer_evidence_span_ids: string[];
  peer_justification: string;
  verification_question: string;
};

export async function simulateDispute(runId: string, forA: SimulationItem[], forB: SimulationItem[]) {
  return readEvaluation(await fetch(`/api/evaluations?simulate=1&run_id=${encodeURIComponent(runId)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ for_a: forA, for_b: forB }),
  }));
}

async function readEvaluation(response: Response): Promise<EvaluationRun> {
  const data = await response.json().catch(() => null);
  if (response.ok && data?.run_id) return data;
  const detail = data?.detail;
  if (typeof detail === "string") throw new Error(detail);
  if (Array.isArray(detail)) {
    throw new Error(detail.map((item: { msg?: string }) => item.msg).filter(Boolean).join("; ") || "Check the evaluation inputs.");
  }
  throw new Error("The evaluation could not be loaded.");
}

export async function startEvaluation(runId: string, answer: AnswerReady, rubricVersion: number, increment: MarkIncrement) {
  return readEvaluation(await fetch("/api/evaluations", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ run_id: runId, answer, rubric_version: rubricVersion, mark_increment: increment }),
  }));
}

export async function loadEvaluation(runId: string, signal?: AbortSignal) {
  return readEvaluation(await fetch(`/api/evaluations?run_id=${encodeURIComponent(runId)}`, { cache: "no-store", signal }));
}

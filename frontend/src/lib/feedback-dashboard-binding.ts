import type { ApprovedRubric } from "./approved-rubrics";
import { buildFeedbackAnswerEvidence, buildFeedbackGenerationRequest } from "./feedback";
import type { FeedbackGenerationRequestInput } from "./feedback";
import { prepareFeedbackSelection } from "./feedback-draft-state";
import type { FeedbackDraftSelection } from "./feedback-draft-state";
import type { Question, RubricVersion, SessionUser, State } from "./types";

type Decisions = Pick<FeedbackGenerationRequestInput, "criterionStatuses" | "partialMarks">;
type ExactCriterion = {
  maximum: string;
  // Both values come from the same approved option. The number is its existing UI projection.
  options: readonly { decimal: string; projected: number }[];
};
type AnswerScope = {
  assessmentId: string;
  questionId: string;
  studentId: string;
  scriptId: string;
  answerId: string;
  transcriptVersion: number;
  markingEvidence?: FeedbackGenerationRequestInput["markingEvidence"];
};

/** Bindings supplied by the owning source integration. The current assessment page supplies none. */
export type FeedbackDashboardSources = {
  session?: { username: string; epoch: string };
  answers?: readonly AnswerScope[];
  exactRubric?: {
    assessmentId: string;
    questionId: string;
    rubricId: string;
    version: number;
    criteria: Readonly<Record<string, ExactCriterion>>;
  };
};

type Unavailable = Extract<FeedbackDraftSelection, { status: "unavailable" }>;
type Context =
  | Unavailable
  | {
      status: "ready";
      sourceIdentity: string;
      sessionScope: string;
      inputs: Omit<FeedbackGenerationRequestInput, keyof Decisions | "exactCriteria">;
      exact: NonNullable<FeedbackDashboardSources["exactRubric"]>["criteria"];
    };

const unavailable = (reason: Unavailable["reason"]): Unavailable => ({ status: "unavailable", reason });

export function currentFeedbackQuestion(assessment: State["assessment"]): Question | undefined {
  const questions = assessment.questions.filter((question) => question.number === "Q1");
  return questions.length === 1 ? questions[0] : undefined;
}

export function currentFeedbackRubric(rubrics: readonly RubricVersion[], questionId: string): RubricVersion | undefined {
  const approved = rubrics.filter((rubric) => rubric.approved && rubric.questionId === questionId);
  if (!approved.length || approved.some(({ version }) => !Number.isSafeInteger(version) || version < 1)) return;
  const latest = Math.max(...approved.map(({ version }) => version));
  const current = approved.filter(({ version }) => version === latest);
  return current.length === 1 ? current[0] : undefined;
}

// Stable across equivalent objects, including reordered record keys. Array ordering stays significant.
function sourceKey(value: unknown): string {
  return JSON.stringify(value, (_key, item: unknown) => {
    if (item === null || typeof item !== "object" || Array.isArray(item)) return item;
    return Object.fromEntries(Object.entries(item).sort(([left], [right]) => left < right ? -1 : left === right ? 0 : 1));
  });
}

function approvedRubricFor(state: State, question: Question, rubric: RubricVersion | undefined): ApprovedRubric | undefined {
  if (!rubric?.rubricId?.trim() || !rubric.approvedAt?.trim() || !rubric.approvedBy?.trim()
      || typeof rubric.modelAnswerText !== "string" || !rubric.subquestions?.length || !rubric.criteria.length) return;
  return {
    rubricId: rubric.rubricId, assessmentId: state.assessment.id, questionId: question.id,
    version: rubric.version, approvedAt: rubric.approvedAt, approvedBy: rubric.approvedBy,
    question: {
      number: question.number, prompt: question.prompt, maxMarks: question.maxMarks,
      modelAnswerText: rubric.modelAnswerText, subquestions: rubric.subquestions, criteria: rubric.criteria,
    },
  };
}

export function resolveFeedbackDashboardContext(
  state: State,
  selectedStudent: string,
  user: SessionUser | null,
  sources?: FeedbackDashboardSources,
): Context {
  if (user?.role !== "TEACHER" || !user.username.trim()) return unavailable("session");
  const studentId = selectedStudent.trim();
  const question = currentFeedbackQuestion(state.assessment);
  if (!studentId || !question) return unavailable("selection");
  const resolved = buildFeedbackAnswerEvidence(state, studentId, question.id);
  if (!resolved.ok || !resolved.eligibleForGroundedFeedback) return unavailable("source");
  const evidence = resolved.evidence;
  const approvedRubric = approvedRubricFor(state, question, currentFeedbackRubric(state.rubrics, question.id));
  if (!approvedRubric) return unavailable("source");

  const exact = sources?.exactRubric;
  if (!exact || exact.assessmentId !== state.assessment.id || exact.questionId !== question.id
      || exact.rubricId !== approvedRubric.rubricId || exact.version !== approvedRubric.version) return unavailable("marks");
  const session = sources?.session;
  if (session?.username !== user.username || !session.epoch.trim()) return unavailable("session");
  const script = state.scripts.find(({ pseudonymousCode }) => pseudonymousCode === evidence.script_code);
  const answer = state.answers.find(({ id }) => id === evidence.answer_id);
  const matches = sources?.answers?.filter((scope) => scope.assessmentId === evidence.assessment_id
    && scope.questionId === evidence.question_id && scope.studentId === studentId) ?? [];
  const [scope] = matches;
  if (matches.length !== 1 || !script || !answer || scope.scriptId !== script.id || scope.answerId !== answer.id
      || scope.transcriptVersion !== evidence.transcript_version) return unavailable("source");
  const version = answer.versions.find((item) => item.version === evidence.transcript_version);
  if (!version) return unavailable("source");

  const { approved_transcript: _text, ...evidenceIdentity } = evidence;
  return {
    status: "ready",
    sessionScope: JSON.stringify([user.username, session.epoch]),
    sourceIdentity: sourceKey([
      studentId, script.id, evidenceIdentity, version.spans.map(({ id, line, regionId }) => [id, line, regionId]),
      approvedRubric, exact.criteria, scope.markingEvidence ?? {},
    ]),
    exact: exact.criteria,
    inputs: {
      state, studentId, question, approvedRubric,
      answer: { answer_id: evidence.answer_id, script_code: evidence.script_code, transcript_version: evidence.transcript_version },
      rubricBinding: {
        assessment_id: approvedRubric.assessmentId, question_id: approvedRubric.questionId,
        rubric_id: approvedRubric.rubricId, rubric_version: approvedRubric.version,
      },
      markingEvidence: scope.markingEvidence,
    },
  };
}

export function buildFeedbackDashboardSelection(context: Context, decisions: Decisions): FeedbackDraftSelection {
  if (context.status === "unavailable") return context;
  if (Object.keys(context.exact).length !== context.inputs.approvedRubric.question.criteria.length) return unavailable("marks");
  const exactCriteria: Record<string, FeedbackGenerationRequestInput["exactCriteria"][string]> = Object.create(null);
  for (const criterion of context.inputs.approvedRubric.question.criteria) {
    const id = criterion.id;
    const source = Object.hasOwn(context.exact, id) ? context.exact[id] : undefined;
    if (!source) return unavailable("marks");
    const selected = decisions.criterionStatuses[id] === "PARTIAL"
      ? source.options.filter(({ projected }) => projected === decisions.partialMarks[id])
      : [];
    if (decisions.criterionStatuses[id] === "PARTIAL" && selected.length !== 1) return unavailable("marks");
    exactCriteria[id] = {
      max_marks: source.maximum,
      allowed_partial_marks: source.options.map(({ decimal }) => decimal),
      ...(selected.length === 1 ? { selected_partial_mark: selected[0].decimal } : {}),
    };
  }
  const result = buildFeedbackGenerationRequest({ ...context.inputs, ...decisions, exactCriteria });
  if (!result.ok) return unavailable("marks");
  const selection: FeedbackDraftSelection = {
    status: "ready", request: result.request, maximums: result.maximums,
    sourceIdentity: context.sourceIdentity, sessionScope: context.sessionScope,
  };
  return prepareFeedbackSelection(selection).status === "ready" ? selection : unavailable("marks");
}

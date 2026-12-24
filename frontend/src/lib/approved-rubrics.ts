import type { Assessment, Question, RubricCriterion, RubricSubquestion } from "./types";

export type ApprovedRubric = {
  rubricId: string;
  assessmentId: string;
  questionId: string;
  version: number;
  approvedAt: string;
  approvedBy: string;
  question: Omit<Question, "id"> & {
    criteria: RubricCriterion[];
    subquestions: RubricSubquestion[];
    modelAnswerText: string;
  };
};

async function readResponse(response: Response): Promise<ApprovedRubric> {
  const data = await response.json();
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : Array.isArray(data.detail)
      ? data.detail.map((item: { msg: string; loc?: (string | number)[] }) => `${item.loc?.slice(1).join(".") || "Rubric"}: ${item.msg}`).join("; ")
      : "Could not save or load the approved rubric.";
    if (response.status === 409) throw new Error(`Approval conflict. Your draft is still here. ${detail}`);
    throw new Error(detail);
  }
  return data;
}

function path(assessmentId: string, questionId: string) {
  return `/api/rubric/approved/${encodeURIComponent(assessmentId)}/${encodeURIComponent(questionId)}`;
}

export async function loadApprovedRubric(assessmentId: string, questionId: string, version?: number) {
  const url = path(assessmentId, questionId) + (version === undefined ? "" : `?version=${version}`);
  return readResponse(await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(35000) }));
}

export function approvalQuestionId(answerId: string) {
  return /^(q[1-9][0-9]*)[a-z]$/i.exec(answerId)?.[1].toLowerCase() ?? answerId;
}

export async function loadEvaluationRubric(assessmentId: string, answerId: string, version?: number) {
  const url = path(assessmentId, answerId) + "?scope=evaluation" + (version ? `&version=${version}` : "");
  return readResponse(await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(35000) }));
}

export async function archiveMarkingScheme(assessmentId: string, questionId?: string) {
  const response = await fetch(`/api/rubric/approved/${encodeURIComponent(assessmentId)}/archive`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ questionId: questionId ?? null }),
    signal: AbortSignal.timeout(35000),
  });
  const result = await response.json();
  if (!response.ok || !Number.isInteger(result.archivedQuestions)) {
    throw new Error(typeof result.detail === "string" ? result.detail : "The marking scheme removal could not be confirmed.");
  }
}

export async function saveApprovedRubric(assessment: Assessment, question: Question, criteria: RubricCriterion[], modelAnswerText: string, subquestions: RubricSubquestion[], expectedVersion: number) {
  if (!subquestions.length) throw new Error("Add the original answer and mark breakdown for each subquestion before approving.");
  const url = path(assessment.id, question.id);
  // A replacement draft can reuse a question whose history is absent from this browser.
  // Read only the version for the conditional write. Never hydrate the editor here.
  if (assessment.pendingSchemeVersions?.[question.id] !== undefined || expectedVersion === 0) {
    const latest = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(35000) });
    if (latest.status === 404) {
      if (expectedVersion > 0) throw new Error("The previous approval could not be verified. Your draft is unchanged.");
    } else {
      const stored = await readResponse(latest);
      if (stored.assessmentId !== assessment.id || stored.questionId !== question.id ||
          !Number.isInteger(stored.version) || stored.version < 1) {
        throw new Error("The saved question could not be verified. Your draft is unchanged.");
      }
      if (stored.version !== expectedVersion && !window.confirm(
        `${question.number} already has a saved version (v${stored.version}). Approve your new draft as v${stored.version + 1}? Previous versions will be kept.`
      )) throw new Error("Approval cancelled. Your new draft is unchanged.");
      expectedVersion = stored.version;
    }
  }
  let response: Response;
  try {
    response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: AbortSignal.timeout(35000),
      body: JSON.stringify({
        assessmentTitle: assessment.title, course: assessment.course, expectedVersion,
        question: {
          number: question.number, prompt: question.prompt, maxMarks: question.maxMarks,
          modelAnswerText, subquestions,
          criteria: criteria.map(c => ({
            id: c.id, subquestionId: c.subquestionId, sourceExcerpt: c.sourceExcerpt,
            description: c.description, maxMarks: c.maxMarks, allowedPartialCredits: c.allowedPartialCredits,
            acceptedAlternatives: c.acceptedAlternatives, scoringGuide: c.scoringGuide,
          })),
        },
      }),
    });
  } catch {
    throw new Error("The save could not be confirmed. Use Load saved approval before retrying; Supabase may have completed the approval.");
  }
  const saved = await readResponse(response);
  // Confirm persistence via a separate read, using the exact version (not a racing latest).
  try {
    const stored = await readResponse(await fetch(`${url}?version=${saved.version}`, { cache: "no-store", signal: AbortSignal.timeout(35000) }));
    if (stored.rubricId !== saved.rubricId || stored.assessmentId !== assessment.id || stored.questionId !== question.id || stored.version !== saved.version) throw new Error("Saved rubric identity did not match.");
    return stored;
  } catch {
    throw new Error("The approval was saved, but could not be read back. Use Load saved approval to recover it before approving again.");
  }
}

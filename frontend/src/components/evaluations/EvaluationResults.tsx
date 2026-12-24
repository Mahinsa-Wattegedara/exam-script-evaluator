import { Alert, Badge, Button, Card, CardHeader } from "@/components/shared/ui";
import { DisputeSimulator } from "./DisputeSimulator";
import type { ApprovedRubric } from "@/lib/approved-rubrics";
import type { CriterionJudgment, EvaluationRun, EvaluatorOutcome } from "@/lib/evaluations";
import type { AnswerReady } from "@/lib/types";

const COVERAGE = { COVERED: "Covered", PARTIAL: "Partly covered", MISSING: "Missing", UNCERTAIN: "Uncertain" };
const FAILURES: Record<string, string> = {
  INVALID_JUDGMENT: "The model returned marks or evidence that failed validation.",
  MODEL_UNAVAILABLE: "The model did not respond successfully after retrying.",
  MODEL_REQUEST_REJECTED: "The model provider rejected the request.",
};
const QUEUE_FAILURES: Record<NonNullable<EvaluationRun["failure_reason"]>, string> = {
  EVALUATOR_FAILED: "At least one evaluator could not return a valid judgment.",
  WORKER_INTERRUPTED: "The grading worker stopped before saving both judgments.",
  WORKER_ERROR: "The grading worker could not finish this run.",
  WORKER_TIMEOUT: "The grading worker reached its time limit.",
};

function JudgmentCell({ row, evidence }: { row?: CriterionJudgment; evidence: Map<string, string> }) {
  if (!row) return <span className="text-muted">No judgment</span>;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold text-ink">{Number(row.mark)} marks</span>
        <Badge tone={row.coverage === "UNCERTAIN" ? "amber" : "slate"}>{COVERAGE[row.coverage]}</Badge>
      </div>
      <p>{row.justification}</p>
      {row.evidence_span_ids.length > 0 && (
        <details>
          <summary className="cursor-pointer text-primary-text">Evidence ({row.evidence_span_ids.length})</summary>
          <ul className="mt-1 space-y-1 text-muted">
            {row.evidence_span_ids.map(id => (
              <li key={id}><span className="font-mono">{id}</span>{evidence.has(id) && <> · {evidence.get(id)}</>}</li>
            ))}
          </ul>
        </details>
      )}
      {row.uncertainty_flags.length > 0 && (
        <ul className="space-y-1 text-amber-800">
          {row.uncertainty_flags.map((flag, index) => <li key={index}>{flag}</li>)}
        </ul>
      )}
    </div>
  );
}

function Round({ title, outcomes, rubric, evidence }: {
  title: string;
  outcomes: [EvaluatorOutcome, EvaluatorOutcome];
  rubric?: ApprovedRubric;
  evidence: Map<string, string>;
}) {
  const [a, b] = outcomes;
  const aRows = new Map(a.judgment?.criteria.map(row => [row.criterion_id, row]));
  const bRows = new Map(b.judgment?.criteria.map(row => [row.criterion_id, row]));
  const ids = [...new Set([...aRows.keys(), ...bRows.keys()])];
  const differences = ids.filter(id => {
    const left = aRows.get(id);
    const right = bRows.get(id);
    return left && right && (Number(left.mark) !== Number(right.mark) || left.coverage !== right.coverage);
  });
  const hasBothJudgments = Boolean(a.judgment && b.judgment);

  return (
    <Card>
      <CardHeader
        title={title}
        right={hasBothJudgments && <Badge tone={differences.length ? "amber" : "green"}>
          {differences.length === 1 ? "1 criterion differs" : differences.length ? `${differences.length} criteria differ` : "Scores and coverage match"}
        </Badge>}
      />
      <div className="grid gap-3 border-b border-border px-5 py-4 sm:grid-cols-2">
        {outcomes.map(outcome => (
          <div key={outcome.role} className="rounded-xl bg-primary-tint p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-ink">Evaluator {outcome.role}</h3>
              <Badge tone={outcome.judgment ? "indigo" : "red"}>
                {outcome.judgment ? `${Number(outcome.judgment.total)}${rubric ? ` / ${rubric.question.maxMarks}` : ""} marks` : "No mark"}
              </Badge>
            </div>
            <p className="mt-1 text-xs text-secondary">{outcome.role === "A" ? "Criterion coverage" : "Claims and omissions"}</p>
            <p className="mt-1 break-words text-xs text-muted">{outcome.attempts.at(-1)?.model_id}</p>
            {outcome.failure_reason && <p className="mt-2 text-xs text-rose-700">{FAILURES[outcome.failure_reason] || "The evaluation failed."}</p>}
            {outcome.revision_reason && <p className="mt-2 text-xs text-secondary">
              {outcome.revision_decision === "RETAINED" ? "Retained" : "Revised"} · {outcome.revision_reason}
            </p>}
          </div>
        ))}
      </div>
      {ids.length > 0 && (
        <div className="overflow-x-auto">
          <table aria-label={title} className="w-full min-w-[38rem] table-fixed text-left text-xs text-secondary">
            <thead className="border-b border-border bg-bg text-ink">
              <tr>
                <th scope="col" className="w-1/4 px-5 py-3">Criterion</th>
                <th scope="col" className="px-5 py-3">Evaluator A</th>
                <th scope="col" className="px-5 py-3">Evaluator B</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {ids.map(id => {
                const criterion = rubric?.question.criteria.find(item => item.id === id);
                const differs = differences.includes(id);
                return (
                  <tr key={id} className={differs ? "bg-amber-50/50" : ""}>
                    <th scope="row" className="px-5 py-3 align-top font-medium text-ink">
                      {criterion?.description || id}
                      {criterion && <p className="mt-1 font-normal text-muted">{id} · {criterion.maxMarks} max</p>}
                      {differs && <p className="mt-1 font-normal text-amber-800">Different judgments</p>}
                    </th>
                    <td className="break-words px-5 py-3 align-top"><JudgmentCell row={aRows.get(id)} evidence={evidence} /></td>
                    <td className="break-words px-5 py-3 align-top"><JudgmentCell row={bRows.get(id)} evidence={evidence} /></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

export function EvaluationResults({ run, answer, rubric, busy, onRefresh }: {
  run: EvaluationRun;
  answer?: AnswerReady;
  rubric?: ApprovedRubric;
  busy: boolean;
  onRefresh: () => void;
}) {
  const evidence = new Map(answer?.evidence.map(span => [span.span_id, span.text]));
  const exactRubric = rubric?.rubricId === run.rubric_id ? rubric : undefined;
  return (
    <div className="space-y-4" aria-label="Evaluation results">
      <Card>
        <CardHeader
          title={`${run.pseudonymous_script_code} · ${exactRubric?.question.number ?? run.question_id}`}
          sub={`Transcript v${run.transcript_version} · Rubric v${run.rubric_version} · Evaluator judgments`}
          right={<Button size="sm" disabled={busy} onClick={onRefresh}>Refresh results</Button>}
        />
        <p className="break-all px-5 py-3 text-xs text-muted">Run ID <span className="font-mono">{run.run_id}</span></p>
      </Card>
      {run.status === "QUEUED" && <div role="status"><Alert tone="blue" title="Queued">Waiting for the grading worker.</Alert></div>}
      {run.status === "RUNNING" && <div role="status"><Alert tone="blue" title="Grading in progress">Both evaluators are working on this answer.</Alert></div>}
      {run.status === "FAILED" && <Alert tone="red" title="Evaluation incomplete">
        {run.failure_reason ? QUEUE_FAILURES[run.failure_reason] : "The run could not finish."}
      </Alert>}
      {run.initial && <Round title="Initial judgments" outcomes={run.initial} rubric={exactRubric} evidence={evidence} />}
      {process.env.NODE_ENV === "development" && run.status === "COMPLETED" && !run.revision_started &&
        run.initial && <DisputeSimulator key={run.run_id} runId={run.run_id} initial={run.initial} evidence={evidence}>
          {preview => <Round title="Simulated revision · Unsaved" outcomes={preview} rubric={exactRubric} evidence={evidence} />}
        </DisputeSimulator>}
      {run.revision && <Round title="Revised judgments" outcomes={run.revision} rubric={exactRubric} evidence={evidence} />}
      {run.revision_started && !run.revision && <Alert tone="blue" title="Revision in progress">Refresh to check for the revised judgments.</Alert>}
    </div>
  );
}

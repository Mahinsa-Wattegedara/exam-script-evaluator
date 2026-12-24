"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { EvaluationResults } from "@/components/evaluations/EvaluationResults";
import { Alert, Button, Card, CardHeader, PageHeader } from "@/components/shared/ui";
import { approvalQuestionId, loadEvaluationRubric, type ApprovedRubric } from "@/lib/approved-rubrics";
import { loadEvaluation, startEvaluation, type EvaluationRun, type MarkIncrement } from "@/lib/evaluations";
import { buildAnswerReady } from "@/lib/logic";
import { useStore } from "@/lib/store";
import type { State } from "@/lib/types";

type RecentRun = { id: string; label: string };
type RubricLookup = { key: string; rubric?: ApprovedRubric; error?: string };

const inputClass = "mt-1 w-full rounded-lg border border-border bg-white px-3 py-2 text-sm text-ink disabled:bg-bg";

function loadRecent(key: string): RecentRun[] {
  try {
    const items = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(items) ? items.filter(item => typeof item?.id === "string" && typeof item?.label === "string") : [];
  } catch {
    return [];
  }
}

function EvaluationWorkspace({ state, storageKey }: { state: State; storageKey: string }) {
  const answers = useMemo(() => state.answers.flatMap(record => {
    if (record.routingStatus !== "READY_FOR_AI") return [];
    const answer = buildAnswerReady(state, record);
    if (!answer || answer.transcript_version !== record.activeVersion) return [];
    const question = state.assessment.questions.find(item => item.id === record.questionId);
    return [{ id: record.id, answer, label: `${answer.pseudonymous_script_code} · ${question?.number || record.questionId} · Transcript v${answer.transcript_version}` }];
  }), [state]);
  const [answerId, setAnswerId] = useState("");
  const [increment, setIncrement] = useState<MarkIncrement>("0.5");
  const [rubricLookup, setRubricLookup] = useState<RubricLookup>();
  const [resultRubric, setResultRubric] = useState<{ runId: string; rubric: ApprovedRubric }>();
  const [recent, setRecent] = useState<RecentRun[]>([]);
  const [savedId, setSavedId] = useState("");
  const [run, setRun] = useState<EvaluationRun>();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState<"running" | "loading">();
  const selected = answers.find(item => item.id === answerId) ?? answers[0];
  const assessmentId = selected?.answer.assessment_id;
  const questionId = selected?.answer.question_id;
  const lookupKey = JSON.stringify([assessmentId, questionId]);
  // Approvals belong to the main question. OCR may leave a stale reset flag for a part.
  const approvalId = questionId && approvalQuestionId(questionId);
  const pendingReplacement = approvalId && state.assessment.pendingSchemeVersions?.[approvalId] !== undefined;
  const currentLookup = pendingReplacement
    ? { key: lookupKey, error: `Approve the replacement rubric for ${approvalId?.toUpperCase()} before grading.`, rubric: undefined }
    : rubricLookup?.key === lookupKey ? rubricLookup : undefined;
  const rubric = currentLookup?.rubric;
  const pendingRunId = run && (run.status === "QUEUED" || run.status === "RUNNING") ? run.run_id : undefined;
  const runAssessmentId = run?.assessment_id;
  const runQuestionId = run?.question_id;
  const runRubricId = run?.rubric_id;
  const runRubricVersion = run?.rubric_version;
  const runId = run?.run_id;
  // Sibling answers share a rubric ID but have different marks and criteria.
  const selectedRunRubric = rubric && rubric.rubricId === runRubricId && questionId === runQuestionId &&
    assessmentId === runAssessmentId && rubric.version === runRubricVersion ? rubric : undefined;

  useEffect(() => setRecent(loadRecent(storageKey)), [storageKey]);

  useEffect(() => {
    if (!pendingRunId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let failedReads = 0;
    const poll = async () => {
      try {
        const current = await loadEvaluation(pendingRunId, controller.signal);
        if (controller.signal.aborted) return;
        failedReads = 0;
        setRun(previous => previous?.run_id === current.run_id &&
          (previous.status === "QUEUED" || previous.status === "RUNNING") ? current : previous);
        if (current.status !== "QUEUED" && current.status !== "RUNNING") return;
      } catch {
        if (controller.signal.aborted) return;
        failedReads += 1;
        if (failedReads >= 3) {
          setMessage("Automatic updates stopped. Use Refresh results to check the saved run.");
          return;
        }
      }
      timer = setTimeout(poll, 2500);
    };
    timer = setTimeout(poll, 2500);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [pendingRunId]);

  useEffect(() => {
    if (!assessmentId || !questionId || pendingReplacement) return;
    let ignored = false;
    loadEvaluationRubric(assessmentId, questionId)
      .then(saved => { if (!ignored) setRubricLookup({ key: lookupKey, rubric: saved }); })
      .catch(error => { if (!ignored) setRubricLookup({ key: lookupKey, error: error.message }); });
    return () => { ignored = true; };
  }, [assessmentId, questionId, lookupKey, pendingReplacement]);

  useEffect(() => {
    if (!runId || !runAssessmentId || !runQuestionId || !runRubricId || !runRubricVersion || selectedRunRubric) return;
    let ignored = false;
    loadEvaluationRubric(runAssessmentId, runQuestionId, runRubricVersion)
      .then(saved => { if (!ignored && saved.rubricId === runRubricId) setResultRubric({ runId, rubric: saved }); })
      .catch(() => { /* The stored criterion IDs are still available. */ });
    return () => { ignored = true; };
  }, [runId, runAssessmentId, runQuestionId, runRubricId, runRubricVersion, selectedRunRubric]);

  function remember(item: RecentRun) {
    const next = [item, ...recent.filter(existing => existing.id !== item.id)].slice(0, 12);
    try { localStorage.setItem(storageKey, JSON.stringify(next)); } catch { /* Keep the run in this session. */ }
    setRecent(next);
  }

  async function evaluate() {
    if (!selected || !rubric || busy) return;
    const id = crypto.randomUUID();
    setBusy("running");
    setMessage("");
    setRun(undefined);
    setSavedId(id);
    remember({ id, label: `${selected.label} · Rubric v${rubric.version}` });
    try {
      setRun(await startEvaluation(id, selected.answer, rubric.version, increment));
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not start the evaluation.");
    } finally {
      setBusy(undefined);
    }
  }

  async function openRun(id: string) {
    if (!id || busy) return;
    setBusy("loading");
    setMessage("");
    setSavedId(id);
    try {
      const result = await loadEvaluation(id);
      setRun(result);
      remember({ id, label: `${result.pseudonymous_script_code} · ${result.question_id.toUpperCase()} · Transcript v${result.transcript_version} · Rubric v${result.rubric_version}` });
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not load the evaluation.");
    } finally {
      setBusy(undefined);
    }
  }

  const resultAnswer = answers.find(({ answer }) =>
    answer.assessment_id === run?.assessment_id && answer.pseudonymous_script_code === run.pseudonymous_script_code &&
    answer.question_id === run.question_id && answer.transcript_version === run.transcript_version,
  )?.answer;

  return (
    <div className="space-y-5">
      <PageHeader title="Evaluations" sub="Run independent marking and compare the two judgments before teacher review." />
      <div className="grid gap-4 lg:grid-cols-[3fr_2fr]">
        <Card>
          <CardHeader title="Run an evaluation" />
          {selected ? (
            <form className="space-y-4 p-5" onSubmit={event => { event.preventDefault(); void evaluate(); }}>
              <label className="block text-xs font-semibold text-secondary">
                Approved answer
                <select value={selected.id} onChange={event => setAnswerId(event.target.value)} disabled={!!busy} className={inputClass}>
                  {answers.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
                </select>
              </label>
              <div className="flex flex-wrap items-end gap-4">
                <label className="text-xs font-semibold text-secondary">
                  Mark increment
                  <select value={increment} disabled={!!busy} className={inputClass}
                    onChange={event => setIncrement(event.target.value === "1" ? "1" : "0.5")}>
                    <option value="0.5">Half mark</option>
                    <option value="1">Whole mark</option>
                  </select>
                </label>
                <Button type="submit" variant="primary" disabled={!rubric || !!busy}>
                  {busy === "running" ? "Submitting evaluation…" : "Run both evaluators"}
                </Button>
              </div>
              {rubric ? <p className="text-xs text-secondary">{rubric.question.number} · Approved rubric v{rubric.version} · {rubric.question.maxMarks} marks</p>
                : currentLookup?.error ? <Alert title="Approved rubric unavailable">
                  {currentLookup.error}{" "}
                  <Link href={`/rubric?q=${encodeURIComponent(approvalId || "")}`} className="font-semibold underline">Open marking scheme</Link>
                </Alert>
                : <p role="status" className="text-xs text-muted">Loading the approved rubric…</p>}
            </form>
          ) : (
            <div className="space-y-2 p-5 text-sm text-secondary">
              <p>Approve a transcript before running an evaluation.</p>
              <Link href="/scripts" className="font-semibold text-primary-text underline">Open scripts</Link>
            </div>
          )}
        </Card>
        <Card>
          <CardHeader title="Saved runs" />
          <div className="space-y-3 p-5">
            <form className="flex items-end gap-2" onSubmit={event => { event.preventDefault(); void openRun(savedId.trim()); }}>
              <label className="min-w-0 flex-1 text-xs font-semibold text-secondary">
                Evaluation run ID
                <input value={savedId} onChange={event => setSavedId(event.target.value)} disabled={!!busy} className={inputClass} />
              </label>
              <Button type="submit" disabled={!savedId.trim() || !!busy}>Open</Button>
            </form>
            {recent.length > 0 && (
              <div className="max-h-44 space-y-1 overflow-y-auto">
                {recent.map(item => (
                  <button type="button" key={item.id} onClick={() => void openRun(item.id)} disabled={!!busy}
                    className="block w-full rounded-md px-2 py-1.5 text-left text-xs text-primary-text hover:bg-bg disabled:text-muted">
                    {item.label}
                  </button>
                ))}
              </div>
            )}
          </div>
        </Card>
      </div>
      {busy && <p role="status" className="text-sm text-secondary">{busy === "running" ? "Submitting the answer for grading." : "Loading the saved evaluation…"}</p>}
      {message && <div role="alert"><Alert tone="red" title="Evaluation could not be confirmed">{message}</Alert></div>}
      {run && <EvaluationResults run={run} answer={resultAnswer}
        rubric={selectedRunRubric ?? (resultRubric?.runId === run.run_id ? resultRubric.rubric : undefined)}
        busy={!!busy} onRefresh={() => void openRun(run.run_id)} />}
    </div>
  );
}

export default function EvaluationsPage() {
  const { state, user } = useStore();
  if (user?.role !== "TEACHER") return null;
  const key = `scriptx-evaluations:${user.username}:${state.assessment.id}`;
  return <EvaluationWorkspace key={key} state={state} storageKey={key} />;
}

"use client";

import { useId } from "react";
import { countPreviewWords } from "../lib/feedback-draft-state";
import type { FeedbackDraftSelection } from "../lib/feedback-draft-state";
import { useFeedbackDraft } from "../lib/useFeedbackDraft";

const focusClass = "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-text/50 focus-visible:ring-offset-2";
const buttonClass = "rounded-lg border border-border px-3 py-2 text-sm font-medium disabled:opacity-50 " + focusClass;
const phases = {
  idle: "Ready to generate feedback.",
  unavailable: "",
  generating: "Generating feedback\u2026",
  generated: "Checked generated draft. Teacher review is required.",
  editing: "Unvalidated revision. Validate the current text before confirming review.",
  validating_edit: "Validating revision\u2026",
  edited_validated: "The edited revision passed checks. Teacher review is required.",
  generation_needs_review: "Generation returned no usable feedback draft.",
  edit_failed_checks: "The edited revision failed checks.",
  edit_error: "The revision is unvalidated.",
  error: "A current feedback draft is unavailable.",
  blocked: "Feedback access must be re-established before continuing.",
};

export function FeedbackPreview({ selection }: { selection: FeedbackDraftSelection }) {
  const model = useFeedbackDraft(selection);
  return <FeedbackPreviewPanel model={model} />;
}

export function FeedbackPreviewPanel({ model }: { model: ReturnType<typeof useFeedbackDraft> }) {
  const id = useId();
  const { selection, draft } = model;
  const ready = selection.status === "ready" && draft.phase !== "blocked";
  const current = "original" in draft ? draft : null;
  const original = current?.original.response;
  const checked = draft.phase === "edited_validated" ? draft.checked : null;
  const words = current ? countPreviewWords(current.revision.edited_text) : 0;
  const trustedMarks = checked?.trusted_mark_summary ?? original?.trusted_mark_summary;
  const warnings = original ? [...new Set([...original.warnings, ...original.draft.warnings])] : [];
  const review = "review" in draft ? draft.review : null;
  const source = original?.status === "validated_fallback" ? "Validated template fallback"
    : original?.returned_source === "llm_api" ? "LLM-generated feedback" : "Template-generated feedback";

  return (
    <section aria-labelledby={id + "-heading"} className="space-y-4 rounded-xl border border-border bg-card p-4">
      <h2 id={id + "-heading"} className="text-lg font-semibold">Feedback</h2>
      <p role="status" className="text-sm">
        {selection.status === "unavailable" ? selection.message : phases[draft.phase]}
      </p>
      {ready && (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <caption className="mb-2 text-left font-medium">Selected marks</caption>
            <thead>
              <tr>
                <th scope="col">Criterion</th>
                <th scope="col">Coverage</th>
                <th scope="col">Awarded</th>
                <th scope="col">Maximum</th>
              </tr>
            </thead>
            <tbody>
              {selection.request.criteria.map((row) => (
                <tr className="border-t border-border" key={row.criterion_id}>
                  <th scope="row" className="py-1 font-medium">{row.criterion_id}</th>
                  <td>{row.status}</td>
                  <td>{row.awarded_marks}</td>
                  <td>{selection.maximums[row.criterion_id]}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {trustedMarks && (
            <p className="mt-2 text-sm">
              {checked ? "Checked revision total" : "Checked generation total"}{" "}
              {trustedMarks.total_awarded}/{trustedMarks.total_maximum}
            </p>
          )}
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <button type="button" className={buttonClass} disabled={!model.canGenerate} onClick={model.generate}>Generate Feedback</button>
        {model.canCancel && <button type="button" className={buttonClass} onClick={model.cancel}>Cancel Request</button>}
        {model.canClear && <button type="button" className={buttonClass} onClick={model.clear}>Clear Draft</button>}
      </div>
      {"message" in draft && (
        <p role={draft.phase === "generation_needs_review" ? "status" : "alert"} className="text-sm">{draft.message}</p>
      )}
      {current && (
        <div className="space-y-3">
          <p className="text-sm">Original source <strong>{source}</strong></p>
          {original?.status === "validated_fallback" && <p className="text-sm">A template supplied the checked fallback.</p>}
          {warnings.length > 0 && (
            <ul aria-label="Generation warnings" className="list-disc pl-5 text-sm">
              {warnings.map((warning) => <li key={warning}>{warning}</li>)}
            </ul>
          )}
          <label htmlFor={id + "-text"} className="block text-sm font-medium">
            {draft.phase === "generated" ? "Feedback text" : "Teacher-edited feedback text"}
          </label>
          <textarea
            id={id + "-text"}
            aria-describedby={id + "-words"}
            className={"w-full rounded-lg border border-border bg-background p-2 text-sm " + focusClass}
            rows={7}
            value={current.revision.edited_text}
            disabled={!model.canEdit}
            onChange={(event) => model.editText(event.target.value)}
          />
          <p id={id + "-words"} className="text-sm">
            {words} {words === 1 ? "word" : "words"}. Required range 40–100 words.
            {words < 40 ? " Add more detail." : words > 100 ? " Shorten the feedback." : ""}
          </p>
          <dl className="text-sm">
            <dt className="font-medium">Criterion references</dt>
            <dd>{current.revision.criterion_ids.join(", ") || "None"}</dd>
            <dt className="font-medium">Evidence references</dt>
            <dd>{current.revision.evidence_span_ids.join(", ") || "None"}</dd>
          </dl>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={buttonClass} disabled={!model.canValidate} onClick={model.validate}>Validate Revision</button>
            <button type="button" className={buttonClass} disabled={!model.canReset} onClick={model.reset}>Reset to Original</button>
          </div>
          {draft.phase === "edit_failed_checks" && (
            <ul role="alert" aria-label="Validation issues" className="list-disc pl-5 text-sm">
              {draft.issues.map((issue) => <li key={issue.code}>{issue.message}</li>)}
            </ul>
          )}
          <button type="button" className={buttonClass} disabled={!model.canReview} onClick={model.confirm}>
            I have reviewed this feedback against the approved rubric, selected marks and answer evidence.
          </button>
          {review && <p role="status" className="text-sm">Teacher review confirmed for the current draft on this screen.</p>}
        </div>
      )}
      <p className="text-sm">Review confirmation is local to this preview. Publication is unavailable here.</p>
    </section>
  );
}

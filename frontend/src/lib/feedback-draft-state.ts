import { buildFeedbackEditRequest, parseFeedbackGenerationRequest, safeFeedbackHttpError } from "./feedback";
import type { requestFeedback, validateEditedFeedback } from "./feedback";
import type {
  CapturedFeedbackOriginal, FeedbackAPICriterionSelection, FeedbackApprovedMaximums, FeedbackEditAPIRequest, FeedbackEditResponse,
  FeedbackGenerationAPIRequest, FeedbackGenerationResponse, FeedbackTransportFailure,
} from "./feedback-types";

const unavailableMessages = {
  selection: "Select an answer to start feedback.",
  source: "An approved rubric and answer source are required.",
  marks: "Exact approved marks are required.",
  session: "An active teacher session is required.",
};

export type FeedbackDraftSelection =
  | { status: "unavailable"; reason: keyof typeof unavailableMessages }
  | {
      status: "ready";
      request: FeedbackGenerationAPIRequest;
      maximums: FeedbackApprovedMaximums;
      /** Change this when an approved source fact changes outside the public request. */
      sourceIdentity: string;
      /** Caller-owned opaque local epoch. Never pass a session token. */
      sessionScope: string;
    };

export type PreparedFeedbackSelection =
  | { status: "unavailable"; key: string; message: string }
  | { status: "ready"; key: string; request: FeedbackGenerationAPIRequest; maximums: FeedbackApprovedMaximums; sessionScope: string };

function freeze<T>(value: T): T {
  if (value && typeof value === "object" && !Object.isFrozen(value)) {
    for (const entry of Object.values(value)) freeze(entry);
    Object.freeze(value);
  }
  return value;
}

function unavailable(reason: keyof typeof unavailableMessages): PreparedFeedbackSelection {
  return freeze({ status: "unavailable", key: JSON.stringify(["unavailable", reason]), message: unavailableMessages[reason] });
}

function exactMarkUnits(value: unknown): bigint | null {
  const scale = 32;
  if (typeof value !== "string" || value.length > scale || value.trim() !== value
      || !/^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$/.test(value)) return null;
  const [whole, fraction = ""] = value.split(".");
  return BigInt(whole + fraction.padEnd(scale, "0"));
}

// Check local consistency. Approved partial-credit membership belongs to the request builder and backend.
function matchesApprovedMaximum(row: FeedbackAPICriterionSelection, maximum: bigint): boolean {
  const awarded = exactMarkUnits(row.awarded_marks);
  if (awarded === null) return false;
  switch (row.status) {
    case "COVERED": return awarded === maximum;
    case "PARTIAL": return awarded > 0n && awarded < maximum;
    case "MISSING": return awarded === 0n;
  }
}

export function prepareFeedbackSelection(selection: FeedbackDraftSelection): PreparedFeedbackSelection {
  if (selection.status === "unavailable") return unavailable(selection.reason);
  if (typeof selection.sessionScope !== "string" || !selection.sessionScope.trim()) return unavailable("session");
  if (typeof selection.sourceIdentity !== "string" || !selection.sourceIdentity.trim()) return unavailable("source");
  const criteria = selection.request?.criteria;
  if (!Array.isArray(criteria) || !criteria.length) return unavailable("selection");
  const pairs: [string, string][] = [];
  const maximums = selection.maximums;
  if (!maximums || typeof maximums !== "object" || Object.keys(maximums).length !== criteria.length) {
    return unavailable("marks");
  }
  // Check marks before the public parser so status/award mismatches use the safe marks message.
  for (const row of criteria) {
    const id = row?.criterion_id;
    if (typeof id !== "string") return unavailable("selection");
    if (!Object.hasOwn(maximums, id)) return unavailable("marks");
    const maximum = maximums[id];
    const units = exactMarkUnits(maximum);
    if (units === null || units <= 0n || !matchesApprovedMaximum(row, units)) return unavailable("marks");
    pairs.push([id, maximum]);
  }

  const request = parseFeedbackGenerationRequest(selection.request);
  if (!request) return unavailable("selection");
  const key = JSON.stringify(["ready", request, pairs, selection.sourceIdentity, selection.sessionScope]);
  return freeze({ status: "ready", key, request, maximums: Object.fromEntries(pairs), sessionScope: selection.sessionScope });
}

export function countPreviewWords(text: string): number {
  // The installed Group A counter is private. Mirror Python's str.split() here for display.
  return text.match(/[^\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/gu)?.length ?? 0;
}

type Generated = Exclude<FeedbackGenerationResponse, { status: "needs_teacher_review" }>;
type CheckedEdit = Extract<FeedbackEditResponse, { status: "checks_passed" }>;
type FailedEdit = Extract<FeedbackEditResponse, { status: "failed_checks" }>;

type Original = { response: Generated; context: CapturedFeedbackOriginal };
type Revision = Pick<FeedbackEditAPIRequest, "edited_text" | "criterion_ids" | "evidence_span_ids"> & { identity: string };
type Editable = { original: Original; revision: Revision };

export type FeedbackLocalReview = {
  selectionIdentity: string;
  epoch: number;
  revisionIdentity: string;
  inputFingerprint: string;
  originalContentFingerprint: string;
  editedContentFingerprint: string | null;
};

export type FeedbackDraftState =
  | { phase: "idle" | "unavailable" | "generating" }
  | { phase: "generation_needs_review" | "error" | "blocked"; message: string }
  | (Editable & { phase: "generated"; review: FeedbackLocalReview | null })
  | (Editable & { phase: "editing" | "validating_edit" })
  | (Editable & { phase: "edited_validated"; checked: CheckedEdit; review: FeedbackLocalReview | null })
  | (Editable & { phase: "edit_failed_checks"; issues: FailedEdit["issues"] })
  | (Editable & { phase: "edit_error"; message: string });

export type FeedbackDraftSnapshot = Readonly<{
  selection: PreparedFeedbackSelection | null;
  epoch: number;
  draft: FeedbackDraftState;
}>;

type Operations = { requestFeedback: typeof requestFeedback; validateEditedFeedback: typeof validateEditedFeedback };
type Operation = {
  id: number;
  epoch: number;
  selectionKey: string;
  controller: AbortController;
} & (
  | { kind: "generate" }
  | { kind: "validate"; original: Original; revisionIdentity: string }
);

function failureMessage(outcome: FeedbackTransportFailure): string {
  switch (outcome.kind) {
    case "http_error": return safeFeedbackHttpError(outcome.status).detail;
    case "cancelled": return "The feedback request was cancelled.";
    case "invalid_request": return "Check the selected marks and feedback inputs.";
    case "invalid_response": return "The feedback service returned an unusable response.";
    case "unavailable": return "The feedback service is currently unavailable.";
  }
}

export function feedbackDraftActions(view: Pick<FeedbackDraftSnapshot, "selection" | "draft"> | null) {
  const draft = view?.draft;
  const ready = view?.selection?.status === "ready";
  const pending = draft?.phase === "generating" || draft?.phase === "validating_edit";
  const editable = !!draft && "original" in draft;
  const reviewable = draft?.phase === "generated" || draft?.phase === "edited_validated";
  return {
    canGenerate: ready && !pending && draft?.phase !== "blocked",
    canValidate: ready && editable && !pending,
    canEdit: ready && editable,
    canReview: ready && reviewable && !draft.review,
    canReset: ready && editable && !pending,
    canClear: ready && !pending && draft?.phase !== "idle" && draft?.phase !== "blocked",
    canCancel: ready && pending,
  };
}

/** Owns one local lifecycle. The hook calls connect/select/disconnect at React commit boundaries. */
export function createFeedbackDraftController(api: Operations) {
  let connected = false;
  let requestNumber = 0;
  let revisionNumber = 0;
  let active: Operation | null = null;
  let snapshot: FeedbackDraftSnapshot = freeze({ selection: null, epoch: 0, draft: { phase: "unavailable" } });
  const listeners = new Set<() => void>();
  const blockedSessions = new Map<string, string>();
  const blockedSelections = new Map<string, string>();

  function notify() {
    for (const listener of listeners) listener();
  }

  function publish(draft: FeedbackDraftState) {
    snapshot = freeze({ ...snapshot, draft });
    notify();
  }

  function takeActive() {
    const previous = active;
    active = null;
    return previous;
  }

  function select(selection: PreparedFeedbackSelection) {
    if (!connected || snapshot.selection?.key === selection.key) return;
    const previous = takeActive();
    let draft: FeedbackDraftState = { phase: "unavailable" };
    if (selection.status === "ready") {
      const message = blockedSessions.get(selection.sessionScope) ?? blockedSelections.get(selection.key);
      draft = message ? { phase: "blocked", message } : { phase: "idle" };
    }
    snapshot = freeze({ selection, epoch: snapshot.epoch + 1, draft });
    previous?.controller.abort();
    notify();
  }

  function disconnect() {
    if (!connected) return;
    connected = false;
    blockedSessions.clear();
    blockedSelections.clear();
    snapshot = freeze({ selection: null, epoch: snapshot.epoch + 1, draft: { phase: "unavailable" } });
    takeActive()?.controller.abort();
  }

  function revision(original: Original, text: string): Revision {
    const { criterion_ids, evidence_span_ids } = original.response.draft;
    return makeRevision(original, text, criterion_ids, evidence_span_ids);
  }

  function makeRevision(original: Original, text: string, criteria: readonly string[], evidence: readonly string[]): Revision {
    return freeze({
      edited_text: text, criterion_ids: [...criteria], evidence_span_ids: [...evidence],
      identity: JSON.stringify([snapshot.selection?.key, snapshot.epoch, ++revisionNumber,
        original.context.input_fingerprint, original.context.original_content_fingerprint, text, criteria, evidence]),
    });
  }

  function owns(view: FeedbackDraftSnapshot) {
    return connected && view === snapshot && snapshot.selection?.status === "ready";
  }

  function requestIdentity(view: FeedbackDraftSnapshot) {
    return { id: ++requestNumber, epoch: view.epoch, selectionKey: view.selection!.key, controller: new AbortController() };
  }

  function accepts(op: Operation) {
    if (!connected || active?.id !== op.id || active.kind !== op.kind || op.controller.signal.aborted
        || snapshot.epoch !== op.epoch || snapshot.selection?.key !== op.selectionKey) return false;
    if (op.kind === "generate") return snapshot.draft.phase === "generating";
    const draft = snapshot.draft;
    return draft.phase === "validating_edit" && draft.original === op.original
      && draft.revision.identity === op.revisionIdentity;
  }

  function settle(op: Operation, draft: FeedbackDraftState) {
    if (!accepts(op)) return;
    active = null;
    publish(draft);
  }

  function operationFailure(outcome: FeedbackTransportFailure, editing?: Editable): FeedbackDraftState {
    const message = failureMessage(outcome);
    const selection = snapshot.selection;
    if (selection?.status === "ready" && outcome.kind === "http_error" && [401, 403, 404, 409].includes(outcome.status)) {
      if (outcome.status === 401) blockedSessions.set(selection.sessionScope, message);
      else blockedSelections.set(selection.key, message);
      return { phase: "blocked", message };
    }
    if (editing && outcome.kind !== "invalid_response" && !(outcome.kind === "http_error" && outcome.status === 502)) return { ...editing, phase: "edit_error", message };
    return { phase: "error", message };
  }

  async function generate(view: FeedbackDraftSnapshot) {
    if (!owns(view) || active || !feedbackDraftActions(view).canGenerate || view.selection?.status !== "ready") return;
    const { request, maximums } = view.selection;
    const op: Operation = { ...requestIdentity(view), kind: "generate" };
    active = op;
    publish({ phase: "generating" });
    if (!accepts(op)) return;
    try {
      const outcome = await api.requestFeedback(request, op.controller.signal, maximums);
      if (!accepts(op)) return;
      if (!outcome.ok) {
        settle(op, operationFailure(outcome));
      } else if (outcome.response.status === "needs_teacher_review") {
        settle(op, { phase: "generation_needs_review", message: outcome.response.message });
      } else if (outcome.original) {
        const original = freeze(structuredClone({ response: outcome.response, context: outcome.original }));
        settle(op, { phase: "generated", original, revision: revision(original, original.response.draft.feedback_text), review: null });
      } else {
        settle(op, { phase: "error", message: "The feedback service returned an unusable response." });
      }
    } catch {
      settle(op, { phase: "error", message: "The feedback request could not be completed." });
    }
  }

  async function validate(view: FeedbackDraftSnapshot) {
    if (!owns(view) || active || !feedbackDraftActions(view).canValidate || !("original" in view.draft)) return;
    const { original, revision } = view.draft;
    const editing = { original, revision };
    const request = buildFeedbackEditRequest(original.context, revision);
    if (!request) {
      publish({ ...editing, phase: "edit_error", message: "Check the edited feedback inputs before validating." });
      return;
    }
    const op: Operation = { ...requestIdentity(view), kind: "validate", original, revisionIdentity: revision.identity };
    active = op;
    publish({ ...editing, phase: "validating_edit" });
    if (!accepts(op)) return;
    try {
      const outcome = await api.validateEditedFeedback(request, original.context, op.controller.signal);
      if (!accepts(op)) return;
      if (!outcome.ok) {
        settle(op, operationFailure(outcome, editing));
      } else if (outcome.response.status === "checks_passed") {
        settle(op, { ...editing, phase: "edited_validated", checked: structuredClone(outcome.response), review: null });
      } else {
        settle(op, { ...editing, phase: "edit_failed_checks", issues: structuredClone(outcome.response.issues) });
      }
    } catch {
      settle(op, { phase: "error", message: "The feedback request could not be completed. Generate a new draft." });
    }
  }

  function editText(view: FeedbackDraftSnapshot, text: string) {
    const draft = snapshot.draft;
    if (!owns(view) || !("original" in draft) || text === draft.revision.edited_text) return;
    const previous = takeActive();
    publish({ phase: "editing", original: draft.original, revision: revision(draft.original, text) });
    previous?.controller.abort();
  }

  function reset(view: FeedbackDraftSnapshot) {
    if (!owns(view) || !feedbackDraftActions(view).canReset || !("original" in view.draft)) return;
    const { original } = view.draft;
    const text = original.response.draft;
    publish({ phase: "generated", original,
      revision: makeRevision(original, text.feedback_text, text.criterion_ids, text.evidence_span_ids), review: null });
  }

  function cancel(view: FeedbackDraftSnapshot) {
    if (!owns(view) || !active || !feedbackDraftActions(view).canCancel) return;
    const previous = takeActive();
    const draft = view.draft;
    if (draft.phase === "validating_edit") {
      publish({ phase: "edit_error", original: draft.original, revision: draft.revision, message: "The feedback request was cancelled." });
    } else {
      publish({ phase: "error", message: "The feedback request was cancelled." });
    }
    previous?.controller.abort();
  }

  function confirm(view: FeedbackDraftSnapshot) {
    const draft = view.draft;
    if (!owns(view) || active || !feedbackDraftActions(view).canReview
        || (draft.phase !== "generated" && draft.phase !== "edited_validated")) return;
    const { input_fingerprint, original_content_fingerprint } = draft.original.context;
    publish({ ...draft, review: {
      selectionIdentity: view.selection!.key, epoch: view.epoch, revisionIdentity: draft.revision.identity,
      inputFingerprint: input_fingerprint, originalContentFingerprint: original_content_fingerprint,
      editedContentFingerprint: draft.phase === "edited_validated" ? draft.checked.candidate.edited_content_fingerprint : null,
    } });
  }

  return {
    connect() { connected = true; },
    disconnect, select,
    subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; },
    getSnapshot: () => snapshot,
    generate, validate, editText, reset, cancel, confirm,
    clear(view: FeedbackDraftSnapshot) {
      if (owns(view) && !active && feedbackDraftActions(view).canClear) publish({ phase: "idle" });
    },
  };
}

"use client";

import { useState } from "react";

type ScenarioId =
  | "agreement_clean"
  | "equal_total_dispute"
  | "threshold_exceeded"
  | "post_revision_deadlock";
type AblationMode = "no_exchange" | "score_exchange" | "evidence_exchange";

type EvidenceSpan = {
  span_id: string;
  text: string;
};

type CriterionMark = {
  criterion_id: string;
  description: string;
  max_mark: number;
  initial_mark: number;
  revised_mark: number;
  evidence_spans: EvidenceSpan[];
};

type AgentResult = {
  agent_id: "A" | "B";
  label: string;
  criteria: CriterionMark[];
  initial_total: number;
  revised_total: number;
  revision_action: "REVISED" | "RETAINED";
};

type FipaAclMessage = {
  message_id: string;
  workflow_stage: "PEER_EXCHANGE" | "REVISION";
  performative: "inform" | "propose";
  sender: string;
  receiver: string;
  sender_role: "EVALUATOR_A" | "EVALUATOR_B";
  receiver_role: "EVALUATOR_A" | "EVALUATOR_B";
  content: Record<string, unknown>;
  language: string;
  ontology: string;
  protocol: string;
  conversation_id: string;
  reply_with: string;
  in_reply_to: string | null;
  reply_by: string | null;
  timestamp_utc: string;
  idempotency_key: string;
};

type AgentDemoStartedEvent = {
  event: "started";
  run_id: string;
  scenario_id: ScenarioId;
  ablation_mode: AblationMode;
};

type AgentDemoMessageEvent = {
  event: "message";
  run_id: string;
  sequence: number;
  message: FipaAclMessage;
};

type AgentDemoCompletedEvent = {
  event: "completed";
  run_id: string;
  scenario_id: ScenarioId;
  ablation_mode: AblationMode;
  agents: AgentResult[];
  summary: {
    final_routing: "ACCEPTED_PROVISIONAL" | "REFER_TO_TEACHER";
    reason_codes: string[];
    total_message_count: number;
    token_totals: {
      input_tokens: number;
      output_tokens: number;
      total_tokens: number;
    };
    cost_usd: number;
  };
};

type AgentDemoErrorEvent = {
  event: "error";
  run_id: string;
  error: string;
};

type AgentDemoEvent =
  | AgentDemoStartedEvent
  | AgentDemoMessageEvent
  | AgentDemoCompletedEvent
  | AgentDemoErrorEvent;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function parseSseEvent(block: string): AgentDemoEvent {
  let eventName = "";
  const data: string[] = [];

  for (const line of block.replace(/\r/g, "").split("\n")) {
    if (line.startsWith("event:")) eventName = line.slice(6).trim();
    if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  if (!eventName || data.length === 0) {
    throw new Error("The simulation stream returned a malformed event.");
  }

  const parsed: unknown = JSON.parse(data.join("\n"));
  if (!isRecord(parsed) || parsed.event !== eventName || typeof parsed.run_id !== "string") {
    throw new Error("The simulation stream returned an invalid event payload.");
  }

  if (
    eventName === "started" &&
    typeof parsed.scenario_id === "string" &&
    typeof parsed.ablation_mode === "string"
  ) {
    return parsed as AgentDemoStartedEvent;
  }
  if (
    eventName === "message" &&
    typeof parsed.sequence === "number" &&
    isRecord(parsed.message) &&
    typeof parsed.message.message_id === "string"
  ) {
    return parsed as AgentDemoMessageEvent;
  }
  if (
    eventName === "completed" &&
    Array.isArray(parsed.agents) &&
    isRecord(parsed.summary) &&
    typeof parsed.summary.final_routing === "string"
  ) {
    return parsed as AgentDemoCompletedEvent;
  }
  if (eventName === "error" && typeof parsed.error === "string") {
    return parsed as AgentDemoErrorEvent;
  }
  throw new Error("The simulation stream returned an unsupported event.");
}

const SCENARIOS: { id: ScenarioId; label: string }[] = [
  { id: "agreement_clean", label: "Clean agreement" },
  { id: "equal_total_dispute", label: "Equal-total dispute" },
  { id: "threshold_exceeded", label: "Threshold exceeded" },
  { id: "post_revision_deadlock", label: "Post-revision deadlock" },
];

const ABLATION_MODES: { id: AblationMode; label: string }[] = [
  { id: "no_exchange", label: "No exchange" },
  { id: "score_exchange", label: "Score exchange" },
  { id: "evidence_exchange", label: "Evidence exchange" },
];

function getErrorMessage(body: unknown, fallback: string): string {
  if (
    typeof body === "object" &&
    body !== null &&
    "error" in body &&
    typeof body.error === "string"
  ) {
    return body.error;
  }
  return fallback;
}

function formatMark(mark: number): string {
  return Number.isInteger(mark) ? String(mark) : mark.toFixed(1);
}

function AgentCard({ agent }: { agent: AgentResult }) {
  return (
    <article className="rounded-2xl border border-[#e4e7ef] bg-white p-5 shadow-2xs">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs font-bold uppercase tracking-[0.12em] text-[#6b7280]">
            Evaluator {agent.agent_id}
          </p>
          <h3 className="mt-1 text-lg font-semibold text-[#111827]">{agent.label}</h3>
        </div>
        <span
          className={`rounded-full px-3 py-1 text-xs font-bold ${
            agent.revision_action === "REVISED"
              ? "bg-indigo-50 text-indigo-800"
              : "bg-slate-100 text-slate-700"
          }`}
        >
          {agent.revision_action}
        </span>
      </div>

      <div className="mt-5 space-y-4">
        {agent.criteria.map((criterion) => (
          <div key={criterion.criterion_id} className="border-t border-slate-100 pt-3">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <p className="text-sm font-semibold text-[#111827]">
                {criterion.criterion_id} · {criterion.description}
              </p>
              <p className="shrink-0 text-xs font-medium text-slate-600">
                Initial {formatMark(criterion.initial_mark)} → Revised{" "}
                {formatMark(criterion.revised_mark)} / {formatMark(criterion.max_mark)}
              </p>
            </div>
            {criterion.evidence_spans.length > 0 && (
              <ul className="mt-2 space-y-1">
                {criterion.evidence_spans.map((span) => (
                  <li key={span.span_id} className="text-xs leading-relaxed text-slate-600">
                    <span className="mr-1.5 rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-700">
                      {span.span_id}
                    </span>
                    {span.text}
                  </li>
                ))}
              </ul>
            )}
          </div>
        ))}
      </div>

      <div className="mt-5 grid grid-cols-2 gap-3 rounded-xl bg-slate-50 p-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
            Initial total
          </p>
          <p className="mt-1 text-lg font-bold text-slate-800">{formatMark(agent.initial_total)}</p>
        </div>
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
            Revised total
          </p>
          <p className="mt-1 text-lg font-bold text-slate-800">{formatMark(agent.revised_total)}</p>
        </div>
      </div>
    </article>
  );
}

function MessageCard({
  message,
  evidenceExchange,
}: {
  message: FipaAclMessage;
  evidenceExchange: boolean;
}) {
  const peerScoreMasked =
    evidenceExchange && message.content.peer_scores_masked === true;

  return (
    <article className="relative rounded-xl border border-slate-200 bg-white p-4">
      <span className="absolute -left-[25px] top-5 size-3 rounded-full border-2 border-white bg-indigo-500 ring-1 ring-indigo-200" />
      <div className="flex flex-wrap items-center gap-2">
        <span className="rounded bg-indigo-50 px-2 py-1 text-[11px] font-bold text-indigo-800">
          {message.workflow_stage}
        </span>
        <span className="rounded bg-slate-100 px-2 py-1 font-mono text-[11px] font-semibold text-slate-700">
          {message.performative.toUpperCase()}
        </span>
        {peerScoreMasked && (
          <span className="rounded bg-amber-100 px-2 py-1 text-[11px] font-bold text-amber-900">
            PEER SCORE MASKED
          </span>
        )}
      </div>
      <p className="mt-2 text-sm font-semibold text-[#111827]">
        {message.sender_role} <span aria-hidden="true">→</span> {message.receiver_role}
      </p>
      <dl className="mt-3 grid gap-2 text-xs sm:grid-cols-2">
        <div>
          <dt className="font-semibold text-slate-500">timestamp_utc</dt>
          <dd className="mt-0.5 break-all font-mono text-slate-700">{message.timestamp_utc}</dd>
        </div>
        <div>
          <dt className="font-semibold text-slate-500">idempotency_key</dt>
          <dd className="mt-0.5 break-all font-mono text-slate-700">{message.idempotency_key}</dd>
        </div>
      </dl>
      <details className="mt-3 rounded-lg border border-slate-200 bg-slate-50">
        <summary className="cursor-pointer px-3 py-2 text-xs font-semibold text-indigo-800">
          Inspect message JSON
        </summary>
        <div className="border-t border-slate-200 p-3">
          {peerScoreMasked && (
            <p className="mb-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-semibold text-amber-900">
              Evidence-only exchange: `peer_score` is masked as `null`; scores are not shared.
            </p>
          )}
          <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-slate-800">
            {JSON.stringify(message, null, 2)}
          </pre>
        </div>
      </details>
    </article>
  );
}

export function AdminAgentDemo() {
  const [scenarioId, setScenarioId] = useState<ScenarioId>("agreement_clean");
  const [ablationMode, setAblationMode] = useState<AblationMode>("evidence_exchange");
  const [result, setResult] = useState<AgentDemoCompletedEvent | null>(null);
  const [messages, setMessages] = useState<AgentDemoMessageEvent[]>([]);
  const [runId, setRunId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function runSimulation() {
    setLoading(true);
    setError(null);
    setResult(null);
    setMessages([]);
    setRunId(null);

    try {
      const response = await fetch("/api/admin/agent-demo/simulations", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ scenario_id: scenarioId, ablation_mode: ablationMode }),
      });
      if (!response.ok) {
        const body: unknown = await response.json().catch(() => null);
        throw new Error(getErrorMessage(body, "The simulation request failed."));
      }
      if (!response.body) {
        throw new Error("The simulation backend did not provide an event stream.");
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let completed = false;

      function handleEvent(event: AgentDemoEvent) {
        if (event.event === "started") {
          setRunId(event.run_id);
        } else if (event.event === "message") {
          setMessages((current) => [...current, event]);
        } else if (event.event === "completed") {
          completed = true;
          setResult(event);
        } else {
          throw new Error(event.error);
        }
      }

      try {
        while (true) {
          const { value, done } = await reader.read();
          buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });

          let boundary = buffer.indexOf("\n\n");
          while (boundary >= 0) {
            const block = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            if (block.trim()) handleEvent(parseSseEvent(block));
            boundary = buffer.indexOf("\n\n");
          }

          if (done) {
            if (buffer.trim()) handleEvent(parseSseEvent(buffer));
            break;
          }
        }
      } finally {
        reader.releaseLock();
      }

      if (!completed) {
        throw new Error("The simulation stream ended before it reported completion.");
      }
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : "An unexpected error occurred while running the simulation.",
      );
    } finally {
      setLoading(false);
    }
  }

  const orderedMessages = [...messages].sort(
    (first, second) =>
      Date.parse(first.message.timestamp_utc) - Date.parse(second.message.timestamp_utc),
  );
  const accepted = result?.summary.final_routing === "ACCEPTED_PROVISIONAL";

  return (
    <section
      aria-labelledby="admin-agent-demo-title"
      className="space-y-5 rounded-2xl border border-[#e4e7ef] bg-white p-5 shadow-2xs sm:p-6"
    >
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <span className="inline-flex rounded-full border border-amber-200 bg-amber-50 px-3 py-1 text-[11px] font-bold uppercase tracking-wide text-amber-900">
            Backend simulation view · interim demo
          </span>
          <h2
            id="admin-agent-demo-title"
            className="mt-3 font-['Plus_Jakarta_Sans'] text-xl font-bold text-[#111827]"
          >
            Multi-agent evaluation
          </h2>
          <p className="mt-1 max-w-3xl text-sm leading-relaxed text-[#6b7280]">
            Deterministic evaluation fixtures exchanged by two SPADE agents using FIPA ACL.
            Messages and run summaries are persisted to Supabase before they appear here; no real
            scripts are graded.
          </p>
        </div>
      </div>

      <div className="grid gap-4 rounded-xl border border-slate-200 bg-slate-50 p-4 md:grid-cols-[1fr_1fr_auto] md:items-end">
        <div>
          <label
            htmlFor="agent-demo-scenario"
            className="mb-1.5 block text-xs font-bold text-slate-700"
          >
            Scenario ID
          </label>
          <select
            id="agent-demo-scenario"
            value={scenarioId}
            onChange={(event) => {
              setScenarioId(event.target.value as ScenarioId);
              setResult(null);
              setMessages([]);
              setRunId(null);
              setError(null);
            }}
            disabled={loading}
            className="h-11 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-800 focus:border-indigo-500 focus:outline-none disabled:opacity-60"
          >
            {SCENARIOS.map((scenario) => (
              <option key={scenario.id} value={scenario.id}>
                {scenario.label} · {scenario.id}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label
            htmlFor="agent-demo-ablation"
            className="mb-1.5 block text-xs font-bold text-slate-700"
          >
            Ablation mode
          </label>
          <select
            id="agent-demo-ablation"
            value={ablationMode}
            onChange={(event) => {
              setAblationMode(event.target.value as AblationMode);
              setResult(null);
              setMessages([]);
              setRunId(null);
              setError(null);
            }}
            disabled={loading}
            className="h-11 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-800 focus:border-indigo-500 focus:outline-none disabled:opacity-60"
          >
            {ABLATION_MODES.map((mode) => (
              <option key={mode.id} value={mode.id}>
                {mode.label} · {mode.id}
              </option>
            ))}
          </select>
        </div>

        <button
          type="button"
          onClick={runSimulation}
          disabled={loading}
          className="inline-flex h-11 items-center justify-center gap-2 rounded-lg bg-[#4338ca] px-5 text-sm font-semibold text-white transition hover:bg-[#3730a3] disabled:cursor-wait disabled:opacity-70"
        >
          {loading && (
            <span
              aria-hidden="true"
              className="size-4 animate-spin rounded-full border-2 border-white/40 border-t-white"
            />
          )}
          {loading ? "Running simulation…" : "Run Simulation"}
        </button>
      </div>

      {error && (
        <div
          role="alert"
          className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-900"
        >
          <p className="font-bold">Simulation failed</p>
          <p className="mt-1">{error}</p>
        </div>
      )}

      {loading && (
        <p role="status" className="text-sm font-medium text-indigo-800">
          {messages.length > 0
            ? `Simulation running · ${messages.length} ACL message${messages.length === 1 ? "" : "s"} received`
            : "Starting the selected backend simulation…"}
        </p>
      )}

      {(runId || result || messages.length > 0) && (
        <div className="space-y-5">
          {result && (
            <>
              <div
                role="status"
                className={`rounded-xl border p-4 ${
                  accepted
                    ? "border-emerald-200 bg-emerald-50 text-emerald-950"
                    : "border-amber-200 bg-amber-50 text-amber-950"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <p className="text-[11px] font-bold uppercase tracking-wide opacity-75">
                      Final routing · simulated
                    </p>
                    <p className="mt-1 text-lg font-extrabold">{result.summary.final_routing}</p>
                  </div>
                  <span className="rounded-lg bg-white/70 px-3 py-2 text-sm font-bold">
                    {result.summary.total_message_count} messages
                  </span>
                </div>
                <div className="mt-3 flex flex-wrap items-center gap-2">
                  <span className="text-xs font-semibold opacity-80">Reason codes</span>
                  {result.summary.reason_codes.map((reasonCode) => (
                    <span
                      key={reasonCode}
                      className="rounded-full bg-white/75 px-2.5 py-1 font-mono text-[11px] font-semibold"
                    >
                      {reasonCode}
                    </span>
                  ))}
                </div>
                <div className="mt-4 grid gap-3 border-t border-current/10 pt-3 text-xs sm:grid-cols-3">
                  <p>
                    <span className="font-semibold">Tokens:</span>{" "}
                    {result.summary.token_totals.total_tokens.toLocaleString()} total
                    <span className="block opacity-75">
                      {result.summary.token_totals.input_tokens.toLocaleString()} in ·{" "}
                      {result.summary.token_totals.output_tokens.toLocaleString()} out
                    </span>
                  </p>
                  <p>
                    <span className="font-semibold">Estimated cost:</span> $
                    {result.summary.cost_usd.toFixed(4)} USD
                  </p>
                  <p className="sm:text-right">Illustrative simulation totals only</p>
                </div>
              </div>

              <div className="grid gap-4 lg:grid-cols-2">
                {result.agents.map((agent) => (
                  <AgentCard key={agent.agent_id} agent={agent} />
                ))}
              </div>
            </>
          )}

          <section aria-labelledby="agent-demo-message-feed-title" className="space-y-3">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h3
                id="agent-demo-message-feed-title"
                className="text-base font-bold text-[#111827]"
              >
                FIPA ACL message feed
              </h3>
              <p className="text-xs text-slate-500">
                {runId ? `Run ${runId} · ` : ""}Chronological · streamed live · timestamps in UTC
              </p>
            </div>
            {orderedMessages.length > 0 ? (
              <ol className="ml-3 space-y-3 border-l-2 border-indigo-100 pl-5">
                {orderedMessages.map(({ message }) => (
                  <li key={message.message_id}>
                    <MessageCard
                      message={message}
                      evidenceExchange={ablationMode === "evidence_exchange"}
                    />
                  </li>
                ))}
              </ol>
            ) : loading ? (
              <p className="rounded-xl border border-dashed border-slate-300 bg-slate-50 p-4 text-sm text-slate-600">
                Waiting for the first persisted FIPA ACL message…
              </p>
            ) : (
              <p className="rounded-xl border border-dashed border-slate-300 bg-slate-50 p-4 text-sm text-slate-600">
                No FIPA ACL peer messages in <span className="font-mono">{ablationMode}</span> mode.
              </p>
            )}
          </section>
        </div>
      )}
    </section>
  );
}

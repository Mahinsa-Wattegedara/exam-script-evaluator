import { useState, type ReactNode } from "react";
import { Alert, Button, Card, CardHeader } from "@/components/shared/ui";
import { simulateDispute, type EvaluationRun, type CriterionJudgment } from "@/lib/evaluations";

type Pair = NonNullable<EvaluationRun["initial"]>;
type Props = {
  runId: string;
  initial: Pair;
  evidence: Map<string, string>;
  children: (result: Pair) => ReactNode;
};

const field = "mt-1 block w-full rounded-lg border border-border bg-white p-2 text-sm";

function PacketFields({ role, peer, evidence }: {
  role: "A" | "B"; peer: CriterionJudgment; evidence: Map<string, string>;
}) {
  const prefix = role + peer.criterion_id;
  return <fieldset className="min-w-0 space-y-2 text-sm">
    <legend className="font-semibold">Send to Evaluator {role}</legend>
    <p className="text-xs text-secondary">Peer citations</p>
    {peer.evidence_span_ids.length === 0 && <p className="text-xs">No spans cited.</p>}
    {peer.evidence_span_ids.map(id => <label key={id} className="block break-words text-xs">
      <input type="checkbox" name={prefix + ":span"} value={id} defaultChecked /> {id} {evidence.get(id)}
    </label>)}
    <label className="block">Evidence note
      <textarea name={prefix + ":note"} required maxLength={600} className={field}
        placeholder="Describe what the answer covers or omits." />
    </label>
  </fieldset>;
}

export function DisputeSimulator({ runId, initial, evidence, children }: Props) {
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<Pair>();
  const [a, b] = initial.map(item => item.judgment);
  if (!a || !b) return null;

  async function submit(form: FormData) {
    const packet = (role: "A" | "B") => selected.map(id => ({
      criterion_id: id,
      peer_evidence_span_ids: form.getAll(role + id + ":span").map(String),
      peer_justification: String(form.get(role + id + ":note")).trim(),
      verification_question: String(form.get(id + ":question")).trim(),
    }));
    setBusy(true);
    setError("");
    try {
      const result = await simulateDispute(runId, packet("A"), packet("B"));
      if (!result.revision) throw new Error("No revision returned.");
      setPreview(result.revision);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Simulation failed.");
    } finally {
      setBusy(false);
    }
  }

  if (preview) return <>
    <Card>
      <CardHeader title="Simulation complete" sub="Saved marks are unchanged."
        right={<Button onClick={() => { setPreview(undefined); setSelected([]); }}>New simulation</Button>} />
      <div className="grid gap-3 p-5 sm:grid-cols-2">
        {preview.map((outcome, index) => <p key={outcome.role} className="text-sm">
          Evaluator {outcome.role} · {initial[index].judgment?.total} → {outcome.judgment?.total ?? "No mark"}
        </p>)}
      </div>
    </Card>
    {children(preview)}
  </>;

  return <Card>
    <details className="p-5">
      <summary className="cursor-pointer font-semibold text-primary-text">Simulate dispute · Development only</summary>
      <form className="mt-4 space-y-4 text-sm" onSubmit={event => {
        event.preventDefault();
        void submit(new FormData(event.currentTarget));
      }}>
        <p>Test one revision using real Gemini calls. This costs tokens. Results are temporary and leave the saved run unchanged.</p>
        <p>Choose criteria, including matching ones for a hypothetical dispute. Omit numbers, scores, confidence and model names from notes and questions.</p>
        <fieldset disabled={busy} className="space-y-3">
          {a.criteria.map(left => {
            const id = left.criterion_id;
            const right = b.criteria.find(row => row.criterion_id === id);
            if (!right) return null;
            const checked = selected.includes(id);
            return <div key={id} className="rounded-lg border border-border p-3">
              <label className="cursor-pointer font-semibold">
                <input type="checkbox" checked={checked} onChange={() => setSelected(checked
                  ? selected.filter(item => item !== id) : [...selected, id])} /> {id} · A {left.mark} / B {right.mark}
              </label>
              {checked && <>
                <div className="my-4 grid gap-4 sm:grid-cols-2">
                  <PacketFields role="A" peer={right} evidence={evidence} />
                  <PacketFields role="B" peer={left} evidence={evidence} />
                </div>
                <label>Verification question for both evaluators
                  <input name={id + ":question"} required maxLength={600} className={field}
                    defaultValue="Does the answer meet the criterion under the approved rubric?" />
                </label>
              </>}
            </div>;
          })}
        </fieldset>
        {error && <Alert tone="red" title="Simulation failed">{error}</Alert>}
        <Button type="submit" variant="primary" disabled={busy || !selected.length}>
          {busy ? "Running both revisions…" : "Run simulated revision"}
        </Button>
      </form>
    </details>
  </Card>;
}

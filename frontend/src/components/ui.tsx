"use client";
import { useEffect, useRef } from "react";
import type { ApprovalStatus, FlagType, MaskStatus, RoutingStatus } from "@/lib/types";

type Tone = "slate" | "indigo" | "green" | "amber" | "red" | "blue" | "violet";
const TONES: Record<Tone, string> = {
  slate: "bg-primary-tint text-secondary ring-border",
  indigo: "bg-primary-tint text-primary-text ring-primary-text/20",
  green: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  amber: "bg-amber-50 text-amber-800 ring-amber-200",
  red: "bg-rose-50 text-rose-700 ring-rose-200",
  blue: "bg-role-evaluator-a-tint text-role-evaluator-a ring-role-evaluator-a-tint",
  violet: "bg-role-teacher-tint text-role-teacher ring-role-teacher-tint",
};

export function Badge({ tone = "slate", children, title }: { tone?: Tone; children: React.ReactNode; title?: string }) {
  return (
    <span title={title} className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-semibold ring-1 ${TONES[tone]}`}>
      {children}
    </span>
  );
}

export const routingBadge: Record<RoutingStatus, { tone: Tone; label: string }> = {
  NOT_EXTRACTED: { tone: "slate", label: "Not extracted" },
  NEEDS_REVIEW: { tone: "amber", label: "Needs teacher review" },
  READY_FOR_AI: { tone: "green", label: "Approved · ready for grading" },
  MANUAL_MARKING: { tone: "violet", label: "Manual marking" },
  NOT_ATTEMPTED: { tone: "slate", label: "Not attempted" },
};
export function RoutingBadge({ s }: { s: RoutingStatus }) {
  return <Badge tone={routingBadge[s].tone}>{routingBadge[s].label}</Badge>;
}

export function ApprovalBadge({ s }: { s: ApprovalStatus }) {
  const map: Record<ApprovalStatus, Tone> = { PENDING: "amber", APPROVED: "green", SUPERSEDED: "slate" };
  return <Badge tone={map[s]}>{s}</Badge>;
}

export function MaskBadge({ s }: { s: MaskStatus }) {
  if (s === "MASKED") return <Badge tone="green">Header masked</Badge>;
  if (s === "NO_HEADER") return <Badge tone="blue">No header</Badge>;
  return <Badge tone="amber">Mask pending</Badge>;
}

export const flagMeta: Record<FlagType, { tone: Tone; label: string }> = {
  UNCLEAR_CHAR: { tone: "amber", label: "Unclear characters" },
  LOW_CONFIDENCE: { tone: "amber", label: "Low OCR confidence" },
  MISSING_PAGE: { tone: "red", label: "Missing page / region" },
  UNSUPPORTED_CONTENT: { tone: "violet", label: "Unsupported content" },
  BLANK_ANSWER: { tone: "blue", label: "Blank answer detected" },
  EXTRACTION_FAILED: { tone: "red", label: "Extraction failed" },
  PROMPT_INJECTION: { tone: "red", label: "Prompt injection (OWASP ASI01)" },
};

export function Card({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return <section className={`rounded-2xl border border-border bg-white shadow-sm ${className}`}>{children}</section>;
}

export function CardHeader({ title, sub, right }: { title: string; sub?: string; right?: React.ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-4 border-b border-border px-5 py-3.5">
      <div>
        <h2 className="text-sm font-semibold text-ink">{title}</h2>
        {sub && <p className="mt-0.5 text-xs text-muted">{sub}</p>}
      </div>
      {right}
    </div>
  );
}

export function PageHeader({ title, sub, right }: { title: string; sub?: string; req?: string[]; right?: React.ReactNode }) {
  return (
    <div className="mb-5 flex flex-wrap items-center justify-between gap-4">
      <div>
        <h1 className="text-lg font-semibold text-ink">{title}</h1>
        {sub && <p className="mt-0.5 text-xs text-muted">{sub}</p>}
      </div>
      {right}
    </div>
  );
}

type BtnProps = React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "danger" | "ghost" | "success"; size?: "sm" | "md" };
export function Button({ variant = "secondary", size = "md", className = "", ...p }: BtnProps) {
  const v = {
    primary: "bg-primary text-deep hover:bg-primary-hover disabled:bg-primary/50",
    success: "bg-emerald-700 text-white hover:bg-emerald-800 disabled:bg-emerald-300",
    secondary: "bg-white text-secondary ring-1 ring-border hover:bg-bg disabled:text-muted",
    danger: "bg-white text-rose-700 ring-1 ring-rose-300 hover:bg-rose-50 disabled:text-rose-300",
    ghost: "text-secondary hover:bg-primary-tint disabled:text-muted",
  }[variant];
  const s = size === "sm" ? "px-2.5 py-1 text-xs" : "px-3.5 py-2 text-sm";
  return <button {...p} className={`inline-flex items-center justify-center gap-1.5 rounded-md font-medium transition disabled:cursor-not-allowed ${v} ${s} ${className}`} />;
}

export function Stepper({ steps, current }: { steps: readonly string[]; current: number }) {
  return (
    <ol className="flex items-center gap-1" aria-label="Script lifecycle">
      {steps.map((s, i) => {
        const done = i < current;
        const now = i === current - 1;
        return (
          <li key={s} className="flex items-center gap-1" title={s}>
            <span
              className={`flex h-5 min-w-5 items-center justify-center rounded-full px-1 text-[10px] font-bold ${
                done ? (now ? "bg-primary text-deep" : "bg-emerald-700 text-white") : "bg-border text-muted"
              }`}
            >
              {done && !now ? "✓" : i + 1}
            </span>
            {i < steps.length - 1 && <span className={`h-0.5 w-4 ${i < current - 1 ? "bg-emerald-400" : "bg-border"}`} />}
          </li>
        );
      })}
    </ol>
  );
}

export function EmptyState({ title, body, action }: { title: string; body?: string; action?: React.ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-border px-6 py-10 text-center">
      <div className="text-sm font-semibold text-secondary">{title}</div>
      {body && <p className="mt-1 max-w-md text-xs text-muted">{body}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

export function Modal({
  open,
  title,
  children,
  onClose,
  footer,
  maxWidth = "max-w-lg",
}: {
  open: boolean;
  title: string;
  children: React.ReactNode;
  onClose: () => void;
  footer?: React.ReactNode;
  maxWidth?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  useEffect(() => {
    if (!open) return;
    const k = (e: KeyboardEvent) => e.key === "Escape" && onCloseRef.current();
    window.addEventListener("keydown", k);
    if (ref.current && !ref.current.contains(document.activeElement)) {
      ref.current.querySelector<HTMLElement>("textarea,input")?.focus();
    }
    return () => window.removeEventListener("keydown", k);
  }, [open]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4" role="dialog" aria-modal="true" aria-label={title}>
      <div ref={ref} className={`w-full ${maxWidth} rounded-xl bg-white shadow-xl max-h-[92vh] flex flex-col`}>
        <div className="flex shrink-0 items-center justify-between border-b border-border px-5 py-3.5 text-sm font-semibold">
          <span>{title}</span>
          <button
            onClick={onClose}
            className="rounded p-1 text-muted hover:bg-primary-tint hover:text-secondary transition"
            aria-label="Close modal"
          >
            ✕
          </button>
        </div>
        <div className="flex-1 overflow-y-auto px-5 py-4 text-sm text-secondary">{children}</div>
        {footer && <div className="shrink-0 flex justify-end gap-2 border-t border-border px-5 py-3">{footer}</div>}
      </div>
    </div>
  );
}

export function Alert({ tone = "amber", title, children }: { tone?: "amber" | "red" | "blue" | "green"; title: string; children?: React.ReactNode }) {
  const c = {
    amber: "border-amber-200 bg-amber-50 text-amber-900",
    red: "border-rose-200 bg-rose-50 text-rose-900",
    blue: "border-role-evaluator-a-tint bg-role-evaluator-a-tint text-role-evaluator-a",
    green: "border-emerald-200 bg-emerald-50 text-emerald-900",
  }[tone];
  return (
    <div className={`rounded-lg border px-4 py-3 text-sm ${c}`} role={tone === "red" ? "alert" : "status"}>
      <div className="font-semibold">{title}</div>
      {children && <div className="mt-1 text-[13px] opacity-90">{children}</div>}
    </div>
  );
}

export function fmtTime(iso?: string) {
  if (!iso) return "-";
  return new Date(iso).toLocaleString(undefined, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}


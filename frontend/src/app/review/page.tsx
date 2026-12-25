"use client";
import Link from "next/link";
import { Suspense, useEffect, useMemo, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { PageImage, RegionCrop } from "@/components/scripts/PageImage";
import {
  Alert,
  ApprovalBadge,
  Badge,
  Button,
  Card,
  CardHeader,
  EmptyState,
  Modal,
  PageHeader,
  RoutingBadge,
  flagMeta,
  fmtTime,
} from "@/components/shared/ui";
import { LOW_CONFIDENCE, activeVersion, regionsForAnswer, unresolvedFlags } from "@/lib/logic";
import { useStore } from "@/lib/store";

export function ReviewQueueInner() {
  const { state, actions } = useStore();
  const router = useRouter();
  const searchParams = useSearchParams();
  const scriptParam = searchParams.get("script");
  const answerParam = searchParams.get("answer");

  const [activeTab, setActiveTab] = useState<"NEEDS_DECISION" | "AUDIT" | "ALL">("NEEDS_DECISION");
  const [selectedAnswerId, setSelectedAnswerId] = useState<string | null>(null);
  const [dismissedParam, setDismissedParam] = useState<boolean>(false);
  const [zoom, setZoom] = useState<number>(1);
  const [showFullPage, setShowFullPage] = useState<boolean>(false);
  const [selectedSpanId, setSelectedSpanId] = useState<string | null>(null);
  const [viewVersionNum, setViewVersionNum] = useState<number | null>(null);
  const [newVerModal, setNewVerModal] = useState<boolean>(false);
  const [newVerReason, setNewVerReason] = useState<string>("Corrected OCR transcription text.");
  const [decisionSuccess, setDecisionSuccess] = useState<string | null>(null);
  const [securityBlockError, setSecurityBlockError] = useState<string | null>(null);

  useEffect(() => {
    if (selectedAnswerId || dismissedParam) return;
    if (answerParam) {
      setSelectedAnswerId(answerParam);
    } else if (scriptParam) {
      const match = state.answers.find((a) => a.scriptId === scriptParam);
      if (match) {
        setSelectedAnswerId(match.id);
      }
    }
  }, [scriptParam, answerParam, selectedAnswerId, dismissedParam, state.answers]);

  const handleBackToQueue = () => {
    setDismissedParam(true);
    setSelectedAnswerId(null);
    router.replace("/review");
  };

  const scriptOf = (scriptId: string) => state.scripts.find((s) => s.id === scriptId);
  const questionOf = (qid: string) => state.assessment.questions.find((q) => q.id === qid);

  // Group / Filter answers
  const answersNeedingReview = useMemo(() => {
    return state.answers.filter((a) => a.routingStatus === "NEEDS_REVIEW" || a.routingStatus === "MANUAL_MARKING");
  }, [state.answers]);

  const auditSampleAnswers = useMemo(() => {
    return state.answers.filter((a) => a.routingStatus === "READY_FOR_AI").slice(0, 12);
  }, [state.answers]);

  const displayedAnswers = useMemo(() => {
    if (activeTab === "NEEDS_DECISION") return answersNeedingReview;
    if (activeTab === "AUDIT") return auditSampleAnswers;
    return state.answers;
  }, [activeTab, answersNeedingReview, auditSampleAnswers, state.answers]);

  const currentAnswer = useMemo(() => {
    if (!selectedAnswerId) return null;
    return state.answers.find((a) => a.id === selectedAnswerId) || null;
  }, [state.answers, selectedAnswerId]);

  const currentScript = useMemo(() => {
    if (!currentAnswer) return null;
    return state.scripts.find((s) => s.id === currentAnswer.scriptId) || null;
  }, [state.scripts, currentAnswer]);

  const currentQuestion = useMemo(() => {
    if (!currentAnswer) return null;
    return questionOf(currentAnswer.questionId) || null;
  }, [currentAnswer, state.assessment.questions]);

  const scriptAnswers = useMemo(() => {
    if (!currentScript) return [];
    return state.answers.filter((a) => a.scriptId === currentScript.id);
  }, [currentScript, state.answers]);

  const currentAnsIdx = useMemo(() => {
    return scriptAnswers.findIndex((a) => a.id === selectedAnswerId);
  }, [scriptAnswers, selectedAnswerId]);

  const answerRegions = useMemo(() => {
    if (!currentAnswer) return [];
    return regionsForAnswer(state, currentAnswer);
  }, [state, currentAnswer]);

  const targetImage = useMemo(() => {
    if (!currentScript || !currentScript.images.length) {
      if (state.scripts.length > 0 && state.scripts[0].images.length > 0) {
        return state.scripts[0].images[0];
      }
      return null;
    }
    if (answerRegions.length > 0) {
      const match = currentScript.images.find((i) => i.id === answerRegions[0].imageId);
      if (match) return match;
    }
    return currentScript.images[0];
  }, [currentScript, answerRegions, state.scripts]);

  const curVersion = useMemo(() => {
    if (!currentAnswer) return undefined;
    if (viewVersionNum !== null) {
      return currentAnswer.versions.find((v) => v.version === viewVersionNum) ?? activeVersion(currentAnswer);
    }
    return activeVersion(currentAnswer);
  }, [currentAnswer, viewVersionNum]);

  return (
    <div className="space-y-6 pb-12">
      {/* VIEW 1: Marking and Review Queue */}
      {!selectedAnswerId || !currentAnswer ? (
        <div className="space-y-6">
          {/* Header */}
          <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h1 className="font-heading text-3xl font-bold tracking-tight text-ink">
                Review queue
              </h1>
              <p className="mt-1 text-sm text-secondary">
                {state.assessment.title || "Mid-semester assessment"}
              </p>
            </div>
          </div>

          {/* Stat Cards */}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {/* Card 1: Needs review */}
            <div className="flex flex-col gap-3 rounded-2xl border border-border bg-white p-6 shadow-sm">
              <div className="flex items-center gap-3">
                <div className="flex size-6 items-center justify-center text-role-teacher">
                  <svg viewBox="0 0 24 24" className="size-5" fill="none" stroke="currentColor" strokeWidth={2}>
                    <path d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </div>
                <span className="text-sm font-normal text-secondary">
                  Needs review
                </span>
              </div>
              <div className="font-heading text-4xl font-bold text-role-teacher">
                {answersNeedingReview.length}
              </div>
            </div>

            {/* Card 2: Extraction issues */}
            <div className="flex flex-col gap-3 rounded-2xl border border-border bg-white p-6 shadow-sm">
              <div className="flex items-center gap-3">
                <div className="flex size-6 items-center justify-center text-amber-600">
                  <svg viewBox="0 0 24 24" className="size-5" fill="none" stroke="currentColor" strokeWidth={2}>
                    <path d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </div>
                <span className="text-sm font-normal text-secondary">
                  Extraction issues
                </span>
              </div>
              <div className="font-heading text-4xl font-bold text-ink">
                {
                  state.answers.filter((a) => {
                    const v = activeVersion(a);
                    return v ? unresolvedFlags(v).length > 0 : false;
                  }).length
                }
              </div>
            </div>

            {/* Card 3: Grading disputes */}
            <div className="flex flex-col gap-3 rounded-2xl border border-border bg-white p-6 shadow-sm">
              <div className="flex items-center gap-3">
                <div className="flex size-6 items-center justify-center text-primary-text">
                  <svg viewBox="0 0 24 24" className="size-5" fill="none" stroke="currentColor" strokeWidth={2}>
                    <path d="M8 7h12m0 0l-4-4m4 4l-4 4m0 6H4m0 0l4 4m-4-4l4-4" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </div>
                <span className="text-sm font-normal text-secondary">
                  Grading disputes
                </span>
              </div>
              <div className="font-heading text-4xl font-bold text-ink">
                {state.answers.filter((a) => a.routingStatus === "NEEDS_REVIEW").length}
              </div>
            </div>

            {/* Card 4: Audit sample */}
            <div className="flex flex-col gap-3 rounded-2xl border border-border bg-white p-6 shadow-sm">
              <div className="flex items-center gap-3">
                <div className="flex size-6 items-center justify-center text-emerald-600">
                  <svg viewBox="0 0 24 24" className="size-5" fill="none" stroke="currentColor" strokeWidth={2}>
                    <path d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </div>
                <span className="text-sm font-normal text-secondary">
                  Audit sample
                </span>
              </div>
              <div className="font-heading text-4xl font-bold text-ink">
                {auditSampleAnswers.length}
              </div>
            </div>
          </div>

          {/* Filter Tabs */}
          <div className="flex items-center gap-2 border-b border-border pb-2">
            <button
              onClick={() => setActiveTab("NEEDS_DECISION")}
              className={`h-11 rounded-xl px-4 text-sm font-semibold transition cursor-pointer ${
                activeTab === "NEEDS_DECISION"
                  ? "bg-mint text-primary-text"
                  : "text-secondary hover:bg-primary-tint"
              }`}
            >
              Needs decision ({answersNeedingReview.length})
            </button>
            <button
              onClick={() => setActiveTab("AUDIT")}
              className={`h-11 rounded-xl px-4 text-sm font-semibold transition cursor-pointer ${
                activeTab === "AUDIT"
                  ? "bg-mint text-primary-text"
                  : "text-secondary hover:bg-primary-tint"
              }`}
            >
              Audit sample ({auditSampleAnswers.length})
            </button>
            <button
              onClick={() => setActiveTab("ALL")}
              className={`h-11 rounded-xl px-4 text-sm font-semibold transition cursor-pointer ${
                activeTab === "ALL"
                  ? "bg-mint text-primary-text"
                  : "text-secondary hover:bg-primary-tint"
              }`}
            >
              All answers ({state.answers.length})
            </button>
          </div>

          {/* Review Work Queue Table Card */}
          <div className="overflow-hidden rounded-2xl border border-border bg-white shadow-sm">
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-border bg-bg/70 text-xs font-normal text-secondary">
                  <tr>
                    <th className="px-6 py-3.5">Answer</th>
                    <th className="px-4 py-3.5">Question</th>
                    <th className="px-4 py-3.5">Reason</th>
                    <th className="px-4 py-3.5">State</th>
                    <th className="px-6 py-3.5 text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {displayedAnswers.length > 0 ? (
                    displayedAnswers.map((ans) => {
                      const sc = scriptOf(ans.scriptId);
                      const q = questionOf(ans.questionId);
                      const curV = activeVersion(ans);
                      const openF = unresolvedFlags(curV);
                      const isManual = ans.routingStatus === "MANUAL_MARKING";
                      const hasDispute = ans.routingStatus === "NEEDS_REVIEW";
                      const reasonText =
                        openF.length > 0
                          ? openF[0].message
                          : isManual
                            ? "Routed to manual teacher marking (excluded from AI grading)"
                            : hasDispute
                              ? "Extraction flag / Review required"
                              : "Ready for AI evaluation";
                      const statePill = hasDispute ? "Needs review" : isManual ? "Manual marking" : "Ready";
                      return (
                        <tr key={ans.id} className="hover:bg-bg/50 transition">
                          <td className="px-6 py-4 font-mono font-semibold text-ink">
                            {sc?.pseudonymousCode || ans.scriptId}
                          </td>
                          <td className="px-4 py-4 font-mono font-semibold text-primary-text">
                            {q?.number || "Q"}
                          </td>
                          <td className="px-4 py-4 text-sm text-ink">
                            <div className="flex items-center gap-2">
                              <span
                                className={`size-2 rounded-full ${
                                  openF.length > 0 ? "bg-amber-500" : isManual ? "bg-role-manual" : "bg-emerald-500"
                                }`}
                              />
                              {reasonText}
                            </div>
                          </td>
                          <td className="px-4 py-4">
                            <span
                              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold ${
                                isManual
                                  ? "bg-role-manual-tint text-role-manual border border-role-manual-tint"
                                  : hasDispute
                                    ? "bg-warning-tint text-ink"
                                    : "bg-emerald-50 text-emerald-800 border border-emerald-200"
                              }`}
                            >
                              <span
                                className={`size-2 rounded-full ${
                                  isManual ? "bg-role-manual" : hasDispute ? "bg-amber-500" : "bg-emerald-500"
                                }`}
                              />
                              {statePill}
                            </span>
                          </td>
                          <td className="px-6 py-4 text-right">
                            <button
                              onClick={() => {
                                setDismissedParam(false);
                                setSelectedAnswerId(ans.id);
                              }}
                              className="inline-flex h-9 items-center justify-center rounded-xl border border-border bg-white px-4 text-xs font-semibold text-primary-text shadow-sm hover:bg-bg transition cursor-pointer"
                            >
                              Review answer →
                            </button>
                          </td>
                        </tr>
                      );
                    })
                  ) : (
                    <tr>
                      <td colSpan={5} className="px-6 py-12 text-center text-xs text-muted">
                        No answers in this review category.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      ) : (
        /* VIEW 2: Teacher Transcript Review */
        <div className="space-y-6">
          {/* Header */}
          <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <div className="flex items-center gap-3">
                <button
                  type="button"
                  onClick={handleBackToQueue}
                  className="rounded-xl border border-border bg-white px-3.5 py-1.5 text-xs font-semibold text-secondary hover:bg-bg shadow-xs cursor-pointer flex items-center gap-1.5"
                >
                  <span>←</span> Back to queue
                </button>
                <h1 className="font-heading text-2xl font-bold tracking-tight text-ink">
                  Review transcript · {currentScript?.pseudonymousCode || "Script"} / {currentQuestion?.number || "Question"}
                </h1>
              </div>
              <p className="mt-1 text-sm text-secondary">
                {currentQuestion?.prompt || "Student answer verification"}
              </p>
            </div>
            <div className="flex items-center gap-2">
              <span
                className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold ${
                  currentAnswer?.routingStatus === "MANUAL_MARKING"
                    ? "bg-role-manual-tint text-role-manual border border-role-manual-tint"
                    : curVersion?.approvalStatus === "APPROVED"
                      ? "bg-emerald-50 text-emerald-700 border border-emerald-200"
                      : "bg-amber-50 text-amber-700 border border-amber-200"
                }`}
              >
                <span
                  className={`size-2 rounded-full ${
                    currentAnswer?.routingStatus === "MANUAL_MARKING"
                      ? "bg-role-manual"
                      : curVersion?.approvalStatus === "APPROVED"
                        ? "bg-emerald-500"
                        : "bg-amber-500"
                  }`}
                />
                {currentAnswer?.routingStatus === "MANUAL_MARKING"
                  ? "Routed to Manual Marking"
                  : curVersion?.approvalStatus === "APPROVED"
                    ? "Approved for AI"
                    : "Pending Teacher Review"}
              </span>
            </div>
          </div>

          {decisionSuccess && (
            <Alert tone="green" title="Decision Recorded">
              {decisionSuccess}
            </Alert>
          )}

          {/* Question Switcher Bar for Multi-Question Scripts */}
          {scriptAnswers.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border bg-white p-3 shadow-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-semibold text-secondary pl-2 pr-1">
                  Questions ({scriptAnswers.length}):
                </span>
                {scriptAnswers.map((ans, idx) => {
                  const q = questionOf(ans.questionId);
                  const isSelected = ans.id === selectedAnswerId;
                  const ver = activeVersion(ans);
                  const isManual = ans.routingStatus === "MANUAL_MARKING";
                  const isApproved = ver?.approvalStatus === "APPROVED" && !isManual;
                  const qLabel = q?.number || `Q${idx + 1}`;
                  return (
                    <button
                      key={ans.id}
                      type="button"
                      onClick={() => setSelectedAnswerId(ans.id)}
                      className={`inline-flex items-center gap-2 rounded-xl px-3.5 py-1.5 text-xs font-semibold transition cursor-pointer ${
                        isSelected
                          ? "bg-primary text-deep shadow-xs"
                          : isManual
                            ? "bg-role-manual-tint text-role-manual border border-role-manual-tint hover:bg-role-manual-tint"
                            : isApproved
                              ? "bg-emerald-50 text-emerald-800 border border-emerald-200 hover:bg-emerald-100"
                              : "bg-primary-tint text-secondary hover:bg-border"
                      }`}
                    >
                      <span
                        className={`size-2 rounded-full ${
                          isSelected ? "bg-white" : isManual ? "bg-role-manual" : isApproved ? "bg-emerald-500" : "bg-amber-500"
                        }`}
                      />
                      <span>{qLabel}</span>
                      {isManual && <span className="text-[10px]">✎ Manual</span>}
                      {isApproved && <span className="text-[10px]">✓</span>}
                    </button>
                  );
                })}
              </div>

              {scriptAnswers.length > 1 && (
                <div className="flex items-center gap-1.5 pr-1">
                  <button
                    type="button"
                    disabled={currentAnsIdx <= 0}
                    onClick={() => {
                      if (currentAnsIdx > 0) setSelectedAnswerId(scriptAnswers[currentAnsIdx - 1].id);
                    }}
                    className="rounded-lg border border-border bg-white px-2.5 py-1 text-xs font-medium text-secondary hover:bg-bg disabled:opacity-30 cursor-pointer"
                  >
                    ← Prev Question
                  </button>
                  <button
                    type="button"
                    disabled={currentAnsIdx >= scriptAnswers.length - 1}
                    onClick={() => {
                      if (currentAnsIdx < scriptAnswers.length - 1) setSelectedAnswerId(scriptAnswers[currentAnsIdx + 1].id);
                    }}
                    className="rounded-lg border border-border bg-white px-2.5 py-1 text-xs font-medium text-secondary hover:bg-bg disabled:opacity-30 cursor-pointer"
                  >
                    Next Question →
                  </button>
                </div>
              )}
            </div>
          )}

          {/* SIDE-BY-SIDE: Original Image (Left) & Extracted Transcript (Right) */}
          <div className="grid gap-6 lg:grid-cols-2 items-stretch">
            {/* Left Column: Original Handwritten Script Image */}
            <div className="flex flex-col h-[600px] rounded-2xl border border-border bg-white p-6 shadow-sm">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border pb-3 shrink-0 min-h-[58px]">
                <div>
                  <h2 className="font-heading text-xl font-semibold text-ink">
                    Original handwritten script
                  </h2>
                  <p className="text-xs text-[color:var(--x-secondary,#4b5563)] mt-0.5">
                    {answerRegions.length > 1
                      ? `Pages ${[
                          ...new Set(
                            answerRegions.map(
                              (r) => currentScript?.images.find((x) => x.id === r.imageId)?.pageNumber ?? 1,
                            ),
                          ),
                        ].join(" & ")} · ${answerRegions.length} regions joined`
                      : targetImage
                      ? `Page ${targetImage.pageNumber} · ${targetImage.fileName}`
                      : "Handwritten scan"}
                  </p>
                </div>

                <div className="flex items-center gap-2">
                  {/* Zoom controls */}
                  <div className="flex items-center gap-1 bg-primary-tint p-1 rounded-xl border border-border">
                    <button
                      type="button"
                      onClick={() => setZoom((z) => Math.max(0.6, Number((z - 0.2).toFixed(2))))}
                      className="size-7 rounded-lg bg-white text-secondary shadow-xs hover:bg-bg text-xs font-bold cursor-pointer"
                      title="Zoom out"
                    >
                      −
                    </button>
                    <span className="w-10 text-center font-mono text-[11px] font-semibold text-secondary">
                      {Math.round(zoom * 100)}%
                    </span>
                    <button
                      type="button"
                      onClick={() => setZoom((z) => Math.min(2.5, Number((z + 0.2).toFixed(2))))}
                      className="size-7 rounded-lg bg-white text-secondary shadow-xs hover:bg-bg text-xs font-bold cursor-pointer"
                      title="Zoom in"
                    >
                      +
                    </button>
                    <button
                      type="button"
                      onClick={() => setZoom(1)}
                      className="px-2 h-7 rounded-lg bg-white text-secondary shadow-xs hover:bg-bg text-[11px] font-medium cursor-pointer"
                      title="Reset zoom"
                    >
                      Reset
                    </button>
                  </div>

                  {/* Toggle Region Crop / Full Page */}
                  {answerRegions.length > 0 && (
                    <div className="inline-flex rounded-xl border border-border bg-primary-tint p-0.5 text-xs font-semibold">
                      <button
                        type="button"
                        onClick={() => setShowFullPage(false)}
                        className={`px-2.5 py-1 rounded-lg transition cursor-pointer ${
                          !showFullPage ? "bg-white text-primary-text shadow-xs" : "text-secondary hover:text-ink"
                        }`}
                      >
                        Snippet
                      </button>
                      <button
                        type="button"
                        onClick={() => setShowFullPage(true)}
                        className={`px-2.5 py-1 rounded-lg transition cursor-pointer ${
                          showFullPage ? "bg-white text-primary-text shadow-xs" : "text-secondary hover:text-ink"
                        }`}
                      >
                        Full page
                      </button>
                    </div>
                  )}
                </div>
              </div>

              {/* Scrollable / Zoomable Image Viewport */}
              <div className="mt-4 flex-1 min-h-0 overflow-auto rounded-xl border border-border bg-slate-900/5 p-3 flex flex-col items-center justify-start relative select-none">
                {targetImage ? (
                  showFullPage || answerRegions.length === 0 ? (
                    answerRegions.length > 1 ? (
                      <div className="space-y-4 w-full flex flex-col items-center">
                        {answerRegions.map((r, i) => {
                          const im = currentScript?.images.find((x) => x.id === r.imageId) || targetImage;
                          return (
                            <div
                              key={r.id || i}
                              style={{ width: `${zoom * 100}%`, minWidth: "100%", transition: "width 0.15s ease-out" }}
                              className="rounded-lg shadow-sm border border-slate-200 overflow-hidden bg-white"
                            >
                              <div className="border-b border-slate-200 bg-slate-50 px-3 py-1.5 text-[11px] font-semibold text-slate-600">
                                Part {i + 1} of {answerRegions.length} · Page {im.pageNumber} ({im.fileName})
                              </div>
                              <PageImage image={im} highlight={r.bbox} className="bg-white" />
                            </div>
                          );
                        })}
                      </div>
                    ) : (
                      <div style={{ width: `${zoom * 100}%`, minWidth: "100%", transition: "width 0.15s ease-out" }}>
                        <PageImage
                          image={targetImage}
                          highlight={answerRegions[0]?.bbox}
                          className="shadow-sm rounded-lg overflow-hidden bg-white"
                        />
                      </div>
                    )
                  ) : (
                    <div className="space-y-4 w-full flex flex-col items-center">
                      {answerRegions.map((r, i) => {
                        const im = currentScript?.images.find((x) => x.id === r.imageId) || targetImage;
                        return (
                          <div
                            key={r.id || i}
                            style={{ width: `${zoom * 100}%`, minWidth: "100%", transition: "width 0.15s ease-out" }}
                            className="rounded-lg shadow-sm border border-border overflow-hidden bg-white"
                          >
                            {answerRegions.length > 1 && (
                              <div className="border-b border-slate-200 bg-slate-50 px-3 py-1.5 text-[11px] font-semibold text-slate-600">
                                Part {i + 1} of {answerRegions.length} · Page {im.pageNumber} ({im.fileName})
                              </div>
                            )}
                            <RegionCrop image={im} rect={r.bbox} zoom={1} />
                          </div>
                        );
                      })}
                    </div>
                  )
                ) : (
                  <div className="flex h-full flex-col items-center justify-center text-center p-6 text-muted">
                    <svg viewBox="0 0 24 24" className="size-12 stroke-[1.2] mb-3 text-slate-300" fill="none" stroke="currentColor">
                      <path d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14m-6-6h.01M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v12a2 2 0 002 2z" strokeLinecap="round" strokeLinejoin="round" />
                    </svg>
                    <p className="font-semibold text-secondary text-sm">No raw image attached</p>
                    <p className="text-xs text-muted mt-1">
                      Upload script page images in the intake page to inspect handwriting.
                    </p>
                  </div>
                )}
              </div>
            </div>

            {/* Right Column: Approved Answer (Extracted Transcript) */}
            <div className="flex flex-col h-[600px] rounded-2xl border border-border bg-white p-6 shadow-sm">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border pb-3 shrink-0 min-h-[58px]">
                <div>
                  <h2 className="font-heading text-xl font-semibold text-ink">
                    {curVersion?.approvalStatus === "APPROVED" ? "Approved answer" : "Draft transcript (editable)"}
                  </h2>
                  <p className="text-xs text-secondary mt-0.5">
                    {curVersion
                      ? `${curVersion.spans.length} lines extracted · Version v${curVersion.version}${
                          curVersion.approvalStatus === "PENDING" ? " · Click any line to edit before approval" : ""
                        }`
                      : "Draft OCR transcript"}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {currentAnswer.versions.length > 1 && (
                    <div className="flex items-center gap-1 text-xs">
                      <span className="text-muted">Versions:</span>
                      {currentAnswer.versions.map((v) => (
                        <button
                          key={v.version}
                          type="button"
                          onClick={() => setViewVersionNum(v.version)}
                          className={`rounded px-2 py-0.5 font-mono text-xs font-semibold cursor-pointer ${
                            (viewVersionNum ?? curVersion?.version) === v.version
                              ? "bg-primary text-deep"
                              : "bg-primary-tint text-secondary hover:bg-border"
                          }`}
                        >
                          v{v.version}
                        </button>
                      ))}
                    </div>
                  )}
                  {curVersion?.approvalStatus === "APPROVED" && (
                    <button
                      type="button"
                      onClick={() => setNewVerModal(true)}
                      className="rounded-lg border border-border bg-white px-2.5 py-1 text-xs font-semibold text-secondary hover:bg-bg cursor-pointer"
                    >
                      + New version
                    </button>
                  )}
                  {curVersion?.approvalStatus === "PENDING" && curVersion.version > 1 && (
                    <button
                      type="button"
                      onClick={() => {
                        actions.discardDraft(currentAnswer.id);
                        setViewVersionNum(null);
                      }}
                      className="rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-semibold text-rose-700 hover:bg-rose-100 cursor-pointer"
                    >
                      Discard draft v{curVersion.version}
                    </button>
                  )}
                </div>
              </div>

              {/* Scrollable Extracted Transcript Container */}
              <div className="mt-4 flex-1 min-h-0 overflow-y-auto rounded-xl bg-bg p-4 font-mono text-xs sm:text-sm leading-relaxed text-ink border border-border divide-y divide-border/60 shadow-inner">
                {curVersion && curVersion.spans.length > 0 ? (
                  curVersion.spans.map((sp, idx) => {
                    const lineMatch = sp.id?.match(/L(\d+)/i);
                    const lineNum = lineMatch ? lineMatch[1] : (sp.line ?? (idx + 1));
                    const isEditable =
                      curVersion.approvalStatus === "PENDING" &&
                      curVersion.version === currentAnswer.activeVersion;
                    const confNum = typeof sp.confidence === "number" ? sp.confidence : null;
                    const confUpper = String(sp.confidence ?? "UNKNOWN").toUpperCase();
                    const isLowConf =
                      (confNum !== null && confNum < 0.75) ||
                      confUpper === "LOW" ||
                      confUpper === "UNKNOWN" ||
                      sp.text.includes("[?]");
                    const confLabel =
                      confNum !== null ? `${Math.round(confNum * 100)}%` : confUpper;
                    return (
                      <div
                        key={sp.id}
                        className={`flex items-start gap-2.5 py-1.5 px-2 rounded transition-colors group ${
                          isLowConf && !sp.edited ? "bg-amber-50/70 hover:bg-amber-100/60" : "hover:bg-primary-tint/80"
                        }`}
                      >
                        <span
                          title={`Span ID: ${sp.id} (Line ${lineNum})`}
                          className="w-8 shrink-0 text-right pr-2 text-muted select-none text-[11px] font-mono font-medium pt-1 border-r border-border/80 group-hover:text-secondary transition-colors"
                        >
                          L{lineNum}
                        </span>
                        {isEditable ? (
                          <div className="flex-1 flex items-start gap-2">
                            <textarea
                              rows={Math.max(1, Math.ceil((sp.text?.length || 1) / 64))}
                              value={sp.text}
                              onChange={(e) => actions.editSpan(currentAnswer.id, sp.id, e.target.value)}
                              aria-label={`Transcript line ${lineNum}`}
                              className="flex-1 resize-y rounded-md border border-transparent bg-transparent px-1.5 py-0.5 text-[13px] leading-relaxed text-ink hover:border-border focus:border-border focus:bg-white focus:outline-none focus:ring-2 focus:ring-primary-text/20"
                            />
                            <div className="mt-1 flex shrink-0 items-center gap-1">
                              <span
                                title={`OCR confidence: ${confLabel}`}
                                className={`rounded px-1.5 py-0.5 text-[10px] font-sans font-semibold border ${
                                  isLowConf && !sp.edited
                                    ? "bg-amber-100 text-amber-900 border-amber-300"
                                    : "bg-primary-tint text-secondary border-border"
                                }`}
                              >
                                {confLabel}
                              </span>
                              {sp.edited && (
                                <span className="rounded bg-primary-tint px-1.5 py-0.5 text-[10px] font-sans font-semibold text-primary-text border border-border">
                                  Edited
                                </span>
                              )}
                            </div>
                          </div>
                        ) : (
                          <div className="flex-1 flex items-start justify-between gap-2 pt-0.5">
                            <span className="flex-1 whitespace-pre-wrap leading-relaxed text-[13px]">{sp.text}</span>
                            <span
                              title={`OCR confidence: ${confLabel}`}
                              className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-sans font-semibold border ${
                                isLowConf && !sp.edited
                                  ? "bg-amber-100 text-amber-900 border-amber-300"
                                  : "bg-primary-tint text-secondary border-border"
                              }`}
                            >
                              {confLabel}
                            </span>
                          </div>
                        )}
                      </div>
                    );
                  })
                ) : (
                  <div className="flex h-full flex-col items-center justify-center p-8 text-center text-muted">
                    <p className="font-semibold text-secondary text-sm">No extracted transcript available</p>
                    <p className="text-xs text-muted mt-1">
                      This answer has not produced text spans yet.
                    </p>
                  </div>
                )}
              </div>

              {/* Downstream Evaluation Run Binding / Stale History (M1-06) */}
              {(() => {
                const answerRuns = state.runs.filter((r) => r.answerId === currentAnswer.id);
                if (answerRuns.length === 0) return null;
                return (
                  <div className="mt-3 flex flex-wrap items-center gap-2 rounded-xl border border-border bg-bg/80 px-3 py-2 text-[11px]">
                    <span className="font-semibold text-secondary">Downstream runs (M1-06):</span>
                    {answerRuns.map((r) => (
                      <span
                        key={r.id}
                        className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-mono font-semibold border ${
                          r.isStale
                            ? "bg-amber-50 text-amber-800 border-amber-200 line-through decoration-amber-600/70"
                            : "bg-emerald-50 text-emerald-800 border-emerald-200"
                        }`}
                      >
                        {r.kind} (v{r.boundTranscriptVersion}) · {r.isStale ? "STALE" : r.status}
                      </span>
                    ))}
                  </div>
                );
              })()}
            </div>
          </div>

          {/* Teacher Review Actions & Flags Section */}
          <div className="rounded-2xl border border-border bg-white p-6 shadow-sm space-y-4">
            <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4">
              <div>
                <h3 className="font-heading text-lg font-semibold text-ink">
                  Transcript verification &amp; routing
                </h3>
                <p className="text-xs text-secondary mt-0.5">
                  Confirm accuracy against the handwritten script before releasing to AI evaluation.
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-3 shrink-0">
                <button
                  type="button"
                  onClick={handleBackToQueue}
                  className="h-10 rounded-xl border border-border bg-white px-5 text-xs font-semibold text-secondary hover:bg-bg transition cursor-pointer"
                >
                  Close
                </button>
                {curVersion?.approvalStatus === "APPROVED" &&
                  (curVersion.storageSynced ? (
                    <span className="inline-flex h-10 items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 text-xs font-semibold text-emerald-800">
                      ✓ Saved to Supabase · <code className="font-mono">{currentAnswer.id}</code> (v{curVersion.version})
                    </span>
                  ) : (
                    <button
                      type="button"
                      title={curVersion.storageError || "Save this approved transcript to Supabase public.answers"}
                      onClick={async () => {
                        const res = await actions.syncApprovedAnswerToSupabase(currentAnswer.id);
                        if (res.ok) {
                          setSecurityBlockError(null);
                          setDecisionSuccess(`Saved ${currentQuestion?.number || "Question"} v${curVersion.version} to Supabase!`);
                          setTimeout(() => setDecisionSuccess(null), 2500);
                        } else {
                          setSecurityBlockError(res.error || "Could not save approved transcript to Supabase.");
                        }
                      }}
                      className="h-10 rounded-xl border border-amber-300 bg-amber-50 px-4 text-xs font-semibold text-amber-800 hover:bg-amber-100 transition cursor-pointer"
                    >
                      Sync to Supabase
                    </button>
                  ))}
                {curVersion?.approvalStatus !== "APPROVED" && (
                  <>
                    {(currentAnswer.blankDetected || (curVersion?.spans.length ?? 0) === 0) && (
                      <button
                        type="button"
                        onClick={() => {
                          setSecurityBlockError(null);
                          actions.markNotAttempted(currentAnswer.id);
                          setDecisionSuccess(
                            `Marked ${currentQuestion?.number || "Question"} as Not Attempted (routed to manual handling).`,
                          );
                          setTimeout(() => {
                            setDecisionSuccess(null);
                            const nextAns = scriptAnswers.find(
                              (a) =>
                                a.id !== currentAnswer.id &&
                                activeVersion(a)?.approvalStatus !== "APPROVED" &&
                                a.routingStatus !== "MANUAL_MARKING",
                            );
                            if (nextAns) {
                              setSelectedAnswerId(nextAns.id);
                            }
                          }, 900);
                        }}
                        className="h-10 rounded-xl border border-border bg-primary-tint px-4 text-xs font-semibold text-secondary hover:bg-border transition cursor-pointer"
                      >
                        Mark not attempted
                      </button>
                    )}
                    {currentAnswer.routingStatus === "MANUAL_MARKING" ? (
                      <span className="inline-flex h-10 items-center gap-2 rounded-xl border border-role-manual-tint bg-role-manual-tint px-5 text-xs font-semibold text-role-manual">
                        <span className="size-2 rounded-full bg-role-manual" />
                        ✓ Routed to manual marking
                      </span>
                    ) : (
                      <>
                        <button
                          type="button"
                          onClick={() => {
                            setSecurityBlockError(null);
                            actions.routeManual(currentAnswer.id, "Requires human manual grading");
                            setDecisionSuccess(
                              `Routed ${currentQuestion?.number || "Question"} to manual teacher marking — excluded from automated AI evaluation.`,
                            );
                            setTimeout(() => {
                              setDecisionSuccess(null);
                              const nextAns = scriptAnswers.find(
                                (a) =>
                                  a.id !== currentAnswer.id &&
                                  activeVersion(a)?.approvalStatus !== "APPROVED" &&
                                  a.routingStatus !== "MANUAL_MARKING",
                              );
                              if (nextAns) {
                                setSelectedAnswerId(nextAns.id);
                              }
                            }, 900);
                          }}
                          className="h-10 rounded-xl border border-amber-300 bg-amber-50 px-5 text-xs font-semibold text-amber-800 hover:bg-amber-100 transition cursor-pointer"
                        >
                          Route to manual marking
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            const openFlags = unresolvedFlags(curVersion);
                            if (openFlags.some((f) => f.type === "PROMPT_INJECTION")) {
                              setSecurityBlockError(
                                "OWASP ASI01 / NFR-04 Guardrail: An unresolved prompt-injection attempt is flagged on this transcript. Please confirm XML delimiter isolation on the flag below or route to manual marking before approving.",
                              );
                              return;
                            }
                            if (
                              (currentAnswer.blankDetected && !currentAnswer.blankConfirmed) ||
                              openFlags.some((f) => f.type === "BLANK_ANSWER")
                            ) {
                              setSecurityBlockError(
                                "M1-03 Blank Answer Check: A blank answer requires explicit teacher confirmation below before treating it as an attempted answer with no content (or mark as Not attempted).",
                              );
                              return;
                            }
                            setSecurityBlockError(null);
                            actions.approve(currentAnswer.id);
                            setDecisionSuccess(`Approved transcript for ${currentQuestion?.number || "Question"}!`);
                            setTimeout(() => {
                              setDecisionSuccess(null);
                              const nextAns = scriptAnswers.find(
                                (a) =>
                                  a.id !== currentAnswer.id &&
                                  activeVersion(a)?.approvalStatus !== "APPROVED" &&
                                  a.routingStatus !== "MANUAL_MARKING",
                              );
                              if (nextAns) {
                                setSelectedAnswerId(nextAns.id);
                              } else {
                                handleBackToQueue();
                              }
                            }, 900);
                          }}
                          className="h-10 rounded-xl bg-primary px-6 text-xs font-semibold text-deep hover:bg-primary-hover transition cursor-pointer shadow-xs"
                        >
                          Approve transcript for AI evaluation →
                        </button>
                      </>
                    )}
                  </>
                )}
              </div>
            </div>

            {securityBlockError && (
              <Alert tone="red" title="OWASP ASI01 · Agent Goal Hijack Guardrail">
                {securityBlockError}
              </Alert>
            )}

            {currentAnswer.routingStatus === "MANUAL_MARKING" && (
              <div className="rounded-xl border border-role-manual-tint bg-role-manual-tint/80 px-4 py-3 text-xs text-role-manual">
                <strong className="font-semibold">Routed to Manual Teacher Marking:</strong> This answer is excluded from
                the automated <code className="font-mono font-semibold">AnswerReady</code> AI evaluation queue. Any
                extraction/security flags have been closed for manual human grading.
              </div>
            )}

            {/* Flags List if any */}
            {curVersion && unresolvedFlags(curVersion).length > 0 && (
              <div className="space-y-2 pt-2 border-t border-border">
                <span className="text-xs font-semibold text-amber-800">Unresolved Extraction &amp; Security Flags:</span>
                <div className="space-y-2">
                  {unresolvedFlags(curVersion).map((f) => {
                    const isInjection = f.type === "PROMPT_INJECTION";
                    return (
                      <div
                        key={f.id}
                        className={`flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl p-3 border ${
                          isInjection
                            ? "bg-rose-50 border-rose-300"
                            : "bg-amber-50 border-amber-200"
                        }`}
                      >
                        <div className="flex items-start sm:items-center gap-2">
                          <span
                            className={`mt-1 sm:mt-0 size-2 shrink-0 rounded-full ${
                              isInjection ? "bg-rose-600" : "bg-amber-500"
                            }`}
                          />
                          {isInjection && (
                            <span className="rounded bg-rose-600 px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wide text-white shrink-0">
                              OWASP ASI01
                            </span>
                          )}
                          <span
                            className={`font-mono text-xs font-bold shrink-0 ${
                              isInjection ? "text-rose-900" : "text-amber-900"
                            }`}
                          >
                            {f.type}:
                          </span>
                          <span
                            className={`text-xs ${
                              isInjection ? "text-rose-800 font-medium" : "text-amber-800"
                            }`}
                          >
                            {f.message}
                          </span>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                          {f.type === "BLANK_ANSWER" ? (
                            <>
                              <button
                                type="button"
                                onClick={() => {
                                  setSecurityBlockError(null);
                                  actions.confirmBlank(currentAnswer.id);
                                }}
                                className="rounded-lg bg-white px-3 py-1 text-xs font-semibold text-amber-800 border border-amber-300 hover:bg-amber-100 transition cursor-pointer"
                              >
                                Confirm blank attempt
                              </button>
                              <button
                                type="button"
                                onClick={() => {
                                  setSecurityBlockError(null);
                                  actions.markNotAttempted(currentAnswer.id);
                                }}
                                className="rounded-lg bg-white px-3 py-1 text-xs font-semibold text-secondary border border-border hover:bg-primary-tint transition cursor-pointer"
                              >
                                Not attempted
                              </button>
                            </>
                          ) : (
                            <button
                              type="button"
                              onClick={() => {
                                setSecurityBlockError(null);
                                actions.resolveFlag(
                                  currentAnswer.id,
                                  f.id,
                                  isInjection
                                    ? "Teacher verified: isolated inside <student_answer_transcript> XML delimiters (NFR-04)"
                                    : "Teacher verified",
                                );
                              }}
                              className={`rounded-lg bg-white px-3 py-1 text-xs font-semibold border transition cursor-pointer ${
                                isInjection
                                  ? "text-rose-800 border-rose-300 hover:bg-rose-100"
                                  : "text-amber-800 border-amber-300 hover:bg-amber-100"
                              }`}
                            >
                              {isInjection ? "Confirm isolated in XML delimiters" : "Resolve flag"}
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Modal for creating a new version */}
      {selectedAnswerId && currentAnswer && (
        <Modal
          open={newVerModal}
          title={`Create version v${(curVersion?.version || 1) + 1}`}
          onClose={() => setNewVerModal(false)}
          footer={
            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setNewVerModal(false)}
                className="rounded-lg border border-border px-4 py-2 text-xs font-semibold text-secondary hover:bg-bg cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => {
                  actions.startNewVersion(currentAnswer.id, newVerReason || "Transcript edit");
                  setViewVersionNum(null);
                  setNewVerReason("");
                  setNewVerModal(false);
                }}
                className="rounded-lg bg-primary px-4 py-2 text-xs font-semibold text-deep hover:bg-primary-hover cursor-pointer"
              >
                Create v{(curVersion?.version || 1) + 1}
              </button>
            </div>
          }
        >
          <label className="block text-xs font-medium text-secondary space-y-1">
            <span>Reason for new version</span>
            <textarea
              rows={3}
              value={newVerReason}
              onChange={(e) => setNewVerReason(e.target.value)}
              className="w-full rounded-md border border-border p-2 text-xs"
            />
          </label>
        </Modal>
      )}
    </div>
  );
}

export default function ReviewQueuePage() {
  return (
    <Suspense fallback={<div className="p-8 text-xs text-muted">Loading review queue...</div>}>
      <ReviewQueueInner />
    </Suspense>
  );
}

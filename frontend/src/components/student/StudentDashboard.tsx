"use client";
import { Suspense, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { RegionCrop } from "@/components/scripts/PageImage";
import { Badge, Button, Card } from "@/components/shared/ui";
import { activeVersion } from "@/lib/logic";
import { useStore } from "@/lib/store";
import type { AnswerRegion, ScriptImage, StudentQuestionResult, TextSpan } from "@/lib/types";

function StudentDashboardContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const currentTab = (searchParams.get("tab") as "dashboard" | "marks" | "review") || "dashboard";

  const { state, user, actions } = useStore();
  const studentId = user?.studentId ?? user?.username ?? "";
  const myResults = studentId ? (state.studentResults[studentId] ?? []) : [];
  const latestResultsByQuestion = (() => {
    const byId = new Map<string, StudentQuestionResult>();
    for (const r of myResults) {
      const prev = byId.get(r.questionId);
      if (!prev || r.resultVersion > prev.resultVersion) byId.set(r.questionId, r);
    }
    return [...byId.values()];
  })();
  const myRequests = studentId ? state.reviewRequests.filter((r) => r.studentId === studentId) : [];

  const mappedCode = studentId
    ? (state.identityMap.find((m) => m.realStudentId === studentId)?.pseudonymousCode ?? user?.pseudonymousCode)
    : undefined;
  const myScript = mappedCode ? state.scripts.find((s) => s.pseudonymousCode === mappedCode) : undefined;

  // Question selection for marks & review tabs
  const [selectedQId, setSelectedQId] = useState<string>("");
  const [selectedCriterion, setSelectedCriterion] = useState<string>("");
  const [reviewReason, setReviewReason] = useState<string>("");
  const [reviewSubmitted, setReviewSubmitted] = useState<boolean>(false);

  // Map real questions from live store
  const currentQuestions = latestResultsByQuestion.map((r) => ({
    id: r.questionId,
    number: r.questionNumber,
    topic: state.assessment.questions.find((q) => q.id === r.questionId)?.prompt.slice(0, 30) || "Question",
    awardedMarks: r.awardedMarks,
    maxMarks: r.maxMarks,
    feedback: r.feedbackText || "No feedback text available.",
    criterionId: r.criteria[0]?.criterionId || "C1",
    criterionName: r.criteria[0]?.description || "General answer criterion",
  }));

  const activeQuestion =
    currentQuestions.find((q) => q.id === selectedQId) || currentQuestions[0] || null;

  const previousResult = (() => {
    if (!activeQuestion) return null;
    const rows = myResults.filter((r) => r.questionId === activeQuestion.id);
    if (rows.length === 0) return null;
    const latest = rows.reduce((a, b) => (b.resultVersion > a.resultVersion ? b : a));
    const older = rows.filter((r) => r.resultVersion < latest.resultVersion);
    if (older.length === 0) return null;
    return older.reduce((a, b) => (b.resultVersion > a.resultVersion ? b : a));
  })();

  const totalAwarded = currentQuestions.reduce((s, q) => s + q.awardedMarks, 0);
  const totalMax = currentQuestions.reduce((s, q) => s + q.maxMarks, 0);

  // Evidence query helper
  function getQuestionEvidence(questionId?: string): {
    crops: { region: AnswerRegion; image: ScriptImage }[];
    spans: TextSpan[];
    versionNum?: number;
  } {
    if (!myScript || !questionId) return { crops: [], spans: [] };
    const answer = state.answers.find((a) => a.scriptId === myScript.id && a.questionId === questionId);
    const regions = state.regions
      .filter((r) => r.scriptId === myScript.id && r.questionId === questionId)
      .sort((a, b) => a.sequenceOrder - b.sequenceOrder);

    const crops = regions
      .map((region) => {
        const image = myScript.images.find((im) => im.id === region.imageId);
        return image ? { region, image } : null;
      })
      .filter((x): x is { region: AnswerRegion; image: ScriptImage } => x !== null);

    const ver = answer ? activeVersion(answer) : undefined;
    return { crops, spans: ver?.spans ?? [], versionNum: ver?.version };
  }

  const { crops, spans } = getQuestionEvidence(activeQuestion?.id);
  const existingRequest = activeQuestion ? myRequests.find((r) => r.questionId === activeQuestion.id) : null;
  const hasPendingReview = activeQuestion
    ? myRequests.some((r) => r.questionId === activeQuestion.id && r.status === "PENDING_TEACHER_REVIEW")
    : false;

  function handleTabChange(tab: "dashboard" | "marks" | "review") {
    router.push(`/?tab=${tab}`);
  }

  function handleSelectQuestion(qId: string) {
    setSelectedQId(qId);
    const q = currentQuestions.find((item) => item.id === qId);
    if (q) {
      setSelectedCriterion(q.criterionName);
    }
  }

  function handleSubmitReviewRequest() {
    if (!activeQuestion || !reviewReason.trim() || hasPendingReview) return;
    actions.submitReviewRequest(
      studentId,
      activeQuestion.id,
      activeQuestion.number,
      "CRITERION_INTERPRETATION",
      reviewReason.trim(),
      [],
    );
    setReviewSubmitted(true);
    setTimeout(() => {
      setReviewSubmitted(false);
      handleTabChange("marks");
    }, 2000);
  }

  return (
    <div className="space-y-6">
      {/* SCREEN 1: 00 / Dashboard */}
      {currentTab === "dashboard" && (
        <div className="space-y-6" data-name="00 / Dashboard">
          {/* Profile Welcome Header */}
          <div className="flex flex-wrap items-center gap-4 bg-white p-6 rounded-2xl border border-border">
            <div className="size-14 overflow-hidden rounded-full ring-2 ring-primary-text/20 shrink-0">
              <img
                src="/student-avatar.png"
                alt="Student Avatar"
                className="size-full object-cover"
                onError={(e) => {
                  (e.target as HTMLElement).style.display = "none";
                }}
              />
            </div>
            <div className="flex-1 min-w-0">
              <h1 className="text-2xl lg:text-3xl font-bold text-ink">
                Good day, {user?.displayName || "Demo Student1"}
              </h1>
              <p className="mt-1 text-sm text-muted">
                Student · Object Oriented Programming Level 2 Semester 1 2026
              </p>
            </div>
          </div>

          {/* Metric Summary Cards */}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div className="rounded-2xl border border-border bg-white p-5 shadow-2xs">
              <div className="text-sm font-medium text-muted">Released results</div>
              <div className="mt-2 text-3xl font-bold text-ink">{currentQuestions.length}</div>
            </div>
            <div className="rounded-2xl border border-border bg-white p-5 shadow-2xs">
              <div className="text-sm font-medium text-muted">Latest mark</div>
              <div className="mt-2 text-3xl font-bold text-ink">
                {activeQuestion ? `${activeQuestion.awardedMarks} / ${activeQuestion.maxMarks}` : "—"}
              </div>
            </div>
          </div>

          {/* Banner 1: Latest Result */}
          <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-border bg-white p-5 shadow-2xs">
            <div className="space-y-1">
              <div className="text-base font-semibold text-ink">Latest result</div>
              <div className="text-sm text-muted">
                {activeQuestion
                  ? `${state.assessment.title || "Mid-semester assessment"} · ${activeQuestion.number} is ${activeQuestion.awardedMarks} / ${activeQuestion.maxMarks}.`
                  : "No assessment results released yet. Marks will appear once published."}
              </div>
            </div>
            {activeQuestion && (
              <button
                type="button"
                onClick={() => {
                  handleSelectQuestion(activeQuestion.id);
                  handleTabChange("marks");
                }}
                className="rounded-xl border border-border bg-white px-5 py-2.5 text-sm font-semibold text-primary-text hover:bg-bg transition shadow-2xs"
              >
                View result
              </button>
            )}
          </div>

          {/* Banner 2: Review */}
          <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-border bg-white p-5 shadow-2xs">
            <div className="space-y-1">
              <div className="text-base font-semibold text-ink">Review requests</div>
              <div className="text-sm text-muted">
                {myRequests.length > 0
                  ? `${myRequests.length} review request(s) submitted.`
                  : "Review requests can be submitted once results are released."}
              </div>
            </div>
            {activeQuestion && (
              <button
                type="button"
                onClick={() => {
                  handleSelectQuestion(activeQuestion.id);
                  handleTabChange("review");
                }}
                className="rounded-xl bg-primary px-5 py-2.5 text-sm font-semibold text-deep hover:bg-primary-hover transition shadow-xs"
              >
                Request a review
              </button>
            )}
          </div>
        </div>
      )}

      {/* SCREEN 2: 10 / Student marks and feedback */}
      {currentTab === "marks" && (
        <div className="space-y-6" data-name="10 / Student marks and feedback">
          {currentQuestions.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-border bg-white p-12 text-center shadow-2xs">
              <div className="mx-auto flex size-12 items-center justify-center rounded-full bg-primary-tint text-muted mb-3">
                <svg viewBox="0 0 24 24" className="size-6" fill="none" stroke="currentColor" strokeWidth={1.5}>
                  <path d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </div>
              <h2 className="text-base font-semibold text-ink">No assessment marks released yet</h2>
              <p className="mt-1 text-xs text-muted">
                Your handwritten script is either pending evaluation or marks have not been published by your examiner.
              </p>
            </div>
          ) : (
            <>
              {/* Header Bar with Overall Score Display */}
              <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-border bg-white p-6 shadow-2xs">
                <div>
                  <h1 className="text-2xl lg:text-3xl font-bold text-ink">{state.assessment.title || "Assessment"}</h1>
                  <p className="mt-1 text-sm text-secondary">Released marks and examiner feedback</p>
                </div>
                <div className="text-3xl lg:text-4xl font-bold text-ink">
                  {totalAwarded} / {totalMax}
                </div>
              </div>

              {/* Question Breakdown Table Card */}
              <div className="overflow-hidden rounded-2xl border border-border bg-white shadow-2xs">
                <div className="grid grid-cols-12 border-b border-border bg-bg px-6 py-3 text-xs font-semibold uppercase tracking-wider text-muted">
                  <div className="col-span-2">Question</div>
                  <div className="col-span-5">Topic</div>
                  <div className="col-span-2 text-center">Marks</div>
                  <div className="col-span-3 text-right">Action</div>
                </div>

                <div className="divide-y divide-border">
                  {currentQuestions.map((q) => {
                    const isSelected = q.id === (activeQuestion?.id || selectedQId);
                    return (
                      <div
                        key={q.id}
                        onClick={() => handleSelectQuestion(q.id)}
                        className={`grid grid-cols-12 items-center px-6 py-4 text-sm transition cursor-pointer ${
                          isSelected ? "bg-primary-tint" : "hover:bg-bg/80"
                        }`}
                      >
                        <div className="col-span-2 font-semibold text-ink">{q.number}</div>
                        <div className="col-span-5 text-secondary truncate">{q.topic}</div>
                        <div className="col-span-2 text-center font-medium text-ink">
                          {q.awardedMarks} / {q.maxMarks}
                        </div>
                        <div className="col-span-3 text-right">
                          {isSelected ? (
                            <span className="font-semibold text-primary-text">Selected</span>
                          ) : (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                handleSelectQuestion(q.id);
                              }}
                              className="text-sm font-medium text-secondary hover:text-primary-text transition"
                            >
                              View feedback →
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>

              {/* Detail Card for Selected Question */}
              {activeQuestion && (
                <div className="space-y-4 rounded-2xl border border-border bg-white p-6 shadow-2xs">
                  <div className="space-y-2">
                    <h2 className="text-xl font-semibold text-ink">
                      {activeQuestion.number} · What your answer covered
                    </h2>
                    <p className="text-sm leading-relaxed text-secondary">{activeQuestion.feedback}</p>
                    {previousResult ? (
                      <p className="text-sm leading-relaxed text-secondary">
                        Previous mark: {previousResult.awardedMarks} / {previousResult.maxMarks} (version{" "}
                        {previousResult.resultVersion}).
                      </p>
                    ) : null}
                  </div>

                  {/* Answer Evidence Crops & OCR Text (If Available) */}
                  {crops.length > 0 && (
                    <div className="mt-4 rounded-xl border border-border bg-bg p-4 space-y-3">
                      <div className="text-xs font-semibold uppercase tracking-wider text-secondary">
                        Your Handwritten Script Evidence
                      </div>
                      <div className="grid gap-4 lg:grid-cols-2">
                        <div className="space-y-2">
                          <div className="text-[11px] font-medium text-muted">Cropped Handwritten Region</div>
                          {crops.map(({ region, image }) => (
                            <div key={region.id} className="overflow-hidden rounded-lg border border-border bg-white p-2">
                              <RegionCrop image={image} rect={region.bbox} />
                            </div>
                          ))}
                        </div>
                        <div className="space-y-2">
                          <div className="text-[11px] font-medium text-muted">Verified OCR Transcript</div>
                          <div className="rounded-lg border border-border bg-white p-3 font-mono text-xs text-secondary leading-relaxed">
                            {spans.length > 0
                              ? spans.map((s) => s.text).join(" ")
                              : "Handwritten transcript verified by examiner."}
                          </div>
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Review Action & Privacy Footnote */}
                  <div className="pt-2 flex flex-wrap items-center justify-between gap-4 border-t border-border">
                    <button
                      type="button"
                      onClick={() => handleTabChange("review")}
                      className="rounded-xl bg-primary px-6 py-3 text-sm font-semibold text-deep hover:bg-primary-hover transition shadow-xs"
                    >
                      Request review for {activeQuestion.number}
                    </button>
                    <span className="text-xs text-muted">
                      Your results are visible only to you and authorized course teachers.
                    </span>
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      )}

      {/* SCREEN 3: 11 / Student review request */}
      {currentTab === "review" && (
        <div className="space-y-6" data-name="11 / Student review request">
          {!activeQuestion ? (
            <div className="rounded-2xl border border-dashed border-border bg-white p-12 text-center shadow-2xs">
              <h2 className="text-base font-semibold text-ink">No review requests available</h2>
              <p className="mt-1 text-xs text-muted">
                You can submit a review request for specific questions once assessment results are released.
              </p>
            </div>
          ) : (
            <>
              {/* Header */}
              <div className="rounded-2xl border border-border bg-white p-6 shadow-2xs">
                <h1 className="text-2xl lg:text-3xl font-bold text-ink">Request a review</h1>
                <p className="mt-1 text-sm text-secondary">
                  {state.assessment.title || "Assessment"} · {activeQuestion.number} · Current mark: {activeQuestion.awardedMarks} /{" "}
                  {activeQuestion.maxMarks}
                </p>
              </div>

              {existingRequest?.status === "RESOLVED" && existingRequest.teacherResolutionNote?.trim() ? (
                <div className="rounded-2xl border border-border bg-white p-6 shadow-2xs">
                  <h2 className="text-base font-semibold text-ink">Teacher response</h2>
                  <p className="mt-2 text-sm text-secondary">{existingRequest.teacherResolutionNote.trim()}</p>
                  <p className="mt-2 text-sm text-secondary">
                    The mark is still {activeQuestion.awardedMarks} / {activeQuestion.maxMarks}.
                  </p>
                </div>
              ) : null}

              {/* Form & Summary Card */}
              <div className="grid gap-6 lg:grid-cols-12 items-start">
                {/* Left Column: Form (8 cols) */}
                <div className="space-y-5 lg:col-span-8">
                  {/* Field: Criterion */}
                  <div className="space-y-1.5">
                    <label className="text-sm font-semibold text-muted">Criterion</label>
                    <div className="rounded-xl border border-border bg-white p-3.5 text-sm font-medium text-ink shadow-2xs">
                      {selectedCriterion || activeQuestion.criterionName}
                    </div>
                  </div>

                  {/* Field: What should your teacher check? */}
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between">
                      <label className="text-sm font-semibold text-muted">What should your teacher check?</label>
                      <span className="text-xs text-muted">{reviewReason.length} / 500 characters</span>
                    </div>
                    <textarea
                      rows={5}
                      maxLength={500}
                      value={reviewReason}
                      onChange={(e) => setReviewReason(e.target.value)}
                      placeholder="Explain clearly what specific line or criterion should be checked..."
                      className="w-full rounded-xl border border-border bg-white p-3.5 text-sm text-ink leading-relaxed focus:border-border focus:outline-none shadow-2xs resize-none"
                    />
                    <p className="text-xs text-muted">Keep your request specific to this answer. Maximum 500 characters.</p>
                  </div>

                  {/* Action Buttons */}
                  <div className="flex flex-wrap items-center gap-3 pt-2">
                    <button
                      type="button"
                      disabled={!reviewReason.trim() || reviewSubmitted || hasPendingReview}
                      onClick={handleSubmitReviewRequest}
                      className="rounded-xl bg-primary px-6 py-3 text-sm font-semibold text-deep hover:bg-primary-hover disabled:opacity-50 transition shadow-xs cursor-pointer"
                    >
                      {reviewSubmitted ? "Submitting..." : "Submit review request"}
                    </button>
                    <button
                      type="button"
                      onClick={() => handleTabChange("marks")}
                      className="rounded-xl border border-border bg-white px-6 py-3 text-sm font-semibold text-primary-text hover:bg-bg transition shadow-2xs cursor-pointer"
                    >
                      Cancel
                    </button>
                  </div>
                  {hasPendingReview ? (
                    <p className="text-sm leading-relaxed text-secondary">
                      A review request for this question is already waiting for your teacher.
                    </p>
                  ) : null}

                  {/* Alert Banner */}
                  <div className="flex items-center gap-3 rounded-2xl bg-primary-tint p-4 text-xs lg:text-sm text-ink border border-border">
                    <svg className="size-5 shrink-0 text-primary-text" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
                    </svg>
                    <span>
                      After submission: Pending teacher review · {activeQuestion.number} mark remains{" "}
                      {activeQuestion.awardedMarks} / {activeQuestion.maxMarks} until a correction is published.
                    </span>
                  </div>
                </div>

                {/* Right Column: Information Card (4 cols) */}
                <div className="lg:col-span-4">
                  <div className="space-y-3 rounded-2xl border border-border bg-white p-6 shadow-2xs">
                    <div className="text-2xl font-bold text-ink">
                      {activeQuestion.number} · {activeQuestion.awardedMarks} / {activeQuestion.maxMarks}
                    </div>
                    <div className="text-sm font-medium text-secondary">Released result</div>
                    <p className="text-xs leading-relaxed text-muted">
                      Submitting a request does not change your mark. Your teacher will respond after reviewing the evidence.
                    </p>
                  </div>
                </div>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

export function StudentDashboard() {
  return (
    <Suspense fallback={<div className="p-8 text-xs text-muted">Loading student workspace…</div>}>
      <StudentDashboardContent />
    </Suspense>
  );
}

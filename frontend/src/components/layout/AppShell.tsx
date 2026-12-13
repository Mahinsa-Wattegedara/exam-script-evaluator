"use client";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { LandingPage } from "@/components/landing/LandingPage";
import { LoginView } from "@/components/auth/LoginView";
import { Alert, Button } from "@/components/shared/ui";
import { useStore } from "@/lib/store";

const TEACHER_NAV = [
  { href: "/", label: "Dashboard", icon: "M3 12l9-8 9 8M5 10v10h14V10" },
  { href: "/assessments", label: "Assessments", icon: "M3 4h8v7H3zM13 4h8v7h-8zM3 13h8v7H3zM13 13h8v7h-8z" },
  { href: "/upload", label: "Upload", icon: "M12 16V4m0 0l-4 4m4-4l4 4M4 20h16" },
  { href: "/scripts", label: "Scripts", icon: "M7 3h7l5 5v13H7zM14 3v5h5" },
  { href: "/rubric", label: "Marking scheme", icon: "M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2m-3 7h3m-3 4h3m-6-4h.01M9 16h.01" },
  { href: "/evaluations", label: "Evaluations", icon: "M4 19h16M7 15V9M12 15V5M17 15v-3" },
  { href: "/review", label: "Review queue", icon: "M4 6h16M4 12h10M4 18h7M17 14l2 2 4-4" },
  { href: "/contract", label: "Export contract", icon: "M8 9l-4 3 4 3M16 9l4 3-4 3M13 6l-2 12" },
];

const STUDENT_NAV = [
  {
    href: "/?tab=dashboard",
    tab: "dashboard",
    label: "Dashboard",
    icon: "M4 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2V6zM14 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2V6zM4 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2v-2zM14 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2v-2z",
  },
  {
    href: "/?tab=marks",
    tab: "marks",
    label: "Marks and feedback",
    icon: "M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z",
  },
  {
    href: "/?tab=review",
    tab: "review",
    label: "Review requests",
    icon: "M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z",
  },
];

const ADMIN_NAV = [
  {
    href: "/?tab=dashboard",
    tab: "dashboard",
    label: "Dashboard",
    icon: "M3 12l9-8 9 8M5 10v10h14V10",
  },
  {
    href: "/?tab=accounts",
    tab: "accounts",
    label: "Demonstration accounts",
    icon: "M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0z",
  },
  {
    href: "/?tab=runtime",
    tab: "runtime",
    label: "Runtime and retention",
    icon: "M12 6V4m0 2a2 2 0 100 4m0-4a2 2 0 110 4m-6 8a2 2 0 100-4m0 4a2 2 0 110-4m0 4v2m0-6V4m6 6v10m6-2a2 2 0 100-4m0 4a2 2 0 110-4m0 4v2m0-6V4",
  },
];

function Icon({ d }: { d: string }) {
  return (
    <svg viewBox="0 0 24 24" className="size-4 shrink-0" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
      <path d={d} />
    </svg>
  );
}

function AppShellInner({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const router = useRouter();
  const searchParams = useSearchParams();
  const { state, user, logout } = useStore();
  const [notifOpen, setNotifOpen] = useState(false);
  const [readSig, setReadSig] = useState("");
  const notifRef = useRef<HTMLDivElement>(null);

  // Rules of Hooks: All hooks must run unconditionally in every render
  useEffect(() => {
    if (user && path === "/login") {
      router.replace("/");
    }
  }, [user, path, router]);

  useEffect(() => {
    if (!notifOpen) return;
    function handleOutside(e: MouseEvent) {
      if (notifRef.current && !notifRef.current.contains(e.target as Node)) {
        setNotifOpen(false);
      }
    }
    function handleEsc(e: KeyboardEvent) {
      if (e.key === "Escape") setNotifOpen(false);
    }
    window.addEventListener("mousedown", handleOutside);
    window.addEventListener("keydown", handleEsc);
    return () => {
      window.removeEventListener("mousedown", handleOutside);
      window.removeEventListener("keydown", handleEsc);
    };
  }, [notifOpen]);

  const notifications = useMemo(() => {
    if (!user) return [];
    const items: { id: string; title: string; detail: string; href: string; dot: string }[] = [];

    if (user.role === "TEACHER") {
      const pendingAns = state.answers.filter((a) => a.routingStatus === "NEEDS_REVIEW").length;
      const pendingMaskScripts = state.scripts.filter((s) => s.images.some((im) => im.maskStatus === "PENDING")).length;
      const openReq = state.reviewRequests.filter((r) => r.status === "PENDING_TEACHER_REVIEW").length;

      if (pendingAns > 0) {
        items.push({
          id: `t-review-${pendingAns}`,
          title: `${pendingAns} transcript${pendingAns > 1 ? "s" : ""} awaiting review`,
          detail: "Verify OCR spans or route unsupported scripts to manual marking.",
          href: "/review",
          dot: "bg-amber-500",
        });
      }
      if (pendingMaskScripts > 0) {
        items.push({
          id: `t-mask-${pendingMaskScripts}`,
          title: `${pendingMaskScripts} script${pendingMaskScripts > 1 ? "s" : ""} need header masking`,
          detail: "Redact student headers before mapping questions.",
          href: "/scripts",
          dot: "bg-primary-text",
        });
      }
      if (openReq > 0) {
        items.push({
          id: `t-req-${openReq}`,
          title: `${openReq} student review request${openReq > 1 ? "s" : ""}`,
          detail: "Check flagged disputes submitted from the student portal.",
          href: "/review",
          dot: "bg-amber-500",
        });
      }
      for (const ev of state.audit.slice(0, 3)) {
        items.push({
          id: `t-audit-${ev.id}`,
          title: ev.action,
          detail: ev.detail,
          href: ev.action === "APPROVE_RUBRIC" || ev.action === "UPLOAD_MODEL_ANSWER_IMAGE" ? "/rubric" : "/scripts",
          dot: "bg-emerald-500",
        });
      }
    } else if (user.role === "STUDENT") {
      const sid = user.studentId ?? user.username ?? "";
      const myResCount = sid ? (state.studentResults[sid]?.length ?? 0) : 0;
      const myReqs = sid ? state.reviewRequests.filter((r) => r.studentId === sid) : [];
      if (myResCount > 0) {
        items.push({
          id: `s-res-${myResCount}`,
          title: `${myResCount} released question result${myResCount > 1 ? "s" : ""}`,
          detail: "View criterion marks, feedback, and matched evidence.",
          href: "/?tab=marks",
          dot: "bg-emerald-500",
        });
      }
      if (myReqs.length > 0) {
        items.push({
          id: `s-req-${myReqs.length}`,
          title: `${myReqs.length} review request${myReqs.length > 1 ? "s" : ""} recorded`,
          detail: "Track resolution notes from your course instructor.",
          href: "/?tab=review",
          dot: "bg-primary-text",
        });
      }
    } else if (user.role === "ADMIN") {
      items.push(
        {
          id: "a-runtime",
          title: "Runtime budget monitor",
          detail: "Current batch estimate USD 3.20 / 5.00 · 90-day retention active.",
          href: "/?tab=runtime",
          dot: "bg-primary-text",
        },
        {
          id: "a-accounts",
          title: "Demonstration accounts active",
          detail: "Manage teacher, student, and administrator demo identities.",
          href: "/?tab=accounts",
          dot: "bg-emerald-500",
        },
      );
      for (const ev of state.audit.slice(0, 2)) {
        items.push({
          id: `a-audit-${ev.id}`,
          title: ev.action,
          detail: ev.detail,
          href: "/?tab=accounts",
          dot: "bg-slate-400",
        });
      }
    }

    return items;
  }, [user, state.answers, state.scripts, state.reviewRequests, state.studentResults, state.audit]);

  const notifSig = notifications.map((n) => n.id).join("|");
  const hasUnread = notifications.length > 0 && readSig !== notifSig;

  if (path === "/reset-password") {
    return <>{children}</>;
  }

  if (!user) {
    if (path === "/login" || searchParams.get("view") === "login") {
      return <LoginView onBack={() => router.push("/")} onSuccess={() => router.push("/")} />;
    }
    if (path === "/") {
      return <LandingPage onLogin={() => router.push("/login")} />;
    }
    return <LoginView onBack={() => router.push("/")} onSuccess={() => router.push("/")} />;
  }

  // If already authenticated and navigating to /login, show brief redirect state
  if (path === "/login") {
    return (
      <div className="flex min-h-screen items-center justify-center bg-bg">
        <div className="text-sm font-semibold text-muted">Redirecting to workspace...</div>
      </div>
    );
  }

  const isTeacher = user.role === "TEACHER";
  const isAdmin = user.role === "ADMIN";
  const isMarkingScheme = path === "/rubric";
  const activeTab = searchParams.get("tab") || "dashboard";
  const studentRequestsCount = user.studentId
    ? state.reviewRequests.filter((r) => r.studentId === user.studentId).length
    : 0;

  const initials = user.displayName
    ? user.displayName
        .split(" ")
        .map((w) => w[0])
        .join("")
        .toUpperCase()
        .slice(0, 2)
    : isTeacher
      ? "TR"
      : isAdmin
        ? "AD"
        : "DS";

  // Explicit teacher-only routes. Students and admins accessing these see the restricted banner.
  const TEACHER_ONLY_ROUTES = ["/assessments", "/upload", "/scripts", "/rubric", "/evaluations", "/review", "/contract"];
  const blockedFromTeacherRoute =
    !isTeacher && TEACHER_ONLY_ROUTES.some((r) => path === r || path.startsWith(`${r}/`));

  return (
    <div className="flex min-h-screen bg-bg">
      {/* FIGMA XEYNERGY SIDEBAR */}
      <aside className={`sticky top-0 flex h-screen ${isTeacher ? "w-[240px]" : "w-[264px]"} teacher-sidebar shrink-0 flex-col text-white z-30 shadow-lg ${isMarkingScheme ? "max-md:hidden" : ""}`}>
        {/* Top Brand & User Card Section */}
        <div className="flex flex-col items-center gap-3 p-5 pb-3">
          {/* Brand Logo */}
          <div className="flex h-12 w-full items-center justify-center px-2">
            <Link href="/" className="flex items-center justify-center">
              <img
                src="/scriptx-logo.png"
                alt="ScriptX"
                className="h-9 w-auto max-w-[160px] object-contain"
              />
            </Link>
          </div>

          {/* User Card */}
          <div className={`flex w-full flex-col items-center gap-2 rounded-2xl p-3.5 border backdrop-blur-xs teacher-profile`}>
            <div className="relative size-11 overflow-hidden rounded-full ring-2 ring-mint/50 shrink-0">
              <img
                src={isTeacher ? "/student-avatar.png" : "/student-avatar.png"}
                alt={user.displayName}
                className="size-full object-cover"
                onError={(e) => {
                  (e.target as HTMLElement).style.display = "none";
                }}
              />
            </div>
            <div className="text-center">
              <div className="text-sm font-semibold text-white leading-tight">
                {user.displayName || (isTeacher ? "Dr. S. Silva" : isAdmin ? "Demo Admin1" : "Demo Student1")}
              </div>
              <div className="mt-0.5 text-[10px] font-bold tracking-wider uppercase text-mint">
                {isAdmin ? "ADMINISTRATOR" : user.role}
              </div>
            </div>
          </div>
        </div>

        {/* Course Chip */}
        <div className="px-4 py-2">
          <div className="rounded-xl p-3 text-center text-xs text-white shadow-xs leading-snug teacher-course">
            <div className="font-semibold text-white">Object Oriented Programming</div>
            <div className="text-mint">Level 2 Semester 1</div>
            <div className="text-[11px] text-mint/80">2026</div>
          </div>
        </div>

        {/* Navigation Items */}
        <nav className="flex-1 space-y-1.5 px-4 py-3 overflow-y-auto" aria-label="Navigation">
          {isTeacher
            ? TEACHER_NAV.map((n) => {
                const active = n.href === "/" ? path === "/" : path.startsWith(n.href);
                return (
                  <Link
                    key={n.href}
                    href={n.href}
                    className={`flex items-center gap-3 rounded-xl px-3.5 py-2.5 text-xs font-semibold transition ${
                      active
                        ? "teacher-nav-active"
                        : "teacher-nav-item hover:bg-white/10 hover:text-white"
                    }`}
                  >
                    <Icon d={n.icon} />
                    <span className="flex-1">{n.label}</span>
                  </Link>
                );
              })
            : (isAdmin ? ADMIN_NAV : STUDENT_NAV).map((n) => {
                const active = activeTab === n.tab;
                return (
                  <Link
                    key={n.href}
                    href={n.href}
                    className={`flex items-center gap-3 rounded-xl px-3.5 py-2.5 text-xs font-semibold transition ${
                      active
                        ? "teacher-nav-active"
                        : "teacher-nav-item hover:bg-white/10 hover:text-white"
                    }`}
                  >
                    <Icon d={n.icon} />
                    <span className="flex-1">{n.label}</span>
                    {!isAdmin && n.tab === "review" && studentRequestsCount > 0 && (
                      <span className="rounded-full bg-mint/20 px-2 py-0.5 text-[10px] font-bold text-white">
                        {studentRequestsCount}
                      </span>
                    )}
                  </Link>
                );
              })}
        </nav>
      </aside>

      {/* MAIN CONTAINER */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* FIGMA XEYNERGY TOP BAR */}
        <header className={`sticky top-0 z-20 flex h-18 lg:h-20 items-center justify-between border-b px-8 shadow-2xs teacher-header ${isMarkingScheme ? "max-md:gap-2 max-md:px-4" : ""}`}>
          {/* Dynamic Breadcrumbs */}
          {isAdmin ? (
            <nav aria-label="Breadcrumb" className="flex items-center gap-2 text-xs sm:text-sm font-medium">
              <Link
                href="/?tab=dashboard"
                className="text-secondary hover:text-primary-text transition font-semibold"
              >
                Dashboard
              </Link>
              <span className="text-slate-300">›</span>
              <span className="font-semibold text-ink">
                {activeTab === "accounts"
                  ? "Demonstration accounts"
                  : activeTab === "runtime"
                    ? "Runtime settings"
                    : "Overview"}
              </span>
            </nav>
          ) : isTeacher ? (
            <nav aria-label="Breadcrumb" className="flex items-center gap-2 text-xs sm:text-sm font-medium">
              {path === "/" ? (
                <span className="font-semibold text-ink">Dashboard</span>
              ) : (
                <>
                  <Link href="/" className="text-secondary hover:text-primary-text transition font-semibold">
                    Dashboard
                  </Link>
                  <span className="text-slate-300">›</span>
                  {path.startsWith("/scripts/") ? (
                    <>
                      <Link
                        href="/scripts"
                        className="text-secondary hover:text-primary-text transition"
                      >
                        Scripts
                      </Link>
                      <span className="text-slate-300">›</span>
                      <span className="font-semibold text-ink">
                        {state.scripts.find((script) => script.id === path.split("/")[2])?.pseudonymousCode || "Workspace"}
                      </span>
                    </>
                  ) : (
                    <span className="font-semibold text-ink">
                      {path === "/assessments"
                        ? "Assessments"
                        : path === "/upload"
                          ? "Upload scripts"
                          : path === "/scripts"
                            ? "Scripts queue"
                            : path === "/rubric"
                              ? "Marking scheme"
                              : path === "/review"
                                ? "Review queue"
                                : path === "/evaluations"
                                  ? "Evaluations"
                                  : path === "/contract"
                                    ? "Export contract"
                                    : "Teacher workspace"}
                    </span>
                  )}
                </>
              )}
            </nav>
          ) : (
            <nav aria-label="Breadcrumb" className="flex items-center gap-2 text-xs sm:text-sm font-medium">
              <Link
                href="/"
                className="text-secondary hover:text-primary-text transition font-semibold"
              >
                Assessments
              </Link>
              <span className="text-slate-300">›</span>
              {path === "/" ? (
                <span className="font-semibold text-ink">Overview</span>
              ) : path === "/upload" ? (
                <span className="font-semibold text-ink">Upload scripts</span>
              ) : path === "/scripts" ? (
                <span className="font-semibold text-ink">Scripts queue</span>
              ) : path.startsWith("/scripts/") ? (
                <>
                  <Link
                    href="/scripts"
                    className="text-secondary hover:text-primary-text transition"
                  >
                    Scripts
                  </Link>
                  <span className="text-slate-300">›</span>
                  <span className="font-semibold text-ink">
                    {state.scripts.find((s) => s.id === path.split("/")[2])?.pseudonymousCode || "Workspace"}
                  </span>
                </>
              ) : path === "/rubric" ? (
                <span className="font-semibold text-ink">Marking scheme</span>
              ) : path === "/review" ? (
                <span className="font-semibold text-ink">Review queue</span>
              ) : path === "/evaluations" ? (
                <span className="font-semibold text-ink">Evaluations</span>
              ) : path === "/contract" ? (
                <span className="font-semibold text-ink">Export contract</span>
              ) : (
                <span className="font-semibold text-ink">
                  {isTeacher ? "Teacher workspace" : "Student portal"}
                </span>
              )}
            </nav>
          )}

          {/* Search, Notifications & Workspace Indicator */}
          <div className="flex items-center gap-3">
            {/* Search Box */}
            <div className="relative hidden items-center lg:flex">
              <input
                type="text"
                placeholder="Search..."
                className="h-10 w-56 lg:w-72 rounded-xl border pl-9 pr-3 text-xs placeholder:text-muted focus:bg-white focus:outline-none transition teacher-search"
              />
              <svg className="absolute left-3 size-4 text-muted pointer-events-none" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
              </svg>
            </div>

            {/* Bell Icon & Notification Dropdown */}
            <div ref={notifRef} className="relative">
              <button
                type="button"
                aria-label="Notifications"
                aria-expanded={notifOpen}
                onClick={() => setNotifOpen((o) => !o)}
                className={`relative flex size-10 items-center justify-center rounded-xl border transition cursor-pointer teacher-notifications ${
                  notifOpen
                    ? "border-primary-text bg-primary-tint text-primary-text"
                    : "border-border bg-white text-muted hover:bg-bg"
                }`}
                title="Notifications"
              >
                <svg className="size-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.8} d="M15 17h5l-1.405-1.405A2.032 2.032 0 0118 14.158V11a6.002 6.002 0 00-4-5.659V5a2 2 0 10-4 0v.341C7.67 6.165 6 8.388 6 11v3.159c0 .538-.214 1.055-.595 1.436L4 17h5m6 0v1a3 3 0 11-6 0v-1m6 0H9" />
                </svg>
                {hasUnread && (
                  <span className={`absolute right-2 top-2 size-2 rounded-full ring-2 ring-white teacher-notification-dot`} />
                )}
              </button>

              {notifOpen && (
                <div className="absolute right-0 mt-2 w-80 sm:w-96 rounded-2xl border border-border bg-white shadow-xl z-40 overflow-hidden">
                  <div className="flex items-center justify-between border-b border-border px-4 py-3 bg-bg">
                    <div className="flex items-center gap-2">
                      <span className="text-xs font-semibold text-ink">Notifications</span>
                      {hasUnread && (
                        <span className="rounded-full bg-primary-tint px-2 py-0.5 text-[10px] font-bold text-primary-text">
                          {notifications.length}
                        </span>
                      )}
                    </div>
                    {notifications.length > 0 && (
                      <button
                        type="button"
                        onClick={() => setReadSig(notifSig)}
                        className="text-[11px] font-semibold text-primary-text hover:underline cursor-pointer"
                      >
                        Mark all as read
                      </button>
                    )}
                  </div>

                  <div className="max-h-80 overflow-y-auto divide-y divide-border">
                    {notifications.length === 0 ? (
                      <div className="px-4 py-8 text-center text-xs text-muted">
                        You are all caught up. No new notifications.
                      </div>
                    ) : (
                      notifications.map((item) => (
                        <button
                          key={item.id}
                          type="button"
                          onClick={() => {
                            setNotifOpen(false);
                            setReadSig(notifSig);
                            router.push(item.href);
                          }}
                          className="w-full text-left px-4 py-3 hover:bg-bg transition flex items-start gap-3 cursor-pointer"
                        >
                          <span className={`mt-1.5 size-2 rounded-full shrink-0 ${item.dot}`} />
                          <div className="min-w-0 flex-1">
                            <div className="text-xs font-semibold text-ink truncate">
                              {item.title}
                            </div>
                            <p className="mt-0.5 text-[11px] text-secondary line-clamp-2 leading-relaxed">
                              {item.detail}
                            </p>
                          </div>
                        </button>
                      ))
                    )}
                  </div>
                </div>
              )}
            </div>

            {/* Role Label */}
            <span className={`px-3 py-1.5 text-xs font-semibold teacher-workspace-pill ${isMarkingScheme ? "max-md:hidden" : ""}`}>
              {isTeacher ? "Teacher workspace" : isAdmin ? "Administrator workspace" : "Student workspace"}
            </span>

            {/* Top Right Log out button */}
            <button
              type="button"
              onClick={() => {
                logout();
                router.push("/");
              }}
              className="inline-flex items-center gap-1.5 rounded-xl border bg-white px-3.5 py-1.5 text-xs font-semibold shadow-2xs hover:bg-rose-50 hover:border-rose-200 hover:text-rose-600 transition teacher-signout"
              title="Sign out of ScriptX"
            >
              <svg viewBox="0 0 24 24" className="size-4 shrink-0 text-muted group-hover:text-rose-600" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
                <path d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1" />
              </svg>
              <span>Sign out</span>
            </button>
          </div>
        </header>

        {/* PAGE CONTENT */}
        <main className={`flex-1 p-6 lg:p-8 ${isMarkingScheme ? "max-md:p-4" : ""}`}>
          {blockedFromTeacherRoute ? (
            <div className="mx-auto max-w-md space-y-4 py-12">
              <Alert tone="red" title="Access restricted">
                {isAdmin
                  ? "Project administration does not grant access to course scripts, marking decisions, or student marks."
                  : "This page is available only to teachers."}
              </Alert>
              <Button variant="primary" onClick={() => router.push("/")}>
                {isAdmin ? "Back to Administrator Dashboard" : "Back to Student Dashboard"}
              </Button>
            </div>
          ) : (
            children
          )}
        </main>
      </div>
    </div>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <Suspense fallback={<div className="flex min-h-screen items-center justify-center text-xs text-muted">Loading...</div>}>
      <AppShellInner>{children}</AppShellInner>
    </Suspense>
  );
}

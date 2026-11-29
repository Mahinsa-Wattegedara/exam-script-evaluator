"use client";
import React, { useState } from "react";
import { useRouter } from "next/navigation";
import { useStore } from "@/lib/store";
import type { UserRole } from "@/lib/types";

interface LoginViewProps {
  onBack?: () => void;
  onSuccess?: () => void;
}

export function LoginView({ onBack, onSuccess }: LoginViewProps) {
  const router = useRouter();
  const { login, register } = useStore();
  const [mode, setMode] = useState<"signin" | "signup" | "forgot">("signin");
  const [role, setRole] = useState<UserRole>("TEACHER");
  const [username, setUsername] = useState<string>("");
  const [email, setEmail] = useState<string>("");
  const [displayName, setDisplayName] = useState<string>("");
  const [password, setPassword] = useState<string>("");
  const [rememberMe, setRememberMe] = useState<boolean>(true);
  const [error, setError] = useState<string>("");
  const [forgotMessage, setForgotMessage] = useState<string>("");
  const [loading, setLoading] = useState<boolean>(false);

  function fillDemo(user: string, pass: string, r: UserRole) {
    setUsername(user);
    setPassword(pass);
    setRole(r);
    setError("");
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (mode === "forgot") {
      const cleanId = (email || username).trim();
      if (!cleanId) {
        setError("Please enter your registered email address or username.");
        return;
      }
      setLoading(true);
      setError("");
      setForgotMessage("");
      try {
        const res = await fetch("/api/auth/forgot-password", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ identifier: cleanId }),
        });
        const data = (await res.json().catch(() => ({}))) as {
          ok?: boolean;
          message?: string;
          error?: string;
        };
        if (!res.ok || !data.ok) {
          setError(data.error || "Could not send password recovery email.");
        } else {
          setForgotMessage(
            data.message ||
              "If an active account matches that email or username, a 15-minute password reset link has been sent.",
          );
        }
      } catch {
        setError("Could not reach authentication service. Please try again.");
      } finally {
        setLoading(false);
      }
      return;
    }

    if (!username.trim() || !password.trim()) {
      setError("Please enter your username/email and password.");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const res =
        mode === "signin"
          ? await login(username, password, role)
          : await register({
              username,
              email: email.trim() || undefined,
              password,
              role,
              displayName: displayName.trim() || username.trim(),
            });
      if (!res.ok) {
        setError(res.error || "Email or password is incorrect. Check your details and try again.");
      } else {
        if (onSuccess) {
          onSuccess();
        } else {
          router.push("/");
        }
      }
    } catch {
      setError("Could not reach authentication service. Please try again.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="min-h-screen bg-bg flex flex-col lg:flex-row items-stretch relative font-sans selection:bg-mint selection:text-deep">
      {/* 1. Left Brand Panel (Figma: Auth/Brand panel) */}
      <div className="bg-sidebar lg:w-[540px] shrink-0 p-8 md:p-14 flex flex-col justify-between text-white relative overflow-hidden">
        <div className="flex flex-1 flex-col">
          {onBack && (
            <button
              type="button"
              onClick={onBack}
              className="inline-flex items-center gap-2 text-xs font-semibold text-mint hover:text-white mb-10 transition-colors cursor-pointer group"
            >
              <svg className="size-4 transition-transform group-hover:-translate-x-1" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M10 19l-7-7m0 0l7-7m-7 7h18" />
              </svg>
              Back to overview & homepage
            </button>
          )}

          <div className="flex flex-1 flex-col items-center justify-center gap-5 text-center">
            <img src="/scriptx-logo.png" alt="ScriptX" className="h-16 w-auto object-contain" />
            <p className="text-lg sm:text-xl text-white/85 max-w-sm leading-relaxed">
              Evaluate scripts from scheme to release.
            </p>
          </div>
        </div>

        <div className="hidden md:flex flex-col gap-4 text-xs text-mint/70 pt-12 border-t border-mint/15">
          <p className="font-semibold text-white">Dual-Evaluator Examination Platform</p>
          <p>
            Features bounded multi-agent grading, human teacher oversight, and privacy-preserving student identity protection (NFR-01, NFR-02).
          </p>
          <span className="text-[11px] text-muted">© 2026 ScriptX</span>
        </div>
      </div>

      {/* 2. Right Form Panel (Figma: Form wrap) */}
      <div className="flex-1 flex items-center justify-center p-6 md:p-12">
        <div className="w-full max-w-[480px] bg-white rounded-2xl p-8 shadow-card border border-border flex flex-col gap-5">
          <div>
            <h2 className="text-[28px] font-bold text-ink leading-tight">
              {mode === "signin"
                ? "Log in"
                : mode === "signup"
                  ? "Create account"
                  : "Reset your password"}
            </h2>
            <p className="text-sm text-secondary mt-1">
              {mode === "forgot"
                ? "Enter your registered work email or username. We will send you a 15-minute recovery link."
                : "Use your work account. Role is set on your profile."}
            </p>
          </div>

          {/* Quick Demo Credentials (Login only) */}
          {mode === "signin" && (
            <div className="bg-bg border border-border/90 rounded-xl p-3">
              <div className="text-[11px] font-bold uppercase tracking-wider text-muted mb-2">
                Instant Demo Logins
              </div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() => fillDemo("dr.silva", "Teacher@123", "TEACHER")}
                  className="px-2.5 py-1 rounded-lg text-xs font-semibold bg-primary-tint text-primary-text hover:bg-primary-tint border border-border transition-colors cursor-pointer"
                >
                  Teacher (Dr. Silva)
                </button>
                <button
                  type="button"
                  onClick={() => fillDemo("245001K", "Student@123", "STUDENT")}
                  className="px-2.5 py-1 rounded-lg text-xs font-semibold bg-emerald-50 text-emerald-700 hover:bg-emerald-100 border border-emerald-200 transition-colors cursor-pointer"
                >
                  Student (Kasun)
                </button>
                <button
                  type="button"
                  onClick={() => fillDemo("admin", "Admin@123", "ADMIN")}
                  className="px-2.5 py-1 rounded-lg text-xs font-semibold bg-primary-tint text-secondary hover:bg-border border border-border transition-colors cursor-pointer"
                >
                  Admin
                </button>
              </div>
            </div>
          )}

          {/* Role Pill Switcher (Administrator login allowed; self-registration restricted to Teacher / Student) */}
          {mode !== "forgot" && (
            <div>
              <label className="block text-xs font-semibold text-secondary mb-1.5">Workspace Role</label>
              <div
                className={`grid ${mode === "signin" ? "grid-cols-3" : "grid-cols-2"} gap-1.5 bg-bg p-1 rounded-xl border border-border`}
              >
                {(mode === "signin"
                  ? ([
                      { value: "TEACHER", label: "Teacher" },
                      { value: "STUDENT", label: "Student" },
                      { value: "ADMIN", label: "Administrator" },
                    ] as const)
                  : ([
                      { value: "TEACHER", label: "Teacher" },
                      { value: "STUDENT", label: "Student" },
                    ] as const)
                ).map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    onClick={() => setRole(opt.value)}
                    className={`py-1.5 rounded-lg text-xs font-bold transition-all cursor-pointer ${
                      role === opt.value
                        ? "bg-white text-primary-text shadow-xs"
                        : "text-secondary hover:text-ink"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>
          )}

          {/* Success Banner (Password reset link sent) */}
          {forgotMessage && (
            <div className="bg-emerald-50 border border-emerald-300 rounded-xl p-3.5 flex items-start gap-3 text-xs text-emerald-900">
              <span className="size-5 rounded-full bg-emerald-600 text-white flex items-center justify-center font-bold shrink-0">
                ✓
              </span>
              <p className="leading-relaxed pt-0.5">{forgotMessage}</p>
            </div>
          )}

          {/* Error Banner (Figma: Alert / Danger) */}
          {error && (
            <div className="bg-rose-100 border border-rose-300 rounded-xl p-3.5 flex items-start gap-3 text-xs text-rose-800">
              <span className="size-5 rounded-full bg-rose-500 text-white flex items-center justify-center font-bold shrink-0">
                !
              </span>
              <p className="leading-relaxed pt-0.5">{error}</p>
            </div>
          )}

          <form onSubmit={handleSubmit} className="flex flex-col gap-4">
            {mode === "forgot" ? (
              <div>
                <label className="block text-sm font-semibold text-ink mb-1">
                  Registered email or username
                </label>
                <input
                  type="text"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="you@example.com"
                  required
                  className="w-full h-12 px-3.5 rounded-xl border border-border bg-white text-sm text-ink focus:outline-none focus:ring-2 focus:ring-primary-text"
                />
              </div>
            ) : (
              <>
                {mode === "signup" && (
                  <>
                    <div>
                      <label className="block text-sm font-semibold text-ink mb-1">Full Name</label>
                      <input
                        type="text"
                        value={displayName}
                        onChange={(e) => setDisplayName(e.target.value)}
                        placeholder={role === "TEACHER" ? "Dr. S. Silva" : "Kasun Jayawardena"}
                        className="w-full h-12 px-3.5 rounded-xl border border-border bg-white text-sm text-ink focus:outline-none focus:ring-2 focus:ring-primary-text"
                      />
                    </div>
                    <div>
                      <label className="block text-sm font-semibold text-ink mb-1">
                        Email address <span className="font-normal text-xs text-muted">(for password recovery)</span>
                      </label>
                      <input
                        type="email"
                        value={email}
                        onChange={(e) => setEmail(e.target.value)}
                        placeholder="you@example.com"
                        required
                        className="w-full h-12 px-3.5 rounded-xl border border-border bg-white text-sm text-ink focus:outline-none focus:ring-2 focus:ring-primary-text"
                      />
                    </div>
                  </>
                )}

                <div>
                  <label className="block text-sm font-semibold text-ink mb-1">
                    {role === "STUDENT" ? "Student ID / Username" : "Work email / Username"}
                  </label>
                  <input
                    type="text"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    placeholder={role === "STUDENT" ? "245001K" : role === "ADMIN" ? "admin" : "dr.silva"}
                    required
                    className="w-full h-12 px-3.5 rounded-xl border border-border bg-white text-sm text-ink focus:outline-none focus:ring-2 focus:ring-primary-text"
                  />
                </div>

                <div>
                  <div className="flex items-center justify-between mb-1">
                    <label className="block text-sm font-semibold text-ink">Password</label>
                    {mode === "signin" && (
                      <button
                        type="button"
                        onClick={() => {
                          if (!email && username.includes("@")) {
                            setEmail(username);
                          }
                          setMode("forgot");
                          setError("");
                          setForgotMessage("");
                        }}
                        className="text-xs font-medium text-primary-text hover:underline cursor-pointer"
                      >
                        Forgot password?
                      </button>
                    )}
                  </div>
                  <input
                    type="password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="••••••••••••"
                    required
                    minLength={mode === "signup" ? 8 : undefined}
                    className="w-full h-12 px-3.5 rounded-xl border border-border bg-white text-sm text-ink focus:outline-none focus:ring-2 focus:ring-primary-text"
                  />
                </div>

                <div className="flex items-center gap-2 pt-1">
                  <input
                    id="rememberMe"
                    type="checkbox"
                    checked={rememberMe}
                    onChange={(e) => setRememberMe(e.target.checked)}
                    className="size-4 rounded border-border text-primary-text focus:ring-primary-text"
                  />
                  <label htmlFor="rememberMe" className="text-xs text-secondary cursor-pointer">
                    Remember me
                  </label>
                </div>
              </>
            )}

            <button
              type="submit"
              disabled={loading}
              className={`w-full h-12 mt-2 ${
                mode === "signin"
                  ? "bg-sidebar hover:bg-deep text-white"
                  : "bg-primary hover:bg-primary-hover text-deep"
              } font-semibold rounded-xl text-sm transition-all shadow-sm flex items-center justify-center gap-2 cursor-pointer disabled:opacity-60`}
            >
              {loading ? (
                <>
                  <span className="size-4 border-2 border-white/30 border-t-white rounded-full animate-spin"></span>
                  {mode === "forgot" ? "Sending link..." : mode === "signup" ? "Creating account..." : "Signing in..."}
                </>
              ) : mode === "signin" ? (
                "Log in"
              ) : mode === "signup" ? (
                "Create Account"
              ) : (
                "Send recovery link"
              )}
            </button>
          </form>

          <div className="flex items-center justify-between text-xs text-secondary pt-2 border-t border-border">
            <button
              type="button"
              onClick={() => {
                if (mode === "forgot") {
                  setMode("signin");
                } else {
                  const nextMode = mode === "signin" ? "signup" : "signin";
                  setMode(nextMode);
                  if (nextMode === "signup" && role === "ADMIN") {
                    setRole("TEACHER");
                  }
                }
                setError("");
                setForgotMessage("");
              }}
              className="text-primary-text font-semibold hover:underline cursor-pointer"
            >
              {mode === "forgot"
                ? "← Back to log in"
                : mode === "signin"
                  ? "New here? Register account"
                  : "Already registered? Log in"}
            </button>
            <span>Help · Terms · Privacy</span>
          </div>
        </div>
      </div>
    </div>
  );
}

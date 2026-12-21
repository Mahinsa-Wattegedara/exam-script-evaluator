"use client";
import { Suspense, useCallback, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Alert, Button, Modal } from "@/components/shared/ui";
import { AdminAgentDemo } from "@/components/admin/AdminAgentDemo";
import { formatBytes } from "@/lib/image-utils";
import { useStore } from "@/lib/store";
import type { DemoAccount, RuntimeSettings } from "@/lib/types";

const PURGE_CONFIRMATION = "DELETE ALL EXAM FILES";

type StorageSummary = {
  bucket: string;
  fileCount: number;
  scriptCount: number;
  totalBytes: number;
  lastPurgeAt: string | null;
  lastPurgeBy: string | null;
};

type ManagedTeacher = {
  userId: string;
  username: string;
  email: string;
  displayName: string;
  isActive: boolean;
  isProtectedDemo: boolean;
  createdAt?: string;
};

const ACCOUNTS_KEY = "scriptx-admin-demo-accounts-v1";
const RUNTIME_KEY = "scriptx-admin-runtime-v1";

const DEFAULT_DEMO_ACCOUNTS: DemoAccount[] = [
  { id: "acc-teacher-01", name: "Demo Teacher1", identifier: "teacher.01", role: "Teacher", status: "Active" },
  { id: "acc-student-014", name: "S. Fernando", identifier: "student.014", role: "Student", status: "Active" },
  { id: "acc-student-021", name: "N. Silva", identifier: "student.021", role: "Student", status: "Active" },
  { id: "acc-admin-01", name: "Demo administrator", identifier: "admin.01", role: "Administrator", status: "Active" },
];

const DEFAULT_RUNTIME: RuntimeSettings = {
  maxBudgetUsd: "USD 5.00",
  estimatedSpendUsd: "USD 3.20",
  modelProfile: "Standard evaluation profile · version 3",
  retryPolicy: "One retry per model step",
  retentionDays: 90,
};

const RETENTION_OPTIONS = [30, 60, 90, 180, 365] as const;

function formatBudgetDenominator(raw: string): string {
  const num = raw.replace(/[^0-9.]/g, "");
  const parsed = Number.parseFloat(num);
  return Number.isFinite(parsed) && parsed > 0 ? parsed.toFixed(2) : "5.00";
}

function AdminDashboardContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const rawTab = searchParams.get("tab");
  const activeTab: "dashboard" | "accounts" | "runtime" =
    rawTab === "accounts" ? "accounts" : rawTab === "runtime" ? "runtime" : "dashboard";

  const { user, actions } = useStore();

  const [accounts, setAccounts] = useState<DemoAccount[]>(DEFAULT_DEMO_ACCOUNTS);
  const [runtime, setRuntime] = useState<RuntimeSettings>(DEFAULT_RUNTIME);
  const [hydrated, setHydrated] = useState(false);

  // Supabase exam storage state
  const [storageSummary, setStorageSummary] = useState<StorageSummary | null>(null);
  const [storageLoading, setStorageLoading] = useState(false);
  const [storageError, setStorageError] = useState<string | null>(null);
  const [purgeOpen, setPurgeOpen] = useState(false);
  const [purgeConfirmText, setPurgeConfirmText] = useState("");
  const [purgeReason, setPurgeReason] = useState("Exams completed and marks released");
  const [purgeBusy, setPurgeBusy] = useState(false);
  const [purgeFeedback, setPurgeFeedback] = useState<{ tone: "green" | "red"; text: string } | null>(null);

  // Accounts modal state
  const [addOpen, setAddOpen] = useState(false);
  const [editingAccount, setEditingAccount] = useState<DemoAccount | null>(null);
  const [formName, setFormName] = useState("");
  const [formIdentifier, setFormIdentifier] = useState("");
  const [formRole, setFormRole] = useState<DemoAccount["role"]>("Student");
  const [formStatus, setFormStatus] = useState<DemoAccount["status"]>("Active");
  const [formError, setFormError] = useState("");

  // Save feedback
  const [runtimeSavedMsg, setRuntimeSavedMsg] = useState<string | null>(null);

  // Admin-provisioned Supabase teacher accounts
  const [teachers, setTeachers] = useState<ManagedTeacher[]>([]);
  const [teachersLoading, setTeachersLoading] = useState(false);
  const [teachersError, setTeachersError] = useState<string | null>(null);
  const [teacherModalOpen, setTeacherModalOpen] = useState(false);
  const [teacherDisplayName, setTeacherDisplayName] = useState("");
  const [teacherUsername, setTeacherUsername] = useState("");
  const [teacherEmail, setTeacherEmail] = useState("");
  const [teacherPassword, setTeacherPassword] = useState("");
  const [teacherBusy, setTeacherBusy] = useState(false);
  const [teacherFormError, setTeacherFormError] = useState("");
  const [teacherFeedback, setTeacherFeedback] = useState<{ tone: "green" | "red"; text: string } | null>(null);

  useEffect(() => {
    try {
      const savedAccounts = localStorage.getItem(ACCOUNTS_KEY);
      if (savedAccounts) {
        const parsed = JSON.parse(savedAccounts) as DemoAccount[];
        if (Array.isArray(parsed) && parsed.length > 0) setAccounts(parsed);
      }
      const savedRuntime = localStorage.getItem(RUNTIME_KEY);
      if (savedRuntime) {
        const parsedRt = JSON.parse(savedRuntime) as Partial<RuntimeSettings>;
        setRuntime((prev) => ({ ...prev, ...parsedRt }));
      }
    } catch {
      // Ignore storage parse failures and keep defaults
    } finally {
      setHydrated(true);
    }
  }, []);

  useEffect(() => {
    if (!hydrated) return;
    try {
      localStorage.setItem(ACCOUNTS_KEY, JSON.stringify(accounts));
    } catch {
      // Ignore quota errors
    }
  }, [accounts, hydrated]);

  function openTab(tab: "dashboard" | "accounts" | "runtime") {
    setRuntimeSavedMsg(null);
    router.push(`/?tab=${tab}`);
  }

  function openAddModal() {
    setFormName("");
    setFormIdentifier("");
    setFormRole("Student");
    setFormStatus("Active");
    setFormError("");
    setAddOpen(true);
  }

  function openManageModal(acc: DemoAccount) {
    setEditingAccount(acc);
    setFormName(acc.name);
    setFormIdentifier(acc.identifier);
    setFormRole(acc.role);
    setFormStatus(acc.status);
    setFormError("");
  }

  function handleSaveAccount(e: React.FormEvent) {
    e.preventDefault();
    const cleanName = formName.trim();
    const cleanId = formIdentifier.trim();
    if (!cleanName || !cleanId) {
      setFormError("Both display name and demo identifier are required.");
      return;
    }

    if (editingAccount) {
      setAccounts((prev) =>
        prev.map((a) =>
          a.id === editingAccount.id
            ? { ...a, name: cleanName, identifier: cleanId, role: formRole, status: formStatus }
            : a,
        ),
      );
      setEditingAccount(null);
    } else {
      setAccounts((prev) => [
        ...prev,
        {
          id: `acc-${Date.now().toString(36)}`,
          name: cleanName,
          identifier: cleanId,
          role: formRole,
          status: formStatus,
        },
      ]);
      setAddOpen(false);
    }
  }

  function handleDeleteAccount(id: string) {
    setAccounts((prev) => prev.filter((a) => a.id !== id));
    setEditingAccount(null);
  }

  const loadStorageSummary = useCallback(async () => {
    setStorageLoading(true);
    setStorageError(null);
    try {
      const res = await fetch("/api/admin/storage/summary", { cache: "no-store" });
      const data = (await res.json().catch(() => null)) as (StorageSummary & { ok?: boolean; error?: string }) | null;
      if (!res.ok || !data?.ok) {
        setStorageError(data?.error || `Could not load storage summary (${res.status})`);
        setStorageSummary(null);
      } else {
        setStorageSummary({
          bucket: data.bucket,
          fileCount: data.fileCount,
          scriptCount: data.scriptCount,
          totalBytes: data.totalBytes,
          lastPurgeAt: data.lastPurgeAt,
          lastPurgeBy: data.lastPurgeBy,
        });
      }
    } catch {
      setStorageError("Could not reach backend exam storage service.");
      setStorageSummary(null);
    } finally {
      setStorageLoading(false);
    }
  }, []);

  useEffect(() => {
    if (activeTab === "dashboard" || activeTab === "runtime") {
      loadStorageSummary();
    }
  }, [activeTab, loadStorageSummary]);

  const loadTeachers = useCallback(async () => {
    setTeachersLoading(true);
    setTeachersError(null);
    try {
      const res = await fetch("/api/admin/teachers", { cache: "no-store" });
      const data = (await res.json().catch(() => null)) as {
        ok?: boolean;
        teachers?: ManagedTeacher[];
        error?: string;
      } | null;
      if (!res.ok || !data?.ok) {
        setTeachersError(data?.error || `Could not load teacher accounts (${res.status})`);
      } else {
        setTeachers(Array.isArray(data.teachers) ? data.teachers : []);
      }
    } catch {
      setTeachersError("Could not reach backend teacher service.");
    } finally {
      setTeachersLoading(false);
    }
  }, []);

  useEffect(() => {
    if (activeTab === "accounts") {
      loadTeachers();
    }
  }, [activeTab, loadTeachers]);

  async function handleCreateTeacher(e: React.FormEvent) {
    e.preventDefault();
    const cleanUsername = teacherUsername.trim();
    const cleanName = teacherDisplayName.trim() || cleanUsername;
    const cleanEmail = teacherEmail.trim();
    if (!cleanUsername || !cleanEmail || teacherPassword.length < 8) {
      setTeacherFormError("Username, work email, and an initial password (min 8 chars) are required.");
      return;
    }
    setTeacherBusy(true);
    setTeacherFormError("");
    try {
      const res = await fetch("/api/admin/teachers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: cleanUsername,
          displayName: cleanName,
          email: cleanEmail,
          password: teacherPassword,
        }),
      });
      const data = (await res.json().catch(() => null)) as { ok?: boolean; error?: string } | null;
      if (!res.ok || !data?.ok) {
        setTeacherFormError(data?.error || `Could not create teacher (${res.status})`);
        return;
      }
      setTeacherModalOpen(false);
      setTeacherDisplayName("");
      setTeacherUsername("");
      setTeacherEmail("");
      setTeacherPassword("");
      setTeacherFeedback({
        tone: "green",
        text: `Provisioned teacher account ${cleanName} (${cleanUsername}). They can now sign in from the login page.`,
      });
      await loadTeachers();
    } catch {
      setTeacherFormError("Could not reach backend teacher provisioning service.");
    } finally {
      setTeacherBusy(false);
    }
  }

  async function handleRemoveTeacher(username: string) {
    setTeacherBusy(true);
    setTeacherFeedback(null);
    try {
      const res = await fetch(`/api/admin/teachers?username=${encodeURIComponent(username)}`, {
        method: "DELETE",
      });
      const data = (await res.json().catch(() => null)) as { ok?: boolean; error?: string } | null;
      if (!res.ok || !data?.ok) {
        setTeacherFeedback({ tone: "red", text: data?.error || `Could not remove teacher (${res.status})` });
        return;
      }
      setTeacherFeedback({ tone: "green", text: `Removed teacher account "${username}".` });
      await loadTeachers();
    } catch {
      setTeacherFeedback({ tone: "red", text: "Could not reach backend teacher provisioning service." });
    } finally {
      setTeacherBusy(false);
    }
  }

  async function handlePurgeAll() {
    if (purgeConfirmText.trim() !== PURGE_CONFIRMATION) return;
    setPurgeBusy(true);
    setPurgeFeedback(null);
    try {
      const res = await fetch("/api/admin/storage/purge", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          confirm: purgeConfirmText.trim(),
          reason: purgeReason.trim(),
        }),
      });
      const data = (await res.json().catch(() => null)) as {
        ok?: boolean;
        filesDeleted?: number;
        bytesDeleted?: number;
        purgedAt?: string;
        error?: string;
      } | null;
      if (!res.ok || !data?.ok) {
        setPurgeFeedback({ tone: "red", text: data?.error || `Storage purge failed (${res.status})` });
        return;
      }
      // Also wipe local browser script state & IndexedDB files (preserving approved rubrics)
      await actions.clearExamScripts(data.purgedAt);
      setPurgeOpen(false);
      setPurgeConfirmText("");
      setPurgeFeedback({
        tone: "green",
        text: `Cleared ${data.filesDeleted ?? 0} stored file(s) (${formatBytes(data.bytesDeleted ?? 0)}) from Supabase Storage and reset local browser exam data.`,
      });
      await loadStorageSummary();
    } catch {
      setPurgeFeedback({ tone: "red", text: "Could not reach backend storage purge endpoint." });
    } finally {
      setPurgeBusy(false);
    }
  }

  function handleSaveRuntime(e: React.FormEvent) {
    e.preventDefault();
    try {
      localStorage.setItem(RUNTIME_KEY, JSON.stringify(runtime));
    } catch {
      // Ignore quota errors
    }
    setRuntimeSavedMsg(
      `Saved runtime settings: ${runtime.maxBudgetUsd || "USD 5.00"} batch budget and ${runtime.retentionDays}-day retention window.`,
    );
  }

  /* --------------------------------------------------------------------------
   * VIEW 1: Administrator Dashboard (Figma 219:4146)
   * -------------------------------------------------------------------------- */
  if (activeTab === "dashboard") {
    return (
      <div className="space-y-6 max-w-6xl">
        {/* Profile Greeting */}
        <div className="flex items-center gap-4">
          <div className="relative size-14 shrink-0 overflow-hidden rounded-full ring-2 ring-primary-text/20 bg-primary-tint">
            <img
              src="/student-avatar.png"
              alt={user?.displayName || "Demo Admin1"}
              className="size-full object-cover"
              onError={(e) => {
                (e.target as HTMLElement).style.display = "none";
              }}
            />
          </div>
          <div className="min-w-0">
            <h1 className="font-heading text-2xl sm:text-[32px] font-bold leading-tight text-ink">
              Good day, {user?.displayName || "Demo Admin1"}
            </h1>
            <p className="mt-1 text-sm text-muted">
              Administrator &nbsp;·&nbsp; ScriptX administration
            </p>
          </div>
        </div>

        {/* Navigation Action Cards */}
        <div className="space-y-5">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 rounded-2xl border border-border bg-white p-5 sm:p-6 shadow-2xs">
            <div className="space-y-1">
              <h2 className="text-base font-semibold text-ink">Demonstration accounts</h2>
              <p className="text-sm text-muted">
                Manage the accounts used to demonstrate ScriptX.
              </p>
            </div>
            <button
              type="button"
              onClick={() => openTab("accounts")}
              className="inline-flex h-12 shrink-0 items-center justify-center rounded-xl bg-primary px-6 text-sm sm:text-base font-semibold text-deep hover:bg-primary-hover transition cursor-pointer"
            >
              Open accounts
            </button>
          </div>

          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 rounded-2xl border border-border bg-white p-5 sm:p-6 shadow-2xs">
            <div className="space-y-1">
              <h2 className="text-base font-semibold text-ink">Runtime, retention &amp; exam storage</h2>
              <p className="text-sm text-muted">
                Data is kept for {runtime.retentionDays} days after an assessment closes.
                {storageSummary
                  ? ` Currently ${storageSummary.fileCount} masked file(s) (${formatBytes(storageSummary.totalBytes)}) stored in Supabase.`
                  : ""}
              </p>
            </div>
            <button
              type="button"
              onClick={() => openTab("runtime")}
              className="inline-flex h-12 shrink-0 items-center justify-center rounded-xl border border-border bg-white px-6 text-sm sm:text-base font-semibold text-primary-text hover:bg-bg transition cursor-pointer"
            >
              Open settings
            </button>
          </div>
        </div>

        <AdminAgentDemo />
      </div>
    );
  }

  /* --------------------------------------------------------------------------
   * VIEW 2: Demonstration Accounts (Figma 124:797)
   * -------------------------------------------------------------------------- */
  if (activeTab === "accounts") {
    return (
      <div className="space-y-6 max-w-6xl">
        {/* Page Header */}
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h1 className="font-heading text-2xl sm:text-[32px] font-bold leading-tight text-ink">
              Demonstration accounts
            </h1>
            <p className="mt-1.5 text-sm sm:text-base text-secondary">
              Prototype environment · Account and role management
            </p>
          </div>
          <button
            type="button"
            onClick={openAddModal}
            className="inline-flex h-12 shrink-0 items-center justify-center gap-2 rounded-xl bg-primary px-6 text-sm sm:text-base font-semibold text-deep hover:bg-primary-hover transition cursor-pointer"
          >
            <svg viewBox="0 0 24 24" className="size-5 shrink-0" fill="none" stroke="currentColor" strokeWidth={2.2}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M12 5v14m-7-7h14" />
            </svg>
            Add demo account
          </button>
        </div>

        {/* Warning Banner (NFR-01 / Admin Boundary) */}
        <div className="flex flex-col sm:flex-row sm:items-center gap-4 rounded-2xl bg-amber-100 p-5 sm:p-6">
          <svg viewBox="0 0 24 24" className="size-6 shrink-0 text-amber-700" fill="none" stroke="currentColor" strokeWidth={2}>
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              d="M12 9v3.75m-9.303 3.376c-.866 1.5.217 3.374 1.948 3.374h14.71c1.73 0 2.813-1.874 1.948-3.374L13.949 3.378c-.866-1.5-3.032-1.5-3.898 0L2.697 16.126zM12 15.75h.007v.008H12v-.008z"
            />
          </svg>
          <p className="flex-1 text-sm sm:text-base text-ink">
            Project administration does not grant access to course scripts, marking decisions, or student marks.
          </p>
          <button
            type="button"
            onClick={() => openTab("runtime")}
            className="shrink-0 text-left text-sm sm:text-base font-semibold text-primary-text hover:underline cursor-pointer"
          >
            Open remaining work
          </button>
        </div>

        {/* Admin-Provisioned Teacher Accounts (Supabase) */}
        <div className="rounded-2xl border border-border bg-white shadow-2xs overflow-hidden">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-border px-6 py-4">
            <div>
              <h2 className="text-base font-semibold text-ink">Provisioned teacher accounts</h2>
              <p className="text-xs text-muted mt-0.5">
                Only System Administrators can create or remove Teacher accounts. Teacher self-registration and self-service password reset are disabled.
              </p>
            </div>
            <button
              type="button"
              onClick={() => {
                setTeacherDisplayName("");
                setTeacherUsername("");
                setTeacherEmail("");
                setTeacherPassword("");
                setTeacherFormError("");
                setTeacherModalOpen(true);
              }}
              className="inline-flex h-10 shrink-0 items-center justify-center gap-1.5 rounded-xl bg-sidebar px-4 text-xs font-semibold text-white hover:bg-deep transition cursor-pointer"
            >
              + Create teacher account
            </button>
          </div>

          {teacherFeedback && (
            <div className="px-6 pt-4">
              <Alert tone={teacherFeedback.tone} title={teacherFeedback.tone === "green" ? "Updated" : "Action failed"}>
                {teacherFeedback.text}
              </Alert>
            </div>
          )}

          {teachersError ? (
            <div className="p-6">
              <Alert tone="amber" title="Could not load teacher accounts">
                {teachersError}
              </Alert>
            </div>
          ) : teachersLoading ? (
            <div className="p-6 text-sm text-muted">Loading teacher accounts from Supabase…</div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-border bg-bg text-[13px] font-semibold text-muted">
                    <th className="px-6 py-2.5">Display Name</th>
                    <th className="px-6 py-2.5">Username</th>
                    <th className="px-6 py-2.5">Work Email</th>
                    <th className="px-6 py-2.5">Status</th>
                    <th className="px-6 py-2.5">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border text-sm text-ink">
                  {teachers.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="px-6 py-5 text-muted">
                        No teacher accounts found in Supabase yet.
                      </td>
                    </tr>
                  ) : (
                    teachers.map((t) => (
                      <tr key={t.userId || t.username} className="hover:bg-bg/70 transition-colors">
                        <td className="px-6 py-4 font-medium whitespace-nowrap">{t.displayName}</td>
                        <td className="px-6 py-4 font-mono text-secondary whitespace-nowrap">{t.username}</td>
                        <td className="px-6 py-4 text-secondary whitespace-nowrap">{t.email}</td>
                        <td className="px-6 py-4 whitespace-nowrap">
                          <span
                            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold ${
                              t.isActive ? "bg-emerald-100 text-ink" : "bg-slate-100 text-secondary"
                            }`}
                          >
                            <span className={`size-1.5 rounded-full ${t.isActive ? "bg-emerald-500" : "bg-slate-400"}`} />
                            {t.isActive ? "Active" : "Inactive"}
                          </span>
                        </td>
                        <td className="px-6 py-4 whitespace-nowrap">
                          {t.isProtectedDemo ? (
                            <span className="text-xs font-medium text-muted">Protected demo</span>
                          ) : (
                            <button
                              type="button"
                              disabled={teacherBusy}
                              onClick={() => handleRemoveTeacher(t.username)}
                              className="text-xs font-semibold text-rose-700 hover:underline disabled:opacity-50 cursor-pointer"
                            >
                              Remove teacher
                            </button>
                          )}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* Create Teacher Modal */}
        <Modal
          open={teacherModalOpen}
          title="Create teacher account"
          onClose={() => {
            if (!teacherBusy) setTeacherModalOpen(false);
          }}
        >
          <form onSubmit={handleCreateTeacher} className="space-y-4">
            {teacherFormError && <Alert tone="red" title="Validation">{teacherFormError}</Alert>}
            <div>
              <label className="block text-xs font-semibold text-secondary mb-1">Full / Display Name</label>
              <input
                type="text"
                value={teacherDisplayName}
                onChange={(e) => setTeacherDisplayName(e.target.value)}
                placeholder="e.g. Dr. K. Perera"
                required
                className="w-full h-11 rounded-xl border border-border px-3 text-sm text-ink focus:border-primary-text focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-secondary mb-1">Username</label>
              <input
                type="text"
                value={teacherUsername}
                onChange={(e) => setTeacherUsername(e.target.value)}
                placeholder="e.g. dr.perera"
                required
                className="w-full h-11 rounded-xl border border-border px-3 font-mono text-sm text-ink focus:border-primary-text focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-secondary mb-1">Work Email</label>
              <input
                type="email"
                value={teacherEmail}
                onChange={(e) => setTeacherEmail(e.target.value)}
                placeholder="perera@uom.lk"
                required
                className="w-full h-11 rounded-xl border border-border px-3 text-sm text-ink focus:border-primary-text focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-secondary mb-1">Initial Password (min 8 chars)</label>
              <input
                type="password"
                value={teacherPassword}
                onChange={(e) => setTeacherPassword(e.target.value)}
                placeholder="••••••••••••"
                required
                minLength={8}
                className="w-full h-11 rounded-xl border border-border px-3 text-sm text-ink focus:border-primary-text focus:outline-none"
              />
            </div>
            <div className="flex items-center justify-end gap-2 pt-2 border-t border-border">
              <Button type="button" variant="secondary" disabled={teacherBusy} onClick={() => setTeacherModalOpen(false)}>
                Cancel
              </Button>
              <Button type="submit" variant="primary" disabled={teacherBusy}>
                {teacherBusy ? "Creating…" : "Provision teacher"}
              </Button>
            </div>
          </form>
        </Modal>

        {/* Demo Accounts Table Card */}
        <div className="overflow-hidden rounded-2xl border border-border bg-white shadow-2xs">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-border bg-bg text-[13px] font-semibold text-muted">
                  <th className="px-6 py-2.5">Name</th>
                  <th className="px-6 py-2.5">Demo identifier</th>
                  <th className="px-6 py-2.5">Role</th>
                  <th className="px-6 py-2.5">Status</th>
                  <th className="px-6 py-2.5">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border text-[15px] text-ink">
                {accounts.map((acc) => (
                  <tr key={acc.id} className="hover:bg-bg/70 transition-colors">
                    <td className="px-6 py-5 font-medium whitespace-nowrap">{acc.name}</td>
                    <td className="px-6 py-5 font-mono text-sm text-secondary whitespace-nowrap">{acc.identifier}</td>
                    <td className="px-6 py-5 whitespace-nowrap">{acc.role}</td>
                    <td className="px-6 py-5 whitespace-nowrap">
                      <span
                        className={`inline-flex items-center gap-2 rounded-full px-3 py-1.5 text-[13px] font-semibold ${
                          acc.status === "Active"
                            ? "bg-emerald-100 text-ink"
                            : "bg-primary-tint text-secondary"
                        }`}
                      >
                        <span
                          className={`size-2 rounded-full ${
                            acc.status === "Active" ? "bg-emerald-500" : "bg-slate-400"
                          }`}
                        />
                        {acc.status}
                      </span>
                    </td>
                    <td className="px-6 py-5 whitespace-nowrap">
                      <button
                        type="button"
                        onClick={() => openManageModal(acc)}
                        className="font-medium text-ink hover:text-primary-text transition cursor-pointer"
                      >
                        Manage account →
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <p className="text-sm text-muted">
          Demonstration identities shown. No course results are available outside teacher workflows.
        </p>

        {/* Add / Manage Account Modal */}
        <Modal
          open={addOpen || Boolean(editingAccount)}
          title={editingAccount ? `Manage ${editingAccount.name}` : "Add demonstration account"}
          onClose={() => {
            setAddOpen(false);
            setEditingAccount(null);
          }}
        >
          <form onSubmit={handleSaveAccount} className="space-y-4">
            {formError && <Alert tone="red" title="Validation">{formError}</Alert>}
            <div>
              <label className="block text-xs font-semibold text-secondary mb-1">Display name</label>
              <input
                type="text"
                value={formName}
                onChange={(e) => setFormName(e.target.value)}
                placeholder="e.g. K. Perera"
                className="w-full h-11 rounded-xl border border-border px-3 text-sm text-ink focus:border-primary-text focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-secondary mb-1">Demo identifier</label>
              <input
                type="text"
                value={formIdentifier}
                onChange={(e) => setFormIdentifier(e.target.value)}
                placeholder="e.g. student.032"
                className="w-full h-11 rounded-xl border border-border px-3 font-mono text-sm text-ink focus:border-primary-text focus:outline-none"
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-semibold text-secondary mb-1">Role</label>
                <select
                  value={formRole}
                  onChange={(e) => setFormRole(e.target.value as DemoAccount["role"])}
                  className="w-full h-11 rounded-xl border border-border bg-white px-3 text-sm text-ink focus:border-primary-text focus:outline-none"
                >
                  <option value="Teacher">Teacher</option>
                  <option value="Student">Student</option>
                  <option value="Administrator">Administrator</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-semibold text-secondary mb-1">Status</label>
                <select
                  value={formStatus}
                  onChange={(e) => setFormStatus(e.target.value as DemoAccount["status"])}
                  className="w-full h-11 rounded-xl border border-border bg-white px-3 text-sm text-ink focus:border-primary-text focus:outline-none"
                >
                  <option value="Active">Active</option>
                  <option value="Paused">Paused</option>
                </select>
              </div>
            </div>
            <div className="flex items-center justify-between gap-2 pt-2 border-t border-border">
              {editingAccount && accounts.length > 1 ? (
                <Button
                  type="button"
                  variant="danger"
                  size="sm"
                  onClick={() => handleDeleteAccount(editingAccount.id)}
                >
                  Remove account
                </Button>
              ) : (
                <span />
              )}
              <div className="flex items-center gap-2">
                <Button
                  type="button"
                  variant="secondary"
                  onClick={() => {
                    setAddOpen(false);
                    setEditingAccount(null);
                  }}
                >
                  Cancel
                </Button>
                <Button type="submit" variant="primary">
                  {editingAccount ? "Save changes" : "Add account"}
                </Button>
              </div>
            </div>
          </form>
        </Modal>
      </div>
    );
  }

  /* --------------------------------------------------------------------------
   * VIEW 3: Runtime and Retention Settings (Figma 124:929)
   * -------------------------------------------------------------------------- */
  const budgetDenom = formatBudgetDenominator(runtime.maxBudgetUsd);

  return (
    <form onSubmit={handleSaveRuntime} className="space-y-6 max-w-6xl">
      {/* Page Header */}
      <div>
        <h1 className="font-heading text-2xl sm:text-[32px] font-bold leading-tight text-ink">
          Runtime settings
        </h1>
        <p className="mt-1.5 text-sm sm:text-base text-secondary">
          Demonstration environment · Changes apply to new grading runs
        </p>
      </div>

      {runtimeSavedMsg && (
        <Alert tone="green" title="Settings saved">
          {runtimeSavedMsg}
        </Alert>
      )}

      {/* Top Grid: Budget Input + Current Batch */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-stretch">
        <div className="lg:col-span-8 rounded-2xl border border-border bg-white p-6 space-y-3 shadow-2xs">
          <h2 className="text-base font-semibold text-ink">
            Maximum model-call budget per batch
          </h2>
          <div className="space-y-2 max-w-[448px]">
            <label
              htmlFor="batch-budget-input"
              className="block text-sm font-semibold text-ink"
            >
              Batch budget limit
            </label>
            <input
              id="batch-budget-input"
              type="text"
              value={runtime.maxBudgetUsd}
              onChange={(e) => {
                setRuntimeSavedMsg(null);
                setRuntime((prev) => ({ ...prev, maxBudgetUsd: e.target.value }));
              }}
              placeholder="USD 5.00"
              className="h-12 w-full rounded-xl border border-border bg-white px-3.5 text-base text-ink focus:border-primary-text focus:outline-none transition"
            />
          </div>
        </div>

        <div className="lg:col-span-4 rounded-2xl border border-border bg-white p-6 space-y-2 shadow-2xs">
          <h2 className="font-heading text-xl font-semibold text-ink">
            Current batch
          </h2>
          <p className="text-base text-ink">
            {runtime.estimatedSpendUsd} / {budgetDenom} estimated
          </p>
          <p className="text-sm text-muted leading-relaxed">
            New calls stop when the configured budget is reached.
          </p>
        </div>
      </div>

      {/* Policy Fields Card */}
      <div className="rounded-2xl border border-border bg-white p-6 space-y-4 text-base text-secondary shadow-2xs">
        <p>Model configuration — {runtime.modelProfile}</p>
        <p>Retry policy — {runtime.retryPolicy}</p>
      </div>

      {/* Retention and Deletion Card */}
      <div className="rounded-2xl border border-border bg-white p-6 space-y-5 shadow-2xs">
        <div className="space-y-3">
          <h2 className="font-heading text-xl font-semibold text-ink">
            Retention and deletion
          </h2>
          <div className="flex flex-wrap items-center gap-2 text-base text-secondary">
            <label htmlFor="retention-days-select">Retain data after assessment closure —</label>
            <select
              id="retention-days-select"
              value={runtime.retentionDays}
              onChange={(e) => {
                setRuntimeSavedMsg(null);
                setRuntime((prev) => ({ ...prev, retentionDays: Number(e.target.value) }));
              }}
              className="rounded-lg border border-border bg-white px-2.5 py-1 text-sm font-semibold text-ink focus:border-primary-text focus:outline-none cursor-pointer"
            >
              {RETENTION_OPTIONS.map((days) => (
                <option key={days} value={days}>
                  {days} days
                </option>
              ))}
            </select>
          </div>
          <p className="text-sm text-muted">
            Authorized deletion removes active scripts and derived content within 24 hours after the retention window.
          </p>
        </div>

        {/* Exam Script Storage (Supabase) & Post-Exam Purge */}
        <div className="border-t border-border pt-5 space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <div>
              <h3 className="text-base font-semibold text-ink">
                Exam script storage (Supabase private bucket)
              </h3>
              <p className="text-xs text-muted mt-0.5">
                Stores only header-masked script copies (NFR-02). Clear all stored files once exams conclude and marks are released.
              </p>
            </div>
            <button
              type="button"
              onClick={loadStorageSummary}
              disabled={storageLoading}
              className="inline-flex h-9 shrink-0 items-center justify-center rounded-lg border border-border bg-white px-3.5 text-xs font-semibold text-secondary hover:bg-bg disabled:opacity-50 cursor-pointer"
            >
              {storageLoading ? "Refreshing…" : "Refresh status"}
            </button>
          </div>

          {purgeFeedback && (
            <Alert tone={purgeFeedback.tone} title={purgeFeedback.tone === "green" ? "Storage cleared" : "Purge failed"}>
              {purgeFeedback.text}
            </Alert>
          )}

          {storageError ? (
            <Alert tone="amber" title="Storage status unavailable">
              {storageError}
            </Alert>
          ) : storageSummary ? (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div className="rounded-xl border border-border bg-bg/70 p-4">
                <div className="text-xs font-medium text-muted">Stored masked pages</div>
                <div className="mt-1 text-2xl font-bold text-ink">{storageSummary.fileCount}</div>
                <div className="mt-0.5 text-[11px] font-mono text-muted">{storageSummary.bucket}</div>
              </div>
              <div className="rounded-xl border border-border bg-bg/70 p-4">
                <div className="text-xs font-medium text-muted">Scripts in storage</div>
                <div className="mt-1 text-2xl font-bold text-ink">{storageSummary.scriptCount}</div>
                <div className="mt-0.5 text-[11px] text-muted">Pseudonymous scripts</div>
              </div>
              <div className="rounded-xl border border-border bg-bg/70 p-4">
                <div className="text-xs font-medium text-muted">Total size</div>
                <div className="mt-1 text-2xl font-bold text-ink">{formatBytes(storageSummary.totalBytes)}</div>
                <div className="mt-0.5 text-[11px] text-muted">
                  {storageSummary.lastPurgeAt
                    ? `Last cleared by ${storageSummary.lastPurgeBy || "admin"}`
                    : "Never purged yet"}
                </div>
              </div>
            </div>
          ) : (
            <div className="text-xs text-muted">Loading Supabase storage status…</div>
          )}

          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50/70 p-4">
            <div className="space-y-0.5">
              <div className="text-sm font-semibold text-rose-950">Clear all exam files &amp; storage</div>
              <p className="text-xs text-rose-800">
                Permanently deletes every masked script image in Supabase Storage, clears the Module 1 file index, and resets local browser script data. Approved rubrics and user accounts are not deleted.
              </p>
            </div>
            <button
              type="button"
              onClick={() => {
                setPurgeConfirmText("");
                setPurgeFeedback(null);
                setPurgeOpen(true);
              }}
              className="inline-flex h-10 shrink-0 items-center justify-center rounded-xl bg-rose-600 px-4 text-xs font-semibold text-white shadow-xs hover:bg-rose-700 transition cursor-pointer"
            >
              Clear all exam files…
            </button>
          </div>
        </div>
      </div>

      {/* Submit Action */}
      <div className="flex justify-end">
        <button
          type="submit"
          className="h-12 w-full sm:w-[264px] rounded-xl bg-primary px-6 text-base font-semibold text-deep hover:bg-primary-hover transition cursor-pointer"
        >
          Save settings
        </button>
      </div>

      {/* Purge Confirmation Modal */}
      <Modal
        open={purgeOpen}
        title="Clear all exam files & storage"
        onClose={() => {
          if (!purgeBusy) setPurgeOpen(false);
        }}
      >
        <div className="space-y-4">
          <Alert tone="red" title="Irreversible action">
            This will permanently delete all masked script files from Supabase bucket{" "}
            <code className="font-mono font-semibold">{storageSummary?.bucket || "exam-scripts-masked"}</code>, wipe the
            Module 1 file index, and clear local browser script data. An audit record of this purge will be saved.
          </Alert>
          <div>
            <label className="block text-xs font-semibold text-secondary mb-1">Reason (recorded in audit log)</label>
            <input
              type="text"
              value={purgeReason}
              onChange={(e) => setPurgeReason(e.target.value)}
              placeholder="e.g. Semester 1 exams finished and marks released"
              className="w-full h-10 rounded-xl border border-border px-3 text-sm text-ink focus:border-rose-500 focus:outline-none"
            />
          </div>
          <div>
            <label className="block text-xs font-semibold text-secondary mb-1">
              Type <span className="font-mono text-rose-700">{PURGE_CONFIRMATION}</span> to confirm
            </label>
            <input
              type="text"
              value={purgeConfirmText}
              onChange={(e) => setPurgeConfirmText(e.target.value)}
              placeholder={PURGE_CONFIRMATION}
              className="w-full h-10 rounded-xl border border-border px-3 font-mono text-sm text-ink focus:border-rose-500 focus:outline-none"
            />
          </div>
          <div className="flex items-center justify-end gap-2 pt-2 border-t border-border">
            <Button type="button" variant="secondary" disabled={purgeBusy} onClick={() => setPurgeOpen(false)}>
              Cancel
            </Button>
            <Button
              type="button"
              variant="danger"
              disabled={purgeBusy || purgeConfirmText.trim() !== PURGE_CONFIRMATION}
              onClick={handlePurgeAll}
            >
              {purgeBusy ? "Clearing storage…" : "Confirm clear all"}
            </Button>
          </div>
        </div>
      </Modal>
    </form>
  );
}

export function AdminDashboard() {
  return (
    <Suspense fallback={<div className="p-8 text-sm text-muted">Loading administrator workspace...</div>}>
      <AdminDashboardContent />
    </Suspense>
  );
}

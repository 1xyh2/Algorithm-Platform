"use client";

import { AnimatePresence, motion } from "motion/react";
import { ArrowRight, Eye, EyeOff, KeyRound, Lock, LogOut, ShieldAlert } from "lucide-react";
import { useState, type FormEvent } from "react";

import { AppleButton } from "@/components/ui/ApplePrimitives";
import { BrandMark, ThemeToggle } from "@/components/ui/BrandMark";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import { changePasswordRequest, getLocalizedApiError, logoutRequest } from "@/lib/api-client";
import { sanitizeNextPath, type UserSummary } from "@/lib/types";

interface ChangePasswordFormProps {
  user: UserSummary;
  nextPath: string | null;
  forced: boolean;
}

export function ChangePasswordForm({ user, nextPath, forced }: ChangePasswordFormProps) {
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showCurrent, setShowCurrent] = useState(false);
  const [showNew, setShowNew] = useState(false);
  const [showConfirm, setShowConfirm] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError(null);

    if (newPassword !== confirmPassword) {
      setError("两次输入的新密码不一致");
      return;
    }

    if (newPassword.length < 8) {
      setError("新密码长度至少为 8 位");
      return;
    }

    setSubmitting(true);
    try {
      const response = await changePasswordRequest(currentPassword, newPassword);
      const safeNext = sanitizeNextPath(nextPath);
      const safeHome = sanitizeNextPath(response.home_path) ?? "/dashboard";
      window.location.assign(safeNext ?? safeHome);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "修改密码失败，请检查当前密码"));
      setSubmitting(false);
    }
  };

  const handleSignOut = async () => {
    try {
      await logoutRequest();
    } finally {
      window.location.assign("/login");
    }
  };

  const card = (
    <motion.section
      initial={{ opacity: 0, y: 14, scale: 0.985 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      transition={APPLE_SPRING_DEFAULT}
      className={`apple-glass relative z-10 w-full max-w-[496px] overflow-hidden rounded-[32px] p-8 shadow-[var(--apple-shadow-float)] ring-1 ring-white/55 sm:p-10 dark:ring-white/10 ${
        forced ? "" : "mx-auto my-6"
      }`}
    >
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-0 top-0 h-28 opacity-65 dark:opacity-30"
        style={{
          background:
            "linear-gradient(180deg, rgba(255, 255, 255, 0.52) 0%, rgba(255, 255, 255, 0) 100%)",
        }}
      />

      <div className="relative z-10">
        <div className="mb-7 flex flex-col items-center gap-4 text-center">
          <div className="inline-flex items-center justify-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)]/80 px-4 py-2 shadow-[var(--apple-shadow-sm)]">
            <BrandMark size="sm" />
          </div>
          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
            {forced ? "请修改初始密码" : "修改密码"}
          </h1>
          <div className="inline-flex items-center gap-1.5 rounded-full bg-[var(--apple-surface-secondary)] px-3 py-1 font-mono text-[13px] text-[var(--apple-ink-secondary)]">
            <KeyRound className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>{user.username}</span>
          </div>
        </div>

        {forced ? (
          <div
            role="status"
            className="mb-5 flex items-center gap-2 rounded-2xl bg-[var(--apple-orange-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-orange)]"
          >
            <ShieldAlert className="h-4 w-4 shrink-0" strokeWidth={1.8} />
            <span>请先设置新密码，完成后即可进入平台</span>
          </div>
        ) : null}

        <AnimatePresence initial={false}>
          {error ? (
            <motion.div
              key="change-pw-error"
              initial={{ opacity: 0, y: -6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -6 }}
              transition={APPLE_SPRING_SNAPPY}
              role="alert"
              className="mb-5 rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-red)]"
            >
              {error}
            </motion.div>
          ) : null}
        </AnimatePresence>

        <form className="flex flex-col gap-4" onSubmit={(e) => void handleSubmit(e)}>
          <div className="flex flex-col gap-1.5">
            <label htmlFor="current-password" className="text-[14px] font-medium text-[var(--apple-ink)]">
              当前密码
            </label>
            <div className="relative">
              <Lock
                className="pointer-events-none absolute top-1/2 left-4 h-4 w-4 -translate-y-1/2 text-[var(--apple-ink-tertiary)]"
                strokeWidth={1.8}
              />
              <input
                id="current-password"
                name="current_password"
                type={showCurrent ? "text" : "password"}
                autoComplete="current-password"
                required
                placeholder="请输入当前密码"
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                className="h-[50px] w-full rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)]/80 pr-12 pl-11 text-[15px] text-[var(--apple-ink)] outline-none transition-all focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-4 focus:ring-[var(--apple-blue-soft)]"
              />
              <button
                type="button"
                onClick={() => setShowCurrent((prev) => !prev)}
                aria-label={showCurrent ? "隐藏明文" : "显示明文"}
                className="absolute top-1/2 right-3.5 -translate-y-1/2 cursor-pointer rounded-full p-1.5 text-[var(--apple-ink-tertiary)] hover:text-[var(--apple-ink)]"
              >
                {showCurrent ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
          </div>

          <div className="flex flex-col gap-1.5">
            <label htmlFor="new-password" className="text-[14px] font-medium text-[var(--apple-ink)]">
              新密码
            </label>
            <div className="relative">
              <Lock
                className="pointer-events-none absolute top-1/2 left-4 h-4 w-4 -translate-y-1/2 text-[var(--apple-ink-tertiary)]"
                strokeWidth={1.8}
              />
              <input
                id="new-password"
                name="new_password"
                type={showNew ? "text" : "password"}
                autoComplete="new-password"
                minLength={8}
                required
                placeholder="至少 8 位字符"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                className="h-[50px] w-full rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)]/80 pr-12 pl-11 text-[15px] text-[var(--apple-ink)] outline-none transition-all focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-4 focus:ring-[var(--apple-blue-soft)]"
              />
              <button
                type="button"
                onClick={() => setShowNew((prev) => !prev)}
                aria-label={showNew ? "隐藏明文" : "显示明文"}
                className="absolute top-1/2 right-3.5 -translate-y-1/2 cursor-pointer rounded-full p-1.5 text-[var(--apple-ink-tertiary)] hover:text-[var(--apple-ink)]"
              >
                {showNew ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
          </div>

          <div className="flex flex-col gap-1.5">
            <label htmlFor="confirm-password" className="text-[14px] font-medium text-[var(--apple-ink)]">
              确认新密码
            </label>
            <div className="relative">
              <Lock
                className="pointer-events-none absolute top-1/2 left-4 h-4 w-4 -translate-y-1/2 text-[var(--apple-ink-tertiary)]"
                strokeWidth={1.8}
              />
              <input
                id="confirm-password"
                name="confirm_password"
                type={showConfirm ? "text" : "password"}
                autoComplete="new-password"
                minLength={8}
                required
                placeholder="请再次输入新密码"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                className="h-[50px] w-full rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)]/80 pr-12 pl-11 text-[15px] text-[var(--apple-ink)] outline-none transition-all focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-4 focus:ring-[var(--apple-blue-soft)]"
              />
              <button
                type="button"
                onClick={() => setShowConfirm((prev) => !prev)}
                aria-label={showConfirm ? "隐藏明文" : "显示明文"}
                className="absolute top-1/2 right-3.5 -translate-y-1/2 cursor-pointer rounded-full p-1.5 text-[var(--apple-ink-tertiary)] hover:text-[var(--apple-ink)]"
              >
                {showConfirm ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3 pt-2">
            <AppleButton
              type="submit"
              variant="primary"
              size="lg"
              fullWidth={!forced}
              disabled={submitting}
              className={`!h-[50px] ${forced ? "flex-1" : ""}`}
            >
              <span>{submitting ? "正在保存..." : "更新密码"}</span>
              <ArrowRight className="h-4 w-4" />
            </AppleButton>
            {forced ? (
              <AppleButton
                type="button"
                variant="secondary"
                size="lg"
                disabled={submitting}
                onClick={() => void handleSignOut()}
                className="!h-[50px]"
              >
                <LogOut className="h-4 w-4" />
                <span>退出登录</span>
              </AppleButton>
            ) : null}
          </div>
        </form>
      </div>
    </motion.section>
  );

  if (!forced) {
    return card;
  }

  return (
    <main className="apple-surface-root relative flex min-h-screen items-center justify-center overflow-hidden px-5 py-14">
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0"
        style={{
          background:
            "radial-gradient(58% 50% at 18% 16%, rgba(0, 113, 227, 0.2), transparent 62%), radial-gradient(50% 48% at 84% 22%, rgba(94, 92, 230, 0.14), transparent 60%), radial-gradient(56% 52% at 50% 88%, rgba(48, 209, 88, 0.12), transparent 64%)",
        }}
      />
      <div className="fixed top-6 right-6 z-20">
        <ThemeToggle />
      </div>
      {card}
    </main>
  );
}

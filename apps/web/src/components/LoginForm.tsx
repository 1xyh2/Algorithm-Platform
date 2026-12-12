"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  ArrowRight,
  Eye,
  EyeOff,
  Lock,
  User,
} from "lucide-react";
import { useState, type FormEvent } from "react";

import { AppleButton } from "@/components/ui/ApplePrimitives";
import { BrandMark, ThemeToggle } from "@/components/ui/BrandMark";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import { clearActingOrgId } from "@/lib/acting-org";
import { getLocalizedApiError, loginRequest } from "@/lib/api-client";
import { sanitizeNextPath } from "@/lib/types";

interface LoginFormProps {
  nextPath: string | null;
}

export function LoginForm({ nextPath }: LoginFormProps) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSubmitting(true);
    setError(null);

    try {
      clearActingOrgId();
      const response = await loginRequest(username.trim(), password);
      const safeNext = sanitizeNextPath(nextPath);
      const safeHome = sanitizeNextPath(response.home_path) ?? "/dashboard";

      if (response.user.must_change_password) {
        const target = safeNext
          ? `/change-password?next=${encodeURIComponent(safeNext)}`
          : "/change-password";
        window.location.assign(target);
        return;
      }

      window.location.assign(safeNext ?? safeHome);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "用户名或密码错误"));
      setSubmitting(false);
    }
  };

  return (
    <main className="apple-surface-root relative flex min-h-screen items-center justify-center overflow-hidden px-5 py-14">
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0"
        style={{
          background:
            "radial-gradient(58% 50% at 18% 16%, rgba(0, 113, 227, 0.22), transparent 62%), radial-gradient(50% 48% at 84% 22%, rgba(94, 92, 230, 0.16), transparent 60%), radial-gradient(56% 52% at 50% 88%, rgba(48, 209, 88, 0.14), transparent 64%)",
        }}
      />
      <div className="fixed top-6 right-6 z-20">
        <ThemeToggle />
      </div>

      <motion.section
        initial={{ opacity: 0, y: 16, scale: 0.985 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        transition={APPLE_SPRING_DEFAULT}
        className="apple-glass relative z-10 w-full max-w-[448px] overflow-hidden rounded-[28px] p-6 shadow-[var(--apple-shadow-float)] ring-1 ring-white/55 sm:p-10 dark:ring-white/10"
      >
        <div className="relative z-10">
          <div className="mb-8 space-y-7">
            <BrandMark size="lg" />
            <h1 className="apple-display text-[30px] font-semibold text-[var(--apple-ink)]">登录</h1>
          </div>

          <AnimatePresence initial={false}>
            {error ? (
              <motion.div
                key="login-error"
                initial={{ opacity: 0, y: -6 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -6 }}
                transition={APPLE_SPRING_SNAPPY}
                role="alert"
                data-testid="login-error-alert"
                className="mb-6 rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-red)]"
              >
                {error}
              </motion.div>
            ) : null}
          </AnimatePresence>

          <form className="flex flex-col gap-5" onSubmit={(e) => void handleSubmit(e)}>
            <div className="flex flex-col gap-2">
              <label htmlFor="username" className="text-[14px] font-medium text-[var(--apple-ink)]">
                用户名
              </label>
              <div className="relative">
                <User
                  className="pointer-events-none absolute top-1/2 left-4 h-4 w-4 -translate-y-1/2 text-[var(--apple-ink-tertiary)]"
                  strokeWidth={1.8}
                />
                <input
                  id="username"
                  name="username"
                  type="text"
                  autoComplete="username"
                  required

                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  className="h-[52px] w-full rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)]/80 pr-4 pl-11 text-[15px] text-[var(--apple-ink)] outline-none transition-all focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-4 focus:ring-[var(--apple-blue-soft)]"
                />
              </div>
            </div>

            <div className="flex flex-col gap-2">
              <label htmlFor="password" className="text-[14px] font-medium text-[var(--apple-ink)]">
                密码
              </label>
              <div className="relative">
                <Lock
                  className="pointer-events-none absolute top-1/2 left-4 h-4 w-4 -translate-y-1/2 text-[var(--apple-ink-tertiary)]"
                  strokeWidth={1.8}
                />
                <input
                  id="password"
                  name="password"
                  type={showPassword ? "text" : "password"}
                  autoComplete="current-password"
                  required

                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className="h-[52px] w-full rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)]/80 pr-12 pl-11 text-[15px] text-[var(--apple-ink)] outline-none transition-all focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-4 focus:ring-[var(--apple-blue-soft)]"
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((prev) => !prev)}
                  aria-label={showPassword ? "隐藏明文" : "显示明文"}
                  className="absolute top-1/2 right-3.5 -translate-y-1/2 cursor-pointer rounded-full p-1.5 text-[var(--apple-ink-tertiary)] hover:text-[var(--apple-ink)]"
                >
                  {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                </button>
              </div>
            </div>

            <div className="pt-2">
              <AppleButton
                type="submit"
                variant="primary"
                size="lg"
                fullWidth
                disabled={submitting}
                className="!h-[52px] !text-[16px]"
              >
                <span>{submitting ? "正在登录..." : "登录"}</span>
                <ArrowRight className="h-4 w-4" />
              </AppleButton>
            </div>
          </form>
        </div>
      </motion.section>
    </main>
  );
}

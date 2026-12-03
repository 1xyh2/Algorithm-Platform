"use client";

import { useState, type FormEvent } from "react";

import { clearActingOrgId } from "@/lib/acting-org";
import { ApiClientError, loginRequest } from "@/lib/api-client";
import { sanitizeNextPath } from "@/lib/types";

interface LoginFormProps {
  nextPath: string | null;
}

export function LoginForm({ nextPath }: LoginFormProps) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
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
      if (err instanceof ApiClientError) {
        setError(err.message);
      } else {
        setError("Unable to sign in. Check your network connection and try again.");
      }
      setSubmitting(false);
    }
  };

  return (
    <main className="auth-shell">
      <section className="auth-card">
        <div className="auth-brand">
          <span className="brand-mark">OI</span>
          <strong>Algorithm Platform</strong>
        </div>

        <h1 className="auth-title">Sign in</h1>
        <p className="auth-subtitle">
          Enter your platform username and password. No organization selector is required.
        </p>

        {error ? (
          <div className="alert alert-danger" role="alert" style={{ marginBottom: 14 }}>
            {error}
          </div>
        ) : null}

        <form className="form-stack" onSubmit={(e) => void handleSubmit(e)}>
          <div className="field">
            <label htmlFor="username">Username</label>
            <input
              id="username"
              name="username"
              type="text"
              className="input"
              autoComplete="username"
              required
              value={username}
              onChange={(e) => setUsername(e.target.value)}
            />
          </div>

          <div className="field">
            <label htmlFor="password">Password</label>
            <input
              id="password"
              name="password"
              type="password"
              className="input"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>

          <button type="submit" className="btn btn-primary" disabled={submitting}>
            {submitting ? "Signing in..." : "Sign In"}
          </button>
        </form>
      </section>
    </main>
  );
}

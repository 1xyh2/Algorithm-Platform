"use client";

import { useState, type FormEvent } from "react";

import { ApiClientError, changePasswordRequest, logoutRequest } from "@/lib/api-client";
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
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError(null);

    if (newPassword !== confirmPassword) {
      setError("New password and confirmation do not match.");
      return;
    }

    if (newPassword.length < 8) {
      setError("New password must be at least 8 characters long.");
      return;
    }

    setSubmitting(true);
    try {
      const response = await changePasswordRequest(currentPassword, newPassword);
      const safeNext = sanitizeNextPath(nextPath);
      const safeHome = sanitizeNextPath(response.home_path) ?? "/dashboard";
      window.location.assign(safeNext ?? safeHome);
    } catch (err: unknown) {
      if (err instanceof ApiClientError) {
        setError(err.message);
      } else {
        setError("Failed to update password.");
      }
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

  return (
    <section className="auth-card" style={forced ? undefined : { margin: "24px auto" }}>
      <div className="auth-brand">
        <span className="brand-mark">OI</span>
        <strong>Algorithm Platform</strong>
      </div>

      <h1 className="auth-title">
        {forced ? "Password change required" : "Change password"}
      </h1>
      <p className="auth-subtitle">
        {forced
          ? `Account ${user.username} must set a new password before accessing the platform.`
          : `Update the password for ${user.username}. Other active sessions will be signed out.`}
      </p>

      {forced ? (
        <div className="alert alert-warning" role="status" style={{ marginBottom: 14 }}>
          All other routes remain locked until you update your temporary password.
        </div>
      ) : null}

      {error ? (
        <div className="alert alert-danger" role="alert" style={{ marginBottom: 14 }}>
          {error}
        </div>
      ) : null}

      <form className="form-stack" onSubmit={(e) => void handleSubmit(e)}>
        <div className="field">
          <label htmlFor="current-password">Current password</label>
          <input
            id="current-password"
            name="current_password"
            type="password"
            className="input"
            autoComplete="current-password"
            required
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
          />
        </div>

        <div className="field">
          <label htmlFor="new-password">New password</label>
          <input
            id="new-password"
            name="new_password"
            type="password"
            className="input"
            autoComplete="new-password"
            minLength={8}
            required
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
          />
        </div>

        <div className="field">
          <label htmlFor="confirm-password">Confirm new password</label>
          <input
            id="confirm-password"
            name="confirm_password"
            type="password"
            className="input"
            autoComplete="new-password"
            minLength={8}
            required
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
          />
        </div>

        <div className="row-actions">
          <button type="submit" className="btn btn-primary" disabled={submitting}>
            {submitting ? "Updating..." : "Update Password"}
          </button>
          {forced ? (
            <button
              type="button"
              className="btn"
              disabled={submitting}
              onClick={() => void handleSignOut()}
            >
              Sign Out
            </button>
          ) : null}
        </div>
      </form>
    </section>
  );
}

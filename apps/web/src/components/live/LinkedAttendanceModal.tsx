"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";

import { ApiClientError } from "@/lib/api-client";
import { fetchTeachAttendanceSessionDetail } from "@/lib/attendance-api";
import type { AttendanceSessionDetail } from "@/lib/attendance-types";
import { createLinkedAttendanceSession } from "@/lib/live-session-api";

export interface LinkedAttendanceModalProps {
  open: boolean;
  liveSessionPublicId: string;
  liveSessionTitle: string | null;
  linkedAttendanceId: number | null;
  initialAttendance: AttendanceSessionDetail | null;
  actingOrgId?: number | null;
  onClose: () => void;
  onAttendanceCreated: (detail: AttendanceSessionDetail) => void;
}

export function LinkedAttendanceModal({
  open,
  liveSessionPublicId,
  liveSessionTitle,
  linkedAttendanceId,
  initialAttendance,
  actingOrgId,
  onClose,
  onAttendanceCreated,
}: LinkedAttendanceModalProps) {
  const [attendance, setAttendance] = useState<AttendanceSessionDetail | null>(initialAttendance);
  const [loading, setLoading] = useState(false);
  const [title, setTitle] = useState(liveSessionTitle ?? "");
  const [durationMinutes, setDurationMinutes] = useState("10");
  const [lateGraceMinutes, setLateGraceMinutes] = useState("2");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setAttendance(initialAttendance);
  }, [initialAttendance]);

  useEffect(() => {
    if (!open || initialAttendance || linkedAttendanceId === null) {
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    fetchTeachAttendanceSessionDetail(linkedAttendanceId, actingOrgId, controller.signal)
      .then((detail) => {
        if (!controller.signal.aborted) {
          setAttendance(detail);
          setLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "Failed to load attendance session");
          setLoading(false);
        }
      });
    return () => controller.abort();
  }, [actingOrgId, initialAttendance, linkedAttendanceId, open]);

  if (!open) {
    return null;
  }

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const duration = Math.min(240, Math.max(1, Number.parseInt(durationMinutes, 10) || 10));
      const grace = Math.min(120, Math.max(0, Number.parseInt(lateGraceMinutes, 10) || 0));
      const created = await createLinkedAttendanceSession(
        liveSessionPublicId,
        {
          title: title.trim() || null,
          duration_minutes: duration,
          late_grace_minutes: grace,
        },
        actingOrgId,
      );
      setAttendance(created);
      onAttendanceCreated(created);
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to create linked attendance session",
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="tb-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Linked Attendance Session"
      data-testid="linked-attendance-modal"
      onClick={onClose}
    >
      <div className="tb-modal" onClick={(event) => event.stopPropagation()}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
          <h2 style={{ margin: 0, fontSize: 16 }}>Linked Attendance Session</h2>
          <button type="button" className="tb-btn tb-btn-xs" onClick={onClose}>
            Close
          </button>
        </div>

        {error ? (
          <div className="alert alert-danger" role="alert">
            {error}
          </div>
        ) : null}

        {loading ? (
          <p className="muted-note">Loading attendance status...</p>
        ) : attendance ? (
          <div
            style={{
              background: "var(--bg-subtle)",
              border: "1px solid var(--border)",
              borderRadius: 8,
              padding: 12,
              display: "flex",
              flexDirection: "column",
              gap: 8,
            }}
            data-testid="linked-attendance-status"
          >
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
              <strong>{attendance.title || `Session #${attendance.id}`}</strong>
              <span className="tb-badge tb-badge-ac">{attendance.status}</span>
            </div>
            <div style={{ fontSize: 13 }}>
              Check-in Code:{" "}
              <strong
                className="mono"
                style={{ fontSize: 18, letterSpacing: 2 }}
                data-testid="linked-attendance-code"
              >
                {attendance.checkin_code}
              </strong>
            </div>
            <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>
              Present {attendance.counts.present} · Late {attendance.counts.late} · Excused{" "}
              {attendance.counts.excused} · Absent {attendance.counts.absent} (Total{" "}
              {attendance.counts.total_students})
            </div>
            <div style={{ display: "flex", gap: 8 }}>
              <Link href="/teach/attendance" className="tb-btn tb-btn-primary tb-btn-xs">
                Open Full Attendance Roster
              </Link>
            </div>
          </div>
        ) : null}

        <form
          onSubmit={(event) => void handleSubmit(event)}
          style={{ display: "flex", flexDirection: "column", gap: 10 }}
        >
          <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12.5 }}>
            <span>Title (optional)</span>
            <input
              type="text"
              className="input"
              data-testid="attendance-title-input"
              value={title}
              placeholder="e.g. Live Class Check-in"
              onChange={(event) => setTitle(event.target.value)}
            />
          </label>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
            <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12.5 }}>
              <span>Duration (minutes)</span>
              <input
                type="number"
                className="input"
                min={1}
                max={240}
                data-testid="attendance-duration-input"
                value={durationMinutes}
                onChange={(event) => setDurationMinutes(event.target.value)}
              />
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12.5 }}>
              <span>Late grace (minutes)</span>
              <input
                type="number"
                className="input"
                min={0}
                max={120}
                data-testid="attendance-grace-input"
                value={lateGraceMinutes}
                onChange={(event) => setLateGraceMinutes(event.target.value)}
              />
            </label>
          </div>
          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
            <button type="button" className="tb-btn" onClick={onClose}>
              Cancel
            </button>
            <button
              type="submit"
              className="tb-btn tb-btn-primary"
              data-testid="create-linked-attendance-submit"
              disabled={submitting}
            >
              {submitting ? "Starting..." : "Start Attendance Session"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

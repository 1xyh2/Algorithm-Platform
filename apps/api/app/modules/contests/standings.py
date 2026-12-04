from __future__ import annotations

import datetime as dt
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import normalize_utc_naive, parse_utc_iso_timestamp
from app.models.contest import Contest, ContestParticipant, ContestProblem
from app.models.org_user import User
from app.modules.contests.scoring import (
    ContestStatus,
    ParticipationStatus,
    ScoringMode,
    compute_freeze_at,
    derive_effective_contest_phase,
    is_scoreboard_frozen,
)

logger = logging.getLogger(__name__)

StandingsViewScope = Literal["live", "frozen", "oi_blind"]

CONTEST_STANDINGS_CACHE_TTL_SECONDS = 86400
_MAX_UTC_NAIVE = dt.datetime(9999, 12, 31, 23, 59, 59, 999000)


def contest_standings_live_key(contest_id: int) -> str:
    return f"contest:{contest_id}:standings:live"


def contest_standings_frozen_key(contest_id: int) -> str:
    return f"contest:{contest_id}:standings:frozen"


def contest_standings_version_key(contest_id: int) -> str:
    return f"contest:{contest_id}:standings:version"


def format_standings_etag(standings_version: int, view_scope: StandingsViewScope) -> str:
    return f'"v{int(standings_version)}-{view_scope}"'


def _strip_weak_etag(token: str) -> str:
    cleaned = token.strip()
    if cleaned.startswith("W/") or cleaned.startswith("w/"):
        cleaned = cleaned[2:].strip()
    return cleaned


def etag_matches_if_none_match(etag: str, if_none_match: str | None) -> bool:
    if not if_none_match:
        return False
    target = _strip_weak_etag(etag)
    for part in if_none_match.split(","):
        candidate = part.strip()
        if not candidate:
            continue
        if candidate == "*" or _strip_weak_etag(candidate) == target:
            return True
    return False


def _format_utc_iso(value: dt.datetime | None) -> str | None:
    if value is None:
        return None
    return f"{normalize_utc_naive(value).isoformat()}Z"


@dataclass(frozen=True)
class StandingsProblemColumn:
    problem_id: int
    label: str
    max_score: int
    sort_order: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "problem_id": self.problem_id,
            "label": self.label,
            "max_score": self.max_score,
            "sort_order": self.sort_order,
        }


@dataclass(frozen=True)
class StandingsParticipantRecord:
    user_id: int
    username: str
    display_name: str
    participation_status: str
    submission_count: int
    score: int
    solved_count: int
    penalty: int
    last_effective_at: dt.datetime | None
    problem_states_json: Mapping[str, Any]
    final_rank: int | None = None
    is_finalized: bool = False


def _extract_cell_for_view(
    raw_entry: Any,
    *,
    col: StandingsProblemColumn,
    view_mode: Literal["live", "frozen"],
) -> dict[str, Any]:
    if not isinstance(raw_entry, Mapping):
        return {
            "problem_id": col.problem_id,
            "label": col.label,
            "attempts": 0,
            "wrong_before_ac": 0,
            "solved": False,
            "score": 0,
            "max_score": col.max_score,
            "penalty": 0,
            "first_ac_at": None,
            "effective_submission_id": None,
            "effective_at": None,
            "last_verdict": None,
            "pending_after_freeze": 0,
            "blind_masked": False,
        }

    sub = raw_entry.get(view_mode)
    if isinstance(sub, Mapping):
        return {
            "problem_id": int(sub.get("problem_id") or col.problem_id),
            "label": str(sub.get("label") or col.label),
            "attempts": int(sub.get("attempts", 0)),
            "wrong_before_ac": int(sub.get("wrong_before_ac", 0)),
            "solved": bool(sub.get("solved", False)),
            "score": int(sub.get("score", 0)),
            "max_score": int(sub.get("max_score", col.max_score)),
            "penalty": int(sub.get("penalty", 0)),
            "first_ac_at": sub.get("first_ac_at"),
            "effective_submission_id": sub.get("effective_submission_id"),
            "effective_at": sub.get("effective_at"),
            "last_verdict": sub.get("last_verdict"),
            "pending_after_freeze": int(sub.get("pending_after_freeze", 0))
            if view_mode == "frozen"
            else 0,
            "blind_masked": False,
        }

    return {
        "problem_id": int(raw_entry.get("problem_id") or col.problem_id),
        "label": str(raw_entry.get("label") or col.label),
        "attempts": int(raw_entry.get("total_attempts", raw_entry.get("attempts", 0))),
        "wrong_before_ac": int(
            raw_entry.get("wrong_attempts", raw_entry.get("wrong_before_ac", 0))
        ),
        "solved": bool(raw_entry.get("solved", False)),
        "score": int(raw_entry.get("score", 0)),
        "max_score": int(raw_entry.get("max_score", col.max_score)),
        "penalty": int(raw_entry.get("penalty", 0)),
        "first_ac_at": raw_entry.get("first_ac_at")
        or (raw_entry.get("effective_at") if raw_entry.get("solved") else None),
        "effective_submission_id": raw_entry.get("effective_submission_id"),
        "effective_at": raw_entry.get("effective_at"),
        "last_verdict": raw_entry.get("last_verdict"),
        "pending_after_freeze": 0,
        "blind_masked": False,
    }


def _standings_rank_key(
    mode: ScoringMode,
    *,
    score: int,
    solved_count: int,
    penalty: int,
    last_effective_at: dt.datetime | None,
) -> tuple[Any, ...]:
    ts_key = (
        (0, normalize_utc_naive(last_effective_at))
        if last_effective_at is not None
        else (1, _MAX_UTC_NAIVE)
    )
    if mode == ScoringMode.ICPC:
        return (-solved_count, penalty, ts_key)
    return (-score, ts_key)


def build_ranked_standings_rows(
    scoring_mode: ScoringMode | str,
    columns: Sequence[StandingsProblemColumn],
    participants: Sequence[StandingsParticipantRecord],
    *,
    view_mode: Literal["live", "frozen"],
) -> tuple[int, list[dict[str, Any]]]:
    mode = (
        scoring_mode
        if isinstance(scoring_mode, ScoringMode)
        else ScoringMode(str(scoring_mode).strip().lower())
    )
    active_items: list[tuple[tuple[Any, ...], str, int, dict[str, Any]]] = []
    inactive_items: list[tuple[str, int, dict[str, Any]]] = []

    for rec in participants:
        raw_states = rec.problem_states_json if isinstance(rec.problem_states_json, Mapping) else {}
        cells: dict[str, dict[str, Any]] = {}
        for col in columns:
            raw_entry = raw_states.get(col.label)
            if raw_entry is None:
                raw_entry = raw_states.get(str(col.problem_id))
            cells[col.label] = _extract_cell_for_view(raw_entry, col=col, view_mode=view_mode)

        if view_mode == "live":
            row_score = int(rec.score)
            row_solved = int(rec.solved_count)
            row_penalty = int(rec.penalty)
            row_last_eff = rec.last_effective_at
            row_submission_count = int(rec.submission_count)
            pending_total = 0
        else:
            row_solved = sum(1 for cell in cells.values() if cell["solved"])
            if mode == ScoringMode.ICPC:
                row_score = row_solved
                row_penalty = sum(
                    int(cell["penalty"]) for cell in cells.values() if cell["solved"]
                )
                eff_ts_list = [
                    parsed
                    for cell in cells.values()
                    if cell["solved"] and cell["effective_at"] is not None
                    for parsed in (parse_utc_iso_timestamp(str(cell["effective_at"])),)
                    if parsed is not None
                ]
            else:
                row_score = sum(int(cell["score"]) for cell in cells.values())
                row_penalty = 0
                eff_ts_list = [
                    parsed
                    for cell in cells.values()
                    if cell["effective_at"] is not None
                    for parsed in (parse_utc_iso_timestamp(str(cell["effective_at"])),)
                    if parsed is not None
                ]
            row_last_eff = max(eff_ts_list) if eff_ts_list else None
            pending_total = sum(int(cell["pending_after_freeze"]) for cell in cells.values())
            row_submission_count = sum(int(cell["attempts"]) for cell in cells.values())

        row_dict: dict[str, Any] = {
            "rank": None,
            "user_id": rec.user_id,
            "username": rec.username,
            "display_name": rec.display_name,
            "participation_status": rec.participation_status,
            "submission_count": row_submission_count,
            "score": row_score,
            "solved_count": row_solved,
            "penalty": row_penalty,
            "last_effective_at": _format_utc_iso(row_last_eff),
            "pending_after_freeze": pending_total,
            "is_finalized": bool(rec.is_finalized),
            "blind_masked": False,
            "problems": cells,
        }

        if row_submission_count >= 1:
            rank_key = _standings_rank_key(
                mode,
                score=row_score,
                solved_count=row_solved,
                penalty=row_penalty,
                last_effective_at=row_last_eff,
            )
            active_items.append((rank_key, rec.username.lower(), rec.user_id, row_dict))
        else:
            inactive_items.append((rec.username.lower(), rec.user_id, row_dict))

    active_items.sort(key=lambda item: (item[0], item[1], item[2]))
    inactive_items.sort(key=lambda item: (item[0], item[1]))

    ranked_rows: list[dict[str, Any]] = []
    prev_key: tuple[Any, ...] | None = None
    current_rank = 0
    for idx, (rank_key, _uname, _uid, row_dict) in enumerate(active_items, start=1):
        if prev_key is None or rank_key != prev_key:
            current_rank = idx
            prev_key = rank_key
        row_dict["rank"] = current_rank
        ranked_rows.append(row_dict)

    for _uname, _uid, row_dict in inactive_items:
        row_dict["rank"] = None
        ranked_rows.append(row_dict)

    return len(active_items), ranked_rows


def mask_standings_payload_for_oi_blind(payload: Mapping[str, Any]) -> dict[str, Any]:
    masked = dict(payload)
    masked["view_scope"] = "oi_blind"
    masked["blind_masked"] = True
    masked_rows: list[dict[str, Any]] = []
    for raw_row in payload.get("rows", []):
        if not isinstance(raw_row, Mapping):
            continue
        row_copy = dict(raw_row)
        row_copy["rank"] = None
        row_copy["score"] = None
        row_copy["solved_count"] = None
        row_copy["penalty"] = None
        row_copy["last_effective_at"] = None
        row_copy["blind_masked"] = True
        masked_cells: dict[str, Any] = {}
        raw_probs = raw_row.get("problems")
        if isinstance(raw_probs, Mapping):
            for label, raw_cell in raw_probs.items():
                if not isinstance(raw_cell, Mapping):
                    continue
                attempts = int(raw_cell.get("attempts", 0))
                masked_cells[str(label)] = {
                    "problem_id": raw_cell.get("problem_id"),
                    "label": raw_cell.get("label", label),
                    "attempts": attempts,
                    "wrong_before_ac": None,
                    "solved": None,
                    "score": None,
                    "max_score": raw_cell.get("max_score"),
                    "penalty": None,
                    "first_ac_at": None,
                    "effective_submission_id": None,
                    "effective_at": None,
                    "last_verdict": None,
                    "pending_after_freeze": attempts,
                    "blind_masked": True,
                }
        row_copy["problems"] = masked_cells
        masked_rows.append(row_copy)
    masked_rows.sort(
        key=lambda r: (
            0 if int(r.get("submission_count") or 0) > 0 else 1,
            str(r.get("username") or "").lower(),
            int(r.get("user_id") or 0),
        )
    )
    masked["rows"] = masked_rows
    return masked


def build_standings_snapshots(
    db: Session,
    contest_id: int,
) -> tuple[int, dict[str, Any], dict[str, Any]] | None:
    contest = db.execute(
        select(Contest)
        .where(Contest.id == contest_id)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if contest is None:
        return None

    cp_rows = (
        db.execute(
            select(
                ContestProblem.problem_id,
                ContestProblem.label,
                ContestProblem.max_score,
                ContestProblem.sort_order,
            )
            .where(ContestProblem.contest_id == contest.id)
            .order_by(ContestProblem.sort_order.asc(), ContestProblem.id.asc())
        )
        .all()
    )
    columns = [
        StandingsProblemColumn(
            problem_id=int(row[0]),
            label=str(row[1]),
            max_score=int(row[2]),
            sort_order=int(row[3]),
        )
        for row in cp_rows
    ]

    participant_rows = (
        db.execute(
            select(ContestParticipant)
            .where(ContestParticipant.contest_id == contest.id)
            .order_by(ContestParticipant.id.asc())
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )

    user_ids = [int(p.user_id) for p in participant_rows]
    user_lookup: dict[int, tuple[str, str]] = {}
    if user_ids:
        user_rows = db.execute(
            select(User.id, User.username, User.display_name).where(User.id.in_(user_ids))
        ).all()
        user_lookup = {
            int(uid): (str(uname), str(dname)) for uid, uname, dname in user_rows
        }

    records = [
        StandingsParticipantRecord(
            user_id=int(p.user_id),
            username=user_lookup.get(int(p.user_id), (f"user_{p.user_id}", f"User {p.user_id}"))[0],
            display_name=user_lookup.get(int(p.user_id), (f"user_{p.user_id}", f"User {p.user_id}"))[1],
            participation_status=str(p.participation_status),
            submission_count=int(p.submission_count),
            score=int(p.score),
            solved_count=int(p.solved_count),
            penalty=int(p.penalty),
            last_effective_at=p.last_effective_at,
            problem_states_json=p.problem_states_json if isinstance(p.problem_states_json, dict) else {},
            final_rank=p.final_rank,
            is_finalized=bool(p.is_finalized),
        )
        for p in participant_rows
    ]

    freeze_at = compute_freeze_at(
        end_at=contest.end_at,
        freeze_minutes_before_end=int(contest.freeze_minutes_before_end),
    )
    version = int(contest.standings_version)
    live_total, live_rows = build_ranked_standings_rows(
        contest.scoring_mode,
        columns,
        records,
        view_mode="live",
    )
    frozen_total, frozen_rows = build_ranked_standings_rows(
        contest.scoring_mode,
        columns,
        records,
        view_mode="frozen",
    )

    base_meta = {
        "contest_id": contest.id,
        "contest_title": contest.title,
        "scoring_mode": contest.scoring_mode,
        "status": contest.status,
        "standings_version": version,
        "start_at": _format_utc_iso(contest.start_at),
        "end_at": _format_utc_iso(contest.end_at),
        "freeze_minutes_before_end": int(contest.freeze_minutes_before_end),
        "freeze_at": _format_utc_iso(freeze_at),
        "unfrozen_at": _format_utc_iso(contest.unfrozen_at),
        "is_finalized": contest.status == ContestStatus.FINALIZED.value,
        "finalized_at": _format_utc_iso(contest.finalized_at),
        "problems": [col.to_dict() for col in columns],
    }
    live_snapshot = {
        **base_meta,
        "view_scope": "live",
        "blind_masked": False,
        "total_participants": live_total,
        "rows": live_rows,
    }
    frozen_snapshot = {
        **base_meta,
        "view_scope": "frozen",
        "blind_masked": False,
        "total_participants": frozen_total,
        "rows": frozen_rows,
    }
    return version, live_snapshot, frozen_snapshot


def _write_standings_cache(
    redis_cache: Redis | None,
    *,
    contest_id: int,
    version: int,
    live_snapshot: Mapping[str, Any],
    frozen_snapshot: Mapping[str, Any],
    ttl_seconds: int = CONTEST_STANDINGS_CACHE_TTL_SECONDS,
) -> bool:
    if redis_cache is None or not hasattr(redis_cache, "pipeline"):
        return False
    try:
        live_raw = json.dumps(live_snapshot, separators=(",", ":"), ensure_ascii=False)
        frozen_raw = json.dumps(frozen_snapshot, separators=(",", ":"), ensure_ascii=False)
        pipe = redis_cache.pipeline(transaction=True)
        pipe.set(contest_standings_live_key(contest_id), live_raw, ex=ttl_seconds)
        pipe.set(contest_standings_frozen_key(contest_id), frozen_raw, ex=ttl_seconds)
        pipe.set(contest_standings_version_key(contest_id), str(version), ex=ttl_seconds)
        pipe.execute()
        return True
    except Exception:
        logger.warning(
            "failed to write contest standings cache to redis",
            extra={"contest_id": contest_id, "standings_version": version},
        )
        return False


def refresh_contest_standings_cache(
    db: Session,
    redis_cache: Redis | None,
    contest_id: int,
) -> tuple[int, dict[str, Any], dict[str, Any]] | None:
    built = build_standings_snapshots(db, contest_id)
    if built is None:
        return None
    version, live_snapshot, frozen_snapshot = built
    _write_standings_cache(
        redis_cache,
        contest_id=contest_id,
        version=version,
        live_snapshot=live_snapshot,
        frozen_snapshot=frozen_snapshot,
    )
    return built


def refresh_contest_standings_cache_from_factory(
    session_factory: sessionmaker[Session],
    redis_cache: Redis | None,
    contest_id: int,
) -> None:
    try:
        with session_factory() as db:
            refresh_contest_standings_cache(db, redis_cache, contest_id)
    except Exception:
        logger.warning(
            "failed to refresh contest standings cache post-commit",
            extra={"contest_id": contest_id},
        )


def _decode_redis_value(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        return raw
    return str(raw)


def read_or_rebuild_standings_payload(
    db: Session,
    redis_cache: Redis | None,
    *,
    contest: Contest,
    view_scope: StandingsViewScope,
    now: dt.datetime,
) -> dict[str, Any]:
    target_cache_key = (
        contest_standings_frozen_key(contest.id)
        if view_scope == "frozen"
        else contest_standings_live_key(contest.id)
    )
    expected_version = str(int(contest.standings_version))
    snapshot: dict[str, Any] | None = None

    if redis_cache is not None and hasattr(redis_cache, "mget"):
        try:
            cached_vals = redis_cache.mget(
                contest_standings_version_key(contest.id),
                target_cache_key,
            )
            if isinstance(cached_vals, (list, tuple)) and len(cached_vals) == 2:
                cached_ver = _decode_redis_value(cached_vals[0])
                cached_json = _decode_redis_value(cached_vals[1])
                if cached_ver == expected_version and cached_json:
                    parsed = json.loads(cached_json)
                    if isinstance(parsed, dict):
                        snapshot = parsed
        except Exception:
            logger.warning(
                "failed to read contest standings cache from redis; rebuilding from mysql",
                extra={"contest_id": contest.id},
            )

    if snapshot is None:
        rebuilt = refresh_contest_standings_cache(db, redis_cache, contest.id)
        assert rebuilt is not None
        _ver, live_snapshot, frozen_snapshot = rebuilt
        snapshot = frozen_snapshot if view_scope == "frozen" else live_snapshot

    if view_scope == "oi_blind":
        payload = mask_standings_payload_for_oi_blind(snapshot)
    else:
        payload = dict(snapshot)
        payload["view_scope"] = view_scope
        payload["blind_masked"] = False

    effective_status = derive_effective_contest_phase(
        status=contest.status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        now_utc=now,
    )
    frozen_active = is_scoreboard_frozen(
        status=contest.status,
        end_at=contest.end_at,
        freeze_minutes_before_end=int(contest.freeze_minutes_before_end),
        unfrozen_at=contest.unfrozen_at,
        now_utc=now,
    )
    payload["effective_status"] = effective_status.value
    payload["is_frozen"] = frozen_active
    payload["server_time_utc"] = _format_utc_iso(now)
    payload["etag"] = format_standings_etag(int(contest.standings_version), view_scope)
    return payload

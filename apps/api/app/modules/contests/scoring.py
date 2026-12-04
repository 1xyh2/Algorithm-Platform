from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol


class ScoringMode(str, Enum):
    CF = "cf"
    ICPC = "icpc"
    OI = "oi"
    IOI = "ioi"


class EnrollmentMode(str, Enum):
    CLASSES = "classes"
    ORG_OPEN = "org_open"
    WHITELIST = "whitelist"


class ContestStatus(str, Enum):
    DRAFT = "draft"
    SCHEDULED = "scheduled"
    RUNNING = "running"
    ENDED = "ended"
    FINALIZED = "finalized"


class EffectiveContestPhase(str, Enum):
    DRAFT = "draft"
    SCHEDULED = "scheduled"
    RUNNING = "running"
    ENDED = "ended"
    FINALIZED = "finalized"


class EnrolledVia(str, Enum):
    CLASS = "class"
    SELF = "self"
    WHITELIST = "whitelist"


class ParticipationStatus(str, Enum):
    ENROLLED = "enrolled"
    ACTIVE = "active"
    ABSENT = "absent"


NON_PENALIZED_VERDICTS: frozenset[str] = frozenset({"CE", "SE"})

DEFAULT_WRONG_PENALTY_BY_MODE: Mapping[ScoringMode, int] = {
    ScoringMode.CF: 50,
    ScoringMode.ICPC: 20,
    ScoringMode.OI: 0,
    ScoringMode.IOI: 0,
}

_LABEL_RE = re.compile(r"^[A-Z][A-Z0-9]{0,7}$")
_MAX_UTC_NAIVE = dt.datetime(9999, 12, 31, 23, 59, 59, 999000)


class OIContestLike(Protocol):
    scoring_mode: str | ScoringMode
    status: str | ContestStatus
    end_at: dt.datetime


@dataclass(frozen=True)
class ContestProblemSpec:
    problem_id: int
    label: str
    max_score: int = 100
    wrong_penalty: int = 0


@dataclass(frozen=True)
class ContestSubmissionRecord:
    submission_id: int
    problem_id: int
    verdict: str | None
    raw_score: int | None
    judge_max_score: int | None
    created_at: dt.datetime
    is_terminal: bool = True


@dataclass(frozen=True)
class ProblemScoringState:
    problem_id: int
    label: str
    score: int
    max_score: int
    solved: bool
    wrong_attempts: int
    total_attempts: int
    penalty: int
    effective_at: dt.datetime | None
    effective_submission_id: int | None
    last_verdict: str | None
    first_ac_at: dt.datetime | None = None

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "problem_id": self.problem_id,
            "label": self.label,
            "score": self.score,
            "max_score": self.max_score,
            "solved": self.solved,
            "wrong_attempts": self.wrong_attempts,
            "total_attempts": self.total_attempts,
            "penalty": self.penalty,
            "effective_at": (
                f"{_normalize_utc_naive(self.effective_at).isoformat()}Z"
                if self.effective_at is not None
                else None
            ),
            "first_ac_at": (
                f"{_normalize_utc_naive(self.first_ac_at).isoformat()}Z"
                if self.first_ac_at is not None
                else None
            ),
            "effective_submission_id": self.effective_submission_id,
            "last_verdict": self.last_verdict,
        }

    def to_view_subdict(self, *, pending_after_freeze: int | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {
            "problem_id": self.problem_id,
            "label": self.label,
            "attempts": self.total_attempts,
            "wrong_before_ac": self.wrong_attempts,
            "solved": self.solved,
            "score": self.score,
            "max_score": self.max_score,
            "penalty": self.penalty,
            "first_ac_at": (
                f"{_normalize_utc_naive(self.first_ac_at).isoformat()}Z"
                if self.first_ac_at is not None
                else None
            ),
            "effective_submission_id": self.effective_submission_id,
            "effective_at": (
                f"{_normalize_utc_naive(self.effective_at).isoformat()}Z"
                if self.effective_at is not None
                else None
            ),
            "last_verdict": self.last_verdict,
        }
        if pending_after_freeze is not None:
            data["pending_after_freeze"] = pending_after_freeze
        return data


@dataclass(frozen=True)
class ParticipantScoringResult:
    scoring_mode: ScoringMode
    score: int
    solved_count: int
    penalty: int
    submission_count: int
    last_effective_at: dt.datetime | None
    problem_states: dict[str, ProblemScoringState]

    def problem_states_to_json(self) -> dict[str, dict[str, Any]]:
        return {label: state.to_json_dict() for label, state in self.problem_states.items()}


@dataclass(frozen=True)
class DualViewParticipantResult:
    live: ParticipantScoringResult
    frozen: ParticipantScoringResult
    pending_after_freeze_by_label: dict[str, int]

    def problem_states_to_json(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for label, live_state in self.live.problem_states.items():
            frozen_state = self.frozen.problem_states.get(label, live_state)
            pending_cnt = int(self.pending_after_freeze_by_label.get(label, 0))
            entry = live_state.to_json_dict()
            entry["live"] = live_state.to_view_subdict()
            entry["frozen"] = frozen_state.to_view_subdict(
                pending_after_freeze=pending_cnt
            )
            out[label] = entry
        return out


@dataclass(frozen=True)
class RankedParticipant:
    user_id: int
    rank: int
    result: ParticipantScoringResult


ProblemScoringStrategy = Callable[
    [ContestProblemSpec, Sequence[ContestSubmissionRecord], dt.datetime, dt.datetime],
    ProblemScoringState,
]


def _normalize_utc_naive(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is not None:
        value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return value.replace(microsecond=(value.microsecond // 1000) * 1000)


def _coerce_scoring_mode(mode: ScoringMode | str) -> ScoringMode:
    if isinstance(mode, ScoringMode):
        return mode
    return ScoringMode(str(mode).strip().lower())


def _coerce_contest_status(status: ContestStatus | str) -> ContestStatus:
    if isinstance(status, ContestStatus):
        return status
    return ContestStatus(str(status).strip().lower())


def default_wrong_penalty(mode: ScoringMode | str) -> int:
    return DEFAULT_WRONG_PENALTY_BY_MODE[_coerce_scoring_mode(mode)]


def default_problem_label(index: int) -> str:
    if index < 0:
        raise ValueError("Problem index must be non-negative")
    chars: list[str] = []
    n = index
    while True:
        chars.append(chr(ord("A") + (n % 26)))
        n = (n // 26) - 1
        if n < 0:
            break
    return "".join(reversed(chars))


def normalize_problem_label(raw: str) -> str:
    label = raw.strip().upper()
    if not _LABEL_RE.match(label):
        raise ValueError(
            f"Invalid contest problem label '{raw}'. Use 1-8 uppercase letters/digits starting with A-Z."
        )
    return label


def derive_effective_contest_phase(
    *,
    status: ContestStatus | str,
    start_at: dt.datetime,
    end_at: dt.datetime,
    now_utc: dt.datetime,
) -> EffectiveContestPhase:
    resolved_status = _coerce_contest_status(status)
    if resolved_status == ContestStatus.DRAFT:
        return EffectiveContestPhase.DRAFT
    if resolved_status == ContestStatus.FINALIZED:
        return EffectiveContestPhase.FINALIZED
    if resolved_status == ContestStatus.ENDED:
        return EffectiveContestPhase.ENDED

    now = _normalize_utc_naive(now_utc)
    start = _normalize_utc_naive(start_at)
    end = _normalize_utc_naive(end_at)

    if now >= end:
        return EffectiveContestPhase.ENDED
    if resolved_status == ContestStatus.RUNNING or now >= start:
        return EffectiveContestPhase.RUNNING
    return EffectiveContestPhase.SCHEDULED


def compute_freeze_at(
    *,
    end_at: dt.datetime,
    freeze_minutes_before_end: int,
) -> dt.datetime | None:
    if freeze_minutes_before_end <= 0:
        return None
    return _normalize_utc_naive(end_at) - dt.timedelta(minutes=int(freeze_minutes_before_end))


def is_scoreboard_frozen(
    *,
    status: ContestStatus | str,
    end_at: dt.datetime,
    freeze_minutes_before_end: int,
    unfrozen_at: dt.datetime | None,
    now_utc: dt.datetime,
) -> bool:
    resolved_status = _coerce_contest_status(status)
    if resolved_status in (ContestStatus.DRAFT, ContestStatus.ENDED, ContestStatus.FINALIZED):
        return False
    if unfrozen_at is not None:
        return False
    freeze_at = compute_freeze_at(
        end_at=end_at,
        freeze_minutes_before_end=freeze_minutes_before_end,
    )
    if freeze_at is None:
        return False
    now = _normalize_utc_naive(now_utc)
    end = _normalize_utc_naive(end_at)
    return freeze_at <= now < end


def should_mask_oi_submission(
    contest: OIContestLike,
    *,
    actor_role: str | Enum,
    now_utc: dt.datetime,
) -> bool:
    mode_val = (
        contest.scoring_mode.value
        if isinstance(contest.scoring_mode, Enum)
        else str(contest.scoring_mode)
    ).lower()
    if mode_val != ScoringMode.OI.value:
        return False

    role_val = (
        actor_role.value if isinstance(actor_role, Enum) else str(actor_role)
    ).lower()
    if role_val != "student":
        return False

    status_val = (
        contest.status.value if isinstance(contest.status, Enum) else str(contest.status)
    ).lower()
    if status_val in (ContestStatus.ENDED.value, ContestStatus.FINALIZED.value):
        return False

    return _normalize_utc_naive(now_utc) < _normalize_utc_naive(contest.end_at)


def mask_submission_dict_for_oi_blind(payload: Mapping[str, Any]) -> dict[str, Any]:
    masked = dict(payload)
    masked["blind_masked"] = True
    masked["verdict"] = None
    masked["raw_score"] = None
    masked["max_score"] = None
    masked["passed_cases"] = None
    masked["time_ms"] = None
    masked["memory_kb"] = None
    if "compile_output" in masked:
        masked["compile_output"] = None
    if "case_results" in masked:
        masked["case_results"] = None
    if "error_message" in masked:
        masked["error_message"] = None
    return masked


def mask_progress_dict_for_oi_blind(payload: Mapping[str, Any]) -> dict[str, Any]:
    masked = dict(payload)
    masked["blind_masked"] = True
    masked["passed_cases"] = None
    masked["judged_cases"] = None
    masked.pop("case", None)
    return masked


def scale_submission_score(
    *,
    raw_score: int | None,
    judge_max_score: int | None,
    verdict: str | None,
    contest_max_score: int,
) -> int:
    if contest_max_score <= 0:
        return 0
    if raw_score is not None and judge_max_score is not None and judge_max_score > 0:
        clamped_raw = max(0, min(raw_score, judge_max_score))
        if judge_max_score == contest_max_score:
            return clamped_raw
        scaled = int(round(contest_max_score * (clamped_raw / judge_max_score)))
        return max(0, min(contest_max_score, scaled))
    if raw_score is not None and judge_max_score is None:
        return max(0, min(contest_max_score, raw_score))
    if verdict is not None and verdict.upper() == "AC":
        return contest_max_score
    return 0


def _score_cf_problem(
    spec: ContestProblemSpec,
    ordered_submissions: Sequence[ContestSubmissionRecord],
    start_at: dt.datetime,
    end_at: dt.datetime,
) -> ProblemScoringState:
    duration_sec = max(1.0, (end_at - start_at).total_seconds())
    floor_points = int(round(0.3 * spec.max_score))
    wrong_attempts = 0
    total_attempts = 0
    solved = False
    score = 0
    penalty = 0
    effective_at: dt.datetime | None = None
    effective_submission_id: int | None = None
    last_verdict: str | None = None

    for sub in ordered_submissions:
        total_attempts += 1
        if solved:
            continue
        verdict = (sub.verdict or "SE").upper()
        if verdict == "AC":
            elapsed_sec = min(max(0.0, (sub.created_at - start_at).total_seconds()), duration_sec)
            decay = spec.max_score * 0.5 * (elapsed_sec / duration_sec)
            raw_points = int(round(spec.max_score - decay - wrong_attempts * spec.wrong_penalty))
            score = max(floor_points, min(spec.max_score, raw_points))
            solved = True
            penalty = wrong_attempts * spec.wrong_penalty
            effective_at = sub.created_at
            effective_submission_id = sub.submission_id
            last_verdict = "AC"
        else:
            last_verdict = verdict
            if verdict not in NON_PENALIZED_VERDICTS:
                wrong_attempts += 1

    return ProblemScoringState(
        problem_id=spec.problem_id,
        label=spec.label,
        score=score,
        max_score=spec.max_score,
        solved=solved,
        wrong_attempts=wrong_attempts,
        total_attempts=total_attempts,
        penalty=penalty,
        effective_at=effective_at,
        effective_submission_id=effective_submission_id,
        last_verdict=last_verdict,
        first_ac_at=effective_at if solved else None,
    )


def _score_icpc_problem(
    spec: ContestProblemSpec,
    ordered_submissions: Sequence[ContestSubmissionRecord],
    start_at: dt.datetime,
    _end_at: dt.datetime,
) -> ProblemScoringState:
    wrong_attempts = 0
    total_attempts = 0
    solved = False
    score = 0
    penalty = 0
    effective_at: dt.datetime | None = None
    effective_submission_id: int | None = None
    last_verdict: str | None = None

    for sub in ordered_submissions:
        total_attempts += 1
        if solved:
            continue
        verdict = (sub.verdict or "SE").upper()
        if verdict == "AC":
            elapsed_sec = max(0.0, (sub.created_at - start_at).total_seconds())
            elapsed_minutes = int(elapsed_sec // 60)
            solved = True
            score = 1
            penalty = elapsed_minutes + wrong_attempts * spec.wrong_penalty
            effective_at = sub.created_at
            effective_submission_id = sub.submission_id
            last_verdict = "AC"
        else:
            last_verdict = verdict
            if verdict not in NON_PENALIZED_VERDICTS:
                wrong_attempts += 1

    return ProblemScoringState(
        problem_id=spec.problem_id,
        label=spec.label,
        score=score,
        max_score=1,
        solved=solved,
        wrong_attempts=wrong_attempts,
        total_attempts=total_attempts,
        penalty=penalty,
        effective_at=effective_at,
        effective_submission_id=effective_submission_id,
        last_verdict=last_verdict,
        first_ac_at=effective_at if solved else None,
    )


def _score_oi_problem(
    spec: ContestProblemSpec,
    ordered_submissions: Sequence[ContestSubmissionRecord],
    _start_at: dt.datetime,
    _end_at: dt.datetime,
) -> ProblemScoringState:
    if not ordered_submissions:
        return ProblemScoringState(
            problem_id=spec.problem_id,
            label=spec.label,
            score=0,
            max_score=spec.max_score,
            solved=False,
            wrong_attempts=0,
            total_attempts=0,
            penalty=0,
            effective_at=None,
            effective_submission_id=None,
            last_verdict=None,
        )

    last_sub = ordered_submissions[-1]
    verdict = (last_sub.verdict or "SE").upper()
    score = scale_submission_score(
        raw_score=last_sub.raw_score,
        judge_max_score=last_sub.judge_max_score,
        verdict=verdict,
        contest_max_score=spec.max_score,
    )
    solved = verdict == "AC"
    wrong_attempts = sum(
        1 for sub in ordered_submissions if (sub.verdict or "SE").upper() != "AC"
    )
    first_ac_at = next(
        (sub.created_at for sub in ordered_submissions if (sub.verdict or "SE").upper() == "AC"),
        None,
    )
    return ProblemScoringState(
        problem_id=spec.problem_id,
        label=spec.label,
        score=score,
        max_score=spec.max_score,
        solved=solved,
        wrong_attempts=wrong_attempts,
        total_attempts=len(ordered_submissions),
        penalty=0,
        effective_at=last_sub.created_at if score > 0 else None,
        effective_submission_id=last_sub.submission_id,
        last_verdict=verdict,
        first_ac_at=first_ac_at,
    )


def _score_ioi_problem(
    spec: ContestProblemSpec,
    ordered_submissions: Sequence[ContestSubmissionRecord],
    _start_at: dt.datetime,
    _end_at: dt.datetime,
) -> ProblemScoringState:
    if not ordered_submissions:
        return ProblemScoringState(
            problem_id=spec.problem_id,
            label=spec.label,
            score=0,
            max_score=spec.max_score,
            solved=False,
            wrong_attempts=0,
            total_attempts=0,
            penalty=0,
            effective_at=None,
            effective_submission_id=None,
            last_verdict=None,
        )

    best_score = -1
    best_effective_at: dt.datetime | None = None
    best_submission_id: int | None = None
    best_verdict: str | None = None
    solved = False
    wrong_attempts = 0
    last_verdict: str | None = None
    first_ac_at: dt.datetime | None = None

    for sub in ordered_submissions:
        verdict = (sub.verdict or "SE").upper()
        last_verdict = verdict
        cand_score = scale_submission_score(
            raw_score=sub.raw_score,
            judge_max_score=sub.judge_max_score,
            verdict=verdict,
            contest_max_score=spec.max_score,
        )
        if cand_score > best_score:
            best_score = cand_score
            best_effective_at = sub.created_at
            best_submission_id = sub.submission_id
            best_verdict = verdict
        if verdict == "AC":
            solved = True
            if first_ac_at is None:
                first_ac_at = sub.created_at
        else:
            wrong_attempts += 1

    return ProblemScoringState(
        problem_id=spec.problem_id,
        label=spec.label,
        score=max(0, best_score),
        max_score=spec.max_score,
        solved=solved,
        wrong_attempts=wrong_attempts,
        total_attempts=len(ordered_submissions),
        penalty=0,
        effective_at=best_effective_at if best_score > 0 else None,
        effective_submission_id=best_submission_id,
        last_verdict=best_verdict if best_verdict is not None else last_verdict,
        first_ac_at=first_ac_at,
    )


SCORING_STRATEGIES: dict[ScoringMode, ProblemScoringStrategy] = {
    ScoringMode.CF: _score_cf_problem,
    ScoringMode.ICPC: _score_icpc_problem,
    ScoringMode.OI: _score_oi_problem,
    ScoringMode.IOI: _score_ioi_problem,
}


def evaluate_participant_submissions(
    scoring_mode: ScoringMode | str,
    problems: Sequence[ContestProblemSpec],
    submissions: Sequence[ContestSubmissionRecord],
    *,
    start_at: dt.datetime,
    end_at: dt.datetime,
) -> ParticipantScoringResult:
    mode = _coerce_scoring_mode(scoring_mode)
    strategy = SCORING_STRATEGIES[mode]
    start = _normalize_utc_naive(start_at)
    end = _normalize_utc_naive(end_at)
    problem_ids = {spec.problem_id for spec in problems}

    grouped: dict[int, list[ContestSubmissionRecord]] = defaultdict(list)
    total_counted = 0
    for sub in submissions:
        if not sub.is_terminal or sub.problem_id not in problem_ids:
            continue
        sub_ts = _normalize_utc_naive(sub.created_at)
        if sub_ts < start or sub_ts > end:
            continue
        grouped[sub.problem_id].append(
            ContestSubmissionRecord(
                submission_id=sub.submission_id,
                problem_id=sub.problem_id,
                verdict=sub.verdict,
                raw_score=sub.raw_score,
                judge_max_score=sub.judge_max_score,
                created_at=sub_ts,
                is_terminal=True,
            )
        )
        total_counted += 1

    problem_states: dict[str, ProblemScoringState] = {}
    for spec in problems:
        ordered = sorted(
            grouped.get(spec.problem_id, ()),
            key=lambda item: (item.created_at, item.submission_id),
        )
        problem_states[spec.label] = strategy(spec, ordered, start, end)

    solved_count = sum(1 for state in problem_states.values() if state.solved)
    if mode == ScoringMode.ICPC:
        total_score = solved_count
        total_penalty = sum(
            state.penalty for state in problem_states.values() if state.solved
        )
        effective_timestamps = [
            state.effective_at
            for state in problem_states.values()
            if state.solved and state.effective_at is not None
        ]
    else:
        total_score = sum(state.score for state in problem_states.values())
        total_penalty = 0
        effective_timestamps = [
            state.effective_at
            for state in problem_states.values()
            if state.effective_at is not None
        ]

    last_effective_at = max(effective_timestamps) if effective_timestamps else None

    return ParticipantScoringResult(
        scoring_mode=mode,
        score=total_score,
        solved_count=solved_count,
        penalty=total_penalty,
        submission_count=total_counted,
        last_effective_at=last_effective_at,
        problem_states=problem_states,
    )


def evaluate_participant_dual_view(
    scoring_mode: ScoringMode | str,
    problems: Sequence[ContestProblemSpec],
    submissions: Sequence[ContestSubmissionRecord],
    *,
    start_at: dt.datetime,
    end_at: dt.datetime,
    freeze_at: dt.datetime | None = None,
) -> DualViewParticipantResult:
    live_result = evaluate_participant_submissions(
        scoring_mode,
        problems,
        submissions,
        start_at=start_at,
        end_at=end_at,
    )
    if freeze_at is None:
        return DualViewParticipantResult(
            live=live_result,
            frozen=live_result,
            pending_after_freeze_by_label={spec.label: 0 for spec in problems},
        )

    start = _normalize_utc_naive(start_at)
    end = _normalize_utc_naive(end_at)
    freeze_cut = _normalize_utc_naive(freeze_at)
    label_by_problem_id = {spec.problem_id: spec.label for spec in problems}

    pre_freeze_subs: list[ContestSubmissionRecord] = []
    pending_after_freeze: dict[str, int] = {spec.label: 0 for spec in problems}
    for sub in submissions:
        if not sub.is_terminal:
            continue
        label = label_by_problem_id.get(sub.problem_id)
        if label is None:
            continue
        sub_ts = _normalize_utc_naive(sub.created_at)
        if sub_ts < start or sub_ts > end:
            continue
        if sub_ts < freeze_cut:
            pre_freeze_subs.append(sub)
        else:
            pending_after_freeze[label] += 1

    frozen_result = evaluate_participant_submissions(
        scoring_mode,
        problems,
        pre_freeze_subs,
        start_at=start,
        end_at=end,
    )
    return DualViewParticipantResult(
        live=live_result,
        frozen=frozen_result,
        pending_after_freeze_by_label=pending_after_freeze,
    )


def participant_rank_key(
    scoring_mode: ScoringMode | str,
    result: ParticipantScoringResult,
) -> tuple[Any, ...]:
    mode = _coerce_scoring_mode(scoring_mode)
    ts_key = (
        (0, _normalize_utc_naive(result.last_effective_at))
        if result.last_effective_at is not None
        else (1, _MAX_UTC_NAIVE)
    )
    if mode == ScoringMode.ICPC:
        return (-result.solved_count, result.penalty, ts_key)
    return (-result.score, ts_key)


def rank_participants(
    scoring_mode: ScoringMode | str,
    entries: Sequence[tuple[int, ParticipantScoringResult]],
) -> list[RankedParticipant]:
    mode = _coerce_scoring_mode(scoring_mode)
    keyed = [
        (participant_rank_key(mode, result), user_id, result)
        for user_id, result in entries
    ]
    keyed.sort(key=lambda item: (item[0], item[1]))

    ranked: list[RankedParticipant] = []
    prev_key: tuple[Any, ...] | None = None
    current_rank = 0
    for idx, (rank_key, user_id, result) in enumerate(keyed, start=1):
        if prev_key is None or rank_key != prev_key:
            current_rank = idx
            prev_key = rank_key
        ranked.append(RankedParticipant(user_id=user_id, rank=current_rank, result=result))
    return ranked

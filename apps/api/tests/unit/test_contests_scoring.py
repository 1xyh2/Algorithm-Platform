from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import pytest

from app.modules.contests.scoring import (
    SCORING_STRATEGIES,
    ContestProblemSpec,
    ContestStatus,
    ContestSubmissionRecord,
    EffectiveContestPhase,
    ScoringMode,
    default_problem_label,
    default_wrong_penalty,
    derive_effective_contest_phase,
    evaluate_participant_submissions,
    mask_progress_dict_for_oi_blind,
    mask_submission_dict_for_oi_blind,
    normalize_problem_label,
    rank_participants,
    scale_submission_score,
    should_mask_oi_submission,
)

T0 = dt.datetime(2026, 12, 5, 10, 0, 0)
T_END = T0 + dt.timedelta(hours=2)


@dataclass(frozen=True)
class _FakeContest:
    scoring_mode: str
    status: str
    end_at: dt.datetime


def test_scoring_strategies_registry_covers_all_modes() -> None:
    assert set(SCORING_STRATEGIES.keys()) == {
        ScoringMode.CF,
        ScoringMode.ICPC,
        ScoringMode.OI,
        ScoringMode.IOI,
    }
    assert default_wrong_penalty(ScoringMode.CF) == 50
    assert default_wrong_penalty(ScoringMode.ICPC) == 20
    assert default_wrong_penalty(ScoringMode.OI) == 0
    assert default_wrong_penalty(ScoringMode.IOI) == 0


def test_label_helpers_and_phase_derivation() -> None:
    assert default_problem_label(0) == "A"
    assert default_problem_label(25) == "Z"
    assert default_problem_label(26) == "AA"
    assert normalize_problem_label(" b ") == "B"
    assert normalize_problem_label("a1") == "A1"
    with pytest.raises(ValueError):
        normalize_problem_label("1A")
    with pytest.raises(ValueError):
        normalize_problem_label("")

    assert (
        derive_effective_contest_phase(
            status=ContestStatus.DRAFT,
            start_at=T0,
            end_at=T_END,
            now_utc=T0 + dt.timedelta(minutes=10),
        )
        == EffectiveContestPhase.DRAFT
    )
    assert (
        derive_effective_contest_phase(
            status=ContestStatus.SCHEDULED,
            start_at=T0,
            end_at=T_END,
            now_utc=T0 - dt.timedelta(seconds=1),
        )
        == EffectiveContestPhase.SCHEDULED
    )
    assert (
        derive_effective_contest_phase(
            status=ContestStatus.SCHEDULED,
            start_at=T0,
            end_at=T_END,
            now_utc=T0,
        )
        == EffectiveContestPhase.RUNNING
    )
    assert (
        derive_effective_contest_phase(
            status=ContestStatus.SCHEDULED,
            start_at=T0,
            end_at=T_END,
            now_utc=T_END,
        )
        == EffectiveContestPhase.ENDED
    )
    assert (
        derive_effective_contest_phase(
            status=ContestStatus.FINALIZED,
            start_at=T0,
            end_at=T_END,
            now_utc=T0,
        )
        == EffectiveContestPhase.FINALIZED
    )


def test_cf_decay_wrong_penalty_ce_se_exclusion_floor_and_first_ac_lock() -> None:
    problems = [
        ContestProblemSpec(problem_id=1, label="A", max_score=1000, wrong_penalty=50),
        ContestProblemSpec(problem_id=2, label="B", max_score=500, wrong_penalty=50),
    ]
    subs = [
        # Problem A: CE and SE excluded, 1 WA (-50), AC at midpoint (60 min -> 25% decay = 250)
        # Expected A = 1000 - 250 - 50 = 700
        ContestSubmissionRecord(1, 1, "CE", 0, 100, T0 + dt.timedelta(minutes=5)),
        ContestSubmissionRecord(2, 1, "SE", 0, 100, T0 + dt.timedelta(minutes=10)),
        ContestSubmissionRecord(3, 1, "WA", 0, 100, T0 + dt.timedelta(minutes=20)),
        ContestSubmissionRecord(4, 1, "AC", 100, 100, T0 + dt.timedelta(minutes=60)),
        # Post-AC WA and later AC must be ignored by first-AC lock
        ContestSubmissionRecord(5, 1, "WA", 0, 100, T0 + dt.timedelta(minutes=80)),
        ContestSubmissionRecord(6, 1, "AC", 100, 100, T0 + dt.timedelta(minutes=90)),
        # Problem B: 10 WAs + late AC at minute 110 -> hits floor round(0.3 * 500) = 150
        *[
            ContestSubmissionRecord(10 + idx, 2, "WA", 0, 100, T0 + dt.timedelta(minutes=idx + 1))
            for idx in range(10)
        ],
        ContestSubmissionRecord(30, 2, "AC", 100, 100, T0 + dt.timedelta(minutes=110)),
        # Out-of-window and non-terminal submissions must be ignored
        ContestSubmissionRecord(90, 2, "AC", 100, 100, T0 - dt.timedelta(seconds=1)),
        ContestSubmissionRecord(91, 2, "AC", 100, 100, T_END + dt.timedelta(seconds=1)),
        ContestSubmissionRecord(92, 2, "AC", 100, 100, T0 + dt.timedelta(minutes=1), is_terminal=False),
    ]

    result = evaluate_participant_submissions(
        ScoringMode.CF,
        problems,
        subs,
        start_at=T0,
        end_at=T_END,
    )
    assert result.solved_count == 2
    assert result.score == 850
    assert result.problem_states["A"].score == 700
    assert result.problem_states["A"].wrong_attempts == 1
    assert result.problem_states["A"].effective_at == T0 + dt.timedelta(minutes=60)
    assert result.problem_states["A"].effective_submission_id == 4
    assert result.problem_states["B"].score == 150
    assert result.problem_states["B"].wrong_attempts == 10
    assert result.last_effective_at == T0 + dt.timedelta(minutes=110)


def test_cf_ranking_tiebreaker_prefers_earlier_last_effective_at() -> None:
    problems = [ContestProblemSpec(problem_id=1, label="A", max_score=1000, wrong_penalty=50)]
    # Both score 700: user 10 gets AC at 60m with 1 WA (1000-250-50=700);
    # user 20 gets AC at 72m with 0 WA (1000-300=700)
    res_10 = evaluate_participant_submissions(
        ScoringMode.CF,
        problems,
        [
            ContestSubmissionRecord(1, 1, "WA", 0, 100, T0 + dt.timedelta(minutes=10)),
            ContestSubmissionRecord(2, 1, "AC", 100, 100, T0 + dt.timedelta(minutes=60)),
        ],
        start_at=T0,
        end_at=T_END,
    )
    res_20 = evaluate_participant_submissions(
        ScoringMode.CF,
        problems,
        [
            ContestSubmissionRecord(3, 1, "AC", 100, 100, T0 + dt.timedelta(minutes=72)),
        ],
        start_at=T0,
        end_at=T_END,
    )
    assert res_10.score == 700
    assert res_20.score == 700

    ranked = rank_participants(ScoringMode.CF, [(20, res_20), (10, res_10)])
    assert [(r.user_id, r.rank) for r in ranked] == [(10, 1), (20, 2)]


def test_icpc_penalty_solved_only_ce_se_excluded_first_ac_lock_and_tiebreak() -> None:
    problems = [
        ContestProblemSpec(problem_id=1, label="A", max_score=100, wrong_penalty=20),
        ContestProblemSpec(problem_id=2, label="B", max_score=100, wrong_penalty=20),
    ]
    # User 1: A solved at 15m59s (floor -> 15) with 1 WA + 1 CE + 1 SE => 15 + 20 = 35;
    #         B unsolved with 3 WAs => 0 penalty contributed!
    res_u1 = evaluate_participant_submissions(
        ScoringMode.ICPC,
        problems,
        [
            ContestSubmissionRecord(1, 1, "CE", 0, 100, T0 + dt.timedelta(minutes=1)),
            ContestSubmissionRecord(2, 1, "SE", 0, 100, T0 + dt.timedelta(minutes=2)),
            ContestSubmissionRecord(3, 1, "WA", 0, 100, T0 + dt.timedelta(minutes=5)),
            ContestSubmissionRecord(4, 1, "AC", 100, 100, T0 + dt.timedelta(minutes=15, seconds=59)),
            ContestSubmissionRecord(5, 1, "WA", 0, 100, T0 + dt.timedelta(minutes=25)),
            ContestSubmissionRecord(6, 2, "WA", 0, 100, T0 + dt.timedelta(minutes=30)),
            ContestSubmissionRecord(7, 2, "TLE", 0, 100, T0 + dt.timedelta(minutes=35)),
            ContestSubmissionRecord(8, 2, "RE", 0, 100, T0 + dt.timedelta(minutes=40)),
        ],
        start_at=T0,
        end_at=T_END,
    )
    assert res_u1.solved_count == 1
    assert res_u1.score == 1
    assert res_u1.penalty == 35
    assert res_u1.problem_states["A"].penalty == 35
    assert res_u1.problem_states["B"].penalty == 0
    assert res_u1.last_effective_at == T0 + dt.timedelta(minutes=15, seconds=59)

    # User 2: A solved at 35m00s with 0 WAs => penalty 35 (tie on solved & penalty, loses on last_effective_at)
    res_u2 = evaluate_participant_submissions(
        ScoringMode.ICPC,
        problems,
        [
            ContestSubmissionRecord(9, 1, "AC", 100, 100, T0 + dt.timedelta(minutes=35)),
        ],
        start_at=T0,
        end_at=T_END,
    )
    # User 3: exact same score/penalty/effective_at as user 1 -> shares rank 1, user 2 gets rank 3
    res_u3 = evaluate_participant_submissions(
        ScoringMode.ICPC,
        problems,
        [
            ContestSubmissionRecord(10, 1, "WA", 0, 100, T0 + dt.timedelta(minutes=3)),
            ContestSubmissionRecord(11, 1, "AC", 100, 100, T0 + dt.timedelta(minutes=15, seconds=59)),
        ],
        start_at=T0,
        end_at=T_END,
    )

    ranked = rank_participants(ScoringMode.ICPC, [(2, res_u2), (3, res_u3), (1, res_u1)])
    assert [(r.user_id, r.rank) for r in ranked] == [(1, 1), (3, 1), (2, 3)]


def test_oi_last_submission_wins_proportional_scaling_and_blind_masking() -> None:
    problems = [
        ContestProblemSpec(problem_id=1, label="A", max_score=200, wrong_penalty=0),
        ContestProblemSpec(problem_id=2, label="B", max_score=100, wrong_penalty=0),
    ]
    # Problem A: AC (100/100 -> 200) overwritten by PA (50/100 -> 100)
    # Problem B: AC (100/100 -> 100) overwritten by WA (0/100 -> 0)
    result = evaluate_participant_submissions(
        ScoringMode.OI,
        problems,
        [
            ContestSubmissionRecord(1, 1, "AC", 100, 100, T0 + dt.timedelta(minutes=10)),
            ContestSubmissionRecord(2, 1, "PA", 50, 100, T0 + dt.timedelta(minutes=30)),
            ContestSubmissionRecord(3, 2, "AC", 100, 100, T0 + dt.timedelta(minutes=15)),
            ContestSubmissionRecord(4, 2, "WA", 0, 100, T0 + dt.timedelta(minutes=45)),
        ],
        start_at=T0,
        end_at=T_END,
    )
    assert result.score == 100
    assert result.solved_count == 0
    assert result.problem_states["A"].score == 100
    assert result.problem_states["A"].effective_submission_id == 2
    assert result.problem_states["B"].score == 0
    assert result.problem_states["B"].effective_at is None
    assert result.last_effective_at == T0 + dt.timedelta(minutes=30)

    assert scale_submission_score(raw_score=3, judge_max_score=4, verdict="PA", contest_max_score=100) == 75
    assert scale_submission_score(raw_score=None, judge_max_score=None, verdict="AC", contest_max_score=150) == 150

    oi_contest = _FakeContest(scoring_mode="oi", status="scheduled", end_at=T_END)
    assert should_mask_oi_submission(oi_contest, actor_role="student", now_utc=T0 + dt.timedelta(minutes=10)) is True
    assert should_mask_oi_submission(oi_contest, actor_role="teacher", now_utc=T0 + dt.timedelta(minutes=10)) is False
    assert should_mask_oi_submission(oi_contest, actor_role="org_admin", now_utc=T0 + dt.timedelta(minutes=10)) is False
    assert should_mask_oi_submission(oi_contest, actor_role="super_admin", now_utc=T0 + dt.timedelta(minutes=10)) is False
    assert should_mask_oi_submission(oi_contest, actor_role="student", now_utc=T_END) is False
    assert (
        should_mask_oi_submission(
            _FakeContest(scoring_mode="oi", status="ended", end_at=T_END),
            actor_role="student",
            now_utc=T0 + dt.timedelta(minutes=10),
        )
        is False
    )
    assert (
        should_mask_oi_submission(
            _FakeContest(scoring_mode="ioi", status="scheduled", end_at=T_END),
            actor_role="student",
            now_utc=T0 + dt.timedelta(minutes=10),
        )
        is False
    )

    masked_detail = mask_submission_dict_for_oi_blind(
        {
            "id": 1,
            "status": "finished",
            "verdict": "AC",
            "raw_score": 100,
            "max_score": 100,
            "passed_cases": 5,
            "total_cases": 5,
            "time_ms": 12,
            "memory_kb": 4096,
            "compile_output": "ok",
            "case_results": [{"case_id": "1", "verdict": "AC"}],
            "error_message": None,
        }
    )
    assert masked_detail["blind_masked"] is True
    assert masked_detail["verdict"] is None
    assert masked_detail["raw_score"] is None
    assert masked_detail["max_score"] is None
    assert masked_detail["passed_cases"] is None
    assert masked_detail["time_ms"] is None
    assert masked_detail["memory_kb"] is None
    assert masked_detail["compile_output"] is None
    assert masked_detail["case_results"] is None
    assert masked_detail["total_cases"] == 5

    masked_prog = mask_progress_dict_for_oi_blind(
        {
            "event_type": "testcase_progress",
            "status": "judging",
            "passed_cases": 3,
            "judged_cases": 4,
            "total_cases": 5,
            "case": {"case_id": "4", "verdict": "WA"},
        }
    )
    assert masked_prog["blind_masked"] is True
    assert masked_prog["passed_cases"] is None
    assert masked_prog["judged_cases"] is None
    assert "case" not in masked_prog


def test_ioi_best_score_wins_and_earliest_achieving_timestamp_tiebreak() -> None:
    problems = [
        ContestProblemSpec(problem_id=1, label="A", max_score=100, wrong_penalty=0),
        ContestProblemSpec(problem_id=2, label="B", max_score=100, wrong_penalty=0),
    ]
    # User 1: A -> 40 at 10m, 80 at 20m, 80 at 35m (tie keeps 20m!), 60 at 40m (lower ignored)
    #         B -> 0 at 50m (must NOT move last_effective_at away from 20m!)
    res_u1 = evaluate_participant_submissions(
        ScoringMode.IOI,
        problems,
        [
            ContestSubmissionRecord(1, 1, "PA", 40, 100, T0 + dt.timedelta(minutes=10)),
            ContestSubmissionRecord(2, 1, "PA", 80, 100, T0 + dt.timedelta(minutes=20)),
            ContestSubmissionRecord(3, 1, "PA", 80, 100, T0 + dt.timedelta(minutes=35)),
            ContestSubmissionRecord(4, 1, "PA", 60, 100, T0 + dt.timedelta(minutes=40)),
            ContestSubmissionRecord(5, 2, "WA", 0, 100, T0 + dt.timedelta(minutes=50)),
        ],
        start_at=T0,
        end_at=T_END,
    )
    assert res_u1.score == 80
    assert res_u1.solved_count == 0
    assert res_u1.problem_states["A"].score == 80
    assert res_u1.problem_states["A"].effective_at == T0 + dt.timedelta(minutes=20)
    assert res_u1.problem_states["A"].effective_submission_id == 2
    assert res_u1.problem_states["B"].effective_at is None
    assert res_u1.last_effective_at == T0 + dt.timedelta(minutes=20)

    # User 2: A -> 80 at 25m (later than user 1's 20m)
    res_u2 = evaluate_participant_submissions(
        ScoringMode.IOI,
        problems,
        [
            ContestSubmissionRecord(6, 1, "PA", 80, 100, T0 + dt.timedelta(minutes=25)),
        ],
        start_at=T0,
        end_at=T_END,
    )
    ranked = rank_participants(ScoringMode.IOI, [(2, res_u2), (1, res_u1)])
    assert [(r.user_id, r.rank) for r in ranked] == [(1, 1), (2, 2)]

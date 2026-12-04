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
    assert res_u1.problem_states["B"].effective_submission_id == 5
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


def _make_sqlite_session():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.db import Base

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def test_governance_seams_active_contest_cross_org_and_gc_exemption() -> None:
    from app.models import (
        Contest,
        ContestProblem,
        Organization,
        Problem,
        TestBundle,
        User,
    )
    from app.modules.governance import (
        get_hidden_active_contest_ids,
        has_cross_org_phase2_references,
        is_problem_in_active_contest,
        is_test_bundle_gc_exempt,
    )

    engine, session_factory = _make_sqlite_session()
    try:
        with session_factory() as db:
            org_a = Organization(name="Org A", slug="org-a", timezone="Asia/Shanghai", status="active")
            org_b = Organization(name="Org B", slug="org-b", timezone="Asia/Shanghai", status="active")
            db.add_all([org_a, org_b])
            db.flush()

            teacher_a = User(
                org_id=org_a.id,
                username="teacher_a",
                display_name="Teacher A",
                password_hash="x",
                role="teacher",
                status="active",
                must_change_password=False,
            )
            teacher_b = User(
                org_id=org_b.id,
                username="teacher_b",
                display_name="Teacher B",
                password_hash="x",
                role="teacher",
                status="active",
                must_change_password=False,
            )
            db.add_all([teacher_a, teacher_b])
            db.flush()

            prob = Problem(
                problem_code="P1001",
                visibility="platform_public",
                status="published",
                origin_org_id=org_a.id,
                created_by=teacher_a.id,
                source_platform="local",
                difficulty="medium",
                time_limit_ms=1000,
                memory_limit_kb=262144,
            )
            db.add(prob)
            db.flush()

            bundle_v1 = TestBundle(
                problem_id=prob.id,
                bundle_id="prob-1001",
                version=1,
                provenance="manual",
                checker_type="standard",
                testcase_count=2,
                total_size_bytes=128,
                manifest_sha256="a" * 64,
                storage_path="prob-1001/1",
                uploaded_by=teacher_a.id,
            )
            bundle_v2 = TestBundle(
                problem_id=prob.id,
                bundle_id="prob-1001",
                version=2,
                provenance="manual",
                checker_type="standard",
                testcase_count=2,
                total_size_bytes=128,
                manifest_sha256="b" * 64,
                storage_path="prob-1001/2",
                uploaded_by=teacher_a.id,
            )
            bundle_v3 = TestBundle(
                problem_id=prob.id,
                bundle_id="prob-1001",
                version=3,
                provenance="manual",
                checker_type="standard",
                testcase_count=2,
                total_size_bytes=128,
                manifest_sha256="c" * 64,
                storage_path="prob-1001/3",
                uploaded_by=teacher_a.id,
            )
            db.add_all([bundle_v1, bundle_v2, bundle_v3])
            db.flush()
            prob.active_test_bundle_id = bundle_v3.id

            draft_contest = Contest(
                org_id=org_a.id,
                title="Draft Round",
                created_by=teacher_a.id,
                scoring_mode="cf",
                enrollment_mode="org_open",
                status="draft",
                start_at=T0,
                end_at=T_END,
            )
            db.add(draft_contest)
            db.flush()
            cp_a = ContestProblem(
                contest_id=draft_contest.id,
                problem_id=prob.id,
                org_id=org_a.id,
                label="A",
                sort_order=0,
                max_score=500,
                wrong_penalty=50,
            )
            db.add(cp_a)
            db.commit()

            # Draft contest never blocks
            assert is_problem_in_active_contest(db, prob.id, include_scheduled=False, now_utc=T0 + dt.timedelta(minutes=5)) is False
            assert is_problem_in_active_contest(db, prob.id, include_scheduled=True, now_utc=T0 - dt.timedelta(minutes=5)) is False
            assert get_hidden_active_contest_ids(db, org_a.id, now=T0 + dt.timedelta(minutes=5)) == set()

            # Same-org contest is NOT a cross-org reference for org_a, IS for None
            assert has_cross_org_phase2_references(db, prob.id, org_a.id) is False
            assert has_cross_org_phase2_references(db, prob.id, None) is True

            # Scheduled contest: before start blocks ONLY include_scheduled=True
            draft_contest.status = "scheduled"
            db.commit()
            assert is_problem_in_active_contest(db, prob.id, include_scheduled=False, now_utc=T0 - dt.timedelta(minutes=1)) is False
            assert is_problem_in_active_contest(db, prob.id, include_scheduled=True, now_utc=T0 - dt.timedelta(minutes=1)) is True
            assert get_hidden_active_contest_ids(db, org_a.id, now=T0 - dt.timedelta(minutes=1)) == set()

            # Scheduled contest during [start_at, end_at): blocks BOTH
            assert is_problem_in_active_contest(db, prob.id, include_scheduled=False, now_utc=T0) is True
            assert is_problem_in_active_contest(db, prob.id, include_scheduled=True, now_utc=T0) is True
            assert get_hidden_active_contest_ids(db, org_a.id, now=T0) == {draft_contest.id}

            # Scheduled contest at/after end_at: unblocks BOTH
            assert is_problem_in_active_contest(db, prob.id, include_scheduled=False, now_utc=T_END) is False
            assert is_problem_in_active_contest(db, prob.id, include_scheduled=True, now_utc=T_END) is False
            assert get_hidden_active_contest_ids(db, org_a.id, now=T_END) == set()

            # Explicit status='running' blocks both
            draft_contest.status = "running"
            db.commit()
            assert is_problem_in_active_contest(db, prob.id, include_scheduled=False, now_utc=T_END + dt.timedelta(minutes=5)) is True
            assert is_problem_in_active_contest(db, prob.id, include_scheduled=True, now_utc=T_END + dt.timedelta(minutes=5)) is True

            # Ended / finalized unblock both
            draft_contest.status = "ended"
            db.commit()
            assert is_problem_in_active_contest(db, prob.id, include_scheduled=False, now_utc=T0 + dt.timedelta(minutes=5)) is False
            assert is_problem_in_active_contest(db, prob.id, include_scheduled=True, now_utc=T0 + dt.timedelta(minutes=5)) is False

            # GC exemption: active v3 is exempt, unpinned v1/v2 are not
            assert is_test_bundle_gc_exempt(db, "prob-1001", 3) is True
            assert is_test_bundle_gc_exempt(db, "prob-1001", 2) is False
            assert is_test_bundle_gc_exempt(db, "prob-1001", 1) is False

            # Pin v1 on contest problem -> v1 becomes GC exempt while v2 remains non-exempt
            cp_a.pinned_bundle_id = "prob-1001"
            cp_a.pinned_bundle_version = 1
            cp_a.pinned_at = T0
            db.commit()
            assert is_test_bundle_gc_exempt(db, "prob-1001", 1) is True
            assert is_test_bundle_gc_exempt(db, "prob-1001", 2) is False
            assert is_test_bundle_gc_exempt(db, "prob-1001", 3) is True

            # Cross-org contest in Org B triggers has_cross_org_phase2_references for org_a
            contest_b = Contest(
                org_id=org_b.id,
                title="Org B Round",
                created_by=teacher_b.id,
                scoring_mode="icpc",
                enrollment_mode="org_open",
                status="draft",
                start_at=T0,
                end_at=T_END,
            )
            db.add(contest_b)
            db.flush()
            db.add(
                ContestProblem(
                    contest_id=contest_b.id,
                    problem_id=prob.id,
                    org_id=org_b.id,
                    label="A",
                    sort_order=0,
                    max_score=100,
                    wrong_penalty=20,
                )
            )
            db.commit()
            assert has_cross_org_phase2_references(db, prob.id, org_a.id) is True
    finally:
        engine.dispose()


def test_teacher_class_membership_enforcement_and_contest_result_isolation(tmp_path) -> None:
    import hashlib
    import json

    from app.models import (
        AuditLog,
        Classroom,
        ClassStudent,
        ClassTeacher,
        ContestParticipant,
        Organization,
        Problem,
        ProblemStatement,
        Submission,
        SubmissionDetail,
        TestBundle,
        User,
        UserProblemStatus,
    )
    from app.modules.auth.errors import ApiError
    from app.modules.auth.types import (
        ActingOrg,
        ActorUser,
        AuthContext,
        OrgScopedAuthContext,
        OrgStatus,
        Role,
        UserStatus,
    )
    from app.modules.contests.schemas import (
        ContestCreateRequest,
        ContestExtendRequest,
        ContestProblemInput,
    )
    from app.modules.contests.scoring import EnrollmentMode
    from app.modules.contests.service import (
        create_contest,
        extend_contest,
        get_teach_contest_detail,
        publish_contest,
    )
    from app.modules.judge_transport.contract import CaseResultData, JobSummaryData, JudgeResultEvent
    from app.modules.submissions.result_handler import apply_submission_result

    class _NoopRedis:
        def get(self, *_a, **_k):
            return None

        def delete(self, *_a, **_k):
            return 0

        def publish(self, *_a, **_k):
            return 0

        def eval(self, *_a, **_k):
            return 1

        def hincrby(self, *_a, **_k):
            return 1

        def expire(self, *_a, **_k):
            return True

    engine, session_factory = _make_sqlite_session()
    try:
        with session_factory() as db:
            org = Organization(name="Org T", slug="org-t", timezone="Asia/Shanghai", status="active")
            db.add(org)
            db.flush()
            teacher = User(
                org_id=org.id,
                username="teach1",
                display_name="Teacher 1",
                password_hash="x",
                role="teacher",
                status="active",
                must_change_password=False,
            )
            student = User(
                org_id=org.id,
                username="stu1",
                display_name="Student 1",
                password_hash="x",
                role="student",
                status="active",
                must_change_password=False,
            )
            db.add_all([teacher, student])
            db.flush()

            cls = Classroom(org_id=org.id, name="Class 1", status="active")
            db.add(cls)
            db.flush()
            ct = ClassTeacher(class_id=cls.id, teacher_id=teacher.id, org_id=org.id, is_lead=True)
            cs = ClassStudent(class_id=cls.id, student_id=student.id, org_id=org.id)
            db.add_all([ct, cs])

            prob = Problem(
                problem_code="P2001",
                visibility="private",
                status="published",
                origin_org_id=org.id,
                created_by=teacher.id,
                source_platform="local",
                difficulty="easy",
                time_limit_ms=1000,
                memory_limit_kb=262144,
            )
            db.add(prob)
            db.flush()
            db.add(
                ProblemStatement(
                    problem_id=prob.id,
                    lang="zh",
                    is_original=True,
                    title="Private Contest Problem",
                    description_md="desc",
                    input_format_md="in",
                    output_format_md="out",
                    constraints_and_hints_md="c",
                    samples_json=[],
                )
            )

            rel = "b-2001/1"
            bdir = tmp_path / rel
            cdir = bdir / "cases"
            cdir.mkdir(parents=True, exist_ok=True)
            in_b = b"1 2\n"
            out_b = b"3\n"
            (cdir / "1.in").write_bytes(in_b)
            (cdir / "1.out").write_bytes(out_b)
            manifest = {
                "schema_version": "1.0",
                "checker": {"mode": "standard"},
                "cases": [
                    {
                        "case_id": "1",
                        "input_file": "cases/1.in",
                        "output_file": "cases/1.out",
                        "input_sha256": hashlib.sha256(in_b).hexdigest(),
                        "output_sha256": hashlib.sha256(out_b).hexdigest(),
                    }
                ],
            }
            raw_m = json.dumps(manifest).encode("utf-8")
            (bdir / "manifest.json").write_bytes(raw_m)

            bundle = TestBundle(
                problem_id=prob.id,
                bundle_id="b-2001",
                version=1,
                provenance="manual",
                checker_type="standard",
                testcase_count=1,
                total_size_bytes=len(raw_m) + len(in_b) + len(out_b),
                manifest_sha256=hashlib.sha256(raw_m).hexdigest(),
                storage_path=rel,
                uploaded_by=teacher.id,
            )
            db.add(bundle)
            db.flush()
            prob.active_test_bundle_id = bundle.id
            db.commit()

            acting_org = ActingOrg(
                id=org.id,
                name=org.name,
                slug=org.slug,
                timezone=org.timezone,
                status=OrgStatus.ACTIVE,
            )
            scoped = OrgScopedAuthContext(
                auth=AuthContext(
                    actor_user=ActorUser(
                        id=teacher.id,
                        org_id=org.id,
                        org_name=org.name,
                        username=teacher.username,
                        display_name=teacher.display_name,
                        role=Role.TEACHER,
                        status=UserStatus.ACTIVE,
                        must_change_password=False,
                        avatar_url=None,
                        preferred_language="cpp",
                        bio=None,
                    ),
                    effective_org_id=org.id,
                    is_acting_org=False,
                    session_id="sess-1",
                    acting_org=None,
                ),
                org=acting_org,
            )

            created = create_contest(
                db,
                scoped=scoped,
                payload=ContestCreateRequest(
                    title="Class Quiz",
                    scoring_mode=ScoringMode.ICPC,
                    enrollment_mode=EnrollmentMode.CLASSES,
                    start_at=T0,
                    end_at=T_END,
                    problems=[ContestProblemInput(problem_id=prob.id, label="A")],
                    class_ids=[cls.id],
                ),
                testcases_dir=tmp_path,
                now_utc=T0 - dt.timedelta(hours=1),
            )
            assert created.warnings == []

            published = publish_contest(
                db,
                scoped=scoped,
                contest_id=created.id,
                testcases_dir=tmp_path,
                now_utc=T0 - dt.timedelta(minutes=30),
            )
            assert published.status == ContestStatus.SCHEDULED
            assert published.problems[0].pinned_bundle_id is None

            extended = extend_contest(
                db,
                scoped=scoped,
                contest_id=created.id,
                payload=ContestExtendRequest(add_minutes=15, reason="Network lag"),
                now_utc=T0 + dt.timedelta(minutes=5),
            )
            assert extended.end_at == T_END + dt.timedelta(minutes=15)
            audit_rows = db.query(AuditLog).filter(AuditLog.action == "contest.extended").all()
            assert len(audit_rows) == 1
            assert audit_rows[0].summary_json["delta_minutes"] == 15.0

            # Remove teacher from class -> created_by must NOT bypass removal!
            db.delete(ct)
            db.commit()
            with pytest.raises(ApiError) as exc_info:
                get_teach_contest_detail(db, scoped=scoped, contest_id=created.id, now_utc=T0)
            assert exc_info.value.status_code == 403

            # Contest submission result must isolate Problem counters & UserProblemStatus
            sub = Submission(
                org_id=org.id,
                user_id=student.id,
                problem_id=prob.id,
                judge_job_id="sub-contest-1",
                context_type="contest",
                context_id=created.id,
                language="cpp17",
                bundle_id="b-2001",
                bundle_version=1,
                status="pending",
                passed_cases=0,
                total_cases=1,
                is_terminal=False,
                created_at=T0 + dt.timedelta(minutes=12),
            )
            db.add(sub)
            db.flush()
            db.add(SubmissionDetail(submission_id=sub.id, source_code="int main(){}"))
            db.add(
                ContestParticipant(
                    contest_id=created.id,
                    org_id=org.id,
                    user_id=student.id,
                    enrolled_via="class",
                    participation_status="active",
                    joined_at=T0 + dt.timedelta(minutes=12),
                    updated_at=T0 + dt.timedelta(minutes=12),
                )
            )
            db.commit()

        event = JudgeResultEvent(
            schema_version="1.0",
            job_id="sub-contest-1",
            seq=1,
            event_type="finished",
            is_final=True,
            verdict="AC",
            error=None,
            compile=None,
            summary=JobSummaryData(time_ms=10, memory_kb=2048, raw_score=100.0, max_score=100.0),
            exit_code=0,
            stdout=None,
            stdout_truncated=False,
            stderr=None,
            stderr_truncated=False,
            raw={},
            cases=(
                CaseResultData(
                    case_id="1",
                    subtask_id=None,
                    verdict="AC",
                    time_ms=10,
                    memory_kb=2048,
                    score_ratio=1.0,
                    checker_message="ok",
                    exit_code=0,
                ),
            ),
        )
        apply_submission_result(
            session_factory,
            _NoopRedis(),  # type: ignore[arg-type]
            event,
            clock=lambda: T0 + dt.timedelta(minutes=12, seconds=2),
        )

        with session_factory() as db:
            prob_after = db.get(Problem, prob.id)
            assert prob_after is not None
            assert prob_after.submission_count == 0
            assert prob_after.accepted_count == 0
            assert db.get(UserProblemStatus, (student.id, prob.id)) is None
            part_after = db.query(ContestParticipant).filter_by(
                contest_id=created.id, user_id=student.id
            ).one()
            assert part_after.solved_count == 1
            assert part_after.score == 1
            assert part_after.penalty == 12
            assert part_after.submission_count == 1
            assert part_after.problem_states_json["A"]["solved"] is True
    finally:
        engine.dispose()



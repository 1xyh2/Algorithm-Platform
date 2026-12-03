from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session

from app.models.org_user import Organization
from app.models.problem import MediaAsset, Problem
from app.models.submission import Submission

if TYPE_CHECKING:
    from app.worker import WorkerContext

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReconciliationReport:
    problems_updated: int
    organizations_updated: int


def reconcile_platform_counters(db: Session) -> ReconciliationReport:
    submission_rows = db.execute(
        select(
            Submission.problem_id,
            func.count(Submission.id),
            func.coalesce(
                func.sum(case((Submission.verdict == "AC", 1), else_=0)),
                0,
            ),
        )
        .where(Submission.is_terminal.is_(True))
        .group_by(Submission.problem_id)
    ).all()
    expected_problem_counts: dict[int, tuple[int, int]] = {
        int(problem_id): (int(total_cnt), int(ac_cnt))
        for problem_id, total_cnt, ac_cnt in submission_rows
    }

    problems_updated = 0
    existing_problems = db.execute(
        select(Problem.id, Problem.submission_count, Problem.accepted_count)
    ).all()
    for problem_id, cur_sub_cnt, cur_ac_cnt in existing_problems:
        exp_sub_cnt, exp_ac_cnt = expected_problem_counts.get(int(problem_id), (0, 0))
        if int(cur_sub_cnt) != exp_sub_cnt or int(cur_ac_cnt) != exp_ac_cnt:
            db.execute(
                update(Problem)
                .where(Problem.id == problem_id)
                .values(
                    submission_count=exp_sub_cnt,
                    accepted_count=exp_ac_cnt,
                )
            )
            problems_updated += 1

    storage_rows = db.execute(
        select(
            MediaAsset.org_id,
            func.coalesce(func.sum(MediaAsset.size_bytes), 0),
        )
        .where(
            MediaAsset.status == "attached",
            MediaAsset.org_id.is_not(None),
        )
        .group_by(MediaAsset.org_id)
    ).all()
    expected_org_storage: dict[int, int] = {
        int(org_id): int(total_bytes)
        for org_id, total_bytes in storage_rows
        if org_id is not None
    }

    organizations_updated = 0
    existing_orgs = db.execute(
        select(Organization.id, Organization.storage_used_bytes)
    ).all()
    for org_id, cur_storage in existing_orgs:
        exp_storage = expected_org_storage.get(int(org_id), 0)
        if int(cur_storage) != exp_storage:
            db.execute(
                update(Organization)
                .where(Organization.id == org_id)
                .values(storage_used_bytes=exp_storage)
            )
            organizations_updated += 1

    db.commit()
    return ReconciliationReport(
        problems_updated=problems_updated,
        organizations_updated=organizations_updated,
    )


def run_nightly_counter_reconciliation_once(ctx: WorkerContext) -> None:
    with ctx.session_factory() as db:
        report = reconcile_platform_counters(db)
    logger.info(
        "nightly counter reconciliation completed",
        extra={
            "problems_updated": report.problems_updated,
            "organizations_updated": report.organizations_updated,
        },
    )

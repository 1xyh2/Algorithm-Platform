from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import and_, case, func, not_, select, text, update
from sqlalchemy.orm import Session

from app.models.contest import Contest
from app.models.org_user import Organization
from app.models.problem import MediaAsset, Problem, TestBundle
from app.models.submission import Submission

if TYPE_CHECKING:
    from app.worker import WorkerContext

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReconciliationReport:
    problems_updated: int
    organizations_updated: int


def _is_mysql_session(db: Session) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "mysql"


def reconcile_platform_counters(db: Session) -> ReconciliationReport:
    is_mysql = _is_mysql_session(db)

    db.rollback()
    problem_ids = [
        int(pid)
        for pid in db.execute(select(Problem.id).order_by(Problem.id.asc())).scalars().all()
    ]
    db.rollback()

    problems_updated = 0
    for problem_id in problem_ids:
        db.rollback()
        if is_mysql:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))

        prob_stmt = select(
            Problem.submission_count,
            Problem.accepted_count,
        ).where(Problem.id == problem_id)
        if is_mysql:
            prob_stmt = prob_stmt.with_for_update()
        prob_row = db.execute(prob_stmt).one_or_none()
        if prob_row is None:
            db.rollback()
            continue

        unfinalized_contest_ids = [
            int(cid)
            for cid in db.execute(
                select(Contest.id).where(Contest.status != "finalized")
            ).scalars().all()
        ]
        counts_filters = [
            Submission.problem_id == problem_id,
            Submission.is_terminal.is_(True),
        ]
        if unfinalized_contest_ids:
            counts_filters.append(
                not_(
                    and_(
                        Submission.context_type == "contest",
                        Submission.context_id.in_(unfinalized_contest_ids),
                    )
                )
            )
        counts_stmt = select(
            func.coalesce(
                func.sum(case((Submission.is_terminal.is_(True), 1), else_=0)),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Submission.is_terminal.is_(True),
                                Submission.verdict == "AC",
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
        ).where(*counts_filters)
        total_cnt, ac_cnt = db.execute(counts_stmt).one()
        exp_sub_cnt = int(total_cnt)
        exp_ac_cnt = int(ac_cnt)

        cur_sub_cnt, cur_ac_cnt = int(prob_row[0]), int(prob_row[1])
        if cur_sub_cnt != exp_sub_cnt or cur_ac_cnt != exp_ac_cnt:
            db.execute(
                update(Problem)
                .where(Problem.id == problem_id)
                .values(
                    submission_count=exp_sub_cnt,
                    accepted_count=exp_ac_cnt,
                )
            )
            problems_updated += 1
        db.commit()

    db.rollback()
    org_ids = [
        int(oid)
        for oid in db.execute(
            select(Organization.id).order_by(Organization.id.asc())
        ).scalars().all()
    ]
    db.rollback()

    organizations_updated = 0
    for org_id in org_ids:
        db.rollback()
        if is_mysql:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))

        org_stmt = select(Organization.storage_used_bytes).where(Organization.id == org_id)
        if is_mysql:
            org_stmt = org_stmt.with_for_update()
        org_row = db.execute(org_stmt).one_or_none()
        if org_row is None:
            db.rollback()
            continue

        asset_storage_stmt = select(
            func.coalesce(
                func.sum(MediaAsset.size_bytes),
                0,
            )
        ).where(
            MediaAsset.org_id == org_id,
            MediaAsset.status == "attached",
        )
        bundle_storage_stmt = (
            select(
                func.coalesce(
                    func.sum(TestBundle.total_size_bytes),
                    0,
                )
            )
            .join(Problem, Problem.id == TestBundle.problem_id)
            .where(
                Problem.origin_org_id == org_id,
                Problem.visibility != "platform_public",
            )
        )
        exp_storage = int(db.execute(asset_storage_stmt).scalar_one()) + int(
            db.execute(bundle_storage_stmt).scalar_one()
        )

        cur_storage = int(org_row[0])
        if cur_storage != exp_storage:
            db.execute(
                update(Organization)
                .where(Organization.id == org_id)
                .values(storage_used_bytes=exp_storage)
            )
            organizations_updated += 1
        db.commit()

    db.expire_all()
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

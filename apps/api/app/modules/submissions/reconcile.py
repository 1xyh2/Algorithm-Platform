from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, case, func, select, text, update
from sqlalchemy.orm import Session

from app.models.community import (
    CodeTemplate,
    ContentUpvote,
    DiscussionReply,
    DiscussionThread,
    TemplateComment,
)
from app.models.org_user import Organization
from app.models.problem import MediaAsset, Problem, TestBundle
from app.models.submission import Submission
from app.modules.contests.isolation import (
    active_contest_submission_exclusion_clause,
    get_unfinalized_contest_ids,
)

if TYPE_CHECKING:
    from app.worker import WorkerContext

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReconciliationReport:
    problems_updated: int
    organizations_updated: int
    discussion_threads_reply_count_updated: int = 0
    discussion_threads_upvote_count_updated: int = 0
    discussion_replies_upvote_count_updated: int = 0
    code_templates_upvote_count_updated: int = 0
    template_comments_upvote_count_updated: int = 0


def _reconcile_upvote_counter(
    db: Session,
    *,
    is_mysql: bool,
    model_cls: Any,
    target_type: str,
) -> int:
    db.rollback()
    target_ids = [
        int(tid)
        for tid in db.execute(select(model_cls.id).order_by(model_cls.id.asc())).scalars().all()
    ]
    db.rollback()

    updated = 0
    for target_id in target_ids:
        db.rollback()
        if is_mysql:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))

        row_stmt = select(model_cls.upvote_count).where(model_cls.id == target_id)
        if is_mysql:
            row_stmt = row_stmt.with_for_update()
        cur_upvote = db.execute(row_stmt).scalar_one_or_none()
        if cur_upvote is None:
            db.rollback()
            continue

        exp_upvote = int(
            db.execute(
                select(func.count(ContentUpvote.user_id)).where(
                    ContentUpvote.target_type == target_type,
                    ContentUpvote.target_id == target_id,
                )
            ).scalar_one()
        )
        if int(cur_upvote) != exp_upvote:
            db.execute(
                update(model_cls)
                .where(model_cls.id == target_id)
                .values(upvote_count=exp_upvote)
            )
            updated += 1
        db.commit()
    return updated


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

        unfinalized_contest_ids = get_unfinalized_contest_ids(db)
        counts_filters = [
            Submission.problem_id == problem_id,
            Submission.is_terminal.is_(True),
        ]
        exclusion = active_contest_submission_exclusion_clause(unfinalized_contest_ids)
        if exclusion is not None:
            counts_filters.append(exclusion)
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

    db.rollback()
    thread_ids = [
        int(tid)
        for tid in db.execute(
            select(DiscussionThread.id).order_by(DiscussionThread.id.asc())
        ).scalars().all()
    ]
    db.rollback()

    discussion_threads_reply_count_updated = 0
    discussion_threads_upvote_count_updated = 0
    for thread_id in thread_ids:
        db.rollback()
        if is_mysql:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))

        thread_stmt = select(
            DiscussionThread.reply_count,
            DiscussionThread.upvote_count,
        ).where(DiscussionThread.id == thread_id)
        if is_mysql:
            thread_stmt = thread_stmt.with_for_update()
        thread_row = db.execute(thread_stmt).one_or_none()
        if thread_row is None:
            db.rollback()
            continue

        exp_reply_cnt = int(
            db.execute(
                select(func.count(DiscussionReply.id)).where(
                    DiscussionReply.thread_id == thread_id,
                    DiscussionReply.deleted_at.is_(None),
                )
            ).scalar_one()
        )
        exp_upvote_cnt = int(
            db.execute(
                select(func.count(ContentUpvote.user_id)).where(
                    ContentUpvote.target_type == "discussion_thread",
                    ContentUpvote.target_id == thread_id,
                )
            ).scalar_one()
        )
        cur_reply_cnt, cur_upvote_cnt = int(thread_row[0]), int(thread_row[1])
        if cur_reply_cnt != exp_reply_cnt or cur_upvote_cnt != exp_upvote_cnt:
            db.execute(
                update(DiscussionThread)
                .where(DiscussionThread.id == thread_id)
                .values(
                    reply_count=exp_reply_cnt,
                    upvote_count=exp_upvote_cnt,
                )
            )
            if cur_reply_cnt != exp_reply_cnt:
                discussion_threads_reply_count_updated += 1
            if cur_upvote_cnt != exp_upvote_cnt:
                discussion_threads_upvote_count_updated += 1
        db.commit()

    discussion_replies_upvote_count_updated = _reconcile_upvote_counter(
        db,
        is_mysql=is_mysql,
        model_cls=DiscussionReply,
        target_type="discussion_reply",
    )
    code_templates_upvote_count_updated = _reconcile_upvote_counter(
        db,
        is_mysql=is_mysql,
        model_cls=CodeTemplate,
        target_type="code_template",
    )
    template_comments_upvote_count_updated = _reconcile_upvote_counter(
        db,
        is_mysql=is_mysql,
        model_cls=TemplateComment,
        target_type="template_comment",
    )

    db.expire_all()
    return ReconciliationReport(
        problems_updated=problems_updated,
        organizations_updated=organizations_updated,
        discussion_threads_reply_count_updated=discussion_threads_reply_count_updated,
        discussion_threads_upvote_count_updated=discussion_threads_upvote_count_updated,
        discussion_replies_upvote_count_updated=discussion_replies_upvote_count_updated,
        code_templates_upvote_count_updated=code_templates_upvote_count_updated,
        template_comments_upvote_count_updated=template_comments_upvote_count_updated,
    )


def run_nightly_counter_reconciliation_once(ctx: WorkerContext) -> None:
    with ctx.session_factory() as db:
        report = reconcile_platform_counters(db)
    logger.info(
        "nightly counter reconciliation completed",
        extra={
            "problems_updated": report.problems_updated,
            "organizations_updated": report.organizations_updated,
            "discussion_threads_reply_count_updated": report.discussion_threads_reply_count_updated,
            "discussion_threads_upvote_count_updated": report.discussion_threads_upvote_count_updated,
            "discussion_replies_upvote_count_updated": report.discussion_replies_upvote_count_updated,
            "code_templates_upvote_count_updated": report.code_templates_upvote_count_updated,
            "template_comments_upvote_count_updated": report.template_comments_upvote_count_updated,
        },
    )

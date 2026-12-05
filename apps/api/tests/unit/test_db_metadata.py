from __future__ import annotations

import sys

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, Integer, MetaData, String, Table, UniqueConstraint
from sqlalchemy.dialects import mysql as mysql_dialect

from app.core.config import Settings
from app.core.db import NAMING_CONVENTION, Base
from app.main import create_app
from app.models import (
    Assignment,
    AssignmentProblem,
    AssignmentTarget,
    AttendanceAuditLog,
    AttendanceRecord,
    AttendanceSession,
    AuditLog,
    Classroom,
    ClassStudent,
    ClassTeacher,
    CodeTemplate,
    CodeTemplateRevision,
    CodeTemplateTopicTag,
    ContentUpvote,
    Contest,
    ContestParticipant,
    ContestProblem,
    ContestTargetClass,
    DataIssueReport,
    DiscussionReply,
    DiscussionThread,
    ImportApiToken,
    LiveSession,
    LiveWhiteboardSnapshot,
    MediaAsset,
    ModerationLog,
    Organization,
    OrgExport,
    Problem,
    ProblemEditProposal,
    ProblemStatement,
    ProblemTopicTag,
    PromotionRequest,
    Submission,
    SubmissionDetail,
    TemplateComment,
    TestBundle,
    TestcaseGenJob,
    TopicTag,
    User,
    UserDailyCheckin,
    UserProblemStatus,
    WorkspaceFileContent,
    WorkspaceNode,
)


def test_base_metadata_uses_adr0013_naming_convention() -> None:
    for key in ("ix", "uq", "ck", "fk", "pk"):
        assert key in Base.metadata.naming_convention
        assert Base.metadata.naming_convention[key] == NAMING_CONVENTION[key]

    isolated = MetaData(naming_convention=NAMING_CONVENTION)
    parent = Table("orgs", isolated, Column("id", Integer, primary_key=True))
    child = Table(
        "members",
        isolated,
        Column("id", Integer, primary_key=True),
        Column("org_id", Integer, ForeignKey("orgs.id"), nullable=False),
        Column("slug", String(64), nullable=False),
        Column("status", String(32), nullable=False),
        UniqueConstraint("org_id", "slug"),
        CheckConstraint("status IN ('active','disabled')", name="status_valid"),
        Index(None, "org_id", "status"),
    )

    assert parent.primary_key.name == "pk_orgs"
    assert child.primary_key.name == "pk_members"
    fk_names = {fk.name for fk in child.foreign_key_constraints}
    assert fk_names == {"fk_members_org_id_orgs"}
    uq_names = {c.name for c in child.constraints if isinstance(c, UniqueConstraint)}
    assert uq_names == {"uq_members_org_id_slug"}
    ck_names = {c.name for c in child.constraints if isinstance(c, CheckConstraint)}
    assert ck_names == {"ck_members_status_valid"}
    ix_names = {ix.name for ix in child.indexes}
    assert ix_names == {"ix_members_org_id_status"}


def test_create_app_does_not_import_alembic(sample_settings: Settings) -> None:
    alembic_modules_before = {name for name in sys.modules if name == "alembic" or name.startswith("alembic.")}
    app = create_app(sample_settings)
    assert app is not None
    alembic_modules_after = {name for name in sys.modules if name == "alembic" or name.startswith("alembic.")}
    assert alembic_modules_after == alembic_modules_before


def test_org_and_user_models_registered_with_expected_constraints() -> None:
    assert "organizations" in Base.metadata.tables
    assert "users" in Base.metadata.tables

    orgs = Organization.__table__
    users = User.__table__

    assert orgs.primary_key.name == "pk_organizations"
    assert {"max_concurrent_submissions", "max_low_inflight"} <= set(orgs.columns.keys())
    assert {c.name for c in orgs.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_organizations_slug"
    }
    assert {c.name for c in orgs.constraints if isinstance(c, CheckConstraint)} == {
        "ck_organizations_status_valid"
    }

    assert users.primary_key.name == "pk_users"
    assert {fk.name for fk in users.foreign_key_constraints} == {
        "fk_users_org_id_organizations"
    }
    assert {c.name for c in users.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_users_username"
    }
    assert {c.name for c in users.constraints if isinstance(c, CheckConstraint)} == {
        "ck_users_role_valid",
        "ck_users_status_valid",
        "ck_users_super_admin_org_scope",
    }
    assert {ix.name for ix in users.indexes} == {
        "ix_users_org_id",
        "ix_users_org_id_role_status",
    }


def test_classroom_models_registered_with_expected_constraints() -> None:
    assert "classes" in Base.metadata.tables
    assert "class_teachers" in Base.metadata.tables
    assert "class_students" in Base.metadata.tables

    classes = Classroom.__table__
    class_teachers = ClassTeacher.__table__
    class_students = ClassStudent.__table__

    assert classes.primary_key.name == "pk_classes"
    assert {fk.name for fk in classes.foreign_key_constraints} == {
        "fk_classes_org_id_organizations"
    }
    assert {c.name for c in classes.constraints if isinstance(c, CheckConstraint)} == {
        "ck_classes_status_valid"
    }
    assert {ix.name for ix in classes.indexes} == {"ix_classes_org_id_status"}

    assert class_teachers.primary_key.name == "pk_class_teachers"
    assert [col.name for col in class_teachers.primary_key.columns] == ["class_id", "teacher_id"]
    assert {fk.name for fk in class_teachers.foreign_key_constraints} == {
        "fk_class_teachers_class_id_classes",
        "fk_class_teachers_teacher_id_users",
        "fk_class_teachers_org_id_organizations",
    }
    assert {ix.name for ix in class_teachers.indexes} == {
        "ix_class_teachers_org_id_teacher_id"
    }

    assert class_students.primary_key.name == "pk_class_students"
    assert [col.name for col in class_students.primary_key.columns] == ["class_id", "student_id"]
    assert {fk.name for fk in class_students.foreign_key_constraints} == {
        "fk_class_students_class_id_classes",
        "fk_class_students_student_id_users",
        "fk_class_students_org_id_organizations",
    }
    assert {ix.name for ix in class_students.indexes} == {
        "ix_class_students_org_id_student_id"
    }


def test_problem_bank_models_registered_with_expected_constraints() -> None:
    expected_tables = {
        "problems",
        "problem_statements",
        "topic_tags",
        "problem_topic_tags",
        "test_bundles",
        "media_assets",
    }
    assert expected_tables <= set(Base.metadata.tables)

    problems = Problem.__table__
    statements = ProblemStatement.__table__
    tags = TopicTag.__table__
    problem_tags = ProblemTopicTag.__table__
    bundles = TestBundle.__table__
    assets = MediaAsset.__table__

    assert problems.primary_key.name == "pk_problems"
    assert {c.name for c in problems.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_problems_problem_code",
        "uq_problems_dedup_scope_org_id_source_platform_external_id",
    }
    assert {c.name for c in problems.constraints if isinstance(c, CheckConstraint)} == {
        "ck_problems_visibility_valid",
        "ck_problems_status_valid",
        "ck_problems_difficulty_valid",
    }
    assert {ix.name for ix in problems.indexes} >= {
        "ix_problems_status_visibility_origin_org_id_difficulty_id",
        "ix_problems_contest_series_contest_year",
    }

    assert statements.primary_key.name == "pk_problem_statements"
    assert {c.name for c in statements.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_problem_statements_problem_id_lang"
    }
    assert {c.name for c in statements.constraints if isinstance(c, CheckConstraint)} == {
        "ck_problem_statements_translation_source_valid"
    }
    assert {fk.name for fk in statements.foreign_key_constraints} == {
        "fk_problem_statements_problem_id_problems",
        "fk_problem_statements_translated_by_users",
    }
    assert {"is_original", "is_stale", "translation_source", "translated_by"} <= set(
        statements.columns.keys()
    )
    assert "ft_problem_statements_title" in {ix.name for ix in statements.indexes}

    assert tags.primary_key.name == "pk_topic_tags"
    assert {c.name for c in tags.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_topic_tags_slug"
    }
    assert [col.name for col in problem_tags.primary_key.columns] == ["problem_id", "tag_id"]
    assert {ix.name for ix in problem_tags.indexes} == {
        "ix_problem_topic_tags_tag_id_problem_id"
    }

    assert {c.name for c in bundles.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_test_bundles_bundle_id_version"
    }
    assert {c.name for c in bundles.constraints if isinstance(c, CheckConstraint)} == {
        "ck_test_bundles_checker_type_valid",
        "ck_test_bundles_provenance_valid",
    }
    assert {"verified_by", "verified_at"} <= set(bundles.columns.keys())
    assert "fk_test_bundles_verified_by_users" in {
        fk.name for fk in bundles.foreign_key_constraints
    }

    assert {c.name for c in assets.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_media_assets_public_id"
    }
    assert {c.name for c in assets.constraints if isinstance(c, CheckConstraint)} == {
        "ck_media_assets_status_valid",
        "ck_media_assets_attached_target_type_valid",
    }
    assert {ix.name for ix in assets.indexes} == {
        "ix_media_assets_status_created_at",
        "ix_media_assets_problem_id",
        "ix_media_assets_attached_target",
    }


def test_attendance_models_registered_with_expected_constraints() -> None:
    expected_tables = {
        "user_daily_checkins",
        "attendance_sessions",
        "attendance_records",
        "attendance_audit_logs",
    }
    assert expected_tables <= set(Base.metadata.tables)

    daily = UserDailyCheckin.__table__
    sessions = AttendanceSession.__table__
    records = AttendanceRecord.__table__
    audit_logs = AttendanceAuditLog.__table__

    assert set(daily.columns.keys()) == {"user_id", "checkin_date", "created_at"}
    assert "id" not in daily.columns
    assert daily.primary_key.name == "pk_user_daily_checkins"
    assert [col.name for col in daily.primary_key.columns] == ["user_id", "checkin_date"]
    assert not [c for c in daily.constraints if isinstance(c, UniqueConstraint)]
    assert {fk.name for fk in daily.foreign_key_constraints} == {
        "fk_user_daily_checkins_user_id_users"
    }

    assert sessions.primary_key.name == "pk_attendance_sessions"
    assert sessions.columns["live_session_id"].nullable is True
    att_live_fks = [
        fk for fk in sessions.foreign_key_constraints
        if "live_session_id" in [c.name for c in fk.columns]
    ]
    assert len(att_live_fks) == 1
    assert att_live_fks[0].name == "fk_attendance_sessions_live_session_id_live_sessions"
    assert att_live_fks[0].ondelete == "RESTRICT"
    assert {c.name for c in sessions.constraints if isinstance(c, CheckConstraint)} == {
        "ck_attendance_sessions_status_valid"
    }
    assert {ix.name for ix in sessions.indexes} == {
        "ix_attendance_sessions_org_id_class_id_opens_at",
        "ix_attendance_sessions_live_session_id",
    }

    assert records.primary_key.name == "pk_attendance_records"
    assert {c.name for c in records.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_attendance_records_session_id_student_id"
    }
    assert {c.name for c in records.constraints if isinstance(c, CheckConstraint)} == {
        "ck_attendance_records_status_valid"
    }
    assert {ix.name for ix in records.indexes} == {
        "ix_attendance_records_org_id_student_id_status"
    }

    assert audit_logs.primary_key.name == "pk_attendance_audit_logs"
    assert {c.name for c in audit_logs.constraints if isinstance(c, CheckConstraint)} == {
        "ck_attendance_audit_logs_from_status_valid",
        "ck_attendance_audit_logs_to_status_valid",
    }
    assert {ix.name for ix in audit_logs.indexes} == {
        "ix_attendance_audit_logs_session_id_created_at"
    }


def test_workspace_models_registered_with_expected_constraints() -> None:
    assert "workspace_nodes" in Base.metadata.tables
    assert "workspace_file_contents" in Base.metadata.tables

    nodes = WorkspaceNode.__table__
    contents = WorkspaceFileContent.__table__

    assert nodes.primary_key.name == "pk_workspace_nodes"
    assert nodes.columns["org_id"].nullable is True
    assert nodes.columns["parent_id"].nullable is True
    assert nodes.columns["problem_id"].nullable is True
    assert nodes.columns["parent_key"].computed is not None
    assert nodes.columns["active_flag"].computed is not None
    assert nodes.columns["active_flag"].nullable is True
    assert {c.name for c in nodes.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_workspace_nodes_active_name"
    }
    assert {c.name for c in nodes.constraints if isinstance(c, CheckConstraint)} == {
        "ck_workspace_nodes_node_type_valid",
        "ck_workspace_nodes_language_valid",
        "ck_workspace_nodes_node_type_language_match",
    }
    assert {ix.name for ix in nodes.indexes} == {
        "ix_workspace_nodes_user_id_deleted_at_parent_key_node_type_name",
        "ix_workspace_nodes_user_id_problem_id_deleted_at",
        "ix_workspace_nodes_deleted_at",
    }

    assert contents.primary_key.name == "pk_workspace_file_contents"
    assert [col.name for col in contents.primary_key.columns] == ["node_id"]
    fk = next(iter(contents.foreign_key_constraints))
    assert fk.name == "fk_workspace_file_contents_node_id_workspace_nodes"
    assert fk.ondelete == "CASCADE"


def test_s9_phase3_44_table_schema() -> None:
    expected_44_tables = {
        "organizations",
        "users",
        "classes",
        "class_teachers",
        "class_students",
        "problems",
        "problem_statements",
        "topic_tags",
        "problem_topic_tags",
        "test_bundles",
        "media_assets",
        "user_daily_checkins",
        "attendance_sessions",
        "attendance_records",
        "attendance_audit_logs",
        "workspace_nodes",
        "workspace_file_contents",
        "submissions",
        "submission_details",
        "user_problem_status",
        "import_api_tokens",
        "testcase_gen_jobs",
        "audit_logs",
        "org_exports",
        "promotion_requests",
        "problem_edit_proposals",
        "data_issue_reports",
        "assignments",
        "assignment_problems",
        "assignment_targets",
        "contests",
        "contest_target_classes",
        "contest_problems",
        "contest_participants",
        "live_sessions",
        "live_whiteboard_snapshots",
        "code_templates",
        "code_template_topic_tags",
        "code_template_revisions",
        "template_comments",
        "discussion_threads",
        "discussion_replies",
        "content_upvotes",
        "moderation_logs",
    }
    assert set(Base.metadata.tables.keys()) == expected_44_tables
    assert len(Base.metadata.tables) == 44

    tpl_tbl = CodeTemplate.__table__
    assert tpl_tbl.primary_key.name == "pk_code_templates"
    assert {c.name for c in tpl_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_code_templates_language_valid",
        "ck_code_templates_visibility_valid",
    }
    assert {fk.name: fk.ondelete for fk in tpl_tbl.foreign_key_constraints} == {
        "fk_code_templates_org_id_organizations": "RESTRICT",
        "fk_code_templates_author_id_users": "RESTRICT",
        "fk_code_templates_verified_by_users": "RESTRICT",
        "fk_code_templates_deleted_by_users": "RESTRICT",
    }
    assert {ix.name for ix in tpl_tbl.indexes} == {
        "ix_code_templates_org_filter",
        "ix_code_templates_org_author",
        "ft_code_templates_search",
    }
    ft_tpl_idx = next(ix for ix in tpl_tbl.indexes if ix.name == "ft_code_templates_search")
    assert [col.name for col in ft_tpl_idx.columns] == ["title", "notes", "free_tags_text"]
    assert "code" not in [col.name for col in ft_tpl_idx.columns]

    tpl_tags_tbl = CodeTemplateTopicTag.__table__
    assert tpl_tags_tbl.primary_key.name == "pk_code_template_topic_tags"
    assert [col.name for col in tpl_tags_tbl.primary_key.columns] == ["template_id", "tag_id"]
    assert {fk.name: fk.ondelete for fk in tpl_tags_tbl.foreign_key_constraints} == {
        "fk_code_template_topic_tags_template_id_code_templates": "CASCADE",
        "fk_code_template_topic_tags_tag_id_topic_tags": "CASCADE",
    }
    assert {ix.name for ix in tpl_tags_tbl.indexes} == {
        "ix_code_template_topic_tags_tag_template",
    }

    rev_tbl = CodeTemplateRevision.__table__
    assert rev_tbl.primary_key.name == "pk_code_template_revisions"
    assert {c.name for c in rev_tbl.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_code_template_revisions_template_rev",
    }
    assert {fk.name: fk.ondelete for fk in rev_tbl.foreign_key_constraints} == {
        "fk_code_template_revisions_org_id_organizations": "RESTRICT",
        "fk_code_template_revisions_template_id_code_templates": "CASCADE",
        "fk_code_template_revisions_editor_id_users": "RESTRICT",
    }

    cmt_tbl = TemplateComment.__table__
    assert cmt_tbl.primary_key.name == "pk_template_comments"
    assert {fk.name: fk.ondelete for fk in cmt_tbl.foreign_key_constraints} == {
        "fk_template_comments_org_id_organizations": "RESTRICT",
        "fk_template_comments_template_id_code_templates": "RESTRICT",
        "fk_template_comments_author_id_users": "RESTRICT",
        "fk_template_comments_root_comment_id_template_comments": "RESTRICT",
        "fk_template_comments_reply_to_user_id_users": "RESTRICT",
        "fk_template_comments_deleted_by_users": "RESTRICT",
    }
    assert {ix.name for ix in cmt_tbl.indexes} == {
        "ix_template_comments_template_root_created",
        "ix_template_comments_org_author",
    }

    thr_tbl = DiscussionThread.__table__
    assert thr_tbl.primary_key.name == "pk_discussion_threads"
    assert {c.name for c in thr_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_discussion_threads_scope_valid",
        "ck_discussion_threads_category_valid",
        "ck_discussion_threads_scope_problem_consistency",
    }
    assert {fk.name: fk.ondelete for fk in thr_tbl.foreign_key_constraints} == {
        "fk_discussion_threads_org_id_organizations": "RESTRICT",
        "fk_discussion_threads_problem_id_problems": "RESTRICT",
        "fk_discussion_threads_class_id_classes": "RESTRICT",
        "fk_discussion_threads_author_id_users": "RESTRICT",
        "fk_discussion_threads_deleted_by_users": "RESTRICT",
        "fk_discussion_threads_accepted_reply_id_discussion_replies": "SET NULL",
    }
    assert {ix.name for ix in thr_tbl.indexes} == {
        "ix_discussion_threads_org_problem_feed",
        "ix_discussion_threads_org_forum_feed",
        "ix_discussion_threads_org_author",
        "ft_discussion_threads_search",
    }
    ft_thr_idx = next(ix for ix in thr_tbl.indexes if ix.name == "ft_discussion_threads_search")
    assert [col.name for col in ft_thr_idx.columns] == ["title", "content"]

    rep_tbl_disc = DiscussionReply.__table__
    assert rep_tbl_disc.primary_key.name == "pk_discussion_replies"
    assert {fk.name: fk.ondelete for fk in rep_tbl_disc.foreign_key_constraints} == {
        "fk_discussion_replies_org_id_organizations": "RESTRICT",
        "fk_discussion_replies_thread_id_discussion_threads": "RESTRICT",
        "fk_discussion_replies_author_id_users": "RESTRICT",
        "fk_discussion_replies_root_reply_id_discussion_replies": "RESTRICT",
        "fk_discussion_replies_reply_to_user_id_users": "RESTRICT",
        "fk_discussion_replies_deleted_by_users": "RESTRICT",
    }
    assert {ix.name for ix in rep_tbl_disc.indexes} == {
        "ix_discussion_replies_thread_root_created",
        "ix_discussion_replies_org_author",
    }

    upv_tbl = ContentUpvote.__table__
    assert upv_tbl.primary_key.name == "pk_content_upvotes"
    assert [col.name for col in upv_tbl.primary_key.columns] == ["target_type", "target_id", "user_id"]
    assert {c.name for c in upv_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_content_upvotes_target_type_valid",
    }
    assert {fk.name: fk.ondelete for fk in upv_tbl.foreign_key_constraints} == {
        "fk_content_upvotes_user_id_users": "CASCADE",
        "fk_content_upvotes_org_id_organizations": "RESTRICT",
    }
    assert {ix.name for ix in upv_tbl.indexes} == {
        "ix_content_upvotes_org_user_type",
    }

    mod_tbl = ModerationLog.__table__
    assert mod_tbl.primary_key.name == "pk_moderation_logs"
    assert {c.name for c in mod_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_moderation_logs_target_type_valid",
        "ck_moderation_logs_action_valid",
    }
    assert {fk.name: fk.ondelete for fk in mod_tbl.foreign_key_constraints} == {
        "fk_moderation_logs_org_id_organizations": "RESTRICT",
        "fk_moderation_logs_actor_user_id_users": "RESTRICT",
    }
    assert {ix.name for ix in mod_tbl.indexes} == {
        "ix_moderation_logs_org_created",
        "ix_moderation_logs_target",
    }

    ls_tbl = LiveSession.__table__
    assert ls_tbl.primary_key.name == "pk_live_sessions"
    assert ls_tbl.columns["active_flag"].computed is not None
    assert ls_tbl.columns["active_flag"].nullable is True
    assert {c.name for c in ls_tbl.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_live_sessions_public_id",
        "uq_live_sessions_class_active",
    }
    assert {c.name for c in ls_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_live_sessions_status_valid",
        "ck_live_sessions_end_reason_valid",
    }
    assert {fk.name: fk.ondelete for fk in ls_tbl.foreign_key_constraints} == {
        "fk_live_sessions_org_id_organizations": "RESTRICT",
        "fk_live_sessions_class_id_classes": "RESTRICT",
        "fk_live_sessions_started_by_users": "RESTRICT",
        "fk_live_sessions_ended_by_users": "RESTRICT",
    }
    assert {ix.name for ix in ls_tbl.indexes} == {
        "ix_live_sessions_org_status_started",
        "ix_live_sessions_status_started",
    }

    wb_tbl = LiveWhiteboardSnapshot.__table__
    assert wb_tbl.primary_key.name == "pk_live_whiteboard_snapshots"
    assert wb_tbl.columns["scene_json"].type.compile(dialect=mysql_dialect.dialect()) == "LONGTEXT"
    assert {c.name for c in wb_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_live_whiteboard_snapshots_type_valid",
        "ck_live_whiteboard_snapshots_page_count",
    }
    assert {fk.name: fk.ondelete for fk in wb_tbl.foreign_key_constraints} == {
        "fk_live_whiteboard_snapshots_org_id_organizations": "RESTRICT",
        "fk_live_whiteboard_snapshots_live_session_id_live_sessions": "CASCADE",
        "fk_live_whiteboard_snapshots_class_id_classes": "RESTRICT",
        "fk_live_whiteboard_snapshots_created_by_users": "RESTRICT",
        "fk_live_whiteboard_snapshots_preview_asset_id_media_assets": "SET NULL",
    }
    assert {ix.name for ix in wb_tbl.indexes} == {
        "ix_live_wb_snapshots_org_class_created",
        "ix_live_wb_snapshots_expires_at",
    }

    contest_tbl = Contest.__table__
    assert contest_tbl.primary_key.name == "pk_contests"
    assert contest_tbl.columns["org_id"].nullable is False
    assert contest_tbl.columns["start_at"].nullable is False
    assert contest_tbl.columns["end_at"].nullable is False
    assert contest_tbl.columns["announcements_json"].nullable is False
    assert {c.name for c in contest_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_contests_scoring_mode_valid",
        "ck_contests_enrollment_mode_valid",
        "ck_contests_status_valid",
        "ck_contests_time_window_valid",
        "ck_contests_exam_mode_enrollment_valid",
    }
    assert {fk.name: fk.ondelete for fk in contest_tbl.foreign_key_constraints} == {
        "fk_contests_org_id_organizations": "RESTRICT",
        "fk_contests_created_by_users": "RESTRICT",
    }
    assert {ix.name for ix in contest_tbl.indexes} == {
        "ix_contests_org_id_start_at",
        "ix_contests_org_id_status_end_at",
        "ix_contests_status_start_at_end_at",
    }

    ctc_tbl = ContestTargetClass.__table__
    assert ctc_tbl.primary_key.name == "pk_contest_target_classes"
    assert [col.name for col in ctc_tbl.primary_key.columns] == ["contest_id", "class_id"]
    assert {fk.name: fk.ondelete for fk in ctc_tbl.foreign_key_constraints} == {
        "fk_contest_target_classes_contest_id_contests": "CASCADE",
        "fk_contest_target_classes_class_id_classes": "RESTRICT",
        "fk_contest_target_classes_org_id_organizations": "RESTRICT",
    }
    assert {ix.name for ix in ctc_tbl.indexes} == {
        "ix_contest_target_classes_class_id_contest_id",
    }

    cp_tbl = ContestProblem.__table__
    assert cp_tbl.primary_key.name == "pk_contest_problems"
    assert cp_tbl.columns["pinned_bundle_id"].nullable is True
    assert cp_tbl.columns["pinned_bundle_version"].nullable is True
    assert cp_tbl.columns["pinned_time_limit_ms"].nullable is True
    assert cp_tbl.columns["pinned_memory_limit_kb"].nullable is True
    assert cp_tbl.columns["pinned_at"].nullable is True
    assert {c.name for c in cp_tbl.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_contest_problems_contest_id_problem_id",
        "uq_contest_problems_contest_id_label",
    }
    assert {fk.name: fk.ondelete for fk in cp_tbl.foreign_key_constraints} == {
        "fk_contest_problems_contest_id_contests": "CASCADE",
        "fk_contest_problems_problem_id_problems": "RESTRICT",
        "fk_contest_problems_org_id_organizations": "RESTRICT",
    }
    assert {ix.name for ix in cp_tbl.indexes} == {
        "ix_contest_problems_contest_id_sort_order",
        "ix_contest_problems_problem_id_contest_id",
        "ix_contest_problems_pinned_bundle_id_pinned_bundle_version",
    }

    part_tbl = ContestParticipant.__table__
    assert part_tbl.primary_key.name == "pk_contest_participants"
    assert part_tbl.columns["org_id"].nullable is False
    assert part_tbl.columns["problem_states_json"].nullable is False
    assert part_tbl.columns["proctor_alerts_json"].nullable is False
    assert {c.name for c in part_tbl.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_contest_participants_contest_id_user_id",
    }
    assert {c.name for c in part_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_contest_participants_enrolled_via_valid",
        "ck_contest_participants_participation_status_valid",
    }
    assert {fk.name: fk.ondelete for fk in part_tbl.foreign_key_constraints} == {
        "fk_contest_participants_contest_id_contests": "CASCADE",
        "fk_contest_participants_org_id_organizations": "RESTRICT",
        "fk_contest_participants_user_id_users": "RESTRICT",
    }
    assert {ix.name for ix in part_tbl.indexes} == {
        "ix_contest_participants_contest_id_score_penalty",
        "ix_contest_participants_user_id_finalized_at",
        "ix_contest_participants_org_id_user_id",
    }

    asgn_tbl = Assignment.__table__
    assert asgn_tbl.primary_key.name == "pk_assignments"
    assert asgn_tbl.columns["org_id"].nullable is False
    assert asgn_tbl.columns["published_at"].nullable is True
    assert asgn_tbl.columns["due_at"].nullable is True
    assert asgn_tbl.columns["hard_deadline"].nullable is False
    assert {c.name for c in asgn_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_assignments_status_valid"
    }
    assert {fk.name for fk in asgn_tbl.foreign_key_constraints} == {
        "fk_assignments_org_id_organizations",
        "fk_assignments_created_by_users",
    }
    for fk in asgn_tbl.foreign_key_constraints:
        assert fk.ondelete == "RESTRICT"
    assert {ix.name for ix in asgn_tbl.indexes} == {
        "ix_assignments_org_id_status_due_at",
        "ix_assignments_org_id_created_at",
    }

    ap_tbl = AssignmentProblem.__table__
    assert ap_tbl.primary_key.name == "pk_assignment_problems"
    assert [col.name for col in ap_tbl.primary_key.columns] == ["assignment_id", "problem_id"]
    ap_fks = {fk.name: fk.ondelete for fk in ap_tbl.foreign_key_constraints}
    assert ap_fks == {
        "fk_assignment_problems_assignment_id_assignments": "CASCADE",
        "fk_assignment_problems_problem_id_problems": "RESTRICT",
    }
    assert {ix.name for ix in ap_tbl.indexes} == {
        "ix_assignment_problems_assignment_id_sort_order",
        "ix_assignment_problems_problem_id_assignment_id",
    }

    at_tbl = AssignmentTarget.__table__
    assert at_tbl.primary_key.name == "pk_assignment_targets"
    assert at_tbl.columns["org_id"].nullable is False
    assert at_tbl.columns["class_id"].nullable is True
    assert at_tbl.columns["student_id"].nullable is True
    assert at_tbl.columns["target_ref_id"].computed is not None
    assert at_tbl.columns["target_ref_id"].nullable is False
    assert {c.name for c in at_tbl.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_assignment_targets_assignment_id_target_type_target_ref_id"
    }
    assert {c.name for c in at_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_assignment_targets_target_type_valid",
        "ck_assignment_targets_target_exclusivity",
    }
    at_fks = {fk.name: fk.ondelete for fk in at_tbl.foreign_key_constraints}
    assert at_fks == {
        "fk_assignment_targets_assignment_id_assignments": "CASCADE",
        "fk_assignment_targets_org_id_organizations": "RESTRICT",
        "fk_assignment_targets_class_id_classes": "RESTRICT",
        "fk_assignment_targets_student_id_users": "RESTRICT",
    }
    assert {ix.name for ix in at_tbl.indexes} == {
        "ix_assignment_targets_class_id_assignment_id",
        "ix_assignment_targets_student_id_assignment_id",
    }

    promo_tbl = PromotionRequest.__table__
    assert promo_tbl.primary_key.name == "pk_promotion_requests"
    assert promo_tbl.columns["pending_flag"].computed is not None
    assert promo_tbl.columns["pending_flag"].nullable is True
    assert {c.name for c in promo_tbl.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_promotion_requests_problem_id_pending_flag"
    }
    assert {c.name for c in promo_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_promotion_requests_status_valid"
    }
    assert {fk.name for fk in promo_tbl.foreign_key_constraints} == {
        "fk_promotion_requests_problem_id_problems",
        "fk_promotion_requests_origin_org_id_organizations",
        "fk_promotion_requests_requested_by_users",
        "fk_promotion_requests_reviewed_by_users",
    }
    for fk in promo_tbl.foreign_key_constraints:
        assert fk.ondelete == "RESTRICT"
    assert {ix.name for ix in promo_tbl.indexes} == {
        "ix_promotion_requests_status_created_at",
        "ix_promotion_requests_origin_org_id_status_created_at",
    }

    prop_tbl = ProblemEditProposal.__table__
    assert prop_tbl.primary_key.name == "pk_problem_edit_proposals"
    assert {c.name for c in prop_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_problem_edit_proposals_status_valid",
        "ck_problem_edit_proposals_proposal_type_valid",
    }
    assert {fk.name for fk in prop_tbl.foreign_key_constraints} == {
        "fk_problem_edit_proposals_problem_id_problems",
        "fk_problem_edit_proposals_origin_org_id_organizations",
        "fk_problem_edit_proposals_proposed_by_users",
        "fk_problem_edit_proposals_reviewed_by_users",
    }
    for fk in prop_tbl.foreign_key_constraints:
        assert fk.ondelete == "RESTRICT"
    assert {ix.name for ix in prop_tbl.indexes} == {
        "ix_problem_edit_proposals_status_created_at",
        "ix_problem_edit_proposals_problem_id_status",
        "ix_problem_edit_proposals_origin_org_id_created_at",
    }

    rep_tbl = DataIssueReport.__table__
    assert rep_tbl.primary_key.name == "pk_data_issue_reports"
    assert rep_tbl.columns["reporter_org_id"].nullable is True
    assert {c.name for c in rep_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_data_issue_reports_reason_category_valid",
        "ck_data_issue_reports_status_valid",
    }
    assert {fk.name for fk in rep_tbl.foreign_key_constraints} == {
        "fk_data_issue_reports_problem_id_problems",
        "fk_data_issue_reports_test_bundle_id_test_bundles",
        "fk_data_issue_reports_submission_id_submissions",
        "fk_data_issue_reports_reporter_user_id_users",
        "fk_data_issue_reports_reporter_org_id_organizations",
        "fk_data_issue_reports_resolved_by_users",
    }
    for fk in rep_tbl.foreign_key_constraints:
        assert fk.ondelete == "RESTRICT"
    assert {ix.name for ix in rep_tbl.indexes} == {
        "ix_data_issue_reports_problem_bundle_status_reporter",
        "ix_data_issue_reports_status_created_at",
        "ix_data_issue_reports_reporter_org_id_status",
    }

    audit_tbl = AuditLog.__table__
    assert audit_tbl.primary_key.name == "pk_audit_logs"
    assert audit_tbl.columns["acting_org_id"].nullable is True
    assert audit_tbl.columns["target_type"].nullable is True
    assert audit_tbl.columns["target_id"].nullable is True
    assert audit_tbl.columns["ip_address"].nullable is True
    assert audit_tbl.columns["user_agent"].nullable is True
    assert {fk.name for fk in audit_tbl.foreign_key_constraints} == {
        "fk_audit_logs_actor_user_id_users",
        "fk_audit_logs_acting_org_id_organizations",
    }
    for fk in audit_tbl.foreign_key_constraints:
        assert fk.ondelete == "RESTRICT"
    assert {ix.name for ix in audit_tbl.indexes} == {
        "ix_audit_logs_acting_org_id_created_at",
        "ix_audit_logs_actor_user_id_created_at",
        "ix_audit_logs_action_created_at",
        "ix_audit_logs_target_type_target_id",
    }

    exports_tbl = OrgExport.__table__
    assert exports_tbl.primary_key.name == "pk_org_exports"
    assert exports_tbl.columns["file_rel_path"].nullable is True
    assert exports_tbl.columns["size_bytes"].nullable is True
    assert exports_tbl.columns["sha256"].nullable is True
    assert exports_tbl.columns["expires_at"].nullable is True
    assert {c.name for c in exports_tbl.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_org_exports_public_id"
    }
    assert {c.name for c in exports_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_org_exports_status_valid"
    }
    assert {fk.name for fk in exports_tbl.foreign_key_constraints} == {
        "fk_org_exports_org_id_organizations",
        "fk_org_exports_requested_by_users",
    }
    for fk in exports_tbl.foreign_key_constraints:
        assert fk.ondelete == "RESTRICT"
    assert {ix.name for ix in exports_tbl.indexes} == {
        "ix_org_exports_org_id_created_at",
        "ix_org_exports_status_expires_at",
    }

    gen_jobs = TestcaseGenJob.__table__
    assert gen_jobs.primary_key.name == "pk_testcase_gen_jobs"
    assert gen_jobs.columns["org_id"].nullable is True
    assert gen_jobs.columns["judge_batch_job_id"].nullable is True
    assert gen_jobs.columns["result_bundle_id"].nullable is True
    assert {c.name for c in gen_jobs.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_testcase_gen_jobs_job_uuid"
    }
    assert {c.name for c in gen_jobs.constraints if isinstance(c, CheckConstraint)} == {
        "ck_testcase_gen_jobs_mode_valid",
        "ck_testcase_gen_jobs_status_valid",
    }
    assert {fk.name for fk in gen_jobs.foreign_key_constraints} == {
        "fk_testcase_gen_jobs_problem_id_problems",
        "fk_testcase_gen_jobs_org_id_organizations",
        "fk_testcase_gen_jobs_triggered_by_users",
        "fk_testcase_gen_jobs_result_bundle_id_test_bundles",
    }
    for fk in gen_jobs.foreign_key_constraints:
        assert fk.ondelete == "RESTRICT"
    assert {ix.name for ix in gen_jobs.indexes} == {
        "ix_testcase_gen_jobs_status_created_at",
        "ix_testcase_gen_jobs_org_id_status",
        "ix_testcase_gen_jobs_problem_id_created_at",
    }

    tokens = ImportApiToken.__table__
    assert tokens.primary_key.name == "pk_import_api_tokens"
    assert tokens.columns["org_id"].nullable is True
    assert tokens.columns["expires_at"].nullable is True
    assert tokens.columns["last_used_at"].nullable is True
    assert tokens.columns["revoked_at"].nullable is True
    assert tokens.columns["revoked_by"].nullable is True
    assert {c.name for c in tokens.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_import_api_tokens_token_hash"
    }
    assert {c.name for c in tokens.constraints if isinstance(c, CheckConstraint)} == {
        "ck_import_api_tokens_scope_valid",
        "ck_import_api_tokens_default_visibility_valid",
    }
    assert {fk.name for fk in tokens.foreign_key_constraints} == {
        "fk_import_api_tokens_org_id_organizations",
        "fk_import_api_tokens_created_by_users",
        "fk_import_api_tokens_revoked_by_users",
    }
    for fk in tokens.foreign_key_constraints:
        assert fk.ondelete == "RESTRICT"
    assert {ix.name for ix in tokens.indexes} == {
        "ix_import_api_tokens_org_id_revoked_at",
        "ix_import_api_tokens_created_by",
    }

    subs = Submission.__table__
    details = SubmissionDetail.__table__
    status_tbl = UserProblemStatus.__table__

    assert subs.primary_key.name == "pk_submissions"
    assert subs.columns["org_id"].nullable is True
    assert subs.columns["context_type"].nullable is False
    assert subs.columns["context_id"].nullable is True
    assert subs.columns["judge_job_id"].nullable is False
    assert {c.name for c in subs.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_submissions_judge_job_id"
    }
    assert {c.name for c in subs.constraints if isinstance(c, CheckConstraint)} == {
        "ck_submissions_context_type_valid",
        "ck_submissions_language_valid",
        "ck_submissions_status_valid",
        "ck_submissions_verdict_valid",
    }
    assert {ix.name for ix in subs.indexes} == {
        "ix_submissions_org_id_created_at",
        "ix_submissions_context_problem_user_created",
        "ix_submissions_user_id_problem_id_verdict_created_at",
        "ix_submissions_org_id_user_id_created_at",
    }
    for fk in subs.foreign_key_constraints:
        assert fk.ondelete == "RESTRICT"

    assert details.primary_key.name == "pk_submission_details"
    assert [col.name for col in details.primary_key.columns] == ["submission_id"]
    detail_fk = next(iter(details.foreign_key_constraints))
    assert detail_fk.name == "fk_submission_details_submission_id_submissions"
    assert detail_fk.ondelete == "RESTRICT"

    assert status_tbl.primary_key.name == "pk_user_problem_status"
    assert [col.name for col in status_tbl.primary_key.columns] == ["user_id", "problem_id"]
    assert {c.name for c in status_tbl.constraints if isinstance(c, CheckConstraint)} == {
        "ck_user_problem_status_status_valid"
    }
    assert {ix.name for ix in status_tbl.indexes} == {
        "ix_user_problem_status_org_id_user_id_status"
    }
    for fk in status_tbl.foreign_key_constraints:
        assert fk.ondelete == "RESTRICT"

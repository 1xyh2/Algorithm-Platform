import hashlib
import io
import json
import zipfile
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.db import Base
from app.models.classroom import Classroom
from app.models.community import (
    CodeTemplate, CodeTemplateRevision, CodeTemplateTopicTag, DiscussionReply,
    DiscussionThread, ModerationLog, TemplateComment,
)
from app.models.live_session import LiveSession
from app.models.org_user import Organization, User
from app.models.problem import Problem, TopicTag
from app.modules.importer.service import parse_import_zip_bytes
from app.modules.org_exports.builder import build_org_export_zip_atomic


def test_phase3_zip_members_are_org_scoped_and_match_manifest(tmp_path: Path) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for slug in ("local", "foreign"):
            org = Organization(name=slug, slug=slug)
            db.add(org)
            db.flush()
            teacher = User(org_id=org.id, username=slug, display_name=slug, role="teacher",
                           password_hash="sensitive-password-hash")
            classroom = Classroom(org_id=org.id, name=slug)
            db.add_all([teacher, classroom])
            db.flush()
            template = CodeTemplate(org_id=org.id, author_id=teacher.id, title=slug,
                                    language="python3", code=f"print('{slug}')")
            thread = DiscussionThread(org_id=org.id, scope_type="org_forum", category="qa",
                                      author_id=teacher.id, title=slug, content=f"{slug} question")
            live = LiveSession(org_id=org.id, public_id=str(uuid4()), class_id=classroom.id,
                               started_by=teacher.id, title=slug)
            tag = TopicTag(slug=slug, name=slug)
            db.add_all([template, thread, live, tag])
            db.flush()
            db.add_all([
                CodeTemplateTopicTag(template_id=template.id, tag_id=tag.id),
                ModerationLog(org_id=org.id, actor_user_id=teacher.id, action="pin_thread",
                              target_type="discussion_thread", target_id=thread.id, reason=slug,
                              metadata_json={"token": "sensitive-internal-token"}),
            ])
            if slug == "local":
                export_org = org
                template_id, thread_id, tag_id = template.id, thread.id, tag.id

            # Exercise child ownership even when a foreign row references a local parent.
            db.add_all([
                DiscussionReply(org_id=org.id, thread_id=thread_id, author_id=teacher.id,
                                content=f"{slug} reply"),
                TemplateComment(org_id=org.id, template_id=template_id, author_id=teacher.id,
                                content=f"{slug} comment"),
                CodeTemplateRevision(org_id=org.id, template_id=template_id,
                                     revision_no=1 if slug == "local" else 2, editor_id=teacher.id,
                                     title=slug, language="python3", code=f"{slug} revision"),
            ])
        db.commit()
        built = build_org_export_zip_atomic(
            db, org=export_org, public_id="phase3-export", exports_dir=tmp_path,
            assets_dir=tmp_path / "assets", testcases_dir=tmp_path / "testcases",
        )
        with zipfile.ZipFile(tmp_path / built.file_rel_path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            files = {f["path"]: f for f in manifest["files"]}
            assert set(files) == set(archive.namelist()) - {"manifest.json"}
            assert manifest["counts"] == built.counts
            for name in ("code_templates", "discussions", "moderation_logs", "live_sessions"):
                path = f"{name}.json"
                data = archive.read(path)
                assert files[path]["size_bytes"] == len(data)
                assert files[path]["sha256"] == hashlib.sha256(data).hexdigest()
                rows = json.loads(data)
                assert manifest["counts"][name] == len(rows) == 1
                assert rows[0]["org_id"] == export_org.id
            for member in archive.namelist():
                data = archive.read(member)
                assert b"foreign" not in data
                assert b"sensitive-" not in data

            template, = json.loads(archive.read("code_templates.json"))
            assert template["code"] == "print('local')"
            assert template["topic_tag_ids"] == [tag_id]
            assert [r["code"] for r in template["revisions"]] == ["local revision"]
            assert [c["content"] for c in template["comments"]] == ["local comment"]
            thread, = json.loads(archive.read("discussions.json"))
            assert thread["content"] == "local question"
            assert [r["content"] for r in thread["replies"]] == ["local reply"]
            log, = json.loads(archive.read("moderation_logs.json"))
            assert (log["action"], log["target_id"]) == ("pin_thread", thread_id)
            live, = json.loads(archive.read("live_sessions.json"))
            assert (live["title"], live["status"]) == ("local", "active")


def test_template_bytes_count_toward_standalone_problem_volume(tmp_path: Path) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        org = Organization(name="Volume", slug="volume")
        db.add(org)
        db.flush()
        author = User(org_id=org.id, username="author", display_name="Author",
                      password_hash="hash", role="teacher")
        db.add(author)
        db.flush()
        db.add(Problem(problem_code="VOL1", origin_org_id=org.id, visibility="org_only",
                       status="published", difficulty="easy", created_by=author.id))
        db.commit()
        options = dict(org=org, exports_dir=tmp_path, assets_dir=tmp_path / "assets",
                       testcases_dir=tmp_path / "testcases", max_volume_archive_bytes=16_384)
        small = build_org_export_zip_atomic(db, public_id="small", **options)
        with zipfile.ZipFile(tmp_path / small.file_rel_path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["problem_import_volumes"] == ["problems/"]
            for name in ("code_templates", "discussions", "moderation_logs", "live_sessions"):
                assert manifest["counts"][name] == 0
                assert json.loads(archive.read(f"{name}.json")) == []

        code = "\n".join(hashlib.sha256(str(n).encode()).hexdigest() for n in range(1024))
        db.add(CodeTemplate(org_id=org.id, author_id=author.id, title="Large template",
                            language="python3", code=code))
        db.commit()
        large = build_org_export_zip_atomic(db, public_id="large", **options)
        with zipfile.ZipFile(tmp_path / large.file_rel_path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["problem_import_volumes"] == ["problems/volumes/problems_part_001.zip"]
            volume = archive.read(manifest["problem_import_volumes"][0])
            assert len(volume) <= options["max_volume_archive_bytes"]
            with zipfile.ZipFile(io.BytesIO(volume)) as problem_zip:
                assert problem_zip.namelist() == ["problems.json"]
            assert parse_import_zip_bytes(volume).raw_items[0]["external_id"] == "VOL1"

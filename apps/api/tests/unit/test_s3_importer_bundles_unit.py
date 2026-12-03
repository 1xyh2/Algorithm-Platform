from __future__ import annotations

import hashlib
import io
import json
import stat
import struct
import zipfile
import zlib
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.models import Base, MediaAsset, Organization, Problem, TopicTag, User
from app.modules.auth.errors import ApiError
from app.modules.auth.passwords import hash_password
from app.modules.auth.types import AuthContext
from app.modules.importer.bundles import (
    BundleValidationError,
    build_validated_bundle_from_files,
    build_validated_bundle_from_zip,
    create_test_bundle_for_problem,
    materialize_test_bundle_atomic,
)
from app.modules.importer.service import (
    ImportEnvelopeError,
    ImportItemValidationError,
    TopicTagResolver,
    execute_problem_import,
    parse_import_item,
    parse_import_json_bytes,
    parse_import_zip_bytes,
)
from app.modules.importer.zip_safety import ZipLimits, ZipSafetyError, extract_zip_entries_safely
from app.modules.problems.asset_storage import AssetStorage
from app.modules.problems.limits import (
    SUPPORTED_LANGUAGES,
    compute_all_effective_limits,
    compute_effective_limits,
)
from app.modules.problems.service import verify_active_test_bundle_for_publish


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_symlink_zip(link_name: str, target: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo(link_name)
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, target.encode("utf-8"))
    return buf.getvalue()


def _make_minimal_png() -> bytes:
    def chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
    raw = b"".join(b"\x00" + (b"\x25\x63\xeb" * 2) for _ in range(2))
    idat = chunk(b"IDAT", zlib.compress(raw))
    iend = chunk(b"IEND", b"")
    return sig + ihdr + idat + iend


def _sample_import_item(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "source_platform": "codeforces",
        "external_id": "1000A",
        "title": "A+B Sum",
        "time_limit_ms": 1000,
        "memory_limit_kb": 262144,
        "difficulty": "easy",
        "statement": {
            "description": "Compute $a + b$.",
            "input_format": "Two integers $a, b$.",
            "output_format": "One integer $a + b$.",
            "constraints_and_hints": "$|a|, |b| \\le 10^9$.",
        },
        "samples": [{"input": "1 2\n", "output": "3\n"}],
    }
    base.update(overrides)
    return base


def test_language_limit_multipliers_strict_mode_and_overrides_matrix() -> None:
    expected_defaults = {
        "cpp17": (1000, 262144),
        "cpp20": (1000, 262144),
        "go": (1500, 262144),
        "java21": (2000, 393216),
        "python3": (3000, 393216),
    }
    all_default = compute_all_effective_limits(time_limit_ms=1000, memory_limit_kb=262144)
    for lang, (exp_t, exp_m) in expected_defaults.items():
        eff = compute_effective_limits(
            time_limit_ms=1000,
            memory_limit_kb=262144,
            language=lang,
            strict_limits=False,
        )
        assert (eff.time_limit_ms, eff.memory_limit_kb) == (exp_t, exp_m)
        assert all_default[lang] == {"time_limit_ms": exp_t, "memory_limit_kb": exp_m}

    overrides = {
        "cpp17": {"time_limit_ms": 1200},
        "go": {"memory_limit_kb": 524288},
        "java21": {"time_limit_ms": 2500, "memory_limit_kb": 655360},
        "python3": {"time_limit_ms": 5000, "memory_limit_kb": 786432},
    }

    for lang in SUPPORTED_LANGUAGES:
        strict_eff = compute_effective_limits(
            time_limit_ms=1000,
            memory_limit_kb=262144,
            language=lang,
            strict_limits=True,
            language_limit_overrides=overrides,
        )
        assert strict_eff.time_limit_ms == 1000
        assert strict_eff.memory_limit_kb == 262144

    non_strict_all = compute_all_effective_limits(
        time_limit_ms=1000,
        memory_limit_kb=262144,
        strict_limits=False,
        language_limit_overrides=overrides,
    )
    assert non_strict_all["cpp17"] == {"time_limit_ms": 1200, "memory_limit_kb": 262144}
    assert non_strict_all["cpp20"] == {"time_limit_ms": 1000, "memory_limit_kb": 262144}
    assert non_strict_all["go"] == {"time_limit_ms": 1500, "memory_limit_kb": 524288}
    assert non_strict_all["java21"] == {"time_limit_ms": 2500, "memory_limit_kb": 655360}
    assert non_strict_all["python3"] == {"time_limit_ms": 5000, "memory_limit_kb": 786432}

    with pytest.raises(ValueError, match="integer"):
        compute_effective_limits(
            time_limit_ms=1000,
            memory_limit_kb=262144,
            language="python3",
            strict_limits=False,
            language_limit_overrides={"python3": {"time_limit_ms": True}},
        )


def test_zip_safety_rejects_traversal_symlinks_and_bombs() -> None:
    limits = ZipLimits(
        max_archive_bytes=1024 * 1024,
        max_file_bytes=4096,
        max_total_uncompressed_bytes=8192,
        max_files=20,
    )

    for bad_name in ("../escape.txt", "cases/../../etc/passwd", "/etc/passwd", "cases\\1.in", "C:evil.txt"):
        raw_zip = _make_zip({bad_name: b"bad"})
        with pytest.raises(ZipSafetyError) as exc_info:
            extract_zip_entries_safely(raw_zip, limits=limits)
        assert exc_info.value.code == "ZIP_SLIP_DETECTED"

    symlink_zip = _make_symlink_zip("cases/1.in", "/etc/passwd")
    with pytest.raises(ZipSafetyError) as exc_info:
        extract_zip_entries_safely(symlink_zip, limits=limits)
    assert exc_info.value.code == "ZIP_SYMLINK_REJECTED"

    bomb_zip = _make_zip({"1.in": b"A" * 5000})
    with pytest.raises(ZipSafetyError) as exc_info:
        extract_zip_entries_safely(bomb_zip, limits=limits)
    assert exc_info.value.code == "ZIP_TOO_LARGE"

    total_bomb_zip = _make_zip({"1.in": b"A" * 3500, "2.in": b"B" * 3500, "3.in": b"C" * 3500})
    with pytest.raises(ZipSafetyError) as exc_info:
        extract_zip_entries_safely(total_bomb_zip, limits=limits)
    assert exc_info.value.code == "ZIP_TOO_LARGE"


def test_bundle_pairing_natural_sort_checker_and_subtask_validation() -> None:
    files = []
    for i in (10, 2, 1):
        files.append((f"{i}.in", f"{i}\n".encode()))
        files.append((f"{i}.out", f"{i * 2}\n".encode()))

    spec = build_validated_bundle_from_files(files, checker_mode="standard")
    assert [c.case_id for c in spec.cases] == ["1", "2", "10"]
    assert spec.checker.to_manifest_dict() == {"mode": "standard"}

    with pytest.raises(BundleValidationError) as exc_unpaired:
        build_validated_bundle_from_files([("1.in", b"1\n"), ("1.out", b"2\n"), ("2.in", b"3\n")])
    assert exc_unpaired.value.code == "UNPAIRED_TESTCASES"

    ft_spec = build_validated_bundle_from_files(
        [("1.in", b"1\n"), ("1.out", b"1.0\n")],
        checker_mode="float_tolerance",
        checker_eps="1e-6",
    )
    assert ft_spec.checker.to_manifest_dict() == {"mode": "float_tolerance", "eps": 1e-6}

    for bad_eps in (None, "0", "-1e-6", "nan", "inf"):
        with pytest.raises(BundleValidationError) as exc_eps:
            build_validated_bundle_from_files(
                [("1.in", b"1\n"), ("1.out", b"1.0\n")],
                checker_mode="float_tolerance",
                checker_eps=bad_eps,
            )
        assert exc_eps.value.code == "INVALID_CHECKER_CONFIG"

    with pytest.raises(BundleValidationError) as exc_spj:
        build_validated_bundle_from_files(
            [("1.in", b"1\n"), ("1.out", b"1\n")],
            checker_mode="custom_spj",
        )
    assert exc_spj.value.code == "INVALID_CHECKER_CONFIG"

    spj_zip = _make_zip(
        {
            "cases/1.in": b"1 2\n",
            "cases/1.out": b"3\n",
            "cases/2.in": b"3 4\n",
            "cases/2.out": b"7\n",
            "spj/checker.cpp": b"int main() { return 0; }\n",
        }
    )
    spj_spec = build_validated_bundle_from_zip(
        spj_zip,
        checker_mode="custom_spj",
        subtasks_raw=[
            {"subtask_id": "st1", "max_score": 40, "cases": ["1"]},
            {"subtask_id": "st2", "max_score": 60, "cases": ["2"]},
        ],
    )
    assert spj_spec.checker.to_manifest_dict() == {
        "mode": "custom_spj",
        "spj_source": "spj/checker.cpp",
    }
    assert [(c.case_id, c.subtask_id) for c in spj_spec.cases] == [("1", "st1"), ("2", "st2")]

    with pytest.raises(BundleValidationError) as exc_bad_sum:
        build_validated_bundle_from_zip(
            spj_zip,
            checker_mode="standard",
            subtasks_raw=[
                {"subtask_id": "st1", "max_score": 30, "cases": ["1"]},
                {"subtask_id": "st2", "max_score": 30, "cases": ["2"]},
            ],
        )
    assert exc_bad_sum.value.code == "INVALID_SUBTASKS"

    with pytest.raises(BundleValidationError) as exc_missing_case:
        build_validated_bundle_from_zip(
            spj_zip,
            checker_mode="standard",
            subtasks_raw=[
                {"subtask_id": "st1", "max_score": 50, "cases": ["1"]},
                {"subtask_id": "st2", "max_score": 50, "cases": ["2", "99"]},
            ],
        )
    assert exc_missing_case.value.code == "INVALID_SUBTASKS"


def test_atomic_materialization_writes_spec1_manifest_and_keeps_v1_immutable(tmp_path: Path) -> None:
    spec_v1 = build_validated_bundle_from_files(
        [("1.in", b"1 2\n"), ("1.out", b"3\n")],
        checker_mode="standard",
    )
    mat_v1 = materialize_test_bundle_atomic(tmp_path, bundle_id="prob-7", version=1, spec=spec_v1)
    v1_manifest_path = tmp_path / "prob-7" / "1" / "manifest.json"
    assert v1_manifest_path.is_file()
    v1_raw_before = v1_manifest_path.read_bytes()
    assert hashlib.sha256(v1_raw_before).hexdigest() == mat_v1.manifest_sha256

    parsed_v1 = json.loads(v1_raw_before.decode("utf-8"))
    assert parsed_v1 == {
        "schema_version": "1.0",
        "checker": {"mode": "standard"},
        "cases": [
            {
                "case_id": "1",
                "input_file": "cases/1.in",
                "output_file": "cases/1.out",
                "input_sha256": hashlib.sha256(b"1 2\n").hexdigest(),
                "output_sha256": hashlib.sha256(b"3\n").hexdigest(),
            }
        ],
    }

    with pytest.raises(BundleValidationError) as exc_dup:
        materialize_test_bundle_atomic(tmp_path, bundle_id="prob-7", version=1, spec=spec_v1)
    assert exc_dup.value.code == "BUNDLE_VERSION_EXISTS"

    spec_v2 = build_validated_bundle_from_files(
        [("1.in", b"10 20\n"), ("1.out", b"30\n"), ("2.in", b"5 6\n"), ("2.out", b"11\n")],
        checker_mode="float_tolerance",
        checker_eps=1e-5,
        subtasks_raw=[
            {"subtask_id": "sub1", "max_score": 40, "cases": ["1"]},
            {"subtask_id": "sub2", "max_score": 60, "cases": ["2"]},
        ],
    )
    mat_v2 = materialize_test_bundle_atomic(tmp_path, bundle_id="prob-7", version=2, spec=spec_v2)
    assert mat_v2.storage_path == "prob-7/2"
    assert v1_manifest_path.read_bytes() == v1_raw_before
    assert (tmp_path / "prob-7" / "1" / "cases" / "1.in").read_bytes() == b"1 2\n"
    assert (tmp_path / "prob-7" / "2" / "cases" / "1.in").read_bytes() == b"10 20\n"
    parsed_v2 = json.loads((tmp_path / "prob-7" / "2" / "manifest.json").read_text("utf-8"))
    assert parsed_v2["checker"] == {"mode": "float_tolerance", "eps": 1e-5}
    assert parsed_v2["subtasks"] == [
        {"subtask_id": "sub1", "max_score": 40.0},
        {"subtask_id": "sub2", "max_score": 60.0},
    ]


def test_problem_importer_schema_validation_and_topic_tag_resolution() -> None:
    single = parse_import_json_bytes(
        json.dumps({"schema_version": "1.0", **_sample_import_item(auto_generate_tests=True)}).encode()
    )
    assert len(single.raw_items) == 1
    parsed = parse_import_item(single.raw_items[0])
    assert parsed.external_id == "1000A"
    assert parsed.auto_generate_tests is True

    with pytest.raises(ImportEnvelopeError) as exc_ver:
        parse_import_json_bytes(json.dumps({"schema_version": "2.0", "problems": [_sample_import_item()]}).encode())
    assert exc_ver.value.code == "UNSUPPORTED_SCHEMA_VERSION"

    with pytest.raises(ImportEnvelopeError) as exc_cap:
        parse_import_json_bytes(
            json.dumps(
                {"schema_version": "1.0", "problems": [_sample_import_item(external_id=f"P{i}") for i in range(101)]}
            ).encode()
        )
    assert exc_cap.value.code == "INVALID_IMPORT_BATCH_SIZE"

    with pytest.raises(ImportItemValidationError):
        parse_import_item(_sample_import_item(source_platform="luogu", external_id=""))

    with pytest.raises(ImportItemValidationError):
        parse_import_item(_sample_import_item(samples=[]))

    local_item = parse_import_item(_sample_import_item(source_platform="local", external_id=None))
    assert local_item.external_id is None

    resolver = TopicTagResolver(
        [
            TopicTag(id=1, slug="segment-tree", name="线段树", aliases_json=["SegTree", "interval-tree"]),
            TopicTag(id=2, slug="shortest-path", name="最短路", aliases_json=["Dijkstra"]),
        ]
    )
    tag_ids, warnings = resolver.resolve(["SegTree", "最短路", "segment-tree", "Unknown-Algo"])
    assert tag_ids == [1, 2]
    assert warnings == ["Unknown topic tag ignored: Unknown-Algo"]


def test_execute_problem_import_partial_success_zip_assets_and_publish_gate(tmp_path: Path) -> None:
    engine = create_engine("sqlite:///:memory:")
    assets_dir = tmp_path / "assets"
    testcases_dir = tmp_path / "testcases"
    storage = AssetStorage(assets_dir)
    png_bytes = _make_minimal_png()

    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            org = Organization(name="Unit Org", slug="unit-org")
            session.add(org)
            session.flush()
            teacher = User(
                org_id=org.id,
                username="unit_teacher",
                display_name="Unit Teacher",
                password_hash=hash_password("UnitPass#2026"),
                role="teacher",
                status="active",
            )
            tag = TopicTag(slug="dp", name="动态规划", aliases_json=["Dynamic Programming"])
            session.add_all([teacher, tag])
            session.commit()

            ctx = AuthContext(
                session_id="unit-sess",
                actor_user=teacher,
                effective_org_id=org.id,
                is_acting_org=False,
            )

            zip_bytes = _make_zip(
                {
                    "problems.json": json.dumps(
                        {
                            "schema_version": "1.0",
                            "problems": [
                                _sample_import_item(
                                    external_id="P100",
                                    title="With Image and Bundle",
                                    topic_tags=["Dynamic Programming", "nonexistent-tag"],
                                    statement={
                                        "description": "See ![diag](assets/P100/fig.png).",
                                        "input_format": "One integer.",
                                        "output_format": "One integer.",
                                        "constraints_and_hints": "$n \\le 10^5$.",
                                    },
                                ),
                                _sample_import_item(
                                    external_id="P101",
                                    title="SVG Should Fail",
                                    statement={
                                        "description": "Bad ![svg](bad.svg).",
                                        "input_format": "x",
                                        "output_format": "y",
                                        "constraints_and_hints": "z",
                                    },
                                ),
                            ],
                        }
                    ).encode("utf-8"),
                    "assets/P100/fig.png": png_bytes,
                    "testcases/P100/1.in": b"1 2\n",
                    "testcases/P100/1.out": b"3\n",
                    "assets/P101/bad.svg": b"<svg><script>alert(1)</script></svg>",
                }
            )
            pkg = parse_import_zip_bytes(zip_bytes)
            report = execute_problem_import(
                session,
                ctx=ctx,
                package=pkg,
                visibility="org_only",
                origin_org_id=org.id,
                on_conflict="skip",
                asset_storage=storage,
                testcases_dir=testcases_dir,
                max_asset_bytes=5 * 1024 * 1024,
                require_org_id=org.id,
            )

            assert report.created == 1
            assert report.failed == 1
            assert report.items[0].status == "created"
            assert report.items[0].has_test_bundle is True
            assert report.items[0].warnings == ["Unknown topic tag ignored: nonexistent-tag"]
            assert report.items[1].status == "failed"
            assert report.items[1].error_code == "INVALID_IMAGE_FORMAT"

            created_prob = session.execute(
                select(Problem).where(Problem.external_id == "P100")
            ).scalar_one()
            assert created_prob.status == "draft"
            assert created_prob.active_test_bundle_id is not None
            assert "/api/v1/assets/" in created_prob.statements[0].description_md
            bundle = verify_active_test_bundle_for_publish(
                session, created_prob, testcases_dir=testcases_dir
            )
            assert bundle.provenance == "imported"

            manifest_file = testcases_dir / bundle.storage_path / "manifest.json"
            manifest_file.unlink()
            with pytest.raises(ApiError) as exc_pub:
                verify_active_test_bundle_for_publish(
                    session, created_prob, testcases_dir=testcases_dir
                )
            assert exc_pub.value.status_code == 422
            assert exc_pub.value.code == "TEST_BUNDLE_REQUIRED"

            v2_spec = build_validated_bundle_from_files([("1.in", b"5\n"), ("1.out", b"5\n")])
            v2_bundle, _ = create_test_bundle_for_problem(
                session,
                problem=created_prob,
                uploaded_by=teacher.id,
                provenance="manual",
                spec=v2_spec,
                testcases_dir=testcases_dir,
                commit=True,
            )
            assert v2_bundle.version == 2
            assert v2_bundle.provenance == "manual"
            assert verify_active_test_bundle_for_publish(
                session, created_prob, testcases_dir=testcases_dir
            ).id == v2_bundle.id
    finally:
        engine.dispose()


def test_publish_gate_verifies_referenced_case_files_checksums_symlinks_and_spj(
    tmp_path: Path,
) -> None:
    engine = create_engine("sqlite:///:memory:")
    testcases_dir = tmp_path / "testcases"
    outside_file = tmp_path / "outside.out"
    outside_file.write_bytes(b"3\n")

    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            org = Organization(name="Gate Org", slug="gate-org")
            session.add(org)
            session.flush()
            teacher = User(
                org_id=org.id,
                username="gate_teacher",
                display_name="Gate Teacher",
                password_hash=hash_password("GatePass#2026"),
                role="teacher",
                status="active",
            )
            session.add(teacher)
            session.flush()
            prob = Problem(
                problem_code="P9001",
                visibility="org_only",
                status="draft",
                origin_org_id=org.id,
                created_by=teacher.id,
                source_platform="local",
                difficulty="medium",
            )
            session.add(prob)
            session.commit()

            spj_zip = _make_zip(
                {
                    "cases/1.in": b"1 2\n",
                    "cases/1.out": b"3\n",
                    "spj/checker.cpp": b"int main() { return 0; }\n",
                }
            )
            spj_spec = build_validated_bundle_from_zip(spj_zip, checker_mode="custom_spj")
            bundle, _ = create_test_bundle_for_problem(
                session,
                problem=prob,
                uploaded_by=teacher.id,
                provenance="manual",
                spec=spj_spec,
                testcases_dir=testcases_dir,
                commit=True,
            )
            bundle_dir = testcases_dir / bundle.storage_path
            manifest_data = json.loads((bundle_dir / "manifest.json").read_text("utf-8"))
            assert manifest_data["checker"]["spj_sha256"] == hashlib.sha256(
                b"int main() { return 0; }\n"
            ).hexdigest()

            assert (
                verify_active_test_bundle_for_publish(
                    session, prob, testcases_dir=testcases_dir
                ).id
                == bundle.id
            )

            out_path = bundle_dir / "cases" / "1.out"
            out_path.write_bytes(b"corrupted\n")
            with pytest.raises(ApiError) as exc_bad_hash:
                verify_active_test_bundle_for_publish(session, prob, testcases_dir=testcases_dir)
            assert exc_bad_hash.value.status_code == 422
            assert exc_bad_hash.value.code == "TEST_BUNDLE_CORRUPT"

            out_path.unlink()
            with pytest.raises(ApiError) as exc_missing_out:
                verify_active_test_bundle_for_publish(session, prob, testcases_dir=testcases_dir)
            assert exc_missing_out.value.status_code == 422
            assert exc_missing_out.value.code == "TEST_BUNDLE_CORRUPT"

            out_path.symlink_to(outside_file)
            with pytest.raises(ApiError) as exc_symlink:
                verify_active_test_bundle_for_publish(session, prob, testcases_dir=testcases_dir)
            assert exc_symlink.value.status_code == 422
            assert exc_symlink.value.code == "TEST_BUNDLE_CORRUPT"

            out_path.unlink()
            out_path.write_bytes(b"3\n")
            assert (
                verify_active_test_bundle_for_publish(
                    session, prob, testcases_dir=testcases_dir
                ).id
                == bundle.id
            )

            spj_path = bundle_dir / "spj" / "checker.cpp"
            spj_path.write_bytes(b"int main() { return 1; }\n")
            with pytest.raises(ApiError) as exc_bad_spj:
                verify_active_test_bundle_for_publish(session, prob, testcases_dir=testcases_dir)
            assert exc_bad_spj.value.status_code == 422
            assert exc_bad_spj.value.code == "TEST_BUNDLE_CORRUPT"

            spj_path.unlink()
            with pytest.raises(ApiError) as exc_missing_spj:
                verify_active_test_bundle_for_publish(session, prob, testcases_dir=testcases_dir)
            assert exc_missing_spj.value.status_code == 422
            assert exc_missing_spj.value.code == "TEST_BUNDLE_CORRUPT"
    finally:
        engine.dispose()


def test_update_statement_preserves_limits_strict_limits_overrides_and_difficulty(
    tmp_path: Path,
) -> None:
    engine = create_engine("sqlite:///:memory:")
    storage = AssetStorage(tmp_path / "assets")
    testcases_dir = tmp_path / "testcases"

    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            org = Organization(name="Upd Org", slug="upd-org")
            session.add(org)
            session.flush()
            teacher = User(
                org_id=org.id,
                username="upd_teacher",
                display_name="Upd Teacher",
                password_hash=hash_password("UpdPass#2026"),
                role="teacher",
                status="active",
            )
            tag_a = TopicTag(slug="dp", name="动态规划", aliases_json=[])
            tag_b = TopicTag(slug="greedy", name="贪心", aliases_json=[])
            session.add_all([teacher, tag_a, tag_b])
            session.commit()

            ctx = AuthContext(
                session_id="upd-sess",
                actor_user=teacher,
                effective_org_id=org.id,
                is_acting_org=False,
            )

            initial_pkg = parse_import_json_bytes(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        **_sample_import_item(
                            external_id="CF999A",
                            title="Original Title",
                            difficulty="easy",
                            time_limit_ms=2500,
                            memory_limit_kb=524288,
                            strict_limits=True,
                            language_limit_overrides={"python3": {"time_limit_ms": 5000}},
                            topic_tags=["dp"],
                            source_url="https://codeforces.com/problemset/problem/999/A",
                        ),
                    }
                ).encode("utf-8")
            )
            r1 = execute_problem_import(
                session,
                ctx=ctx,
                package=initial_pkg,
                visibility="private",
                origin_org_id=org.id,
                on_conflict="skip",
                asset_storage=storage,
                testcases_dir=testcases_dir,
                max_asset_bytes=5 * 1024 * 1024,
                require_org_id=org.id,
            )
            assert r1.created == 1

            reimport_item = _sample_import_item(
                external_id="CF999A",
                title="Revised Title",
                time_limit_ms=1000,
                memory_limit_kb=262144,
                topic_tags=["greedy"],
                source_url="https://codeforces.com/contest/999/problem/A",
                statement={
                    "description": "Revised description.",
                    "input_format": "Revised input.",
                    "output_format": "Revised output.",
                    "constraints_and_hints": "Revised hints.",
                },
                samples=[{"input": "4 5\n", "output": "9\n"}],
            )
            reimport_item.pop("difficulty", None)
            reimport_item.pop("strict_limits", None)
            reimport_item.pop("language_limit_overrides", None)

            r2 = execute_problem_import(
                session,
                ctx=ctx,
                package=parse_import_json_bytes(
                    json.dumps({"schema_version": "1.0", **reimport_item}).encode("utf-8")
                ),
                visibility="org_only",
                origin_org_id=org.id,
                on_conflict="update_statement",
                asset_storage=storage,
                testcases_dir=testcases_dir,
                max_asset_bytes=5 * 1024 * 1024,
                require_org_id=org.id,
            )
            assert r2.updated == 1

            updated = session.execute(
                select(Problem).where(Problem.external_id == "CF999A")
            ).scalar_one()
            assert updated.statements[0].title == "Revised Title"
            assert updated.statements[0].description_md == "Revised description."
            assert updated.source_url == "https://codeforces.com/contest/999/problem/A"
            assert updated.difficulty == "easy"
            assert updated.strict_limits is True
            assert updated.time_limit_ms == 2500
            assert updated.memory_limit_kb == 524288
            assert updated.language_limit_overrides_json == {"python3": {"time_limit_ms": 5000}}
            assert updated.visibility == "private"
            assert [link.tag.slug for link in updated.tag_links] == ["dp"]
    finally:
        engine.dispose()


def test_importer_rewrites_reference_style_markdown_images_and_rejects_svg(
    tmp_path: Path,
) -> None:
    engine = create_engine("sqlite:///:memory:")
    storage = AssetStorage(tmp_path / "assets")
    testcases_dir = tmp_path / "testcases"
    png_bytes = _make_minimal_png()

    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            org = Organization(name="RefImg Org", slug="refimg-org")
            session.add(org)
            session.flush()
            teacher = User(
                org_id=org.id,
                username="ref_teacher",
                display_name="Ref Teacher",
                password_hash=hash_password("RefPass#2026"),
                role="teacher",
                status="active",
            )
            session.add(teacher)
            session.commit()

            ctx = AuthContext(
                session_id="ref-sess",
                actor_user=teacher,
                effective_org_id=org.id,
                is_acting_org=False,
            )

            desc_md = "\n".join(
                [
                    "Inspect ![diagram][fig] and ![second][fig2].",
                    "",
                    "```markdown",
                    "[codefig]: assets/REF100/diagram.png",
                    "```",
                    "",
                    "[fig]: assets/REF100/diagram.png",
                    '[fig2]: <assets/REF100/diagram.png> "Titled Figure"',
                ]
            )
            zip_bytes = _make_zip(
                {
                    "problems.json": json.dumps(
                        {
                            "schema_version": "1.0",
                            "problems": [
                                _sample_import_item(
                                    external_id="REF100",
                                    title="Reference Style Image",
                                    statement={
                                        "description": desc_md,
                                        "input_format": "One integer.",
                                        "output_format": "One integer.",
                                        "constraints_and_hints": "See [hint][fig].\n\n[fig]: assets/REF100/diagram.png",
                                    },
                                ),
                                _sample_import_item(
                                    external_id="REFSVG",
                                    title="Reference Style SVG Rejected",
                                    statement={
                                        "description": "![bad][svg]\n\n[svg]: assets/REFSVG/evil.svg",
                                        "input_format": "x",
                                        "output_format": "y",
                                        "constraints_and_hints": "z",
                                    },
                                ),
                            ],
                        }
                    ).encode("utf-8"),
                    "assets/REF100/diagram.png": png_bytes,
                    "assets/REFSVG/evil.svg": b"<svg><script>alert(1)</script></svg>",
                }
            )
            report = execute_problem_import(
                session,
                ctx=ctx,
                package=parse_import_zip_bytes(zip_bytes),
                visibility="org_only",
                origin_org_id=org.id,
                on_conflict="skip",
                asset_storage=storage,
                testcases_dir=testcases_dir,
                max_asset_bytes=5 * 1024 * 1024,
                require_org_id=org.id,
            )

            assert report.created == 1
            assert report.failed == 1
            assert report.items[0].status == "created"
            assert report.items[1].status == "failed"
            assert report.items[1].error_code == "INVALID_IMAGE_FORMAT"

            prob = session.execute(
                select(Problem).where(Problem.external_id == "REF100")
            ).scalar_one()
            assets = (
                session.execute(select(MediaAsset).where(MediaAsset.problem_id == prob.id))
                .scalars()
                .all()
            )
            assert len(assets) == 1
            assert assets[0].status == "attached"
            expected_url = f"/api/v1/assets/{assets[0].public_id}"

            saved_desc = prob.statements[0].description_md
            assert f"[fig]: {expected_url}" in saved_desc
            assert f'[fig2]: {expected_url} "Titled Figure"' in saved_desc
            assert "[codefig]: assets/REF100/diagram.png" in saved_desc
            assert f"[fig]: {expected_url}" in prob.statements[0].constraints_and_hints_md
    finally:
        engine.dispose()


def test_rewrite_markdown_handles_list_fences_and_blockquote_refs() -> None:
    from app.modules.importer.service import _rewrite_markdown_bundled_assets

    md = (
        "- Step 1:\n"
        "    ```markdown\n"
        "    [code]: assets/diagram.png\n"
        "    ```\n"
        "![fig][fig]\n"
        "[fig]: assets/diagram.png\n"
        "> ![qfig][qfig]\n"
        "> [qfig]: assets/diagram.png\n"
    )
    rewritten = _rewrite_markdown_bundled_assets(
        md,
        external_id="EXT1",
        item_assets={"diagram.png": b"fake"},
        resolve_url=lambda key: f"/api/v1/assets/uuid-{key}",
    )
    assert "    [code]: assets/diagram.png" in rewritten
    assert "[fig]: /api/v1/assets/uuid-diagram.png" in rewritten
    assert "> [qfig]: /api/v1/assets/uuid-diagram.png" in rewritten


def test_markdown_asset_rewriter_closes_list_item_fence_when_list_ends() -> None:
    from app.modules.importer.service import _rewrite_markdown_bundled_assets

    md_inline_list_fence = (
        "- ```python\n"
        "  ![inside_code](assets/diagram.png)\n"
        "![sample](assets/diagram.png)\n"
    )
    rewritten_inline = _rewrite_markdown_bundled_assets(
        md_inline_list_fence,
        external_id="EXT1",
        item_assets={"diagram.png": b"fake"},
        resolve_url=lambda key: f"/api/v1/assets/uuid-{key}",
    )
    assert "  ![inside_code](assets/diagram.png)" in rewritten_inline
    assert "![sample](/api/v1/assets/uuid-diagram.png)" in rewritten_inline

    md_indented_list_fence = (
        "- Example:\n"
        "  ```text\n"
        "  ![still_code](assets/diagram.png)\n"
        "\n"
        "![after_list](assets/diagram.png)\n"
    )
    rewritten_indented = _rewrite_markdown_bundled_assets(
        md_indented_list_fence,
        external_id="EXT1",
        item_assets={"diagram.png": b"fake"},
        resolve_url=lambda key: f"/api/v1/assets/uuid-{key}",
    )
    assert "  ![still_code](assets/diagram.png)" in rewritten_indented
    assert "![after_list](/api/v1/assets/uuid-diagram.png)" in rewritten_indented


def test_publish_gate_rejects_custom_spj_manifest_missing_spj_sha256(tmp_path: Path) -> None:
    from app.modules.auth.errors import ApiError
    from app.models.problem import Problem, TestBundle
    from app.modules.problems.service import verify_active_test_bundle_for_publish

    case_in = b"1 2\n"
    case_out = b"3\n"
    spj_src = b"int main() { return 0; }\n"
    bundle_dir = tmp_path / "B1" / "1"
    (bundle_dir / "cases").mkdir(parents=True)
    (bundle_dir / "spj").mkdir(parents=True)
    (bundle_dir / "cases" / "1.in").write_bytes(case_in)
    (bundle_dir / "cases" / "1.out").write_bytes(case_out)
    (bundle_dir / "spj" / "checker.cpp").write_bytes(spj_src)
    manifest_obj = {
        "schema_version": "1.0",
        "bundle_id": "B1",
        "version": 1,
        "checker": {"mode": "custom_spj", "spj_source": "spj/checker.cpp"},
        "cases": [
            {
                "id": "1",
                "input_file": "cases/1.in",
                "input_sha256": hashlib.sha256(case_in).hexdigest(),
                "output_file": "cases/1.out",
                "output_sha256": hashlib.sha256(case_out).hexdigest(),
            }
        ],
    }
    manifest_bytes = json.dumps(manifest_obj).encode()
    (bundle_dir / "manifest.json").write_bytes(manifest_bytes)
    bundle = TestBundle(
        id=1,
        problem_id=1,
        bundle_id="B1",
        version=1,
        provenance="manual",
        checker_type="custom_spj",
        checker_config_json={"mode": "custom_spj"},
        testcase_count=1,
        total_size_bytes=len(case_in) + len(case_out) + len(spj_src),
        manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        storage_path="B1/1",
        uploaded_by=1,
    )
    problem = Problem(id=1, active_test_bundle_id=1)

    class _FakeDB:
        def get(self, model, pk):
            return bundle if pk == 1 else None

    with pytest.raises(ApiError) as exc_info:
        verify_active_test_bundle_for_publish(_FakeDB(), problem, testcases_dir=tmp_path)  # type: ignore[arg-type]
    assert exc_info.value.status_code == 422
    assert exc_info.value.code == "TEST_BUNDLE_CORRUPT"


def test_markdown_asset_rewriter_preserves_gt_lines_inside_list_fence() -> None:
    from app.modules.importer.service import _rewrite_markdown_bundled_assets

    md = (
        "- ```text\n"
        "  > ![inside_gt](assets/diagram.png)\n"
        "  ```\n"
        "![outside](assets/diagram.png)\n"
    )
    rewritten = _rewrite_markdown_bundled_assets(
        md,
        external_id="EXT1",
        item_assets={"diagram.png": b"fake"},
        resolve_url=lambda key: f"/api/v1/assets/uuid-{key}",
    )
    assert "  > ![inside_gt](assets/diagram.png)" in rewritten
    assert "![outside](/api/v1/assets/uuid-diagram.png)" in rewritten

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.core.config import Settings
from app.core.db import get_db
from app.modules.auth.audit import AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import (
    get_audit_recorder,
    record_super_admin_org_write,
    require_org_scope,
    require_super_admin,
)
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role
from app.modules.importer.bundles import (
    MAX_BUNDLE_FILE_BYTES,
    MAX_BUNDLE_TOTAL_BYTES,
    MAX_SPJ_BYTES,
    BundleValidationError,
    build_validated_bundle_from_files,
    build_validated_bundle_from_zip,
    bundle_to_detail_response,
    create_test_bundle_for_problem,
    list_test_bundles_for_problem,
    raise_api_error_from_bundle_exc,
)
from app.modules.importer.schemas import (
    ImportConflictPolicy,
    ProblemImportReportResponse,
    TestBundleDetailResponse,
    TestBundleListResponse,
)
from app.modules.importer.service import (
    MAX_IMPORT_JSON_BYTES,
    MAX_IMPORT_ZIP_ARCHIVE_BYTES,
    ImportEnvelopeError,
    ParsedImportPackage,
    execute_problem_import,
    parse_import_json_bytes,
    parse_import_zip_bytes,
)
from app.modules.importer.zip_safety import ZipSafetyError
from app.modules.problems.asset_storage import AssetStorage
from app.modules.problems.schemas import ProblemVisibility
from app.modules.problems.service import get_editable_problem_or_404

router = APIRouter(tags=["importer", "test-bundles"])

_READ_CHUNK_BYTES = 64 * 1024


def _get_asset_storage(request: Request) -> AssetStorage:
    storage: AssetStorage | None = getattr(request.app.state, "asset_storage", None)
    if storage is None:
        settings: Settings = request.app.state.settings
        storage = AssetStorage(settings.assets_dir)
        request.app.state.asset_storage = storage
    return storage


async def _read_bounded_bytes(
    upload: StarletteUploadFile,
    max_bytes: int,
    *,
    label: str,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ApiError(
                413,
                "PAYLOAD_TOO_LARGE",
                f"{label} exceeds maximum allowed size of {max_bytes} bytes",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_bool_flag(raw: str | None) -> bool:
    if raw is None:
        return False
    return raw.strip().lower() in ("1", "true", "yes", "on")


async def _parse_bundle_upload(
    *,
    file: UploadFile | None,
    files: list[UploadFile] | None,
    spj_file: UploadFile | None,
    checker_type: str | None,
    checker_mode: str | None,
    checker_eps: str | None,
    eps: str | None,
    subtasks_json: str | None,
    subtasks: str | None,
    spj_source: str | None,
):
    uploads: list[UploadFile] = []
    if file is not None:
        uploads.append(file)
    if files:
        uploads.extend(files)
    if not uploads:
        raise ApiError(
            422,
            "MISSING_TEST_BUNDLE_FILES",
            "Upload either a .zip archive or .in/.out test case files",
        )

    effective_mode = checker_type or checker_mode or "standard"
    effective_eps = checker_eps if checker_eps is not None else eps
    effective_subtasks = subtasks_json if subtasks_json is not None else subtasks

    spj_bytes: bytes | None = None
    if spj_file is not None:
        spj_bytes = await _read_bounded_bytes(spj_file, MAX_SPJ_BYTES, label="spj/checker.cpp")
    elif spj_source is not None and spj_source.strip():
        encoded = spj_source.encode("utf-8")
        if len(encoded) > MAX_SPJ_BYTES:
            raise ApiError(
                413,
                "INVALID_CHECKER_CONFIG",
                f"spj_source exceeds maximum size of {MAX_SPJ_BYTES} bytes",
            )
        spj_bytes = encoded

    try:
        if len(uploads) == 1 and (uploads[0].filename or "").strip().lower().endswith(".zip"):
            zip_bytes = await _read_bounded_bytes(
                uploads[0],
                MAX_BUNDLE_TOTAL_BYTES,
                label="Test bundle ZIP",
            )
            return build_validated_bundle_from_zip(
                zip_bytes,
                checker_mode=effective_mode,
                checker_eps=effective_eps,
                subtasks_raw=effective_subtasks,
                spj_bytes=spj_bytes,
            )

        collected: list[tuple[str, bytes]] = []
        running_total = 0
        for upload in uploads:
            fname = (upload.filename or "").strip()
            if fname.lower().endswith(".zip"):
                raise ApiError(
                    422,
                    "INVALID_TEST_BUNDLE",
                    "Upload either a single .zip archive or individual .in/.out files, not both",
                )
            data = await _read_bounded_bytes(
                upload,
                MAX_BUNDLE_FILE_BYTES,
                label=fname or "Uploaded file",
            )
            running_total += len(data)
            if running_total > MAX_BUNDLE_TOTAL_BYTES:
                raise ApiError(
                    413,
                    "BUNDLE_TOO_LARGE",
                    f"Total uploaded test data exceeds {MAX_BUNDLE_TOTAL_BYTES} bytes",
                )
            collected.append((fname, data))

        return build_validated_bundle_from_files(
            collected,
            checker_mode=effective_mode,
            checker_eps=effective_eps,
            subtasks_raw=effective_subtasks,
            spj_bytes=spj_bytes,
        )
    except (ZipSafetyError, BundleValidationError) as exc:
        raise raise_api_error_from_bundle_exc(exc) from exc


async def _parse_import_request(
    request: Request,
) -> tuple[ParsedImportPackage, str | None, str | None, bool]:
    content_type = (request.headers.get("content-type") or "").lower()
    if content_type.startswith("application/json"):
        raw_body = await request.body()
        if len(raw_body) > MAX_IMPORT_JSON_BYTES:
            raise ApiError(
                413,
                "IMPORT_TOO_LARGE",
                f"Import JSON exceeds maximum allowed size of {MAX_IMPORT_JSON_BYTES} bytes",
            )
        try:
            package = parse_import_json_bytes(raw_body)
        except ImportEnvelopeError as exc:
            raise ApiError(exc.status_code, exc.code, exc.message) from exc
        on_conflict = request.query_params.get("on_conflict")
        visibility = request.query_params.get("visibility")
        auto_gen = _parse_bool_flag(request.query_params.get("auto_generate_tests"))
        return package, on_conflict, visibility, auto_gen

    if "multipart/form-data" not in content_type:
        raise ApiError(
            415,
            "UNSUPPORTED_MEDIA_TYPE",
            "Expected multipart/form-data (.json or .zip file) or application/json",
        )

    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, StarletteUploadFile):
        raise ApiError(422, "MISSING_IMPORT_FILE", "Upload a .json or .zip import file in field 'file'")

    raw_on_conflict = form.get("on_conflict")
    raw_visibility = form.get("visibility")
    raw_auto_gen = form.get("auto_generate_tests")

    on_conflict_val = str(raw_on_conflict).strip() if isinstance(raw_on_conflict, str) and raw_on_conflict.strip() else None
    visibility_val = str(raw_visibility).strip() if isinstance(raw_visibility, str) and raw_visibility.strip() else None
    auto_gen_val = _parse_bool_flag(raw_auto_gen if isinstance(raw_auto_gen, str) else None)

    filename = (upload.filename or "").strip().lower()
    if filename.endswith(".zip"):
        raw_bytes = await _read_bounded_bytes(
            upload,
            MAX_IMPORT_ZIP_ARCHIVE_BYTES,
            label="Import ZIP archive",
        )
        try:
            package = parse_import_zip_bytes(raw_bytes)
        except (ZipSafetyError, ImportEnvelopeError) as exc:
            raise ApiError(exc.status_code, exc.code, exc.message) from exc
    elif filename.endswith(".json") or not filename:
        raw_bytes = await _read_bounded_bytes(
            upload,
            MAX_IMPORT_JSON_BYTES,
            label="Import JSON file",
        )
        try:
            package = parse_import_json_bytes(raw_bytes)
        except ImportEnvelopeError as exc:
            raise ApiError(exc.status_code, exc.code, exc.message) from exc
    else:
        raise ApiError(
            422,
            "UNSUPPORTED_IMPORT_FILE",
            "Import file must have a .json or .zip extension",
        )

    return package, on_conflict_val, visibility_val, auto_gen_val


def _resolve_on_conflict(
    override: str | None,
    envelope_default: ImportConflictPolicy | None,
) -> ImportConflictPolicy:
    chosen = override or envelope_default or "skip"
    if chosen not in ("skip", "update_statement"):
        raise ApiError(
            422,
            "INVALID_ON_CONFLICT",
            f"on_conflict must be 'skip' or 'update_statement' (got {chosen!r})",
        )
    return chosen  # type: ignore[return-value]


@router.post("/api/v1/teach/problems/import", response_model=ProblemImportReportResponse)
async def import_teach_problems(
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> ProblemImportReportResponse:
    package, raw_conflict, raw_visibility, _auto_gen = await _parse_import_request(request)
    on_conflict = _resolve_on_conflict(raw_conflict, package.envelope_on_conflict)

    chosen_visibility = raw_visibility or "org_only"
    if chosen_visibility == "platform_public":
        if not scoped.auth.is_super_admin:
            raise ApiError(
                403,
                "FORBIDDEN",
                "Only Super Admin may import platform_public problems",
            )
        raise ApiError(
            422,
            "INVALID_VISIBILITY",
            "Use /api/v1/admin/problems/import to import platform_public problems",
        )
    if chosen_visibility not in ("org_only", "private"):
        raise ApiError(
            422,
            "INVALID_VISIBILITY",
            f"Unsupported visibility: {chosen_visibility!r}",
        )

    settings: Settings = request.app.state.settings
    report = execute_problem_import(
        db,
        ctx=scoped.auth,
        package=package,
        visibility=chosen_visibility,  # type: ignore[arg-type]
        origin_org_id=scoped.org_id,
        on_conflict=on_conflict,
        asset_storage=_get_asset_storage(request),
        testcases_dir=settings.testcases_dir,
        max_asset_bytes=settings.asset_max_bytes,
        require_org_id=scoped.org_id,
    )
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="problem_import",
        resource_id=f"org-{scoped.org_id}",
        action="import_problems",
        metadata={
            "created": report.created,
            "updated": report.updated,
            "skipped": report.skipped,
            "failed": report.failed,
        },
    )
    return report


@router.post("/api/v1/admin/problems/import", response_model=ProblemImportReportResponse)
async def import_admin_problems(
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> ProblemImportReportResponse:
    package, raw_conflict, raw_visibility, _auto_gen = await _parse_import_request(request)
    on_conflict = _resolve_on_conflict(raw_conflict, package.envelope_on_conflict)

    chosen_visibility: ProblemVisibility
    if raw_visibility is None:
        chosen_visibility = "platform_public"
    elif raw_visibility in ("platform_public", "org_only", "private"):
        chosen_visibility = raw_visibility  # type: ignore[assignment]
    else:
        raise ApiError(
            422,
            "INVALID_VISIBILITY",
            f"Unsupported visibility: {raw_visibility!r}",
        )

    origin_org_id: int | None
    if chosen_visibility == "platform_public":
        origin_org_id = None
    else:
        if ctx.effective_org_id is None:
            raise ApiError(
                400,
                "ACTING_ORG_REQUIRED",
                "X-Acting-Org-Id header is required when importing non-public problems via /admin/problems/import",
            )
        origin_org_id = ctx.effective_org_id

    settings: Settings = request.app.state.settings
    return execute_problem_import(
        db,
        ctx=ctx,
        package=package,
        visibility=chosen_visibility,
        origin_org_id=origin_org_id,
        on_conflict=on_conflict,
        asset_storage=_get_asset_storage(request),
        testcases_dir=settings.testcases_dir,
        max_asset_bytes=settings.asset_max_bytes,
        require_org_id=origin_org_id,
    )


@router.get(
    "/api/v1/teach/problems/{id_or_code}/test-bundles",
    response_model=TestBundleListResponse,
)
def list_teach_problem_test_bundles(
    id_or_code: str,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> TestBundleListResponse:
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    return list_test_bundles_for_problem(db, problem)


@router.post(
    "/api/v1/teach/problems/{id_or_code}/test-bundles",
    response_model=TestBundleDetailResponse,
    status_code=201,
)
async def upload_teach_problem_test_bundle(
    id_or_code: str,
    request: Request,
    file: UploadFile | None = File(default=None),
    files: list[UploadFile] | None = File(default=None),
    spj_file: UploadFile | None = File(default=None),
    checker_type: str | None = Form(default=None),
    checker_mode: str | None = Form(default=None),
    checker_eps: str | None = Form(default=None),
    eps: str | None = Form(default=None),
    subtasks_json: str | None = Form(default=None),
    subtasks: str | None = Form(default=None),
    spj_source: str | None = Form(default=None),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> TestBundleDetailResponse:
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    spec = await _parse_bundle_upload(
        file=file,
        files=files,
        spj_file=spj_file,
        checker_type=checker_type,
        checker_mode=checker_mode,
        checker_eps=checker_eps,
        eps=eps,
        subtasks_json=subtasks_json,
        subtasks=subtasks,
        spj_source=spj_source,
    )
    settings: Settings = request.app.state.settings
    try:
        bundle, materialized = create_test_bundle_for_problem(
            db,
            problem=problem,
            uploaded_by=scoped.auth.actor_user.id,
            provenance="manual",
            spec=spec,
            testcases_dir=settings.testcases_dir,
            commit=True,
        )
    except (ZipSafetyError, BundleValidationError) as exc:
        raise raise_api_error_from_bundle_exc(exc) from exc

    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="test_bundle",
        resource_id=f"{bundle.bundle_id}/v{bundle.version}",
        action="upload_test_bundle",
        metadata={"problem_code": problem.problem_code, "testcase_count": bundle.testcase_count},
    )
    return bundle_to_detail_response(problem, bundle, materialized)


@router.get(
    "/api/v1/admin/problems/{id_or_code}/test-bundles",
    response_model=TestBundleListResponse,
)
def list_admin_problem_test_bundles(
    id_or_code: str,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> TestBundleListResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    return list_test_bundles_for_problem(db, problem)


@router.post(
    "/api/v1/admin/problems/{id_or_code}/test-bundles",
    response_model=TestBundleDetailResponse,
    status_code=201,
)
async def upload_admin_problem_test_bundle(
    id_or_code: str,
    request: Request,
    file: UploadFile | None = File(default=None),
    files: list[UploadFile] | None = File(default=None),
    spj_file: UploadFile | None = File(default=None),
    checker_type: str | None = Form(default=None),
    checker_mode: str | None = Form(default=None),
    checker_eps: str | None = Form(default=None),
    eps: str | None = Form(default=None),
    subtasks_json: str | None = Form(default=None),
    subtasks: str | None = Form(default=None),
    spj_source: str | None = Form(default=None),
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> TestBundleDetailResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    spec = await _parse_bundle_upload(
        file=file,
        files=files,
        spj_file=spj_file,
        checker_type=checker_type,
        checker_mode=checker_mode,
        checker_eps=checker_eps,
        eps=eps,
        subtasks_json=subtasks_json,
        subtasks=subtasks,
        spj_source=spj_source,
    )
    settings: Settings = request.app.state.settings
    try:
        bundle, materialized = create_test_bundle_for_problem(
            db,
            problem=problem,
            uploaded_by=ctx.actor_user.id,
            provenance="manual",
            spec=spec,
            testcases_dir=settings.testcases_dir,
            commit=True,
        )
    except (ZipSafetyError, BundleValidationError) as exc:
        raise raise_api_error_from_bundle_exc(exc) from exc

    return bundle_to_detail_response(problem, bundle, materialized)

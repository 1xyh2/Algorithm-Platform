from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.models.org_user import User, utc_now
from app.models.problem import Problem, ProblemStatement
from app.models.testcase_gen import TestcaseGenJob
from app.modules.auth.audit import AuditEvent, AuditRecorder, StructuredLogAuditRecorder
from app.modules.importer.bundles import (
    BundleValidationError,
    build_validated_bundle_from_files,
    create_test_bundle_for_problem,
)
from app.modules.judge_transport.contract import BatchInputItemData, CaseResultData, JudgeResultEvent
from app.modules.llm.client import LlmCompletionResult, LlmMessage, OpenAICompatibleLlmClient
from app.modules.llm.errors import LlmGatewayError
from app.modules.problems.limits import compute_effective_limits
from app.modules.testcase_gen.batch_runner import (
    BatchRunCancelledError,
    BatchRunTimeoutError,
)
from app.modules.testcase_gen.domain import (
    MAX_BUNDLE_BYTES,
    MAX_CASE_FILE_BYTES,
    MAX_REPAIR_ATTEMPTS,
    CaseTierSpec,
    DiagnosticLogBuilder,
    ProblemPromptContext,
    SampleCase,
    build_analyze_spj_messages,
    build_brute_force_messages,
    build_case_plan,
    build_generator_messages,
    build_repair_solution_messages,
    build_solution_messages,
    compare_outputs_standard,
    compute_large_runtime_limit_ms,
    exceeds_large_runtime_margin,
    normalize_gen_language,
    parse_code_response,
    parse_spj_analysis,
)
from app.modules.testcase_gen.staging_store import (
    StagingPathError,
    cleanup_transient_batch_dir,
    list_staged_input_files,
    prepare_job_staging_dirs,
    read_batch_case_output_bytes,
    read_staging_file_bytes,
    write_staged_input,
    write_staged_output,
)

logger = logging.getLogger(__name__)

_GENERATOR_TIME_LIMIT_MS = 5000
_GENERATOR_MEMORY_LIMIT_KB = 524288
_BRUTE_FORCE_MIN_TIME_LIMIT_MS = 5000
_BRUTE_FORCE_MIN_MEMORY_LIMIT_KB = 524288


class _JobCancelledSignal(Exception):
    pass


class _GateFailure(Exception):
    def __init__(self, code: str, message: str, *, terminal_status: str = "failed") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.terminal_status = terminal_status


@dataclass(frozen=True)
class _StagedCaseInput:
    case_id: str
    staging_path: str
    data: bytes
    tier: str | None = None


def load_original_prompt_context(db: Session, problem: Problem) -> ProblemPromptContext:
    rows = (
        db.execute(
            select(ProblemStatement)
            .where(ProblemStatement.problem_id == problem.id)
            .order_by(ProblemStatement.id.asc())
        )
        .scalars()
        .all()
    )
    if not rows:
        raise _GateFailure("MISSING_STATEMENT", "Problem has no statements to analyze")

    original = next((row for row in rows if row.is_original), None)
    if original is None:
        original = rows[0]

    samples: list[SampleCase] = []
    for idx, raw_sample in enumerate(original.samples_json or [], start=1):
        if not isinstance(raw_sample, dict):
            continue
        inp = raw_sample.get("input")
        out = raw_sample.get("output")
        if isinstance(inp, str) and isinstance(out, str):
            exp = raw_sample.get("explanation")
            samples.append(
                SampleCase(
                    index=idx,
                    input_text=inp,
                    output_text=out,
                    explanation=exp if isinstance(exp, str) and exp.strip() else None,
                )
            )

    return ProblemPromptContext(
        problem_id=problem.id,
        problem_code=problem.problem_code,
        difficulty=problem.difficulty,
        time_limit_ms=problem.time_limit_ms,
        memory_limit_kb=problem.memory_limit_kb,
        strict_limits=problem.strict_limits,
        language_limit_overrides=problem.language_limit_overrides_json,
        statement_lang=original.lang,
        title=original.title,
        description_md=original.description_md,
        input_format_md=original.input_format_md,
        output_format_md=original.output_format_md,
        constraints_and_hints_md=original.constraints_and_hints_md,
        samples=tuple(samples),
    )


def _format_compile_failure(event: JudgeResultEvent) -> str:
    msg = ""
    if event.compile is not None and event.compile.message:
        msg = event.compile.message
    elif event.error:
        msg = event.error
    return f"Compilation Error (CE): {msg[:4000] or 'compiler rejected source'}"


def _evaluate_sample_batch_result(
    *,
    event: JudgeResultEvent,
    samples: Sequence[SampleCase],
    staging_root: str,
) -> tuple[bool, str]:
    if event.verdict == "CE" or (event.compile is not None and not event.compile.ok):
        return False, _format_compile_failure(event)
    if event.verdict == "SE" and not event.cases:
        return False, f"Judge Engine system error: {event.error or 'SE'}"
    if len(event.cases) != len(samples):
        return (
            False,
            f"Expected {len(samples)} sample results, got {len(event.cases)} (overall verdict={event.verdict}, error={event.error})",
        )

    by_case_id = {c.case_id: c for c in event.cases}
    failures: list[str] = []
    for sample in samples:
        cid = f"s{sample.index}"
        case_res = by_case_id.get(cid)
        if case_res is None:
            failures.append(f"Sample #{sample.index}: missing result")
            continue
        if case_res.verdict != "AC":
            stderr_snippet = (case_res.stderr or "")[:500]
            failures.append(
                f"Sample #{sample.index}: verdict={case_res.verdict}, time_ms={case_res.time_ms}, "
                f"memory_kb={case_res.memory_kb}, exit_code={case_res.exit_code}, stderr={stderr_snippet!r}"
            )
            continue
        try:
            raw_bytes = read_batch_case_output_bytes(
                staging_root,
                case_res,
                max_bytes=MAX_CASE_FILE_BYTES,
            )
        except StagingPathError as exc:
            failures.append(f"Sample #{sample.index}: failed reading output ({exc})")
            continue
        actual_text = raw_bytes.decode("utf-8", errors="replace")
        matched, diff_msg = compare_outputs_standard(sample.output_text, actual_text)
        if not matched:
            failures.append(
                f"Sample #{sample.index}: Wrong Answer ({diff_msg}). "
                f"Expected={sample.output_text[:200]!r} Actual={actual_text[:200]!r}"
            )

    if failures:
        return False, "\n".join(failures)
    return True, f"All {len(samples)} sample(s) passed"


class BatchRunnerProtocol(Protocol):
    def execute_batch_run(
        self,
        *,
        language: str,
        source_code: str,
        inputs: Sequence[BatchInputItemData | Mapping[str, Any]],
        time_limit_ms: int,
        memory_limit_kb: int,
        output_dir: str | None = None,
        stop_on_first_failure: bool = False,
        on_enqueued: Callable[[str], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
        stop_event: threading.Event | None = None,
        timeout_seconds: float | None = None,
    ) -> tuple[str, JudgeResultEvent]: ...


class LlmClientProtocol(Protocol):
    def chat_completion(
        self,
        *,
        model: str,
        messages: Sequence[LlmMessage],
        temperature: float = 0.0,
        max_tokens: int | None = None,
        response_format: Mapping[str, Any] | None = None,
        stop_event: threading.Event | None = None,
    ) -> LlmCompletionResult: ...


class TestcaseGenExecutor:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        batch_client: BatchRunnerProtocol,
        llm_client: LlmClientProtocol | None = None,
        audit_recorder: AuditRecorder | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._batch_client = batch_client
        self._llm_client = llm_client or OpenAICompatibleLlmClient.from_settings(settings)
        self._audit_recorder = audit_recorder or StructuredLogAuditRecorder()
        self._stop_event = stop_event
        self._staging_root = settings.effective_testgen_staging_dir()

    def _is_cancelled(self, job_id: int) -> bool:
        if self._stop_event is not None and self._stop_event.is_set():
            return True
        with self._session_factory() as db:
            status = db.execute(
                select(TestcaseGenJob.status).where(TestcaseGenJob.id == job_id)
            ).scalar_one_or_none()
            return status == "cancelled"

    def _update_job(
        self,
        job_id: int,
        log: DiagnosticLogBuilder,
        *,
        allow_if_cancelled: bool = False,
        **fields: Any,
    ) -> None:
        fields["diagnostic_log"] = log.render()
        fields["updated_at"] = utc_now()
        with self._session_factory() as db:
            stmt = update(TestcaseGenJob).where(TestcaseGenJob.id == job_id)
            if not allow_if_cancelled:
                stmt = stmt.where(TestcaseGenJob.status != "cancelled")
            res = db.execute(stmt.values(**fields))
            db.commit()
            if not allow_if_cancelled and res.rowcount == 0:
                raise _JobCancelledSignal()

    def _record_batch_job_id(self, job_id: int, batch_job_id: str) -> None:
        with self._session_factory() as db:
            db.execute(
                update(TestcaseGenJob)
                .where(TestcaseGenJob.id == job_id, TestcaseGenJob.status != "cancelled")
                .values(judge_batch_job_id=batch_job_id, updated_at=utc_now())
            )
            db.commit()

    def _run_batch(
        self,
        *,
        job_id: int,
        language: str,
        source_code: str,
        inputs: Sequence[BatchInputItemData],
        time_limit_ms: int,
        memory_limit_kb: int,
        output_dir: str | None = None,
        stop_on_first_failure: bool = False,
    ) -> tuple[str, JudgeResultEvent]:
        try:
            return self._batch_client.execute_batch_run(
                language=language,
                source_code=source_code,
                inputs=inputs,
                time_limit_ms=time_limit_ms,
                memory_limit_kb=memory_limit_kb,
                output_dir=output_dir,
                stop_on_first_failure=stop_on_first_failure,
                on_enqueued=lambda bjid: self._record_batch_job_id(job_id, bjid),
                is_cancelled=lambda: self._is_cancelled(job_id),
                stop_event=self._stop_event,
                timeout_seconds=self._settings.testgen_batch_wait_timeout_seconds,
            )
        except BatchRunCancelledError as exc:
            raise _JobCancelledSignal() from exc
        except BatchRunTimeoutError as exc:
            raise _GateFailure("BATCH_RUN_TIMEOUT", str(exc)) from exc

    def _verify_solution_on_samples(
        self,
        *,
        job_id: int,
        prompt_ctx: ProblemPromptContext,
        solution_lang: str,
        solution_code: str,
    ) -> tuple[bool, str]:
        eff = compute_effective_limits(
            time_limit_ms=prompt_ctx.time_limit_ms,
            memory_limit_kb=prompt_ctx.memory_limit_kb,
            language=solution_lang,
            strict_limits=prompt_ctx.strict_limits,
            language_limit_overrides=prompt_ctx.language_limit_overrides,
        )
        batch_inputs = [
            BatchInputItemData(case_id=f"s{sample.index}", inline=sample.input_text)
            for sample in prompt_ctx.samples
        ]
        batch_job_id, event = self._run_batch(
            job_id=job_id,
            language=solution_lang,
            source_code=solution_code,
            inputs=batch_inputs,
            time_limit_ms=eff.time_limit_ms,
            memory_limit_kb=eff.memory_limit_kb,
            output_dir=None,
            stop_on_first_failure=False,
        )
        try:
            return _evaluate_sample_batch_result(
                event=event,
                samples=prompt_ctx.samples,
                staging_root=self._staging_root,
            )
        finally:
            cleanup_transient_batch_dir(self._staging_root, batch_job_id)

    def _run_generator_and_stage_inputs(
        self,
        *,
        job_id: int,
        job_uuid: str,
        generator_lang: str,
        generator_code: str,
        case_plan: Sequence[CaseTierSpec],
        log: DiagnosticLogBuilder,
    ) -> list[_StagedCaseInput]:
        prepare_job_staging_dirs(self._staging_root, job_uuid)
        batch_inputs = [
            BatchInputItemData(case_id=spec.case_id, inline=spec.generator_stdin)
            for spec in case_plan
        ]
        batch_job_id, event = self._run_batch(
            job_id=job_id,
            language=generator_lang,
            source_code=generator_code,
            inputs=batch_inputs,
            time_limit_ms=_GENERATOR_TIME_LIMIT_MS,
            memory_limit_kb=_GENERATOR_MEMORY_LIMIT_KB,
            output_dir="__auto_job_out__",
            stop_on_first_failure=True,
        )
        try:
            if event.verdict == "CE" or (event.compile is not None and not event.compile.ok):
                raise _GateFailure(
                    "GENERATOR_COMPILE_ERROR",
                    _format_compile_failure(event),
                )
            if event.verdict != "AC" or len(event.cases) != len(case_plan):
                failed_case = next((c for c in event.cases if c.verdict != "AC"), None)
                detail = (
                    f"case {failed_case.case_id} returned {failed_case.verdict} "
                    f"(stderr={(failed_case.stderr or '')[:400]!r})"
                    if failed_case is not None
                    else f"verdict={event.verdict} error={event.error}"
                )
                raise _GateFailure(
                    "GENERATOR_EXECUTION_FAILED",
                    f"Input generator failed inside Judge Engine batch_run: {detail}",
                )

            by_case_id = {c.case_id: c for c in event.cases}
            staged_inputs: list[_StagedCaseInput] = []
            running_bytes = 0
            for spec in case_plan:
                case_res = by_case_id.get(spec.case_id)
                if case_res is None:
                    raise _GateFailure(
                        "GENERATOR_EXECUTION_FAILED",
                        f"Missing generator output for case {spec.case_id}",
                    )
                try:
                    raw_in = read_batch_case_output_bytes(
                        self._staging_root,
                        case_res,
                        max_bytes=MAX_CASE_FILE_BYTES,
                    )
                except StagingPathError as exc:
                    raise _GateFailure("INPUT_SIZE_EXCEEDED", str(exc)) from exc
                if not raw_in:
                    raise _GateFailure(
                        "GENERATOR_EMPTY_INPUT",
                        f"Input generator emitted empty input for case {spec.case_id} ({spec.tier} {spec.seed})",
                    )
                running_bytes += len(raw_in)
                if running_bytes > MAX_BUNDLE_BYTES:
                    raise _GateFailure(
                        "BUNDLE_TOO_LARGE",
                        f"Generated inputs exceed maximum bundle size of {MAX_BUNDLE_BYTES} bytes",
                    )
                rel_in = write_staged_input(
                    self._staging_root,
                    job_uuid,
                    spec.case_id,
                    raw_in,
                    max_bytes=MAX_CASE_FILE_BYTES,
                )
                staged_inputs.append(
                    _StagedCaseInput(
                        case_id=spec.case_id,
                        staging_path=rel_in,
                        data=raw_in,
                        tier=spec.tier,
                    )
                )

            log.append(
                "generating_inputs",
                f"Staged {len(staged_inputs)} inputs ({running_bytes} bytes total) under {job_uuid}/in/",
            )
            return staged_inputs
        finally:
            cleanup_transient_batch_dir(self._staging_root, batch_job_id)

    def _run_brute_force_crosscheck(
        self,
        *,
        job_id: int,
        prompt_ctx: ProblemPromptContext,
        solution_lang: str,
        solution_code: str,
        brute_force_lang: str,
        brute_force_code: str,
        small_inputs: Sequence[_StagedCaseInput],
        log: DiagnosticLogBuilder,
    ) -> None:
        if not small_inputs:
            return

        batch_inputs = [
            BatchInputItemData(case_id=item.case_id, staging_path=item.staging_path)
            for item in small_inputs
        ]
        bf_eff = compute_effective_limits(
            time_limit_ms=prompt_ctx.time_limit_ms,
            memory_limit_kb=prompt_ctx.memory_limit_kb,
            language=brute_force_lang,
            strict_limits=prompt_ctx.strict_limits,
            language_limit_overrides=prompt_ctx.language_limit_overrides,
        )
        bf_job_id, bf_event = self._run_batch(
            job_id=job_id,
            language=brute_force_lang,
            source_code=brute_force_code,
            inputs=batch_inputs,
            time_limit_ms=max(bf_eff.time_limit_ms, _BRUTE_FORCE_MIN_TIME_LIMIT_MS),
            memory_limit_kb=max(bf_eff.memory_limit_kb, _BRUTE_FORCE_MIN_MEMORY_LIMIT_KB),
            output_dir="__auto_job_out__",
            stop_on_first_failure=True,
        )
        try:
            if bf_event.verdict == "CE" or (bf_event.compile is not None and not bf_event.compile.ok):
                raise _GateFailure(
                    "BRUTE_FORCE_FAILED",
                    f"Brute-force solution failed to compile: {_format_compile_failure(bf_event)}",
                )
            if bf_event.verdict != "AC" or len(bf_event.cases) != len(small_inputs):
                failed = next((c for c in bf_event.cases if c.verdict != "AC"), None)
                detail = (
                    f"case {failed.case_id} verdict={failed.verdict}"
                    if failed is not None
                    else f"verdict={bf_event.verdict} error={bf_event.error}"
                )
                raise _GateFailure(
                    "BRUTE_FORCE_FAILED",
                    f"Brute-force solution failed on small cases: {detail}",
                )
            bf_outputs: dict[str, str] = {}
            for case_res in bf_event.cases:
                raw_out = read_batch_case_output_bytes(
                    self._staging_root,
                    case_res,
                    max_bytes=MAX_CASE_FILE_BYTES,
                )
                bf_outputs[case_res.case_id] = raw_out.decode("utf-8", errors="replace")
        except StagingPathError as exc:
            raise _GateFailure("BRUTE_FORCE_FAILED", str(exc)) from exc
        finally:
            cleanup_transient_batch_dir(self._staging_root, bf_job_id)

        ref_eff = compute_effective_limits(
            time_limit_ms=prompt_ctx.time_limit_ms,
            memory_limit_kb=prompt_ctx.memory_limit_kb,
            language=solution_lang,
            strict_limits=prompt_ctx.strict_limits,
            language_limit_overrides=prompt_ctx.language_limit_overrides,
        )
        ref_job_id, ref_event = self._run_batch(
            job_id=job_id,
            language=solution_lang,
            source_code=solution_code,
            inputs=batch_inputs,
            time_limit_ms=ref_eff.time_limit_ms,
            memory_limit_kb=ref_eff.memory_limit_kb,
            output_dir="__auto_job_out__",
            stop_on_first_failure=True,
        )
        try:
            if ref_event.verdict != "AC" or len(ref_event.cases) != len(small_inputs):
                failed = next((c for c in ref_event.cases if c.verdict != "AC"), None)
                detail = (
                    f"case {failed.case_id} verdict={failed.verdict}"
                    if failed is not None
                    else f"verdict={ref_event.verdict} error={ref_event.error}"
                )
                raise _GateFailure(
                    "SOLUTION_EXECUTION_FAILED",
                    f"Reference solution failed during small cross-check: {detail}",
                )
            for case_res in ref_event.cases:
                raw_out = read_batch_case_output_bytes(
                    self._staging_root,
                    case_res,
                    max_bytes=MAX_CASE_FILE_BYTES,
                )
                ref_text = raw_out.decode("utf-8", errors="replace")
                bf_text = bf_outputs[case_res.case_id]
                matched, diff_msg = compare_outputs_standard(bf_text, ref_text)
                if not matched:
                    raise _GateFailure(
                        "BRUTE_FORCE_MISMATCH",
                        f"Brute-force cross-check mismatch on small case {case_res.case_id}: {diff_msg}",
                    )
        except StagingPathError as exc:
            raise _GateFailure("BRUTE_FORCE_FAILED", str(exc)) from exc
        finally:
            cleanup_transient_batch_dir(self._staging_root, ref_job_id)

        log.append(
            "cross_checking",
            f"Brute-force cross-check matched 100% across {len(small_inputs)} small case(s)",
        )

    def _generate_outputs_and_check_limits(
        self,
        *,
        job_id: int,
        job_uuid: str,
        prompt_ctx: ProblemPromptContext,
        solution_lang: str,
        solution_code: str,
        staged_inputs: Sequence[_StagedCaseInput],
        enforce_large_margin: bool,
        log: DiagnosticLogBuilder,
    ) -> list[tuple[str, bytes]]:
        eff = compute_effective_limits(
            time_limit_ms=prompt_ctx.time_limit_ms,
            memory_limit_kb=prompt_ctx.memory_limit_kb,
            language=solution_lang,
            strict_limits=prompt_ctx.strict_limits,
            language_limit_overrides=prompt_ctx.language_limit_overrides,
        )
        batch_inputs = [
            BatchInputItemData(case_id=item.case_id, staging_path=item.staging_path)
            for item in staged_inputs
        ]
        batch_job_id, event = self._run_batch(
            job_id=job_id,
            language=solution_lang,
            source_code=solution_code,
            inputs=batch_inputs,
            time_limit_ms=eff.time_limit_ms,
            memory_limit_kb=eff.memory_limit_kb,
            output_dir="__auto_job_out__",
            stop_on_first_failure=True,
        )
        try:
            if event.verdict == "CE" or (event.compile is not None and not event.compile.ok):
                raise _GateFailure(
                    "SOLUTION_COMPILE_ERROR",
                    _format_compile_failure(event),
                )
            if event.verdict != "AC" or len(event.cases) != len(staged_inputs):
                failed = next((c for c in event.cases if c.verdict != "AC"), None)
                detail = (
                    f"case {failed.case_id} returned {failed.verdict} "
                    f"(time_ms={failed.time_ms}, memory_kb={failed.memory_kb}, "
                    f"stderr={(failed.stderr or '')[:400]!r})"
                    if failed is not None
                    else f"verdict={event.verdict} error={event.error}"
                )
                raise _GateFailure(
                    "SOLUTION_EXECUTION_FAILED",
                    f"Reference solution failed while generating outputs: {detail}",
                )

            by_case_id: dict[str, CaseResultData] = {c.case_id: c for c in event.cases}
            max_large_ms = 0
            limit_large_ms = compute_large_runtime_limit_ms(eff.time_limit_ms)
            total_bundle_bytes = sum(len(item.data) for item in staged_inputs)
            bundle_files: list[tuple[str, bytes]] = []

            for item in staged_inputs:
                case_res = by_case_id.get(item.case_id)
                if case_res is None:
                    raise _GateFailure(
                        "SOLUTION_EXECUTION_FAILED",
                        f"Missing output result for case {item.case_id}",
                    )
                if enforce_large_margin and item.tier == "large":
                    if case_res.time_ms > max_large_ms:
                        max_large_ms = case_res.time_ms
                    if exceeds_large_runtime_margin(case_res.time_ms, eff.time_limit_ms):
                        raise _GateFailure(
                            "LARGE_RUNTIME_MARGIN_EXCEEDED",
                            f"Large case {item.case_id} took {case_res.time_ms}ms, exceeding "
                            f"0.8x effective time limit ({limit_large_ms}ms of {eff.time_limit_ms}ms)",
                        )
                try:
                    raw_out = read_batch_case_output_bytes(
                        self._staging_root,
                        case_res,
                        max_bytes=MAX_CASE_FILE_BYTES,
                    )
                except StagingPathError as exc:
                    raise _GateFailure("OUTPUT_SIZE_EXCEEDED", str(exc)) from exc

                total_bundle_bytes += len(raw_out)
                if total_bundle_bytes > MAX_BUNDLE_BYTES:
                    raise _GateFailure(
                        "BUNDLE_TOO_LARGE",
                        f"Total test bundle size exceeds {MAX_BUNDLE_BYTES} bytes",
                    )

                write_staged_output(
                    self._staging_root,
                    job_uuid,
                    item.case_id,
                    raw_out,
                    max_bytes=MAX_CASE_FILE_BYTES,
                )
                bundle_files.append((f"{item.case_id}.in", item.data))
                bundle_files.append((f"{item.case_id}.out", raw_out))

            log.append(
                "generating_outputs",
                f"Generated {len(staged_inputs)} outputs ({total_bundle_bytes} bytes total; "
                f"max large runtime={max_large_ms}ms <= {limit_large_ms}ms)",
            )
            return bundle_files
        finally:
            cleanup_transient_batch_dir(self._staging_root, batch_job_id)

    def _materialize_and_finish(
        self,
        *,
        job_id: int,
        job_mode: str,
        bundle_files: Sequence[tuple[str, bytes]],
        log: DiagnosticLogBuilder,
    ) -> None:
        self._update_job(job_id, log, status="materializing")
        try:
            spec = build_validated_bundle_from_files(bundle_files, checker_mode="standard")
        except BundleValidationError as exc:
            raise _GateFailure(exc.code, exc.message) from exc

        provenance = "ai_generated" if job_mode == "ai_auto" else "manual"
        audit_event: AuditEvent | None = None

        with self._session_factory() as db:
            job_stmt = select(TestcaseGenJob).where(TestcaseGenJob.id == job_id)
            bind = db.get_bind()
            if bind is not None and bind.dialect.name == "mysql":
                job_stmt = job_stmt.with_for_update()
            job = db.execute(job_stmt).scalar_one_or_none()
            if job is None or job.status == "cancelled":
                raise _JobCancelledSignal()

            problem = db.get(Problem, job.problem_id)
            if problem is None:
                raise _GateFailure("PROBLEM_NOT_FOUND", "Target problem no longer exists")

            try:
                bundle, materialized = create_test_bundle_for_problem(
                    db,
                    problem=problem,
                    uploaded_by=job.triggered_by,
                    provenance=provenance,
                    spec=spec,
                    testcases_dir=self._settings.testcases_dir,
                    commit=False,
                    charge_org_storage=True,
                )
            except BundleValidationError as exc:
                db.rollback()
                raise _GateFailure(exc.code, exc.message) from exc

            auto_published = False
            if job.mode == "ai_auto" and problem.status == "draft":
                problem.status = "published"
                auto_published = True

            log.append(
                "materializing",
                f"Materialized immutable bundle {bundle.bundle_id}/v{bundle.version} "
                f"({bundle.testcase_count} cases, {bundle.total_size_bytes} bytes, "
                f"provenance={bundle.provenance}, sha256={materialized.manifest_sha256[:12]})"
                + (" and auto-published problem draft -> published" if auto_published else ""),
            )

            job.result_bundle_id = bundle.id
            job.status = "succeeded"
            job.error_code = None
            job.error_message = None
            job.diagnostic_log = log.render()
            job.finished_at = utc_now()
            job.updated_at = utc_now()

            if auto_published:
                trigger_user = db.get(User, job.triggered_by)
                audit_event = AuditEvent(
                    event_type="problem.auto_published",
                    actor_user_id=job.triggered_by,
                    actor_username=trigger_user.username if trigger_user else f"user-{job.triggered_by}",
                    actor_role=trigger_user.role if trigger_user else "teacher",
                    target_org_id=problem.origin_org_id,
                    resource_type="problem",
                    resource_id=str(problem.id),
                    metadata={
                        "problem_code": problem.problem_code,
                        "job_uuid": job.job_uuid,
                        "bundle_id": bundle.bundle_id,
                        "bundle_version": bundle.version,
                        "testcase_count": bundle.testcase_count,
                    },
                )
            db.commit()

        if audit_event is not None:
            self._audit_recorder.record(audit_event)

    def _run_ai_auto(
        self,
        *,
        job_id: int,
        job_uuid: str,
        target_case_count: int,
        prompt_ctx: ProblemPromptContext,
        log: DiagnosticLogBuilder,
    ) -> None:
        if not prompt_ctx.samples:
            raise _GateFailure("NO_SAMPLES", "Original problem statement contains no samples")

        model = self._settings.llm_testgen_model

        log.append(
            "analyzing",
            f"Analyzing original statement ({prompt_ctx.statement_lang}) for Special Judge requirement",
        )
        self._update_job(job_id, log, status="analyzing")
        spj_res = self._llm_client.chat_completion(
            model=model,
            messages=build_analyze_spj_messages(prompt_ctx),
            temperature=0.0,
            stop_event=self._stop_event,
        )
        spj_analysis = parse_spj_analysis(spj_res.content)
        if spj_analysis.requires_spj:
            log.append("analyzing", f"Halted: Special Judge required ({spj_analysis.reason})")
            raise _GateFailure(
                "SPJ_REQUIRED",
                spj_analysis.reason,
                terminal_status="halted_spj_required",
            )
        log.append("analyzing", f"Standard checker confirmed ({spj_analysis.reason})")

        log.append("generating_solution", "Requesting reference solution from LLM")
        self._update_job(job_id, log, status="generating_solution", repair_attempts=0)
        sol_res = self._llm_client.chat_completion(
            model=model,
            messages=build_solution_messages(prompt_ctx),
            temperature=0.0,
            stop_event=self._stop_event,
        )
        solution = parse_code_response(sol_res.content, default_lang="cpp17")
        self._update_job(
            job_id,
            log,
            solution_lang=solution.language,
            solution_code=solution.source_code,
        )

        for attempt in range(MAX_REPAIR_ATTEMPTS + 1):
            log.append(
                "verifying_samples",
                f"Verifying reference solution ({solution.language}) against {len(prompt_ctx.samples)} sample(s) "
                f"(repair_attempts={attempt})",
            )
            self._update_job(
                job_id,
                log,
                status="verifying_samples",
                repair_attempts=attempt,
            )
            passed, feedback = self._verify_solution_on_samples(
                job_id=job_id,
                prompt_ctx=prompt_ctx,
                solution_lang=solution.language,
                solution_code=solution.source_code,
            )
            if passed:
                log.append("verifying_samples", feedback)
                break

            log.append("verifying_samples", f"Verification failed (attempt {attempt + 1}): {feedback}")
            if attempt >= MAX_REPAIR_ATTEMPTS:
                raise _GateFailure(
                    "SAMPLE_VERIFICATION_FAILED",
                    f"Reference solution failed sample verification after {MAX_REPAIR_ATTEMPTS} repair retries: {feedback[:1000]}",
                )

            next_attempt = attempt + 1
            log.append(
                "generating_solution",
                f"Requesting self-repair #{next_attempt}/{MAX_REPAIR_ATTEMPTS} from LLM",
            )
            self._update_job(
                job_id,
                log,
                status="generating_solution",
                repair_attempts=next_attempt,
            )
            repair_res = self._llm_client.chat_completion(
                model=model,
                messages=build_repair_solution_messages(
                    prompt_ctx,
                    previous_lang=solution.language,
                    previous_code=solution.source_code,
                    feedback=feedback,
                    attempt=next_attempt,
                ),
                temperature=0.0,
                stop_event=self._stop_event,
            )
            solution = parse_code_response(repair_res.content, default_lang=solution.language)
            self._update_job(
                job_id,
                log,
                solution_lang=solution.language,
                solution_code=solution.source_code,
            )

        log.append(
            "generating_inputs",
            f"Requesting <tier> <seed> input generator for {target_case_count} cases",
        )
        self._update_job(
            job_id,
            log,
            status="generating_inputs",
            staging_rel_path=job_uuid,
        )
        gen_res = self._llm_client.chat_completion(
            model=model,
            messages=build_generator_messages(prompt_ctx, target_case_count=target_case_count),
            temperature=0.0,
            stop_event=self._stop_event,
        )
        generator = parse_code_response(gen_res.content, default_lang="python3")
        self._update_job(
            job_id,
            log,
            generator_lang=generator.language,
            generator_code=generator.source_code,
        )

        case_plan = build_case_plan(target_case_count)
        staged_inputs = self._run_generator_and_stage_inputs(
            job_id=job_id,
            job_uuid=job_uuid,
            generator_lang=generator.language,
            generator_code=generator.source_code,
            case_plan=case_plan,
            log=log,
        )

        if prompt_ctx.difficulty == "hard":
            log.append(
                "cross_checking",
                "Hard problem detected: requesting brute-force solution for small-case cross-check",
            )
            self._update_job(job_id, log, status="cross_checking")
            bf_res = self._llm_client.chat_completion(
                model=model,
                messages=build_brute_force_messages(prompt_ctx),
                temperature=0.0,
                stop_event=self._stop_event,
            )
            brute_force = parse_code_response(bf_res.content, default_lang="cpp17")
            self._update_job(
                job_id,
                log,
                brute_force_lang=brute_force.language,
                brute_force_code=brute_force.source_code,
            )
            small_inputs = [item for item in staged_inputs if item.tier == "small"]
            self._run_brute_force_crosscheck(
                job_id=job_id,
                prompt_ctx=prompt_ctx,
                solution_lang=solution.language,
                solution_code=solution.source_code,
                brute_force_lang=brute_force.language,
                brute_force_code=brute_force.source_code,
                small_inputs=small_inputs,
                log=log,
            )

        log.append("generating_outputs", f"Running reference solution on {len(staged_inputs)} cases")
        self._update_job(job_id, log, status="generating_outputs")
        bundle_files = self._generate_outputs_and_check_limits(
            job_id=job_id,
            job_uuid=job_uuid,
            prompt_ctx=prompt_ctx,
            solution_lang=solution.language,
            solution_code=solution.source_code,
            staged_inputs=staged_inputs,
            enforce_large_margin=True,
            log=log,
        )
        self._materialize_and_finish(
            job_id=job_id,
            job_mode="ai_auto",
            bundle_files=bundle_files,
            log=log,
        )

    def _run_manual_generator(
        self,
        *,
        job_id: int,
        job_uuid: str,
        target_case_count: int,
        generator_lang: str,
        generator_code: str,
        solution_lang: str,
        solution_code: str,
        prompt_ctx: ProblemPromptContext,
        log: DiagnosticLogBuilder,
    ) -> None:
        if prompt_ctx.samples:
            log.append(
                "verifying_samples",
                f"Verifying manual reference solution ({solution_lang}) against {len(prompt_ctx.samples)} sample(s)",
            )
            self._update_job(job_id, log, status="verifying_samples")
            passed, feedback = self._verify_solution_on_samples(
                job_id=job_id,
                prompt_ctx=prompt_ctx,
                solution_lang=solution_lang,
                solution_code=solution_code,
            )
            if not passed:
                raise _GateFailure(
                    "SAMPLE_VERIFICATION_FAILED",
                    f"Manual reference solution failed sample verification: {feedback[:1000]}",
                )
            log.append("verifying_samples", feedback)

        log.append("generating_inputs", f"Running manual input generator ({generator_lang}) for {target_case_count} cases")
        self._update_job(
            job_id,
            log,
            status="generating_inputs",
            staging_rel_path=job_uuid,
        )
        case_plan = build_case_plan(target_case_count)
        staged_inputs = self._run_generator_and_stage_inputs(
            job_id=job_id,
            job_uuid=job_uuid,
            generator_lang=generator_lang,
            generator_code=generator_code,
            case_plan=case_plan,
            log=log,
        )

        log.append("generating_outputs", f"Running manual reference solution on {len(staged_inputs)} cases")
        self._update_job(job_id, log, status="generating_outputs")
        bundle_files = self._generate_outputs_and_check_limits(
            job_id=job_id,
            job_uuid=job_uuid,
            prompt_ctx=prompt_ctx,
            solution_lang=solution_lang,
            solution_code=solution_code,
            staged_inputs=staged_inputs,
            enforce_large_margin=True,
            log=log,
        )
        self._materialize_and_finish(
            job_id=job_id,
            job_mode="manual_generator",
            bundle_files=bundle_files,
            log=log,
        )

    def _run_manual_inputs(
        self,
        *,
        job_id: int,
        job_uuid: str,
        solution_lang: str,
        solution_code: str,
        prompt_ctx: ProblemPromptContext,
        log: DiagnosticLogBuilder,
    ) -> None:
        log.append("generating_outputs", f"Loading staged manual inputs from {job_uuid}/in/")
        self._update_job(
            job_id,
            log,
            status="generating_outputs",
            staging_rel_path=job_uuid,
        )
        staged_entries = list_staged_input_files(self._staging_root, job_uuid)
        if not staged_entries:
            raise _GateFailure(
                "MISSING_MANUAL_INPUTS",
                "No staged .in files found for manual_inputs job",
            )
        staged_inputs: list[_StagedCaseInput] = []
        total_in_bytes = 0
        for case_id, rel_path in staged_entries:
            try:
                raw_in = read_staging_file_bytes(
                    self._staging_root,
                    rel_path,
                    max_bytes=MAX_CASE_FILE_BYTES,
                )
            except StagingPathError as exc:
                raise _GateFailure("INPUT_SIZE_EXCEEDED", str(exc)) from exc
            total_in_bytes += len(raw_in)
            if total_in_bytes > MAX_BUNDLE_BYTES:
                raise _GateFailure(
                    "BUNDLE_TOO_LARGE",
                    f"Manual inputs exceed maximum bundle size of {MAX_BUNDLE_BYTES} bytes",
                )
            staged_inputs.append(
                _StagedCaseInput(case_id=case_id, staging_path=rel_path, data=raw_in, tier=None)
            )

        bundle_files = self._generate_outputs_and_check_limits(
            job_id=job_id,
            job_uuid=job_uuid,
            prompt_ctx=prompt_ctx,
            solution_lang=solution_lang,
            solution_code=solution_code,
            staged_inputs=staged_inputs,
            enforce_large_margin=False,
            log=log,
        )
        self._materialize_and_finish(
            job_id=job_id,
            job_mode="manual_inputs",
            bundle_files=bundle_files,
            log=log,
        )

    def execute_job(self, job_id: int) -> None:
        with self._session_factory() as db:
            job = db.get(TestcaseGenJob, job_id)
            if job is None or job.status == "cancelled":
                return
            problem = db.get(Problem, job.problem_id)
            if problem is None:
                job.status = "failed"
                job.error_code = "PROBLEM_NOT_FOUND"
                job.error_message = "Problem not found"
                job.finished_at = utc_now()
                db.commit()
                return

            job_uuid = job.job_uuid
            job_mode = job.mode
            target_case_count = job.target_case_count
            generator_code = job.generator_code
            generator_lang = job.generator_lang
            solution_code = job.solution_code
            solution_lang = job.solution_lang
            log = DiagnosticLogBuilder(job.diagnostic_log)
            try:
                prompt_ctx = load_original_prompt_context(db, problem)
            except _GateFailure as exc:
                log.append("init", f"Failed: [{exc.code}] {exc.message}")
                job.status = exc.terminal_status
                job.error_code = exc.code
                job.error_message = exc.message
                job.diagnostic_log = log.render()
                job.finished_at = utc_now()
                db.commit()
                return

        try:
            if job_mode == "ai_auto":
                self._run_ai_auto(
                    job_id=job_id,
                    job_uuid=job_uuid,
                    target_case_count=target_case_count,
                    prompt_ctx=prompt_ctx,
                    log=log,
                )
            elif job_mode == "manual_generator":
                if not generator_code or not solution_code:
                    raise _GateFailure(
                        "MISSING_MANUAL_CODE",
                        "manual_generator requires both generator_code and solution_code",
                    )
                norm_gen_lang = normalize_gen_language(generator_lang)
                norm_sol_lang = normalize_gen_language(solution_lang)
                self._run_manual_generator(
                    job_id=job_id,
                    job_uuid=job_uuid,
                    target_case_count=target_case_count,
                    generator_lang=norm_gen_lang,
                    generator_code=generator_code,
                    solution_lang=norm_sol_lang,
                    solution_code=solution_code,
                    prompt_ctx=prompt_ctx,
                    log=log,
                )
            elif job_mode == "manual_inputs":
                if not solution_code:
                    raise _GateFailure(
                        "MISSING_MANUAL_CODE",
                        "manual_inputs requires solution_code",
                    )
                norm_sol_lang = normalize_gen_language(solution_lang)
                self._run_manual_inputs(
                    job_id=job_id,
                    job_uuid=job_uuid,
                    solution_lang=norm_sol_lang,
                    solution_code=solution_code,
                    prompt_ctx=prompt_ctx,
                    log=log,
                )
            else:
                raise _GateFailure("INVALID_MODE", f"Unsupported mode {job_mode!r}")
        except _JobCancelledSignal:
            log.append("cancelled", "Job cancelled; halting without publishing")
            self._update_job(
                job_id,
                log,
                allow_if_cancelled=True,
                status="cancelled",
                error_code="CANCELLED",
                error_message="Job cancelled",
                finished_at=utc_now(),
            )
            logger.info("testcase_gen job cancelled", extra={"job_id": job_id, "job_uuid": job_uuid})
        except _GateFailure as exc:
            log.append(exc.terminal_status, f"[{exc.code}] {exc.message}")
            self._update_job(
                job_id,
                log,
                status=exc.terminal_status,
                error_code=exc.code,
                error_message=exc.message,
                finished_at=utc_now(),
            )
            logger.info(
                "testcase_gen job halted by gate",
                extra={
                    "job_id": job_id,
                    "job_uuid": job_uuid,
                    "status": exc.terminal_status,
                    "error_code": exc.code,
                },
            )
        except LlmGatewayError as exc:
            log.append("failed", f"[{exc.code}] {exc.message}")
            self._update_job(
                job_id,
                log,
                status="failed",
                error_code=exc.code,
                error_message=exc.message,
                finished_at=utc_now(),
            )
            logger.warning(
                "testcase_gen job failed on LLM gateway",
                extra={
                    "job_id": job_id,
                    "job_uuid": job_uuid,
                    "error_code": exc.code,
                    "status_code": exc.status_code,
                },
            )
        except Exception as exc:
            log.append("failed", f"[INTERNAL_ERROR] {type(exc).__name__}: {exc}")
            self._update_job(
                job_id,
                log,
                status="failed",
                error_code="INTERNAL_ERROR",
                error_message=f"{type(exc).__name__}: {exc}",
                finished_at=utc_now(),
            )
            logger.exception(
                "unexpected error executing testcase_gen job",
                extra={"job_id": job_id, "job_uuid": job_uuid},
            )

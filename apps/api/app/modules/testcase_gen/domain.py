from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.modules.importer.bundles import MAX_BUNDLE_FILE_BYTES, MAX_BUNDLE_TOTAL_BYTES
from app.modules.llm.errors import LLM_INVALID_RESPONSE, LlmGatewayError
from app.modules.llm.parsing import extract_code_block, extract_json_object
from app.modules.llm.client import LlmMessage
from app.modules.problems.limits import SUPPORTED_LANGUAGES

TestcaseGenMode = Literal["ai_auto", "manual_generator", "manual_inputs"]
TestcaseGenStatus = Literal[
    "queued",
    "analyzing",
    "generating_solution",
    "verifying_samples",
    "generating_inputs",
    "cross_checking",
    "generating_outputs",
    "materializing",
    "succeeded",
    "halted_spj_required",
    "failed",
    "cancelled",
]
CaseTier = Literal["small", "edge", "large"]

TESTCASE_GEN_MODES: frozenset[str] = frozenset(
    {"ai_auto", "manual_generator", "manual_inputs"}
)
ACTIVE_JOB_STATUSES: frozenset[str] = frozenset(
    {
        "queued",
        "analyzing",
        "generating_solution",
        "verifying_samples",
        "generating_inputs",
        "cross_checking",
        "generating_outputs",
        "materializing",
    }
)
RUNNING_JOB_STATUSES: frozenset[str] = ACTIVE_JOB_STATUSES - {"queued"}
TERMINAL_JOB_STATUSES: frozenset[str] = frozenset(
    {"succeeded", "halted_spj_required", "failed", "cancelled"}
)

DEFAULT_CASE_COUNT = 20
MIN_CASE_COUNT = 1
MAX_CASE_COUNT = 50
MAX_REPAIR_ATTEMPTS = 2
LARGE_RUNTIME_MARGIN_RATIO = 0.8
MAX_CASE_FILE_BYTES = MAX_BUNDLE_FILE_BYTES
MAX_BUNDLE_BYTES = MAX_BUNDLE_TOTAL_BYTES
MAX_DIAGNOSTIC_LOG_CHARS = 256 * 1024

_LANG_ALIASES: dict[str, str] = {
    "cpp": "cpp17",
    "c++": "cpp17",
    "cpp17": "cpp17",
    "c++17": "cpp17",
    "cpp20": "cpp20",
    "c++20": "cpp20",
    "py": "python3",
    "python": "python3",
    "python3": "python3",
    "go": "go",
    "golang": "go",
    "java": "java21",
    "java21": "java21",
}


@dataclass(frozen=True)
class CaseTierSpec:
    case_id: str
    tier: CaseTier
    seed: int

    @property
    def generator_stdin(self) -> str:
        return f"{self.tier} {self.seed}\n"


@dataclass(frozen=True)
class SampleCase:
    index: int
    input_text: str
    output_text: str
    explanation: str | None = None


@dataclass(frozen=True)
class ProblemPromptContext:
    problem_id: int
    problem_code: str
    difficulty: str
    time_limit_ms: int
    memory_limit_kb: int
    strict_limits: bool
    language_limit_overrides: Mapping[str, Any] | None
    statement_lang: str
    title: str
    description_md: str
    input_format_md: str
    output_format_md: str
    constraints_and_hints_md: str
    samples: tuple[SampleCase, ...]


@dataclass(frozen=True)
class SpjAnalysisResult:
    requires_spj: bool
    reason: str


@dataclass(frozen=True)
class GeneratedCodeArtifact:
    language: str
    source_code: str


class DiagnosticLogBuilder:
    def __init__(self, initial: str | None = None) -> None:
        self._lines: list[str] = []
        if initial:
            self._lines.extend(initial.splitlines())

    def append(self, phase: str, message: str) -> None:
        ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        cleaned = message.rstrip("\r\n")
        self._lines.append(f"[{ts}] [{phase}] {cleaned}")

    def render(self) -> str:
        full = "\n".join(self._lines)
        if len(full) <= MAX_DIAGNOSTIC_LOG_CHARS:
            return full
        marker = "\n... [diagnostic log truncated] ...\n"
        tail_budget = MAX_DIAGNOSTIC_LOG_CHARS - len(marker)
        return marker + full[-tail_budget:]


def normalize_gen_language(raw: str | None, *, default: str | None = None) -> str:
    if raw is None or not raw.strip():
        if default is not None:
            return default
        raise ValueError("language is required")
    key = raw.strip().lower()
    mapped = _LANG_ALIASES.get(key)
    if mapped is not None and mapped in SUPPORTED_LANGUAGES:
        return mapped
    allowed = ", ".join(SUPPORTED_LANGUAGES)
    raise ValueError(f"Unsupported language {raw!r}; expected one of: {allowed}")


def build_case_plan(
    target_case_count: int = DEFAULT_CASE_COUNT,
    *,
    base_seed: int = 1001,
) -> tuple[CaseTierSpec, ...]:
    if not (MIN_CASE_COUNT <= target_case_count <= MAX_CASE_COUNT):
        raise ValueError(
            f"target_case_count must be between {MIN_CASE_COUNT} and {MAX_CASE_COUNT} (got {target_case_count})"
        )

    if target_case_count == 1:
        tiers: list[CaseTier] = ["small"]
    elif target_case_count == 2:
        tiers = ["small", "large"]
    else:
        small_cnt = max(1, int(round(target_case_count * 0.25)))
        edge_cnt = max(1, int(round(target_case_count * 0.25)))
        if small_cnt + edge_cnt >= target_case_count:
            edge_cnt = max(1, target_case_count - small_cnt - 1)
        large_cnt = target_case_count - small_cnt - edge_cnt
        tiers = (["small"] * small_cnt) + (["edge"] * edge_cnt) + (["large"] * large_cnt)

    return tuple(
        CaseTierSpec(
            case_id=f"{idx:03d}",
            tier=tier,
            seed=base_seed + idx - 1,
        )
        for idx, tier in enumerate(tiers, start=1)
    )


def _normalize_standard_lines(raw: str) -> list[str]:
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip(" \t") for line in normalized.split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    return lines


def compare_outputs_standard(expected: str, actual: str) -> tuple[bool, str]:
    exp_lines = _normalize_standard_lines(expected)
    act_lines = _normalize_standard_lines(actual)
    if exp_lines == act_lines:
        return True, ""

    max_len = max(len(exp_lines), len(act_lines))
    for idx in range(max_len):
        exp_line = exp_lines[idx] if idx < len(exp_lines) else "<EOF>"
        act_line = act_lines[idx] if idx < len(act_lines) else "<EOF>"
        if exp_line != act_line:
            return (
                False,
                f"line {idx + 1} mismatch: expected {exp_line[:160]!r}, got {act_line[:160]!r}",
            )
    return False, "output mismatch"


def compute_large_runtime_limit_ms(effective_time_limit_ms: int) -> int:
    if effective_time_limit_ms <= 0:
        raise ValueError("effective_time_limit_ms must be positive")
    return int(math.floor(effective_time_limit_ms * LARGE_RUNTIME_MARGIN_RATIO))


def exceeds_large_runtime_margin(time_ms: int, effective_time_limit_ms: int) -> bool:
    return time_ms > compute_large_runtime_limit_ms(effective_time_limit_ms)


def _format_problem_prompt(ctx: ProblemPromptContext) -> str:
    sample_blocks: list[str] = []
    for sample in ctx.samples:
        block = (
            f"### Sample {sample.index}\n"
            f"Input:\n```\n{sample.input_text}\n```\n"
            f"Output:\n```\n{sample.output_text}\n```"
        )
        if sample.explanation:
            block += f"\nExplanation:\n{sample.explanation}"
        sample_blocks.append(block)
    samples_text = "\n\n".join(sample_blocks)
    return (
        f"Problem Code: {ctx.problem_code}\n"
        f"Difficulty: {ctx.difficulty}\n"
        f"Original Language: {ctx.statement_lang}\n"
        f"Time Limit: {ctx.time_limit_ms} ms\n"
        f"Memory Limit: {ctx.memory_limit_kb} KiB\n"
        f"Title: {ctx.title}\n\n"
        f"## Description\n{ctx.description_md}\n\n"
        f"## Input Format\n{ctx.input_format_md}\n\n"
        f"## Output Format\n{ctx.output_format_md}\n\n"
        f"## Constraints & Hints\n{ctx.constraints_and_hints_md}\n\n"
        f"## Samples\n{samples_text}"
    )


def build_analyze_spj_messages(ctx: ProblemPromptContext) -> list[LlmMessage]:
    return [
        LlmMessage(
            role="system",
            content=(
                "You analyze competitive programming problems for automated test data generation. "
                "Decide whether a problem requires a Special Judge (constructive problem, multiple "
                "valid answers, arbitrary order accepted, or interactive output) rather than standard "
                "exact output comparison. Return ONLY a JSON object with keys: "
                '{"requires_spj": boolean, "reason": string}.'
            ),
        ),
        LlmMessage(
            role="user",
            content=f"[TASK:ANALYZE_SPJ]\n\n{_format_problem_prompt(ctx)}",
        ),
    ]


def build_solution_messages(ctx: ProblemPromptContext) -> list[LlmMessage]:
    return [
        LlmMessage(
            role="system",
            content=(
                "You write optimal competitive programming reference solutions in C++17 (cpp17) "
                "or Python 3 (python3). Prefer cpp17 for speed and reliability within tight time limits. "
                "Return ONLY a JSON object with keys "
                '{"language": "cpp17" | "cpp20" | "python3" | "go" | "java21", "code": "..."} '
                "or a single fenced code block."
            ),
        ),
        LlmMessage(
            role="user",
            content=(
                f"[TASK:GENERATE_SOLUTION]\n"
                f"Write a fast, bug-free reference solution that passes all constraints and samples.\n\n"
                f"{_format_problem_prompt(ctx)}"
            ),
        ),
    ]


def build_repair_solution_messages(
    ctx: ProblemPromptContext,
    *,
    previous_lang: str,
    previous_code: str,
    feedback: str,
    attempt: int,
) -> list[LlmMessage]:
    return [
        LlmMessage(
            role="system",
            content=(
                "You repair competitive programming reference solutions based on Judge Engine "
                "compiler and sample test diagnostics. Return ONLY a JSON object with keys "
                '{"language": "cpp17" | "cpp20" | "python3" | "go" | "java21", "code": "..."} '
                "or a single fenced code block."
            ),
        ),
        LlmMessage(
            role="user",
            content=(
                f"[TASK:REPAIR_SOLUTION]\n"
                f"Repair Attempt: {attempt}\n\n"
                f"{_format_problem_prompt(ctx)}\n\n"
                f"## Previous Solution ({previous_lang})\n"
                f"```{previous_lang}\n{previous_code}\n```\n\n"
                f"## Judge Engine Sample Verification Failure\n{feedback}\n\n"
                f"Fix the bug and return the complete corrected solution."
            ),
        ),
    ]


def build_generator_messages(
    ctx: ProblemPromptContext,
    *,
    target_case_count: int,
) -> list[LlmMessage]:
    return [
        LlmMessage(
            role="system",
            content=(
                "You write deterministic competitive programming test input generators. "
                "The generator MUST read two whitespace-separated tokens from stdin: `<tier> <seed>`, "
                "where `<tier>` is one of `small`, `edge`, or `large`, and `<seed>` is a 64-bit integer. "
                "For `small`, keep input size small (n <= 10) for brute-force cross-checking. "
                "For `edge`, generate boundary/corner cases (min/max values, zeros, duplicates, degenerate cases). "
                "For `large`, generate maximum-constraint stress inputs within the problem limits. "
                "Print exactly ONE valid test case input to stdout and exit 0. "
                "Return ONLY a JSON object with keys "
                '{"language": "cpp17" | "cpp20" | "python3" | "go" | "java21", "code": "..."} '
                "or a single fenced code block."
            ),
        ),
        LlmMessage(
            role="user",
            content=(
                f"[TASK:GENERATE_INPUT_GENERATOR]\n"
                f"Target Case Count: {target_case_count}\n\n"
                f"{_format_problem_prompt(ctx)}"
            ),
        ),
    ]


def build_brute_force_messages(ctx: ProblemPromptContext) -> list[LlmMessage]:
    return [
        LlmMessage(
            role="system",
            content=(
                "You write simple, obviously-correct brute-force solutions for competitive "
                "programming problems to cross-check an optimized solution on small inputs (n <= 10). "
                "Prioritize simplicity and guaranteed correctness over asymptotic speed. "
                "Return ONLY a JSON object with keys "
                '{"language": "cpp17" | "cpp20" | "python3" | "go" | "java21", "code": "..."} '
                "or a single fenced code block."
            ),
        ),
        LlmMessage(
            role="user",
            content=(
                f"[TASK:GENERATE_BRUTE_FORCE]\n"
                f"Write a brute-force solution for small test cases (n <= 10).\n\n"
                f"{_format_problem_prompt(ctx)}"
            ),
        ),
    ]


def parse_spj_analysis(content: str) -> SpjAnalysisResult:
    data = extract_json_object(content)
    raw_flag = data.get("requires_spj")
    if not isinstance(raw_flag, bool):
        raise LlmGatewayError(
            LLM_INVALID_RESPONSE,
            "SPJ analysis JSON must include boolean 'requires_spj'",
        )
    raw_reason = data.get("reason")
    reason = (
        raw_reason.strip()
        if isinstance(raw_reason, str) and raw_reason.strip()
        else ("Problem requires a Special Judge" if raw_flag else "Standard checker applies")
    )
    return SpjAnalysisResult(requires_spj=raw_flag, reason=reason)


def parse_code_response(
    content: str,
    *,
    default_lang: str = "cpp17",
) -> GeneratedCodeArtifact:
    lang_hint, code = extract_code_block(
        content,
        preferred_langs=("cpp17", "cpp20", "cpp", "c++", "python3", "python", "py", "go", "java21", "java"),
    )
    cleaned_code = code.strip("\r\n") + "\n"
    if not cleaned_code.strip():
        raise LlmGatewayError(LLM_INVALID_RESPONSE, "LLM returned blank source code")
    try:
        lang = normalize_gen_language(lang_hint, default=default_lang)
    except ValueError as exc:
        raise LlmGatewayError(LLM_INVALID_RESPONSE, str(exc)) from exc
    return GeneratedCodeArtifact(language=lang, source_code=cleaned_code)

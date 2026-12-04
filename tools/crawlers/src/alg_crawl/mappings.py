from __future__ import annotations

import importlib.resources
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from alg_crawl.models import DifficultyTier, ImporterChecker

_YEAR_RE = re.compile(r"(?<!\d)(19[89]\d|20\d{2})(?!\d)")
_SHORT_YEAR_RE = re.compile(r"(?i)(?:NOIP|CSP-[JS]|NOI|USACO)\s*'?(\d{2})(?:\b|[A-Z])")


@dataclass(frozen=True)
class LuoguDifficultySpec:
    difficulty: DifficultyTier
    label: str


@dataclass(frozen=True)
class ContestSeriesRule:
    pattern: re.Pattern[str]
    series: str


@dataclass(frozen=True)
class CrawlerMappings:
    luogu_native_prefixes: tuple[str, ...]
    luogu_difficulty_levels: Mapping[int, LuoguDifficultySpec]
    cf_easy_max: int
    cf_medium_max: int
    cf_default: DifficultyTier
    atcoder_series_difficulty: Mapping[str, Mapping[str, DifficultyTier]]
    luogu_tag_ids: Mapping[int, str]
    tag_aliases: Mapping[str, str]
    contest_series_rules: tuple[ContestSeriesRule, ...]
    float_tolerance_patterns: tuple[re.Pattern[str], ...]
    custom_spj_patterns: tuple[re.Pattern[str], ...]
    interactive_tags: frozenset[str]
    interactive_patterns: tuple[re.Pattern[str], ...]
    submit_answer_tags: frozenset[str]
    submit_answer_patterns: tuple[re.Pattern[str], ...]

    def is_luogu_native(self, external_id: str) -> bool:
        upper = external_id.strip().upper()
        for prefix in self.luogu_native_prefixes:
            if upper.startswith(prefix) and upper[len(prefix) :].isdigit():
                return True
        return False

    def map_luogu_difficulty(self, level: int | None) -> tuple[DifficultyTier, str | None]:
        if level is None:
            return "medium", None
        spec = self.luogu_difficulty_levels.get(int(level))
        if spec is None:
            return "medium", str(level)
        return spec.difficulty, spec.label

    def map_codeforces_difficulty(self, rating: int | None) -> tuple[DifficultyTier, str | None]:
        if rating is None:
            return self.cf_default, None
        label = f"CF {rating}"
        if rating <= self.cf_easy_max:
            return "easy", label
        if rating <= self.cf_medium_max:
            return "medium", label
        return "hard", label

    def map_atcoder_difficulty(
        self, contest_id: str, task_letter: str
    ) -> tuple[DifficultyTier, str]:
        series_match = re.match(r"^([a-zA-Z]+)", contest_id.strip())
        series_key = series_match.group(1).lower() if series_match else "default"
        letter = task_letter.strip().upper()
        table = self.atcoder_series_difficulty.get(
            series_key,
            self.atcoder_series_difficulty.get("default", {}),
        )
        tier: DifficultyTier = table.get(letter, "medium")
        label = f"{series_key.upper()}-{letter}" if series_match else letter
        return tier, label

    def map_tags(
        self,
        raw_tags: Sequence[str | int],
        *,
        is_luogu: bool = False,
    ) -> list[str]:
        resolved: list[str] = []
        seen: set[str] = set()
        for raw in raw_tags:
            canonical: str | None = None
            if is_luogu and isinstance(raw, int):
                canonical = self.luogu_tag_ids.get(raw)
            elif isinstance(raw, int):
                canonical = self.luogu_tag_ids.get(raw)
            elif isinstance(raw, str):
                trimmed = raw.strip()
                if trimmed:
                    if is_luogu and trimmed.isdigit():
                        canonical = self.luogu_tag_ids.get(int(trimmed))
                    if canonical is None:
                        canonical = self.tag_aliases.get(trimmed.lower())
            if canonical and canonical not in seen:
                seen.add(canonical)
                resolved.append(canonical)
        return resolved[:32]

    def detect_contest_metadata(self, *texts: str | None) -> tuple[str | None, int | None]:
        series: str | None = None
        year: int | None = None
        for text in texts:
            if not text:
                continue
            if series is None:
                for rule in self.contest_series_rules:
                    if rule.pattern.search(text):
                        series = rule.series
                        break
            if year is None:
                m4 = _YEAR_RE.search(text)
                if m4:
                    cand = int(m4.group(1))
                    if 1970 <= cand <= 2100:
                        year = cand
                else:
                    m2 = _SHORT_YEAR_RE.search(text)
                    if m2:
                        two = int(m2.group(1))
                        year = 2000 + two if two <= 69 else 1900 + two
        return series, year

    def detect_checker(self, *texts: str) -> tuple[ImporterChecker | None, list[str]]:
        combined = "\n".join(t for t in texts if t)
        warnings: list[str] = []
        for pat in self.float_tolerance_patterns:
            m = pat.search(combined)
            if m:
                eps = _extract_eps_from_match(m)
                return ImporterChecker(mode="float_tolerance", eps=eps), warnings
        for pat in self.custom_spj_patterns:
            if pat.search(combined):
                warnings.append("checker_heuristic:custom_spj_detected")
                return ImporterChecker(mode="custom_spj"), warnings
        return None, warnings

    def detect_unsupported_reason(
        self,
        *,
        tags: Sequence[str],
        texts: Sequence[str],
        sample_count: int,
    ) -> str | None:
        lower_tags = {t.strip().lower() for t in tags if t and t.strip()}
        if lower_tags & self.interactive_tags:
            return "interactive"
        if lower_tags & self.submit_answer_tags:
            return "submit_answer"
        combined = "\n".join(t for t in texts if t)
        for pat in self.interactive_patterns:
            if pat.search(combined):
                return "interactive"
        for pat in self.submit_answer_patterns:
            if pat.search(combined):
                return "submit_answer"
        if sample_count == 0:
            return "no_samples"
        return None


def _extract_eps_from_match(match: re.Match[str]) -> float:
    for group in match.groups():
        if group is not None:
            try:
                exp = int(group)
                if -15 <= exp <= -1:
                    return float(10**exp)
            except ValueError:
                pass
    token = match.group(0)
    dec_match = re.search(r"0\.0*1", token)
    if dec_match:
        try:
            return float(dec_match.group(0))
        except ValueError:
            pass
    return 1e-6


def default_mappings_path() -> Path | None:
    repo_candidate = Path(__file__).resolve().parents[2] / "config" / "mappings.yaml"
    if repo_candidate.is_file():
        return repo_candidate
    pkg_candidate = Path(__file__).resolve().parent / "config" / "mappings.yaml"
    if pkg_candidate.is_file():
        return pkg_candidate
    return None


def load_mappings(path: str | Path | None = None) -> CrawlerMappings:
    raw_text: str
    if path is not None:
        raw_text = Path(path).read_text(encoding="utf-8")
    else:
        local = default_mappings_path()
        if local is not None:
            raw_text = local.read_text(encoding="utf-8")
        else:
            raw_text = (
                importlib.resources.files("alg_crawl.config")
                .joinpath("mappings.yaml")
                .read_text(encoding="utf-8")
            )

    data: dict[str, Any] = yaml.safe_load(raw_text) or {}
    luogu_cfg = data.get("luogu") or {}
    cf_cfg = data.get("codeforces") or {}
    at_cfg = data.get("atcoder") or {}
    tags_cfg = data.get("tags") or {}
    contest_cfg = data.get("contest_series") or {}
    checker_cfg = data.get("checker") or {}
    unsup_cfg = data.get("unsupported") or {}

    luogu_prefixes = tuple(
        str(p).strip().upper() for p in (luogu_cfg.get("native_prefixes") or ["P", "B"])
    )
    luogu_levels: dict[int, LuoguDifficultySpec] = {}
    for raw_k, raw_v in (luogu_cfg.get("difficulty_levels") or {}).items():
        luogu_levels[int(raw_k)] = LuoguDifficultySpec(
            difficulty=raw_v["difficulty"],
            label=str(raw_v["label"]),
        )

    cf_thresh = cf_cfg.get("rating_thresholds") or {}
    cf_easy_max = int(cf_thresh.get("easy_max", 1300))
    cf_medium_max = int(cf_thresh.get("medium_max", 1900))
    cf_default: DifficultyTier = cf_thresh.get("default", "medium")

    at_series_map: dict[str, dict[str, DifficultyTier]] = {}
    for series_key, letter_map in (at_cfg.get("series_letter_difficulty") or {}).items():
        at_series_map[str(series_key).lower()] = {
            str(letter).upper(): tier for letter, tier in (letter_map or {}).items()
        }

    luogu_tag_ids = {int(k): str(v).strip() for k, v in (tags_cfg.get("luogu_ids") or {}).items()}
    tag_aliases = {
        str(k).strip().lower(): str(v).strip()
        for k, v in (tags_cfg.get("aliases") or {}).items()
    }

    contest_rules = tuple(
        ContestSeriesRule(pattern=re.compile(item["pattern"]), series=str(item["series"]))
        for item in (contest_cfg.get("patterns") or [])
    )

    return CrawlerMappings(
        luogu_native_prefixes=luogu_prefixes,
        luogu_difficulty_levels=luogu_levels,
        cf_easy_max=cf_easy_max,
        cf_medium_max=cf_medium_max,
        cf_default=cf_default,
        atcoder_series_difficulty=at_series_map,
        luogu_tag_ids=luogu_tag_ids,
        tag_aliases=tag_aliases,
        contest_series_rules=contest_rules,
        float_tolerance_patterns=tuple(
            re.compile(p) for p in (checker_cfg.get("float_tolerance_patterns") or [])
        ),
        custom_spj_patterns=tuple(
            re.compile(p) for p in (checker_cfg.get("custom_spj_patterns") or [])
        ),
        interactive_tags=frozenset(
            str(t).strip().lower() for t in (unsup_cfg.get("interactive_tags") or [])
        ),
        interactive_patterns=tuple(
            re.compile(p) for p in (unsup_cfg.get("interactive_patterns") or [])
        ),
        submit_answer_tags=frozenset(
            str(t).strip().lower() for t in (unsup_cfg.get("submit_answer_tags") or [])
        ),
        submit_answer_patterns=tuple(
            re.compile(p) for p in (unsup_cfg.get("submit_answer_patterns") or [])
        ),
    )

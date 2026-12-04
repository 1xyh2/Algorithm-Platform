from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field

from app.modules.problems.schemas import TranslationSource
from app.modules.translation.domain import TranslationStatusValue, TranslationTrigger


class TranslationStatusResponse(BaseModel):
    problem_id: int
    problem_code: str
    status: TranslationStatusValue
    job_id: str | None = None
    source_lang: str | None = None
    target_lang: str = "zh"
    trigger: TranslationTrigger | None = None
    llm_configured: bool
    has_zh_translation: bool
    zh_is_stale: bool
    zh_translation_source: TranslationSource | None = None
    translation_warnings: list[str] = Field(default_factory=list)
    retry_used: bool = False
    model: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    updated_at: dt.datetime | None = None

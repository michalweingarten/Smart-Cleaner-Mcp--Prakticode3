"""Pydantic input models: business validation on top of the JSON Schema FastMCP generates."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from smart_cleaner.config import MAX_RESULTS_CAP, MAX_TIMEOUT_SEC


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScanIn(_Strict):
    path: str = Field(min_length=1, max_length=4096)
    max_results: int = Field(50, ge=1, le=MAX_RESULTS_CAP)
    timeout_sec: int = Field(60, ge=1, le=MAX_TIMEOUT_SEC)

    @field_validator("path")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("path must not be blank")
        return v.strip()


class LargeFilesIn(ScanIn):
    min_size_mb: float = Field(100, gt=0, le=1_000_000)


class OldFilesIn(ScanIn):
    older_than_days: int = Field(180, ge=1, le=36_500)
    min_size_kb: int = Field(0, ge=0)


class DuplicatesIn(ScanIn):
    min_size_kb: int = Field(1, ge=0)


class EmptyFoldersIn(ScanIn):
    pass


class OldProjectsIn(ScanIn):
    inactive_days: int = Field(180, ge=1, le=36_500)


class _Confirmable(_Strict):
    confirm: bool = False
    confirmation_token: str | None = None

    @model_validator(mode="after")
    def _token_when_confirming(self) -> "_Confirmable":
        if self.confirm and not self.confirmation_token:
            raise ValueError(
                "confirmation_token is required when confirm=true; call first with confirm=false"
            )
        return self


class SafeDeleteIn(_Confirmable):
    paths: list[str] = Field(min_length=1, max_length=200)

    @field_validator("paths")
    @classmethod
    def _clean(cls, v: list[str]) -> list[str]:
        cleaned = [p.strip() for p in v if p and p.strip()]
        if not cleaned:
            raise ValueError("paths must contain at least one non-empty path")
        return list(dict.fromkeys(cleaned))  # de-duplicate, keep order


class RestoreIn(_Strict):
    item_ids: list[str] = Field(min_length=1, max_length=200)


class PurgeIn(_Confirmable):
    item_ids: list[str] | None = Field(None, max_length=1000)

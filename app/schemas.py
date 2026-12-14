"""Pydantic v2 request and response schemas for the MuleGraph REST API."""

from __future__ import annotations

from typing import Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.config import (
    ALERT_DEDUPE_MAX,
    ALERT_DEDUPE_MIN,
    ALERT_THRESHOLD_MAX,
    ALERT_THRESHOLD_MIN,
    CRITICAL_THRESHOLD_MAX,
    CRITICAL_THRESHOLD_MIN,
)


class TransactionIn(BaseModel):
    """Single incoming transaction payload."""

    model_config = ConfigDict(extra="forbid")

    ts: str = Field(..., min_length=4, max_length=64)
    src: str = Field(..., min_length=1, max_length=128)
    dst: str = Field(..., min_length=1, max_length=128)
    amt: float = Field(..., gt=0)
    fmt: str = Field(default="Wire", max_length=64)

    @field_validator("ts")
    @classmethod
    def validate_ts(cls, value: str) -> str:
        parsed = pd.to_datetime(value, utc=True, errors="coerce")
        if pd.isna(parsed):
            raise ValueError("Invalid timestamp; expected ISO-8601 format.")
        return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")

    @field_validator("src", "dst")
    @classmethod
    def validate_account_id(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Account ID cannot be blank.")
        return stripped

    @model_validator(mode="after")
    def validate_distinct_endpoints(self) -> "TransactionIn":
        if self.src == self.dst:
            raise ValueError("Self-transfers (src == dst) are not permitted.")
        return self


class AlertPatchIn(BaseModel):
    """Alert status update payload."""

    model_config = ConfigDict(extra="forbid")
    status: Literal["new", "acknowledged", "dismissed"]


class ReplaySpeedIn(BaseModel):
    """Replay speed multiplier payload."""

    model_config = ConfigDict(extra="forbid")
    speed: int = Field(..., ge=1, le=50)


class CaseCreateIn(BaseModel):
    """Create a case from either a ring_id or an explicit list of accounts."""

    model_config = ConfigDict(extra="forbid")

    ring_id: int | None = Field(default=None, ge=1)
    accounts: list[str] | None = None
    title: str | None = Field(default=None, max_length=300)
    priority: Literal["low", "medium", "high"] = "medium"
    summary: str | None = Field(default="", max_length=2000)
    assignee: str | None = Field(default="", max_length=128)
    k: int = Field(default=200, ge=10, le=5000)
    min_size: int = Field(default=3, ge=2, le=100)


class CasePatchIn(BaseModel):
    """Update mutable case fields."""

    model_config = ConfigDict(extra="forbid")

    status: (
        Literal[
            "open",
            "under_review",
            "hold_recommended",
            "closed_false_positive",
            "closed_confirmed",
        ]
        | None
    ) = None
    priority: Literal["low", "medium", "high"] | None = None
    assignee: str | None = Field(default=None, max_length=128)


class CaseNoteIn(BaseModel):
    """Append a note to a case."""

    model_config = ConfigDict(extra="forbid")
    note: str = Field(..., min_length=1, max_length=2000)


class SettingsIn(BaseModel):
    """Alert threshold, critical threshold, auto-simulated freeze, and dedupe settings."""

    model_config = ConfigDict(extra="forbid")

    alert_threshold: float = Field(..., ge=ALERT_THRESHOLD_MIN, le=ALERT_THRESHOLD_MAX)
    alert_dedupe_minutes: int = Field(..., ge=ALERT_DEDUPE_MIN, le=ALERT_DEDUPE_MAX)
    critical_threshold: float | None = Field(default=None, ge=CRITICAL_THRESHOLD_MIN, le=CRITICAL_THRESHOLD_MAX)
    auto_simulated_freeze: bool | None = None


class ReportGenerateIn(BaseModel):
    """Generate and persistently store a LIVE or DATA_ANALYSIS investigation report."""

    model_config = ConfigDict(extra="forbid")

    analysis_type: Literal["LIVE", "DATA_ANALYSIS"] = "LIVE"
    session_id: str | None = Field(default=None, max_length=64)
    ring_id: int | None = Field(default=None, ge=1)


class ResetLiveIn(BaseModel):
    """Explicit confirmation payload for resetting live database tables."""

    model_config = ConfigDict(extra="forbid")
    confirm: bool


class UploadInitIn(BaseModel):
    """Chunked resumable CSV upload initialization payload."""

    model_config = ConfigDict(extra="forbid")

    filename: str = Field(..., min_length=1, max_length=255)
    total_size: int = Field(..., gt=0)
    chunk_size: int = Field(default=8 * 1024 * 1024, ge=65536, le=16 * 1024 * 1024)
    sha256: str | None = Field(default=None, max_length=64)


class UploadCompleteIn(BaseModel):
    """Optional column mapping overrides when completing a chunked upload."""

    model_config = ConfigDict(extra="forbid")
    column_mapping: dict[str, str] | None = None


class FreezeActionIn(BaseModel):
    """Freeze recommendation / simulated freeze / clearance payload."""

    model_config = ConfigDict(extra="forbid")

    rationale: str = Field(default="", max_length=2000)
    ring_id: int | None = Field(default=None, ge=1)
    rec_id: int | None = Field(default=None, ge=1)


class AssistantQueryIn(BaseModel):
    """Grounded AI Investigation Assistant query payload."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1, max_length=500)
    ring_id: int | None = Field(default=None, ge=1)
    acc: str | None = Field(default=None, max_length=128)

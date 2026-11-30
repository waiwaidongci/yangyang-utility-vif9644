from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.domain.contract import CHANNELS
from src.enums import CombinationState


class BatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=3, max_length=120, pattern=r"^[^/\\]+$")
    vif_limit: float = Field(5, ge=2, le=15)


class BatchItem(BaseModel):
    id: UUID
    name: str
    vif_limit: float
    revision: int
    created_at: datetime


class SubmissionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    station: str = Field(min_length=1, max_length=60, pattern=r"^[A-Za-z0-9._-]+$")
    version: int = Field(ge=1, le=100000)
    count: int = Field(ge=1, le=5000)
    sums: list[float] = Field(min_length=len(CHANNELS), max_length=len(CHANNELS))
    cross: list[list[float]] = Field(min_length=len(CHANNELS), max_length=len(CHANNELS))

    @field_validator("cross")
    @classmethod
    def square(cls, value):
        if any(len(row) != len(CHANNELS) for row in value):
            raise ValueError(f"cross must be a {len(CHANNELS)}×{len(CHANNELS)} matrix.")
        return value


class SubmissionItem(BaseModel):
    id: UUID
    batch_id: UUID
    station: str
    version: int
    count: int
    sums: list[float]
    cross: list[list[float]]
    payload_sha256: str
    effective: bool
    created_at: datetime


class SubmissionResult(BaseModel):
    submission: SubmissionItem
    effective: bool
    replayed: bool


class DiagnosticIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vif_limit: float | None = Field(default=None, ge=2, le=15)


class DiagnosticItem(BaseModel):
    id: UUID
    batch_id: UUID
    version: int
    revision: int
    vif_limit: float
    stations: list[dict[str, Any]]
    pooled: dict[str, Any]
    result: dict[str, Any]
    handoff: dict[str, Any]
    verdict: Literal["approve", "reject"] | None
    note: str | None
    approved_at: datetime | None
    created_at: datetime


class DiagnosticReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    verdict: Literal["approve", "reject"]
    note: str = Field(min_length=8, max_length=600)


class ModelInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=3, max_length=120, pattern=r"^[^/\\]+$")
    batch_id: UUID


class ModelItem(BaseModel):
    id: UUID
    name: str
    batch_id: UUID
    created_at: datetime


class CombinationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    diagnostic_id: UUID
    channels: list[str] = Field(min_length=1, max_length=len(CHANNELS))
    note: str = Field(min_length=8, max_length=600)

    @field_validator("channels")
    @classmethod
    def known_and_unique(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("channels must be unique.")
        unknown = [channel for channel in value if channel not in CHANNELS]
        if unknown:
            raise ValueError(f"unknown channels: {', '.join(unknown)}.")
        return value


class CombinationItem(BaseModel):
    id: UUID
    model_id: UUID
    diagnostic_id: UUID
    channels: list[str]
    state: CombinationState
    note: str | None
    decided_at: datetime | None
    created_at: datetime


class FetchItem(BaseModel):
    id: UUID
    model_id: UUID
    combination_id: UUID
    batch_id: UUID
    revision: int
    station_versions: list[dict[str, Any]]
    result: dict[str, Any]
    replayed: bool
    created_at: datetime

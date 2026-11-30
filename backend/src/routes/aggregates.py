from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.aggregates import (
    BatchInput, BatchItem, CombinationInput, CombinationItem, DiagnosticIssue,
    DiagnosticItem, DiagnosticReviewInput, FetchItem, ModelInput, ModelItem,
    SubmissionInput, SubmissionResult,
)
from src.services import aggregates


router = APIRouter(tags=["Station aggregates"])


@router.post("/aggregate-batches", response_model=BatchItem, status_code=201)
def create_batch(data: BatchInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"agg-batch:{user['id']}", 8):
        raise Problem(429, "batch_limited", "Aggregate batch creation quota reached.")
    return aggregates.create_batch(data.name, data.vif_limit, user["id"])


@router.get("/aggregate-batches", response_model=list[BatchItem])
def list_batches(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return aggregates.list_batches(limit, offset)


@router.get("/aggregate-batches/{batch_id}")
def batch_detail(batch_id: UUID, _user=Depends(current_user)):
    return aggregates.batch_detail(batch_id)


@router.post("/aggregate-batches/{batch_id}/submissions", response_model=SubmissionResult, status_code=201)
def submit(
    batch_id: UUID,
    data: SubmissionInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"agg-submit:{user['id']}", 60):
        raise Problem(429, "submission_limited", "Submission quota reached.")
    return aggregates.submit(batch_id, data.station, data.model_dump(), user["id"], key)


@router.get("/aggregate-batches/{batch_id}/submissions")
def station_history(
    batch_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return aggregates.station_history(batch_id, limit, offset)


@router.post("/aggregate-batches/{batch_id}/diagnostics", response_model=DiagnosticItem, status_code=201)
def issue_diagnostic(
    batch_id: UUID,
    data: DiagnosticIssue = DiagnosticIssue(),
    user=Depends(require(Role.ANALYST)),
):
    return aggregates.issue(batch_id, data.vif_limit, user["id"])


@router.get("/aggregate-batches/{batch_id}/diagnostics")
def list_diagnostics(
    batch_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return aggregates.read_diagnostics(batch_id, limit, offset)


@router.get("/aggregate-batches/{batch_id}/diagnostics/latest", response_model=DiagnosticItem)
def latest_diagnostic(batch_id: UUID, _user=Depends(current_user)):
    return aggregates.latest_diagnostic(batch_id)


@router.get("/aggregate-batches/{batch_id}/diagnostics/{version}", response_model=DiagnosticItem)
def read_diagnostic(batch_id: UUID, version: int, _user=Depends(current_user)):
    return aggregates.read_diagnostic(batch_id, version)


@router.put("/diagnostics/{diagnostic_id}/review", response_model=DiagnosticItem)
def review_diagnostic(
    diagnostic_id: UUID,
    data: DiagnosticReviewInput,
    user=Depends(require(Role.REVIEWER)),
):
    return aggregates.review(diagnostic_id, data.verdict, data.note, user["id"])


@router.post("/loss-models", response_model=ModelItem, status_code=201)
def create_model(data: ModelInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"loss-model:{user['id']}", 8):
        raise Problem(429, "model_limited", "Loss model creation quota reached.")
    return aggregates.create_model(data.name, data.batch_id, user["id"])


@router.get("/loss-models", response_model=list[ModelItem])
def list_models(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return aggregates.list_models(limit, offset)


@router.get("/loss-models/{model_id}")
def model_detail(model_id: UUID, _user=Depends(current_user)):
    return aggregates.model_detail(model_id)


@router.post("/loss-models/{model_id}/combinations", response_model=CombinationItem, status_code=201)
def approve_combination(
    model_id: UUID,
    data: CombinationInput,
    user=Depends(require(Role.REVIEWER)),
):
    return aggregates.approve_combination(
        model_id, data.diagnostic_id, data.channels, user["id"], data.note,
    )


@router.get("/loss-models/{model_id}/fetches", response_model=list[FetchItem])
def fetch_history(
    model_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return aggregates.fetch_history(model_id, limit, offset)


@router.post("/loss-models/{model_id}/fetch", response_model=FetchItem, status_code=201)
def fetch(
    model_id: UUID,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"loss-fetch:{user['id']}", 30):
        raise Problem(429, "fetch_limited", "Fetch quota reached.")
    return aggregates.fetch(model_id, user["id"], key)

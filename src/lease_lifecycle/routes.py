"""HTTP routes + FastAPI application factory.

Each lifecycle endpoint runs its service call inside `with session.begin():`
so the whole operation commits atomically; a failure inside the service raises,
the transaction rolls back and nothing is persisted.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import service
from .db import make_session_factory
from .schemas import (
    ChangeRequest,
    ChangeResponse,
    RenewalRequest,
    RenewalResponse,
    TerminationRequest,
    TerminationResponse,
    WorkstationStatusResponse,
)
from .service import (
    LeaseAlreadyRenewedError,
    LeaseNotActiveError,
    LeaseNotFoundError,
    TermAlreadyEndedError,
    TermBeforeStartError,
    WorkstationAlreadyOnLeaseError,
    WorkstationConflictError,
    workstation_status_as_of,
)

API_PREFIX = "/api/v1"


def _acting_user(request: Request):
    """created_by for the audit columns; auth layer maps to this header."""
    raw = request.headers.get("X-Acting-User")
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def _conflict(detail: str, extra: dict | None = None) -> JSONResponse:
    body = {"detail": detail}
    if extra:
        body.update(extra)
    return JSONResponse(status_code=409, content=body)


def create_app(database_url: str | None = None) -> FastAPI:
    session_factory = make_session_factory(database_url)

    app = FastAPI(
        title="Lease Lifecycle API",
        version="1.0.0",
        description=(
            "S2-SPACE-007 lease renewal / expansion-reduction / early "
            "termination. Single-transaction semantics with outbox events; "
            "amounts come exclusively from rule functions."
        ),
    )

    @app.exception_handler(LeaseNotFoundError)
    async def _not_found(_: Request, exc: LeaseNotFoundError):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(LeaseAlreadyRenewedError)
    async def _already_renewed(_: Request, exc: LeaseAlreadyRenewedError):
        return _conflict(str(exc), {"error": "lease_already_renewed"})

    @app.exception_handler(LeaseNotActiveError)
    async def _not_active(_: Request, exc: LeaseNotActiveError):
        return _conflict(str(exc), {"error": "lease_not_active"})

    @app.exception_handler(TermAlreadyEndedError)
    async def _term_ended(_: Request, exc: TermAlreadyEndedError):
        return _conflict(str(exc), {"error": "term_already_ended"})

    @app.exception_handler(TermBeforeStartError)
    async def _term_before_start(_: Request, exc: TermBeforeStartError):
        return _conflict(str(exc), {"error": "term_before_start"})

    @app.exception_handler(WorkstationConflictError)
    async def _ws_conflict(_: Request, exc: WorkstationConflictError):
        return _conflict(
            str(exc),
            {
                "error": "workstation_conflict",
                "conflicting_workstation_ids": exc.conflicting_workstation_ids,
            },
        )

    @app.exception_handler(WorkstationAlreadyOnLeaseError)
    async def _ws_on_lease(_: Request, exc: WorkstationAlreadyOnLeaseError):
        return _conflict(str(exc), {"error": "workstation_already_on_lease"})

    @app.get(f"{API_PREFIX}/health")
    def health():
        return {"status": "ok"}

    @app.post(
        f"{API_PREFIX}/leases/{{lease_id}}/renewal",
        response_model=RenewalResponse,
        status_code=201,
    )
    def renew(lease_id: uuid.UUID, body: RenewalRequest, request: Request):
        override = body.model_dump(exclude_none=True) or None
        created_by = _acting_user(request)
        with session_factory.begin() as session:
            new_lease = service.renew_lease(
                session, lease_id, override=override, created_by=created_by
            )
            return RenewalResponse(
                original_lease_id=lease_id,
                new_lease_id=new_lease.id,
                start_date=new_lease.start_date,
                end_date=new_lease.end_date,
                monthly_rent_cents=new_lease.monthly_rent_cents,
            )

    @app.post(
        f"{API_PREFIX}/leases/{{lease_id}}/changes",
        response_model=ChangeResponse,
        status_code=201,
    )
    def change(lease_id: uuid.UUID, body: ChangeRequest, request: Request):
        with session_factory.begin() as session:
            record = service.change_workstations(
                session,
                lease_id,
                workstations_added=body.workstations_added,
                workstations_removed=body.workstations_removed,
                created_by=_acting_user(request),
            )
            return ChangeResponse(
                lease_id=lease_id,
                change_type=record.change_type,
                workstations_added=record.workstations_added,
                workstations_removed=record.workstations_removed,
                workstations_before=record.workstations_before,
                workstations_after=record.workstations_after,
                amount_delta_cents=record.amount_delta_cents,
            )

    @app.post(
        f"{API_PREFIX}/leases/{{lease_id}}/termination",
        response_model=TerminationResponse,
        status_code=201,
    )
    def terminate(lease_id: uuid.UUID, body: TerminationRequest, request: Request):
        with session_factory.begin() as session:
            record = service.terminate_lease(
                session, lease_id, body.termination_date, body.reason,
                created_by=_acting_user(request),
            )
            lease = service._get_lease(session, lease_id)
            return TerminationResponse(
                lease_id=lease_id,
                status=lease.status,
                termination_date=record.termination_date,
                days_of_use_in_termination_month=record.days_of_use,
                workstations_release_from=body.termination_date + timedelta(days=1),
            )

    @app.get(
        f"{API_PREFIX}/workstations/{{workstation_id}}/status",
        response_model=WorkstationStatusResponse,
    )
    def workstation_status(workstation_id: uuid.UUID, on: date):
        with session_factory.begin() as session:
            status = workstation_status_as_of(session, workstation_id, on)
            return WorkstationStatusResponse(
                workstation_id=workstation_id, on=on, status=status
            )

    return app

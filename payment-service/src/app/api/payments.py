from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
)
from sqlalchemy.orm import Session

from ..db.database import get_db
from ..repositories.payment_repository import PaymentRepository
from ..schemas.payment import PaymentCreate, PaymentResponse
from ..services.payment_service import (
    IdempotencyConflictError,
    PaymentNotFoundError,
    PaymentService,
)
from ..services.payment_state_machine import (
    InvalidPaymentTransitionError,
)

router = APIRouter(
    prefix="/payments",
    tags=["payments"],
)


def get_payment_service(
    db: Annotated[Session, Depends(get_db)],
) -> PaymentService:
    repository = PaymentRepository(db)
    return PaymentService(repository)


PaymentServiceDep = Annotated[
    PaymentService,
    Depends(get_payment_service),
]


@router.post("", response_model=PaymentResponse)
def create_payment(
    data: PaymentCreate,
    service: PaymentServiceDep,
    idempotency_key: Annotated[
        UUID,
        Header(alias="Idempotency-Key"),
    ],
):
    try:
        return service.create_payment(
            data,
            idempotency_key,
        )

    except IdempotencyConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc


@router.get(
    "/{payment_id}",
    response_model=PaymentResponse,
)
def get_payment(
    payment_id: int,
    service: PaymentServiceDep,
):
    try:
        return service.get_payment(payment_id)

    except PaymentNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Payment not found",
        ) from exc


@router.get(
    "",
    response_model=list[PaymentResponse],
)
def get_payments(
    service: PaymentServiceDep,
    limit: int = Query(
        default=50,
        ge=1,
        le=100,
    ),
    offset: int = Query(
        default=0,
        ge=0,
    ),
):
    return service.get_payments(
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{payment_id}/process",
    response_model=PaymentResponse,
)
def process_payment(
    payment_id: int,
    service: PaymentServiceDep,
):
    try:
        return service.process_payment(payment_id)

    except PaymentNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Payment not found",
        ) from exc

    except InvalidPaymentTransitionError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc


@router.post(
    "/{payment_id}/succeed",
    response_model=PaymentResponse,
)
def succeed_payment(
    payment_id: int,
    service: PaymentServiceDep,
):
    try:
        return service.succeed_payment(payment_id)

    except PaymentNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Payment not found",
        ) from exc

    except InvalidPaymentTransitionError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc


@router.post(
    "/{payment_id}/fail",
    response_model=PaymentResponse,
)
def fail_payment(
    payment_id: int,
    service: PaymentServiceDep,
):
    try:
        return service.fail_payment(payment_id)

    except PaymentNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Payment not found",
        ) from exc

    except InvalidPaymentTransitionError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc
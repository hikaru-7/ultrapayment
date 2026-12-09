from decimal import Decimal
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..models.payment import Payment, PaymentAttempt


class PaymentRepository:
    def __init__(self, db: Session):
        self.db = db

    def create_if_absent(
        self,
        merchant_id: str,
        amount: Decimal,
        currency: str,
        idempotency_key: UUID,
    ) -> Payment | None:
        statement = (
            insert(Payment)
            .values(
                merchant_id=merchant_id,
                amount=amount,
                currency=currency,
                idempotency_key=idempotency_key,
                status="created",
            )
            .on_conflict_do_nothing(
                index_elements=[Payment.idempotency_key],
            )
            .returning(Payment)
        )

        return self.db.execute(statement).scalar_one_or_none()

    def create_attempt(
        self,
        payment_id: int,
    ) -> PaymentAttempt:
        attempt = PaymentAttempt(
            payment_id=payment_id,
        )

        self.db.add(attempt)
        self.db.flush()

        return attempt

    def commit(self) -> None:
        self.db.commit()

    def rollback(self) -> None:
        self.db.rollback()

    def refresh(self, payment: Payment) -> None:
        self.db.refresh(payment)

    def get_by_id(self, payment_id: int) -> Payment | None:
        return (
            self.db.query(Payment)
            .filter(Payment.id == payment_id)
            .first()
        )

    def get_by_id_for_update(
        self,
        payment_id: int,
    ) -> Payment | None:
        return (
            self.db.query(Payment)
            .filter(Payment.id == payment_id)
            .with_for_update()
            .first()
        )

    def get_by_idempotency_key_for_update(
        self,
        idempotency_key: UUID,
    ) -> Payment | None:
        return (
            self.db.query(Payment)
            .filter(Payment.idempotency_key == idempotency_key)
            .with_for_update()
            .first()
        )

    def get_all(
        self,
        limit: int,
        offset: int,
    ) -> list[Payment]:
        return (
            self.db.query(Payment)
            .offset(offset)
            .limit(limit)
            .all()
        )
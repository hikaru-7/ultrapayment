from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from queue import Queue
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db.database import SessionLocal
from app.main import app
from app.models.payment import Payment, PaymentAttempt
from app.repositories.payment_repository import PaymentRepository
from app.schemas.payment import PaymentCreate
from app.services.payment_service import PaymentService


def delete_test_payment(idempotency_key):
    with SessionLocal() as db:
        payment = (
            db.query(Payment)
            .filter(Payment.idempotency_key == idempotency_key)
            .first()
        )

        if payment is None:
            return

        (
            db.query(PaymentAttempt)
            .filter(PaymentAttempt.payment_id == payment.id)
            .delete()
        )

        db.delete(payment)
        db.commit()


def test_same_idempotency_key_returns_same_payment():
    idempotency_key = uuid4()

    body = {
        "merchant_id": "idempotency-test",
        "amount": 100,
        "currency": "EUR",
    }

    headers = {
        "Idempotency-Key": str(idempotency_key),
    }

    try:
        with TestClient(app) as client:
            first_response = client.post(
                "/payments",
                headers=headers,
                json=body,
            )

            second_response = client.post(
                "/payments",
                headers=headers,
                json=body,
            )

        assert first_response.status_code == 200
        assert second_response.status_code == 200

        assert (
            first_response.json()["id"]
            == second_response.json()["id"]
        )

    finally:
        delete_test_payment(idempotency_key)


def test_same_idempotency_key_different_body_returns_error():
    idempotency_key = uuid4()

    first_body = {
        "merchant_id": "idempotency-test",
        "amount": 100,
        "currency": "EUR",
    }

    second_body = {
        "merchant_id": "idempotency-test",
        "amount": 200,
        "currency": "EUR",
    }

    headers = {
        "Idempotency-Key": str(idempotency_key),
    }

    try:
        with TestClient(app) as client:
            first_response = client.post(
                "/payments",
                headers=headers,
                json=first_body,
            )

            second_response = client.post(
                "/payments",
                headers=headers,
                json=second_body,
            )

        assert first_response.status_code == 200
        assert second_response.status_code == 409

    finally:
        delete_test_payment(idempotency_key)


def run_concurrent_requests(
    idempotency_key,
    amounts,
    monkeypatch,
):
    start = Barrier(20, timeout=15)

    original_create = PaymentRepository.create_if_absent

    def synchronized_create(self, *args, **kwargs):
        start.wait()

        return original_create(self, *args, **kwargs)

    monkeypatch.setattr(
        PaymentRepository,
        "create_if_absent",
        synchronized_create,
    )

    def send_request(amount):
        body = {
            "merchant_id": "concurrent-idempotency-test",
            "amount": amount,
            "currency": "EUR",
        }

        with TestClient(app) as client:
            return client.post(
                "/payments",
                headers={
                    "Idempotency-Key": str(idempotency_key),
                },
                json=body,
            )

    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = [
            executor.submit(send_request, amount)
            for amount in amounts
        ]

        return [
            future.result()
            for future in futures
        ]


def test_twenty_concurrent_requests_create_one_payment(
    monkeypatch,
):
    idempotency_key = uuid4()

    try:
        responses = run_concurrent_requests(
            idempotency_key,
            [100] * 20,
            monkeypatch,
        )

        assert len(responses) == 20

        assert all(
            response.status_code == 200
            for response in responses
        )

        payment_ids = {
            response.json()["id"]
            for response in responses
        }

        assert len(payment_ids) == 1

        with SessionLocal() as db:
            payments = (
                db.query(Payment)
                .filter(
                    Payment.idempotency_key == idempotency_key,
                )
                .all()
            )

            assert len(payments) == 1
            assert payments[0].id in payment_ids
            assert payments[0].amount == Decimal("100.00")

            attempt_count = (
                db.query(PaymentAttempt)
                .filter(PaymentAttempt.payment_id == payments[0].id)
                .count()
            )

            assert attempt_count == 0

    finally:
        delete_test_payment(idempotency_key)


def test_twenty_concurrent_requests_with_different_amounts(
    monkeypatch,
):
    idempotency_key = uuid4()

    amounts = [100] * 10 + [200] * 10

    try:
        responses = run_concurrent_requests(
            idempotency_key,
            amounts,
            monkeypatch,
        )

        assert len(responses) == 20

        successful_responses = [
            response
            for response in responses
            if response.status_code == 200
        ]

        conflict_responses = [
            response
            for response in responses
            if response.status_code == 409
        ]

        assert len(successful_responses) == 10
        assert len(conflict_responses) == 10

        with SessionLocal() as db:
            payments = (
                db.query(Payment)
                .filter(
                    Payment.idempotency_key == idempotency_key,
                )
                .all()
            )

            assert len(payments) == 1

            payment = payments[0]

            assert payment.amount in {
                Decimal("100.00"),
                Decimal("200.00"),
            }

            for amount, response in zip(
                amounts,
                responses,
                strict=True,
            ):
                if Decimal(amount) == payment.amount:
                    assert response.status_code == 200
                    assert response.json()["id"] == payment.id
                else:
                    assert response.status_code == 409

    finally:
        delete_test_payment(idempotency_key)


@pytest.mark.parametrize("commit_first", [True, False])
def test_insert_waits_for_concurrent_transaction(commit_first):
    idempotency_key = uuid4()

    data = PaymentCreate(
        merchant_id="atomic-insert-test",
        amount=Decimal("100.00"),
        currency="EUR",
    )

    second_pid = Queue()

    def second_request():
        with SessionLocal() as db:
            db.execute(
                text("SET LOCAL lock_timeout = '20s'")
            )

            pid = db.execute(
                text("SELECT pg_backend_pid()")
            ).scalar_one()

            second_pid.put(pid)

            repository = PaymentRepository(db)
            service = PaymentService(repository)

            payment = service.create_payment(
                data,
                idempotency_key,
            )

            return payment.id

    try:
        with (
            SessionLocal() as first_db,
            ThreadPoolExecutor(max_workers=1) as executor,
        ):
            repository = PaymentRepository(first_db)

            first_pid = first_db.execute(
                text("SELECT pg_backend_pid()")
            ).scalar_one()

            first_payment = repository.create_if_absent(
                merchant_id=data.merchant_id,
                amount=data.amount,
                currency=data.currency,
                idempotency_key=idempotency_key,
            )

            assert first_payment is not None

            first_payment_id = first_payment.id

            future = executor.submit(second_request)

            try:
                pid = second_pid.get(timeout=10)

                blocking_pids = []
                deadline = monotonic() + 10

                with SessionLocal() as observer:
                    while monotonic() < deadline:
                        blocking_pids = observer.execute(
                            text(
                                "SELECT pg_blocking_pids(:pid)"
                            ),
                            {"pid": pid},
                        ).scalar_one()

                        if first_pid in blocking_pids:
                            break

                        sleep(0.05)

                assert first_pid in blocking_pids
                assert not future.done()

                if commit_first:
                    first_db.commit()
                else:
                    first_db.rollback()

            finally:
                first_db.rollback()

            second_payment_id = future.result(timeout=10)

            if commit_first:
                assert second_payment_id == first_payment_id
            else:
                assert second_payment_id != first_payment_id

        with SessionLocal() as check_db:
            payments = (
                check_db.query(Payment)
                .filter(
                    Payment.idempotency_key == idempotency_key,
                )
                .all()
            )

            assert len(payments) == 1
            assert payments[0].id == second_payment_id

    finally:
        delete_test_payment(idempotency_key)
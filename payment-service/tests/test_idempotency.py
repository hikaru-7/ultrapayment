from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.payment import Payment, PaymentAttempt


def delete_test_payment(
    idempotency_key,
) -> None:
    db = SessionLocal()

    try:
        payment = (
            db.query(Payment)
            .filter(
                Payment.idempotency_key
                == idempotency_key
            )
            .first()
        )

        if payment is None:
            return

        (
            db.query(PaymentAttempt)
            .filter(
                PaymentAttempt.payment_id
                == payment.id
            )
            .delete()
        )

        db.delete(payment)
        db.commit()

    finally:
        db.close()


def test_same_idempotency_key_returns_same_payment():
    idempotency_key = uuid4()

    body = {
        "merchant_id": "idempotency-test",
        "amount": 100,
        "currency": "EUR",
    }

    try:
        with TestClient(app) as client:
            first_response = client.post(
                "/payments",
                headers={
                    "Idempotency-Key": str(
                        idempotency_key
                    ),
                },
                json=body,
            )

            second_response = client.post(
                "/payments",
                headers={
                    "Idempotency-Key": str(
                        idempotency_key
                    ),
                },
                json=body,
            )

        assert first_response.status_code == 200
        assert second_response.status_code == 200

        assert (
            first_response.json()["id"]
            == second_response.json()["id"]
        )

    finally:
        delete_test_payment(
            idempotency_key,
        )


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

    try:
        with TestClient(app) as client:
            first_response = client.post(
                "/payments",
                headers={
                    "Idempotency-Key": str(
                        idempotency_key
                    ),
                },
                json=first_body,
            )

            second_response = client.post(
                "/payments",
                headers={
                    "Idempotency-Key": str(
                        idempotency_key
                    ),
                },
                json=second_body,
            )

        assert first_response.status_code == 200
        assert second_response.status_code == 409

    finally:
        delete_test_payment(
            idempotency_key,
        )


def test_twenty_concurrent_requests_create_one_payment():
    idempotency_key = uuid4()

    body = {
        "merchant_id": "concurrent-idempotency-test",
        "amount": 100,
        "currency": "EUR",
    }

    start = Barrier(20)

    def send_request():
        start.wait()

        with TestClient(app) as client:
            return client.post(
                "/payments",
                headers={
                    "Idempotency-Key": str(
                        idempotency_key
                    ),
                },
                json=body,
            )

    try:
        with ThreadPoolExecutor(
            max_workers=20,
        ) as executor:
            futures = [
                executor.submit(send_request)
                for _ in range(20)
            ]

            responses = [
                future.result()
                for future in futures
            ]

        assert all(
            response.status_code == 200
            for response in responses
        )

        payment_ids = {
            response.json()["id"]
            for response in responses
        }

        assert len(payment_ids) == 1

        db = SessionLocal()

        try:
            payment_count = (
                db.query(Payment)
                .filter(
                    Payment.idempotency_key
                    == idempotency_key
                )
                .count()
            )

            assert payment_count == 1

        finally:
            db.close()

    finally:
        delete_test_payment(
            idempotency_key,
        ) 
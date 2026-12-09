from decimal import Decimal
from threading import Event, Thread
from time import sleep
from uuid import uuid4

import pytest

from app.db.database import SessionLocal
from app.models.payment import Payment
from app.repositories.payment_repository import PaymentRepository
from app.schemas.payment import PaymentCreate
from app.services.payment_service import PaymentService


def test_transaction_rolls_back(monkeypatch):
    idempotency_key = uuid4()

    data = PaymentCreate(
        merchant_id="rollback-test",
        amount=Decimal("25.50"),
        currency="EUR",
    )

    def fail_commit():
        raise RuntimeError("forced failure")

    with SessionLocal() as db:
        repository = PaymentRepository(db)
        service = PaymentService(repository)

        with monkeypatch.context() as patch:
            patch.setattr(repository, "commit", fail_commit)

            with pytest.raises(RuntimeError, match="forced failure"):
                service.create_payment(data, idempotency_key)

    with SessionLocal() as check_db:
        repository = PaymentRepository(check_db)

        existing_payment = (
            repository.get_by_idempotency_key_for_update(
                idempotency_key,
            )
        )

        assert existing_payment is None

    with SessionLocal() as retry_db:
        repository = PaymentRepository(retry_db)
        service = PaymentService(repository)

        payment = service.create_payment(
            data,
            idempotency_key,
        )

        assert payment.idempotency_key == idempotency_key
        assert payment.amount == Decimal("25.50")

        retry_db.delete(payment)
        retry_db.commit()


def test_concurrent_payment_update():
    setup_db = SessionLocal()

    payment = Payment(
        merchant_id="concurrency-test",
        amount=Decimal("100.00"),
        currency="EUR",
    )

    setup_db.add(payment)
    setup_db.commit()
    setup_db.refresh(payment)

    payment_id = payment.id
    setup_db.close()

    first_has_lock = Event()
    second_is_trying = Event()
    release_first = Event()
    second_has_lock = Event()

    def first_process():
        db = SessionLocal()
        repository = PaymentRepository(db)

        payment = repository.get_by_id_for_update(payment_id)

        print(f"Process 1 locked payment. Amount: {payment.amount}")

        first_has_lock.set()

        release_first.wait()

        payment.amount += Decimal("10.00")
        repository.commit()

        print(f"Process 1 committed. Amount: {payment.amount}")

        db.close()

    def second_process():
        first_has_lock.wait()

        db = SessionLocal()
        repository = PaymentRepository(db)

        print("Process 2 is trying to lock the same payment...")

        second_is_trying.set()

        payment = repository.get_by_id_for_update(payment_id)

        second_has_lock.set()

        print(f"Process 2 got the lock. Amount: {payment.amount}")

        payment.amount += Decimal("10.00")
        repository.commit()

        print(f"Process 2 committed. Amount: {payment.amount}")

        db.close()

    thread_one = Thread(target=first_process)
    thread_two = Thread(target=second_process)

    thread_one.start()
    thread_two.start()

    first_has_lock.wait()
    second_is_trying.wait()

    sleep(1)

    assert second_has_lock.is_set() is False

    print("Process 2 is blocked by Process 1")

    release_first.set()

    thread_one.join()
    thread_two.join()

    assert second_has_lock.is_set() is True

    check_db = SessionLocal()
    payment = check_db.get(Payment, payment_id)

    assert payment.amount == Decimal("120.00")

    check_db.delete(payment)
    check_db.commit()
    check_db.close()
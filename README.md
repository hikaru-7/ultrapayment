# Ultrapayment

Учебный backend-проект для практики, построенный на микросервисной архитектуре с использованием FastAPI, PostgreSQL, SQLAlchemy, Alembic и Docker.

## Сервисы

Проект состоит из трех FastAPI-сервисов:

- `user-service` — работа с пользователями
- `task-service` — работа с задачами
- `payment-service` — работа с платежами

У каждого сервиса своя PostgreSQL база данных.

`task-service` не обращается напрямую к базе пользователей. Для проверки пользователя он отправляет HTTP-запрос в `user-service`.

`payment-service` работает со своей базой данных и содержит отдельную бизнес-логику для платежей, транзакций, состояний платежей и идемпотентности.

## Архитектура

```text
                         Client
                           |
              +------------+------------+
              |            |            |
              v            v            v
        user-service  task-service  payment-service
              |            |            |
              v            v            v
           user-db       task-db     payment-db

task-service ---- HTTP request ----> user-service
```

## Структура сервисов

Сервисы разделены на несколько слоев:

```text
api/
    HTTP endpoints

services/
    бизнес-логика

repositories/
    работа с базой данных

models/
    SQLAlchemy модели

schemas/
    Pydantic схемы

db/
    подключение к PostgreSQL
```

Такое разделение позволяет держать HTTP-логику, бизнес-логику и работу с базой данных отдельно друг от друга.

## Payment Service

Основные возможности:

- создание платежей
- получение платежа по ID
- получение списка платежей с pagination
- валидация суммы платежа
- валидация валюты
- хранение суммы через Decimal
- PostgreSQL constraints
- Alembic migrations
- создание PaymentAttempt
- транзакции
- rollback при ошибках
- конкурентное обновление платежей
- PostgreSQL row-level locking
- Payment State Machine
- проверка допустимых переходов между состояниями
- обработка конкурентных изменений статуса
- идемпотентное создание платежей
- UUID/GUID в качестве Idempotency-Key
- защита от создания дубликатов

### API endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | /payments | Создание платежа |
| GET | /payments | Список платежей |
| GET | /payments/{id} | Получение платежа |
| POST | /payments/{id}/process | Начало обработки |
| POST | /payments/{id}/succeed | Успешное завершение |
| POST | /payments/{id}/fail | Неуспешное завершение |

Для создания платежа необходимо передавать HTTP-заголовок Idempotency-Key в формате UUID.

## Payment transaction

Создание Payment и PaymentAttempt выполняется в рамках одной транзакции.

Упрощенно:

```text
BEGIN

create Payment
create PaymentAttempt

COMMIT
```

Если между операциями возникает ошибка:

```text
BEGIN

create Payment
ERROR

ROLLBACK
```

В результате в базе не остается частично выполненной операции.

Подробнее:

```text
docs/transactions.md
```

## Concurrency

В проекте есть тест конкурентного обновления одного платежа из двух Python threads.

Оба потока работают с одной записью, но используется PostgreSQL:

```sql
SELECT ... FOR UPDATE
```

Первый поток получает row-level lock.

Второй поток пытается получить тот же lock и ждет завершения первой транзакции.

Пример:

```text
Initial amount: 100.00

Process 1:
100.00 -> 110.00
COMMIT

Process 2:
waits for Process 1
110.00 -> 120.00
COMMIT

Final amount: 120.00
```

Это предотвращает проблему lost update.

## Transactions and locking

Основные используемые механизмы:

- BEGIN
- COMMIT
- ROLLBACK
- SELECT ... FOR UPDATE
- PostgreSQL READ COMMITTED
- pessimistic locking
- row-level locks

Проект также использовался для практического изучения deadlock-сценариев между двумя PostgreSQL transactions.

## Payment State Machine — Week 4

Платеж имеет определенный жизненный цикл.

```text
                  CREATED
                     |
                     v
                 PROCESSING
                  /      \
                 v        v
            SUCCEEDED   FAILED
```

Допустимые переходы:

| Current state | New state |
|---------------|-----------|
| CREATED | PROCESSING |
| PROCESSING | SUCCEEDED |
| PROCESSING | FAILED |

SUCCEEDED и FAILED являются терминальными состояниями.

Все остальные переходы запрещены.

Правила переходов находятся в:

```text
payment-service/src/app/services/payment_state_machine.py
```

HTTP-слой не содержит бизнес-логики переходов.

При попытке выполнить недопустимый переход API возвращает:

```text
409 Conflict
```

Для конкурентного изменения статуса используется SELECT FOR UPDATE.

Если два запроса одновременно пытаются перевести один платеж в разные конечные состояния, один переход выполняется, а второй отклоняется после проверки актуального состояния.

Тестами покрыты все 16 комбинаций переходов:

- 3 допустимых перехода
- 13 запрещенных переходов

## Idempotency — Week 5

Идемпотентность предотвращает повторное создание платежа при повторной отправке одного и того же запроса.

Клиент передает уникальный UUID в HTTP-заголовке:

```http
POST /payments
Idempotency-Key: 550e8400-e29b-41d4-a716-446655440000
Content-Type: application/json
```

Тело запроса:

```json
{
    "merchant_id": "merchant-1",
    "amount": 100,
    "currency": "EUR"
}
```

Idempotency-Key хранится непосредственно в таблице payments, поскольку ключ относится к конкретному платежу.

В PostgreSQL ключ имеет тип UUID и защищен уникальным индексом.

### Повторный запрос

Если клиент повторно отправляет запрос с тем же ключом и теми же данными, новый платеж не создается.

Сервис возвращает существующий платеж с тем же ID.

```text
Request 1 -> Payment ID 60
Request 2 -> Payment ID 60
Request 3 -> Payment ID 60

Total payments: 1
```

Возвращается актуальное состояние существующего платежа, а не сохраненная копия первоначального HTTP-ответа.

### Один ключ и разные данные

Если клиент использует тот же ключ, но изменяет merchant_id, amount или currency, сервер возвращает:

```text
409 Conflict
```

```json
{
    "detail": "Idempotency key was already used with different payment data"
}
```

Первоначальный платеж не изменяется.

### Concurrent idempotency

Обычной проверки наличия ключа недостаточно при параллельных запросах.

Два потока могут одновременно проверить ключ и попытаться создать платеж.

Для предотвращения race condition используется уникальный индекс PostgreSQL.

Если создание платежа приводит к IntegrityError, сервис выполняет rollback и повторно ищет платеж по ключу.

Если платеж найден, проверяются данные запроса.

```text
20 concurrent requests
          |
          v
   Same UUID key
          |
          v
PostgreSQL unique index
          |
          v
      1 Payment
          |
          v
All requests return the same Payment ID
```

Основная бизнес-логика идемпотентности находится в:

```text
payment-service/src/app/services/payment_service.py
```

### Idempotency tests

Автоматические тесты проверяют:

- повторный запрос возвращает тот же платеж
- одинаковый ключ с разными данными возвращает ошибку
- 20 параллельных запросов создают ровно один платеж

Для конкурентного тестирования используются:

- ThreadPoolExecutor
- 20 Python threads
- Barrier
- FastAPI TestClient
- PostgreSQL

Тест проверяет, что все 20 запросов получают HTTP 200 и одинаковый Payment ID, а в базе данных существует только одна запись с данным ключом.

## Docker

Запуск проекта:

```bash
docker compose up -d --build
```

Проверка контейнеров:

```bash
docker compose ps
```

Основные сервисы доступны локально:

```text
task-service     http://localhost:8000
user-service     http://localhost:8001
payment-service  http://localhost:8002
```

Swagger:

```text
http://localhost:8000/docs
http://localhost:8001/docs
http://localhost:8002/docs
```

PostgreSQL:

```text
user-db     localhost:5433
task-db     localhost:5434
payment-db  localhost:5435
```

## Payment database

Для локального подключения к payment-db:

```text
Host: localhost
Port: 5435
Database: payments
Username: postgres
Password: postgres
```

Базу можно открыть через pgAdmin.

Основные таблицы:

```text
payments
payment_attempts
alembic_version
```

Основные поля таблицы payments:

```text
id
merchant_id
amount
currency
status
created_at
updated_at
idempotency_key
```

## Tests

Запуск всех тестов payment-service:

```bash
docker compose exec payment-service python -m pytest -v
```

Текущий результат:

```text
31 passed
```

### Test coverage

| Test file | Tests |
|-----------|-------|
| test_payment_service.py | 4 |
| test_transactions.py | 2 |
| test_payment_state_machine.py | 16 |
| test_payment_api.py | 5 |
| test_state_machine_concurrency.py | 1 |
| test_idempotency.py | 3 |
| Total | 31 |

### Transaction concurrency test

```bash
docker compose exec payment-service python -m pytest tests/test_transactions.py::test_concurrent_payment_update -s -v
```

Пример результата:

```text
Process 1 locked payment. Amount: 100.00
Process 2 is trying to lock the same payment...
Process 2 is blocked by Process 1
Process 1 committed. Amount: 110.00
Process 2 got the lock. Amount: 110.00
Process 2 committed. Amount: 120.00

PASSED
```

### State machine tests

```bash
docker compose exec payment-service python -m pytest tests/test_payment_state_machine.py -v
```

### State machine concurrency test

```bash
docker compose exec payment-service python -m pytest tests/test_state_machine_concurrency.py -v
```

### Idempotency tests

```bash
docker compose exec payment-service python -m pytest tests/test_idempotency.py -v
```

### 20 concurrent requests test

```bash
docker compose exec payment-service python -m pytest tests/test_idempotency.py::test_twenty_concurrent_requests_create_one_payment -v
```

## Code quality

Проверка Ruff:

```bash
docker compose exec payment-service python -m ruff check src tests
```

Текущий результат:

```text
All checks passed!
```

## Database migrations

Для управления структурой базы данных используется Alembic.

Миграции payment-service находятся в:

```text
payment-service/alembic/versions/
```

Они включают:

- создание таблицы payments
- создание таблицы payment_attempts
- изменение типа суммы платежа
- ограничения для суммы платежа
- добавление idempotency_key
- создание уникального индекса для idempotency_key

Проверка текущей миграции:

```bash
docker compose exec payment-service python -m alembic current
```

Текущая миграция:

```text
8c2f4a91d7b3 (head)
```

## Technologies

- Python
- FastAPI
- PostgreSQL
- SQLAlchemy
- Alembic
- Pydantic
- Docker
- Docker Compose
- pytest
- Ruff

## Current version

Latest published release:

```text
v1.1.0
```

Основные изменения относительно v1.0.0:

- добавлен payment-service
- добавлена отдельная payment database
- добавлены Alembic migrations
- добавлены payment validation и pagination
- добавлен PaymentAttempt
- добавлены транзакции и rollback
- добавлены concurrency tests
- добавлен PostgreSQL row-level locking
- переработана структура task-service

### Latest development

Week 4:

- Payment State Machine
- terminal states
- validation of state transitions
- concurrent state transitions
- state machine and API tests

Week 5:

- payment idempotency
- UUID Idempotency-Key
- PostgreSQL unique index
- duplicate payment prevention
- request data validation
- concurrent idempotency
- 20 concurrent requests test
- 31 passing tests
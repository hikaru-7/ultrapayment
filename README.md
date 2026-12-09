# Ultrapayment

Учебный backend-проект для практики, построенный на микросервисной архитектуре с использованием FastAPI, PostgreSQL, SQLAlchemy, Alembic и Docker.

## Сервисы

- `user-service` — работа с пользователями
- `task-service` — работа с задачами
- `payment-service` — работа с платежами

У каждого сервиса собственная база данных PostgreSQL.

`task-service` взаимодействует с `user-service` через HTTP.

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

```text
api/             HTTP endpoints
services/        Бизнес-логика
repositories/    Работа с базой данных
models/          SQLAlchemy модели
schemas/         Pydantic схемы
db/              Подключение к PostgreSQL
```

## Payment Service

Основные возможности:

- создание и получение платежей
- pagination
- валидация суммы и валюты
- использование Decimal для денежных сумм
- PostgreSQL constraints
- Alembic migrations
- транзакции и rollback
- конкурентное обновление платежей
- PostgreSQL row-level locking
- Payment State Machine
- идемпотентность создания платежей
- атомарная вставка через PostgreSQL ON CONFLICT

### API endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | /payments | Создание платежа |
| GET | /payments | Список платежей |
| GET | /payments/{id} | Получение платежа |
| POST | /payments/{id}/process | Начало обработки |
| POST | /payments/{id}/succeed | Успешное завершение |
| POST | /payments/{id}/fail | Неуспешное завершение |

## Transactions and locking — Week 3

Для работы с транзакциями используются:

- COMMIT
- ROLLBACK
- SELECT FOR UPDATE
- PostgreSQL READ COMMITTED
- pessimistic locking
- row-level locks

При ошибке до завершения транзакции выполняется rollback.

Для предотвращения lost update используется:

```sql
SELECT ... FOR UPDATE;
```

Пример конкурентного изменения суммы:

```text
Initial amount: 100.00

Thread 1:
100.00 -> 110.00
COMMIT

Thread 2:
waits for Thread 1
110.00 -> 120.00
COMMIT

Final amount: 120.00
```

Подробнее:

```text
docs/transactions.md
```

## Payment State Machine — Week 4

Платеж имеет определенный жизненный цикл:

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

При недопустимом переходе API возвращает:

```text
409 Conflict
```

Для конкурентного изменения статуса используется SELECT FOR UPDATE.

Тестами покрыты все 16 комбинаций переходов:

- 3 допустимых перехода
- 13 запрещенных переходов

## Idempotency — Week 5

Идемпотентность предотвращает повторное создание платежа при повторной отправке одной операции.

Клиент передает UUID в HTTP-заголовке:

```http
POST /payments
Idempotency-Key: 550e8400-e29b-41d4-a716-446655440000
Content-Type: application/json
```

Пример данных:

```json
{
    "merchant_id": "merchant-1",
    "amount": 100,
    "currency": "EUR"
}
```

Idempotency-Key хранится непосредственно в таблице payments.

Ключ имеет тип UUID и защищен уникальным индексом PostgreSQL.

### Request behavior

| Key | Request data | Result |
|-----|--------------|--------|
| New key | New payment data | New Payment |
| Existing key | Same data | Existing Payment |
| Existing key | Different data | 409 Conflict |
| Different key | Same data | New Payment |

При повторном запросе возвращается актуальное состояние существующего платежа, а не сохраненная копия первоначального HTTP-ответа.

При использовании одного ключа с разными данными:

```json
{
    "detail": "Idempotency key was already used with different payment data"
}
```

## Race Condition and atomic operations

Первоначальная реализация использовала предварительную проверку наличия ключа перед созданием платежа.

```text
SELECT
Check existing payment
INSERT
```

При конкурентных запросах несколько потоков могли одновременно не найти платеж и попытаться выполнить INSERT.

Уникальный индекс предотвращал сохранение дубликатов, но конфликт обрабатывался через IntegrityError и rollback.

После ревью предварительная проверка была удалена.

Теперь используется атомарная вставка:

```sql
INSERT INTO payments (...)
VALUES (...)
ON CONFLICT (idempotency_key)
DO NOTHING
RETURNING *;
```

Решение о возможности вставки принимает PostgreSQL.

### Current implementation

```text
POST /payments
       |
       v
INSERT ON CONFLICT DO NOTHING
       |
       +----------------------+
       |                      |
       v                      v
Payment inserted          Conflict
       |                      |
       |                SELECT FOR UPDATE
       |                      |
       |                Compare request data
       |                  /           \
       |               Same         Different
       |                 |              |
       v                 v              v
     COMMIT            COMMIT        ROLLBACK
       |                 |              |
       v                 v              v
     200 OK            200 OK       409 Conflict
```

В Repository используются методы:

- create_if_absent()
- get_by_idempotency_key_for_update()

Если вставка произошла успешно, возвращается новый Payment.

Если ключ уже существует, сервис получает существующий Payment с блокировкой строки и сравнивает merchant_id, amount и currency.

Повторные запросы больше не требуют обработки IntegrityError как штатного сценария.

## Concurrent idempotency

Для проверки конкурентных запросов используются:

- ThreadPoolExecutor
- 20 Python threads
- Barrier
- FastAPI TestClient
- PostgreSQL
- pg_blocking_pids()

Barrier синхронизирует потоки непосредственно перед вызовом метода атомарной вставки.

### Identical requests

```text
20 concurrent requests
Same UUID
Same request data
        |
        v
PostgreSQL atomic insert
        |
        v
1 Payment
```

Проверяется:

- все 20 запросов получают HTTP 200
- все ответы содержат одинаковый Payment ID
- в PostgreSQL существует только один Payment

### Different request data

20 потоков используют один UUID:

- 10 запросов с суммой 100 EUR
- 10 запросов с суммой 200 EUR

Ожидаемый результат:

```text
10 successful responses
10 conflict responses
1 Payment
```

Сумма сохраненного платежа зависит от того, какая транзакция успешно выполнит вставку первой.

### Concurrent COMMIT and ROLLBACK

Добавлены отдельные тесты, проверяющие ожидание конкурентной транзакции.

При COMMIT первый платеж сохраняется, а второй запрос получает существующий Payment.

При ROLLBACK первый платеж не сохраняется, а ожидающий запрос может создать новый Payment.

Для проверки реальной блокировки PostgreSQL используется:

```sql
SELECT pg_blocking_pids(...);
```

## PaymentAttempt

Модель PaymentAttempt и таблица payment_attempts сохранены.

Автоматическое создание PaymentAttempt при создании Payment удалено, поскольку фактическая обработка платежа на этом этапе еще не начинается.

Полноценная логика попыток обработки пока не реализована.

## Docker

Запуск проекта:

```bash
docker compose up -d --build
```

Проверка контейнеров:

```bash
docker compose ps
```

### Services

```text
task-service     http://localhost:8000
user-service     http://localhost:8001
payment-service  http://localhost:8002
```

### Swagger

```text
http://localhost:8000/docs
http://localhost:8001/docs
http://localhost:8002/docs
```

### PostgreSQL

```text
user-db     localhost:5433
task-db     localhost:5434
payment-db  localhost:5435
```

## Payment database

Локальное подключение через pgAdmin:

```text
Host: localhost
Port: 5435
Database: payments
Username: postgres
Password: postgres
```

Основные таблицы:

```text
payments
payment_attempts
alembic_version
```

Проверка уровня изоляции:

```bash
docker compose exec payment-db psql -U postgres -d payments -c "SHOW transaction_isolation;"
```

```text
read committed
```

## Database migrations

Миграции находятся в:

```text
payment-service/alembic/versions/
```

Текущая миграция:

```text
8c2f4a91d7b3 (head)
```

Проверка:

```bash
docker compose exec payment-service python -m alembic current
```

Миграция добавляет UUID idempotency_key и уникальный индекс в таблицу payments.

## Tests

Запуск всех тестов:

```bash
docker compose exec payment-service python -m pytest -v
```

Текущий результат:

```text
34 passed
```

### Test coverage

| Test file | Tests |
|-----------|-------|
| test_payment_service.py | 4 |
| test_transactions.py | 2 |
| test_payment_state_machine.py | 16 |
| test_payment_api.py | 5 |
| test_state_machine_concurrency.py | 1 |
| test_idempotency.py | 6 |
| Total | 34 |

### Idempotency tests

```bash
docker compose exec payment-service python -m pytest tests/test_idempotency.py -v
```

```text
6 passed
```

### 20 concurrent requests test

```bash
docker compose exec payment-service python -m pytest tests/test_idempotency.py::test_twenty_concurrent_requests_create_one_payment -v
```

### Repeated concurrency testing

Конкурентный тест был успешно запущен 50 раз подряд.

```text
Test runs: 50
Threads per run: 20
Total requests: 1000
Successful test runs: 50
Failed test runs: 0
```

Каждый запуск использует новый UUID и проверяет создание ровно одного платежа.

PowerShell:

```powershell
for ($i = 1; $i -le 50; $i++) {
    Write-Host "Run $i / 50"

    docker compose exec -T payment-service python -m pytest tests/test_idempotency.py::test_twenty_concurrent_requests_create_one_payment -q

    if ($LASTEXITCODE -ne 0) {
        Write-Host "FAILED ON RUN $i"
        break
    }
}
```

### State machine tests

```bash
docker compose exec payment-service python -m pytest tests/test_payment_state_machine.py -v
```

### Transaction tests

```bash
docker compose exec payment-service python -m pytest tests/test_transactions.py -v
```

## Code quality

```bash
docker compose exec payment-service python -m ruff check src tests
```

```text
All checks passed!
```

## Current limitations

- Idempotency-Key является глобально уникальным.
- Срок хранения ключей пока не ограничен.
- Возвращается актуальное состояние платежа.
- Полноценная обработка PaymentAttempt не реализована.
- Требуется дополнительная проверка точности денежных сумм.
- Конкурентные тесты проверяют конкретные сценарии, но не гарантируют отсутствие всех возможных race conditions.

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

### Latest development

Week 4:

- Payment State Machine
- terminal states
- state transition validation
- concurrent state transitions

Week 5:

- UUID Idempotency-Key
- PostgreSQL unique index
- atomic INSERT ON CONFLICT
- concurrent request handling
- SELECT FOR UPDATE
- concurrent COMMIT and ROLLBACK tests
- removal of unnecessary PaymentAttempt creation
- 34 passing tests
- 50 successful repeated concurrency tests
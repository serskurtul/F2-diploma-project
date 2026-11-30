# РОЗДІЛ 2. ОБҐРУНТУВАННЯ АРХІТЕКТУРНИХ РІШЕНЬ ТА ПРОЄКТУВАННЯ СИСТЕМИ

Вимоги до системи зафіксовано у специфікації [srs.md](srs.md); архітектурні рішення — у каталозі [adr/](adr/).

## 2.1. Обґрунтування архітектурного стилю та патернів проєктування

Ключові архітектурні рішення:

| ADR | Рішення |
|---|---|
| [ADR-001](adr/0001-choice-of-technology.md) | Серверний стек Swift 6 + Vapor 4 зі спільним ядром `TrainerCore` |
| [ADR-002](adr/0002-pose-estimation-engine.md) | Apple Vision 2D на iOS, абстракція `BodyJoints`; MediaPipe — кандидат для Android |
| [ADR-003](adr/0003-async-processing.md) | Redis Streams + Transactional Outbox для асинхронного аналізу |

## 2.2. Контекстне та контейнерне моделювання системи (C4 Model: Levels 1–2)

### Рівень 1. System Context

```mermaid
C4Context
    title Рівень 1. System Context — Badminton Trainer
    Person(athlete, "Спортсмен", "Виконує тренування, записує вправи, переглядає метрики")
    Person(coach, "Тренер", "Формує плани, призначає їх, контролює результати")
    Person(admin, "Адміністратор контенту", "Публікує версії каталогу")
    System(bt, "Badminton Trainer", "Тренування, аналіз рухів на пристрої, синхронізація та аналітика")
    System_Ext(apple, "Sign in with Apple", "OIDC-провайдер ідентичності")
    System_Ext(llm, "LLM-провайдер", "Генерація текстового фідбеку")
    Rel(athlete, bt, "Тренування, запис, синхронізація", "iOS-застосунок")
    Rel(coach, bt, "Плани, призначення, зведення", "iOS-застосунок")
    Rel(admin, bt, "Публікація контенту", "HTTPS")
    Rel(bt, apple, "Перевірка identity token", "HTTPS, JWKS")
    Rel(bt, llm, "Запит фідбеку за метриками", "HTTPS, JSON")
```

**Опис.** Система взаємодіє з трьома ролями користувачів і двома зовнішніми системами. Спортсмен і тренер працюють через мобільний клієнт; адміністратор контенту публікує нові версії каталогу. Sign in with Apple використовується лише для перевірки особи під час входу ([SRS-FUN-10](srs.md#srs-fun-10)); LLM-провайдер отримує тільки агреговані метрики без персональних даних ([SRS-FUN-21](srs.md#srs-fun-21)).

### Рівень 2. Container Diagram

```mermaid
C4Container
    title Рівень 2. Containers — Badminton Trainer
    Person(athlete, "Спортсмен")
    Person(coach, "Тренер")
    System_Ext(apple, "Sign in with Apple", "OIDC")
    System_Ext(llm, "LLM-провайдер", "HTTPS API")
    System_Boundary(b, "Badminton Trainer") {
        Container(ios, "Мобільний клієнт", "Swift 6, SwiftUI, Apple Vision, TrainerCore", "Тренування, асистенти, відеоаналіз на пристрої, черга синхронізації")
        ContainerDb(local, "Локальне сховище", "JSON-файли, .pose", "Історія, результати аналізу, треки пози, черга вивантаження")
        Container(proxy, "Reverse proxy", "Caddy 2", "TLS-термінація, маршрутизація, ліміт тіла запиту")
        Container(api, "API", "Swift 6, Vapor 4", "Модульний моноліт: identity, content, coaching, sync, feedback, account")
        Container(worker, "Analysis worker", "Swift 6, TrainerCore", "Аналіз треків пози, генерація LLM-фідбеку")
        ContainerDb(pg, "База даних", "PostgreSQL 16", "Користувачі, групи, призначення, сесії, результати, outbox")
        ContainerDb(redis, "Redis", "Redis 7", "Потік завдань, лічильники rate limit, кеш ідемпотентності")
        ContainerDb(s3, "Об'єктне сховище", "MinIO, S3 API", "Треки пози")
        Container(obs, "Observability", "OTel Collector, Prometheus, Grafana", "Метрики, трасування, дашборди")
    }
    Rel(athlete, ios, "Використовує")
    Rel(coach, ios, "Використовує")
    Rel(ios, local, "Читання і запис", "File I/O")
    Rel(ios, proxy, "API-запити; вивантаження треку", "REST / HTTPS, JWT Bearer; HTTPS PUT, pre-signed URL")
    Rel(proxy, api, "Проксування /api", "HTTP/1.1")
    Rel(proxy, s3, "Проксування /objects", "HTTP, S3 API")
    Rel(api, pg, "Запити, транзакції", "SQL / TCP, TLS")
    Rel(api, redis, "XADD, INCR, SET NX", "RESP / TCP")
    Rel(api, s3, "HEAD, DELETE об'єкта", "S3 API / HTTP")
    Rel(api, apple, "Ключі підпису", "HTTPS, JWKS")
    Rel(worker, redis, "XREADGROUP, XACK", "RESP / TCP")
    Rel(worker, s3, "GET треку", "S3 API / HTTP")
    Rel(worker, pg, "Запис результатів", "SQL / TCP, TLS")
    Rel(worker, llm, "Запит фідбеку", "HTTPS, JSON")
    Rel(api, obs, "Метрики і трасування", "OTLP / gRPC")
    Rel(worker, obs, "Метрики і трасування", "OTLP / gRPC")
```

**Опис контейнерів і трасування вимог.**

| Контейнер | Відповідальність | Вимоги та рішення |
|---|---|---|
| Мобільний клієнт | Виконання тренувань, асистенти, аналіз на пристрої, офлайн-черга синхронізації | [SRS-FUN-04…09](srs.md#srs-fun-04), [SRS-NFR-OFF-01](srs.md#srs-nfr-off-01), [SRS-NFR-REL-03](srs.md#srs-nfr-rel-03), [ADR-002](adr/0002-pose-estimation-engine.md) |
| Локальне сховище | Первинне джерело даних клієнта; відео не зберігається після аналізу | [SRS-FUN-09](srs.md#srs-fun-09), [SRS-NFR-PRIV-01](srs.md#srs-nfr-priv-01) |
| Reverse proxy | TLS 1.2+, обмеження тіла запиту 10 МБ, маршрутизація `/api/*` і `/objects/*` | [SRS-NFR-SEC-03](srs.md#srs-nfr-sec-03), [SRS-NFR-DATA-01](srs.md#srs-nfr-data-01) |
| API | Автентифікація, RBAC, контент, тренер–спортсмен, синхронізація, постановка завдань через outbox | [SRS-FUN-01…03](srs.md#srs-fun-01), [SRS-FUN-10…19](srs.md#srs-fun-10), [SRS-FUN-22, 23](srs.md#srs-fun-22), [ADR-001](adr/0001-choice-of-technology.md) |
| Analysis worker | Повторний аналіз треку ядром `TrainerCore`, LLM-фідбек, повтори та dead letter | [SRS-FUN-20, 21](srs.md#srs-fun-20), [SRS-NFR-REL-04](srs.md#srs-nfr-rel-04), [ADR-003](adr/0003-async-processing.md) |
| PostgreSQL | Транзакційні дані та таблиця outbox | [SRS-NFR-REL-02](srs.md#srs-nfr-rel-02) |
| Redis | Потік `analysis-jobs`, лічильники rate limit, ключі ідемпотентності (TTL 24 год) | [SRS-NFR-SEC-04](srs.md#srs-nfr-sec-04), [SRS-NFR-REL-05](srs.md#srs-nfr-rel-05) |
| Об'єктне сховище | Треки пози; доступ лише за pre-signed URL або обліковими даними сервісів | [SRS-FUN-18](srs.md#srs-fun-18) |
| Observability | Метрики Prometheus, трасування OpenTelemetry, дашборди p95 і доступності | [SRS-NFR-OPS-01](srs.md#srs-nfr-ops-01), [SRS-NFR-REL-01](srs.md#srs-nfr-rel-01) |

Кожен серверний контейнер розгортається окремим сервісом Docker Compose. Мобільний клієнт і локальне сховище працюють на пристрої користувача.

## 2.3. Компонентне моделювання та опис серверного ядра (C4 Model: Level 3)

Для декомпозиції обрано контейнер **API** ([Рівень 2](#рівень-2-container-diagram)): він приймає всі зовнішні запити, реалізує модель доступу, ідемпотентну синхронізацію та постановку завдань аналізу.

```mermaid
C4Component
    title Рівень 3. Components — контейнер API
    Container(ios, "Мобільний клієнт", "Swift, SwiftUI")
    ContainerDb(pg, "PostgreSQL", "SQL")
    ContainerDb(redis, "Redis", "Streams, лічильники")
    ContainerDb(s3, "MinIO", "S3 API")
    System_Ext(apple, "Sign in with Apple", "JWKS")
    Container_Boundary(api, "API (Vapor 4)") {
        Component(mw, "Middleware pipeline", "Vapor Middleware", "Tracing, Error, RateLimit, JWTAuthenticator")
        Component(guard, "RoleGuard + AccessPolicy", "Middleware, сервіс", "Перевірка ролі та власника об'єкта")
        Component(ctrl, "Controllers", "RouteCollection", "Auth, Content, Coaching, Sync, Analysis, Feedback, Account; валідація DTO")
        Component(identity, "IdentityService", "Swift", "Вхід через OIDC, видача та ротація токенів")
        Component(coaching, "CoachingService", "Swift", "Групи, запрошення, призначення, зведення")
        Component(sync, "SyncService", "Swift", "Ідемпотентне приймання пакетів сесій")
        Component(analysis, "AnalysisService", "Swift", "Pre-signed URL, підтвердження вивантаження, постановка завдань")
        Component(ports, "Repository ports", "Swift protocols", "Абстракції доступу до даних і інфраструктури")
        Component(repos, "Fluent repositories", "Fluent, PostgresKit", "Реалізації портів даних")
        Component(adapters, "Infrastructure adapters", "RediStack, Soto S3, JWTKit", "IdempotencyStore, S3Presigner, AppleJWKSVerifier")
        Component(relay, "OutboxRelay", "Scheduled job", "Публікація outbox у потік analysis-jobs")
    }
    Rel(ios, mw, "REST / HTTPS", "JWT Bearer")
    Rel(mw, guard, "Автентифікований запит", "Request.auth")
    Rel(guard, ctrl, "Дозволений запит", "in-process")
    Rel(ctrl, identity, "Виклик", "protocol, DI")
    Rel(ctrl, coaching, "Виклик", "protocol, DI")
    Rel(ctrl, sync, "Виклик", "protocol, DI")
    Rel(ctrl, analysis, "Виклик", "protocol, DI")
    Rel(identity, ports, "Залежить від абстракцій")
    Rel(coaching, ports, "Залежить від абстракцій")
    Rel(sync, ports, "Залежить від абстракцій")
    Rel(analysis, ports, "Залежить від абстракцій")
    Rel(repos, ports, "Реалізує")
    Rel(adapters, ports, "Реалізує")
    Rel(repos, pg, "SQL", "TCP")
    Rel(adapters, redis, "RESP", "TCP")
    Rel(adapters, s3, "S3 API", "HTTP")
    Rel(adapters, apple, "JWKS", "HTTPS")
    Rel(relay, pg, "SELECT … FOR UPDATE SKIP LOCKED", "SQL")
    Rel(relay, redis, "XADD", "RESP")
```

**Опис компонентів.**

| Компонент | Шар | Роль |
|---|---|---|
| Middleware pipeline | Inbound | `TracingMiddleware` створює span OpenTelemetry; `ErrorMiddleware` перетворює помилки на єдину схему `Problem` (RFC 9457) без стеку викликів; `RateLimitMiddleware` рахує запити в Redis за `user_id` ([SRS-NFR-SEC-04](srs.md#srs-nfr-sec-04)); `JWTAuthenticator` перевіряє підпис ES256, `exp`, `aud`, `iss` ([SRS-NFR-SEC-01](srs.md#srs-nfr-sec-01)) |
| RoleGuard + AccessPolicy | Inbound / Core | `RoleGuard` обмежує маршрути за роллю ([SRS-FUN-12](srs.md#srs-fun-12)); `AccessPolicy` перевіряє, що об'єкт належить користувачу або групі тренера, і повертає `404` для чужих об'єктів ([SRS-NFR-SEC-02](srs.md#srs-nfr-sec-02)) |
| Controllers | Inbound | Декодують і валідують DTO (`Validatable`: діапазони, довжини, формат UUID), відхиляють невідомі поля, викликають сервіси; до бази даних напряму не звертаються |
| IdentityService | Core | Перевірка identity token Apple, створення користувача, видача та ротація токенів з виявленням повторного використання refresh-токена ([SRS-FUN-10, 11](srs.md#srs-fun-10)) |
| CoachingService | Core | Групи, коди запрошення, призначення планів, зведення для тренера ([SRS-FUN-13…16](srs.md#srs-fun-13)) |
| SyncService | Core | Перевіряє `Idempotency-Key`, зберігає пакет сесій однією транзакцією, кешує відповідь ([SRS-FUN-17](srs.md#srs-fun-17)) |
| AnalysisService | Core | Видає pre-signed URL ([SRS-FUN-18](srs.md#srs-fun-18)); після підтвердження перевіряє наявність і розмір об'єкта та записує завдання й подію outbox в одній транзакції ([SRS-FUN-19](srs.md#srs-fun-19), [ADR-003](adr/0003-async-processing.md)) |
| Repository ports | Core | Протоколи `UserRepository`, `CoachingRepository`, `SessionRepository`, `AnalysisRepository`, `OutboxRepository`, `IdempotencyStore`, `ObjectStorage`; сервіси залежать лише від них (Dependency Inversion) |
| Fluent repositories | Outbound | Реалізації портів на Fluent / PostgreSQL з параметризованими запитами |
| Infrastructure adapters | Outbound | Redis (ідемпотентність, лічильники), підписування S3-посилань, кешований JWKS Apple |
| OutboxRelay | Outbound | Кожні 500 мс вибирає непубліковані події (`FOR UPDATE SKIP LOCKED`), публікує їх у Redis Stream і позначає опублікованими |

Залежності спрямовані всередину: Controllers → Services → Ports ← Repositories / Adapters. Сервіси реєструються в контейнері залежностей Vapor (`app.services`) і в тестах замінюються фіктивними реалізаціями портів.

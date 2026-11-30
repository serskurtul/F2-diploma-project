# РОЗДІЛ 2. ОБҐРУНТУВАННЯ АРХІТЕКТУРНИХ РІШЕНЬ ТА ПРОЄКТУВАННЯ СИСТЕМИ

Вимоги до системи зафіксовано у специфікації [srs.md](srs.md), архітектурні рішення — у каталозі [adr/](adr/), API-контракт — у файлі [api/openapi.yaml](api/openapi.yaml).

## 2.1. Обґрунтування архітектурного стилю та патернів проєктування

Ключові архітектурні рішення:

| ADR | Рішення |
|---|---|
| [ADR-001](adr/0001-choice-of-technology.md) | Серверний стек Swift 6 + Vapor 4 зі спільним ядром `TrainerCore` |
| [ADR-002](adr/0002-pose-estimation-engine.md) | Apple Vision 2D на iOS, абстракція `BodyJoints`; MediaPipe — кандидат для Android |
| [ADR-003](adr/0003-async-processing.md) | Черга завдань аналізу в таблиці PostgreSQL (`FOR UPDATE SKIP LOCKED`) |

### 2.1.1. Архітектурний стиль

Для серверної частини обрано **модульний моноліт з окремим процесом обробки**: один код і одна база даних, розгорнуті двома сервісами — API (`serve`) і worker (`worker`). Мікросервісну архітектуру відхилено: для одного розробника та навантаження до 200 RPS вона додає розподілені транзакції, мережеві виклики між сервісами й окремі конвеєри розгортання без вигоди в масштабуванні. Межі модулів (`Auth`, `Users`, `Coaching`, `Sync`, `PoseTracks`, `Feedback`, `Content`, `Admin`) задано каталогами коду; модуль звертається до чужих таблиць лише через сервіс модуля-власника. Якщо модуль доведеться винести, межею стане його сервіс і таблиці.

Клієнт побудовано за принципом **offline-first**: локальне сховище є первинним джерелом даних, сервер — точкою синхронізації та спільного доступу. Обчислювально важкий аналіз відео виконується на пристрої (edge computing), на сервер передається лише трек пози.

### 2.1.2. Патерни проєктування

| Патерн | Де застосовано | Яку проблему розв'язує |
|---|---|---|
| Layered / Clean Architecture | API: Controllers → Services → Ports ← Adapters | Бізнес-логіка не залежить від Vapor, Fluent і зовнішніх сервісів; сервіси тестуються з фіктивними портами |
| Repository, Dependency Injection | Fluent-моделі за сервісами; залежності в `app.storage` | Заміна PostgreSQL на SQLite у тестах, Redis — на лімітер у пам'яті |
| Strategy | `LLMProvider`: `AnthropicProvider` / `RulesProvider`; `RateLimiter`: Redis / пам'ять | Вибір реалізації конфігурацією без змін коду |
| Adapter | `BodyJoints` над Apple Vision (клієнт), S3-підписувач SigV4 | Ізоляція алгоритмів від рушія пози та SDK сховища ([ADR-002](adr/0002-pose-estimation-engine.md)) |
| Queue-based Load Leveling | Таблиця `analysis_jobs` + worker | Пікові вивантаження треків не збільшують час відповіді API ([ADR-003](adr/0003-async-processing.md)) |
| Idempotent Receiver | `PUT` за ідентифікатором клієнта, `Idempotency-Key` | Повтори після обриву з'єднання не створюють дублікатів |
| Optimistic Concurrency | Ревізія запису + `contentHash`, `409 sync_conflict` | Конфлікти змін з кількох пристроїв без блокувань |
| Cache-Aside / Conditional GET | `ETag`, `If-None-Match` для контенту; кеш фідбеку за об'єктом і мовою | Зменшення трафіку та кількості платних викликів LLM |
| Retry з експоненційною затримкою | Клієнт синхронізації, виклики LLM, завдання worker | Відновлення після тимчасових збоїв мережі та провайдера |

### 2.1.3. Стійкість до збоїв зовнішніх залежностей

Єдина синхронна зовнішня залежність у шляху запиту — LLM-провайдер. Для неї визначено такі механізми:

- **Тайм-аут:** 30 с на HTTP-виклик провайдера (у реалізації); вимога SRS-NFR-PERF-04 передбачає 15 с — розбіжність внесено до аудиту 2.9.
- **Повтори:** лише для тимчасових помилок (`429`, `5xx`, `529`, помилка мережі), до 3 спроб із затримкою 0,5 → 1 → 2 с (не більше 4 с); постійні помилки (`400`, `401`) не повторюються.
- **Деградація:** без ключа провайдера працює `RulesProvider`, що формує фідбек за правилами з тих самих метрик; при вичерпанні спроб клієнт отримує `503 provider_unavailable` з `Retry-After`.
- **Обмеження витрат:** ліміт запитів на користувача (Redis) і бюджети витрат на користувача та глобальний виконуються до виклику провайдера.
- **Circuit Breaker (проєктне рішення, не реалізовано):** після 5 тимчасових помилок поспіль за 60 с запобіжник переходить у стан «відкрито» на 30 с і одразу повертає `503` без виклику провайдера; у стані «напіввідкрито» пропускає один пробний запит. Це не дає повторам кожного користувача множити навантаження на недоступний сервіс. Стан зберігається в Redis, щоб бути спільним для реплік API.

Для PostgreSQL і об'єктного сховища повтори на рівні запиту не застосовуються: помилка повертається як `500`/`503`, а `/readyz` перевіряє доступність залежностей для оркестратора.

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
    System_Boundary(b, "Badminton Trainer") {
        ContainerDb(local, "Локальне сховище", "JSON-файли, .pose", "Історія, результати аналізу, треки пози")
        Container(ios, "Мобільний клієнт", "Swift 6, SwiftUI, Apple Vision, TrainerCore", "Тренування, асистенти, відеоаналіз на пристрої, офлайн-черга")
        Container(proxy, "Reverse proxy", "nginx", "TLS, маршрутизація /v1, ліміт тіла 10 МБ")
        ContainerDb(s3, "Об'єктне сховище", "MinIO, S3 API", "Треки пози")
        Container(api, "API", "Swift 6, Vapor 4", "Модульний моноліт: auth, coaching, sync, pose tracks, feedback, content, admin")
        ContainerDb(redis, "Redis", "Redis 7", "Лічильники обмеження частоти")
        Container(worker, "Analysis worker", "Swift 6, TrainerCore", "Аналіз треків пози з черги")
        ContainerDb(pg, "База даних", "PostgreSQL 17", "Дані та черга analysis_jobs")
        Container(obs, "Observability", "Prometheus, Grafana, Jaeger", "Метрики, трасування")
    }
    System_Ext(apple, "Sign in with Apple", "OIDC")
    System_Ext(llm, "LLM-провайдер", "HTTPS API")
    Rel(athlete, ios, "Використовує")
    Rel(coach, ios, "Використовує")
    Rel(ios, local, "File I/O")
    Rel(ios, proxy, "REST / HTTPS, JWT")
    Rel(ios, s3, "PUT за pre-signed URL", "HTTPS")
    Rel(proxy, api, "HTTP")
    Rel(api, s3, "HEAD, DELETE", "S3 API")
    Rel(api, redis, "INCR", "RESP")
    Rel(api, pg, "SQL; INSERT job", "TCP")
    Rel(worker, pg, "SKIP LOCKED; результат", "SQL")
    Rel(worker, s3, "GET треку", "S3 API")
    Rel(api, obs, "OTLP; /metrics")
    Rel(api, apple, "JWKS", "HTTPS")
    Rel(api, llm, "Фідбек", "HTTPS")
    UpdateRelStyle(api, redis, $offsetY="-25")
    UpdateRelStyle(worker, s3, $offsetX="40", $offsetY="40")
    UpdateRelStyle(worker, pg, $offsetX="-60", $offsetY="-40")
    UpdateRelStyle(api, obs, $offsetX="10", $offsetY="60")
    UpdateRelStyle(api, apple, $offsetX="-40", $offsetY="60")
    UpdateRelStyle(api, llm, $offsetX="20", $offsetY="80")
    UpdateLayoutConfig($c4ShapeInRow="3", $c4BoundaryInRow="1")
```

**Опис контейнерів і трасування вимог.**

| Контейнер | Відповідальність | Вимоги та рішення |
|---|---|---|
| Мобільний клієнт | Виконання тренувань, асистенти, аналіз на пристрої, офлайн-черга синхронізації | [SRS-FUN-04…09](srs.md#srs-fun-04), [SRS-NFR-OFF-01](srs.md#srs-nfr-off-01), [SRS-NFR-REL-03](srs.md#srs-nfr-rel-03), [ADR-002](adr/0002-pose-estimation-engine.md) |
| Локальне сховище | Первинне джерело даних клієнта; відео не зберігається після аналізу | [SRS-FUN-09](srs.md#srs-fun-09), [SRS-NFR-PRIV-01](srs.md#srs-nfr-priv-01) |
| Reverse proxy | TLS 1.2+, обмеження тіла запиту 10 МБ, маршрутизація `/v1/*`; `/metrics` назовні не публікується | [SRS-NFR-SEC-03](srs.md#srs-nfr-sec-03), [SRS-NFR-DATA-01](srs.md#srs-nfr-data-01) |
| API | Автентифікація, RBAC, контент, тренер–спортсмен, синхронізація, постановка завдань аналізу, LLM-фідбек | [SRS-FUN-01…03](srs.md#srs-fun-01), [SRS-FUN-10…19](srs.md#srs-fun-10), [SRS-FUN-21…23](srs.md#srs-fun-21), [ADR-001](adr/0001-choice-of-technology.md) |
| Analysis worker | Повторний аналіз треку ядром `TrainerCore`, повтори з експоненційною затримкою | [SRS-FUN-20](srs.md#srs-fun-20), [SRS-NFR-REL-04](srs.md#srs-nfr-rel-04), [ADR-003](adr/0003-async-processing.md) |
| PostgreSQL | Транзакційні дані та черга `analysis_jobs` | [SRS-NFR-REL-02](srs.md#srs-nfr-rel-02), [ADR-003](adr/0003-async-processing.md) |
| Redis | Лічильники обмеження частоти (фіксоване вікно) | [SRS-NFR-SEC-04](srs.md#srs-nfr-sec-04) |
| Об'єктне сховище | Треки пози; доступ клієнта лише за pre-signed URL (10 хв) | [SRS-FUN-18](srs.md#srs-fun-18), [SRS-NFR-SEC-03](srs.md#srs-nfr-sec-03) |
| Observability | Метрики Prometheus, трасування OpenTelemetry (Jaeger), дашборди Grafana | [SRS-NFR-OPS-01](srs.md#srs-nfr-ops-01), [SRS-NFR-REL-01](srs.md#srs-nfr-rel-01) |

API і worker — це один бінарний файл із командами `serve` і `worker`, розгорнутий двома сервісами Docker Compose; їхня кількість реплік задається незалежно ([SRS-NFR-SCAL-01](srs.md#srs-nfr-scal-01)). LLM-фідбек генерується синхронно в межах запиту `POST /v1/feedback` з тайм-аутом 15 с ([SRS-NFR-PERF-04](srs.md#srs-nfr-perf-04)); асинхронно обробляється лише аналіз треку пози.

## 2.3. Компонентне моделювання та опис серверного ядра (C4 Model: Level 3)

Для декомпозиції обрано контейнер **API** ([Рівень 2](#рівень-2-container-diagram)): він приймає всі зовнішні запити, реалізує модель доступу, ідемпотентну синхронізацію та постановку завдань аналізу.

```mermaid
C4Component
    title Рівень 3. Components — контейнер API
    Container(ios, "Мобільний клієнт", "Swift, SwiftUI")
    ContainerDb(pg, "PostgreSQL", "SQL")
    ContainerDb(redis, "Redis", "Лічильники")
    ContainerDb(s3, "MinIO", "S3 API")
    System_Ext(apple, "Sign in with Apple", "JWKS")
    System_Ext(llm, "LLM-провайдер", "HTTPS")
    Container_Boundary(api, "API (Vapor 4)") {
        Component(mw, "Middleware pipeline", "Vapor Middleware", "RequestId, Tracing, Error, RateLimit, BearerAuthenticator")
        Component(guard, "RoleGuard", "Middleware", "Перевірка ролі на групі маршрутів")
        Component(ctrl, "Controllers", "RouteCollection", "Auth, Me, Links, Plans, Assignments, Sync, PoseTracks, Feedback, Content, Admin; валідація DTO")
        Component(identity, "AuthService", "Swift", "Перевірка Apple identity token, видача та ротація токенів")
        Component(coaching, "CoachingService", "Swift", "Запрошення, зв'язки, плани (SessionBuilder), призначення")
        Component(sync, "SyncService", "Swift", "PUT записів з ревізіями та contentHash")
        Component(tracks, "PoseTrackService", "Swift", "Реєстрація треку, pre-signed URL, підтвердження, постановка завдання")
        Component(feedback, "FeedbackService", "Swift", "Промпт з метрик, ліміти витрат, кеш відповіді")
        Component(ports, "Порти", "Swift protocols", "ObjectStorage, LLMProvider, RateLimiter, IdempotencyStore, AppleKeySource")
        Component(models, "Fluent models", "Fluent, PostgresKit", "Моделі та міграції; запити з фільтром за власником")
        Component(adapters, "Infrastructure adapters", "RediStack, SigV4, JWTKit, AsyncHTTPClient", "S3Storage, AnthropicProvider / RulesProvider, RedisRateLimiter, AppleJWKS")
    }
    Rel(ios, mw, "REST / HTTPS", "JWT Bearer")
    Rel(mw, guard, "Автентифікований запит", "req.auth")
    Rel(guard, ctrl, "Дозволений запит", "in-process")
    Rel(ctrl, identity, "Виклик", "DI")
    Rel(ctrl, coaching, "Виклик", "DI")
    Rel(ctrl, sync, "Виклик", "DI")
    Rel(ctrl, tracks, "Виклик", "DI")
    Rel(ctrl, feedback, "Виклик", "DI")
    Rel(identity, ports, "Залежить від абстракцій")
    Rel(tracks, ports, "Залежить від абстракцій")
    Rel(feedback, ports, "Залежить від абстракцій")
    Rel(coaching, models, "Транзакції")
    Rel(sync, models, "Транзакції")
    Rel(tracks, models, "Трек + analysis_jobs в одній транзакції")
    Rel(adapters, ports, "Реалізує")
    Rel(models, pg, "SQL", "TCP")
    Rel(adapters, redis, "RESP", "TCP")
    Rel(adapters, s3, "S3 API", "HTTP, SigV4")
    Rel(adapters, apple, "JWKS", "HTTPS")
    Rel(adapters, llm, "Messages API", "HTTPS")
```

**Опис компонентів.**

| Компонент | Шар | Роль |
|---|---|---|
| Middleware pipeline | Inbound | Присвоює `X-Request-Id`, створює span OpenTelemetry; `ErrorMiddleware` перетворює помилки на єдину схему `Error` (`code`, `message`, `requestId`, `details`) без стеку викликів; `IPRateLimitMiddleware` обмежує вхід 30 запитами/хв з IP, лічильники — у Redis, без Redis — у пам'яті процесу (лише один екземпляр) ([SRS-NFR-SEC-04](srs.md#srs-nfr-sec-04)); `BearerAuthenticator` перевіряє підпис HS256, `exp`, `aud`, `iss` ([SRS-NFR-SEC-01](srs.md#srs-nfr-sec-01)) |
| RoleGuard | Inbound | Обмежує групи маршрутів за роллю: `/v1/coach/*`, `/v1/plans/*` — тренер, `/v1/admin/*` — адміністратор ([SRS-FUN-12](srs.md#srs-fun-12)) |
| Controllers | Inbound | Декодують і валідують DTO (`Validatable`: діапазони, довжини, формат UUID), викликають сервіси; поля `user_id`, `coachId`, `status` з тіла запиту не приймаються (захист від mass assignment); `PATCH /v1/me` дозволяє лише ролі `athlete` / `coach`, роль `admin` призначає тільки адміністратор |
| AuthService | Core | Перевірка identity token Apple (JWKS, `iss`, `aud`, `exp`, `nonce`), створення користувача з роллю `athlete`, видача та ротація токенів з виявленням повторного використання refresh-токена ([SRS-FUN-10, 11](srs.md#srs-fun-10)) |
| CoachingService | Core | Коди запрошення, зв'язки тренер–спортсмен, плани зі спільного `SessionBuilder`, призначення ([SRS-FUN-13…16](srs.md#srs-fun-13)) |
| SyncService | Core | Ідемпотентний `PUT` записів за ревізією та `contentHash` ([SRS-FUN-17](srs.md#srs-fun-17), [алгоритм 2.8.3](#283-алгоритм-ідемпотентної-синхронізації-запису)) |
| PoseTrackService | Core | Видає pre-signed URL ([SRS-FUN-18](srs.md#srs-fun-18)); після підтвердження перевіряє наявність і розмір об'єкта та в одній транзакції змінює статус треку й створює завдання ([SRS-FUN-19](srs.md#srs-fun-19), [ADR-003](adr/0003-async-processing.md)) |
| FeedbackService | Core | Формує промпт лише з агрегованих метрик, перевіряє ліміт запитів і витрат, повертає збережений фідбек для того самого об'єкта й мови ([SRS-FUN-21](srs.md#srs-fun-21)) |
| Порти | Core | Протоколи зовнішніх залежностей; сервіси не знають конкретного сховища, провайдера LLM чи реалізації лімітера (Dependency Inversion) |
| Fluent models | Outbound | Моделі, міграції та параметризовані запити; кожен запит до ресурсу користувача фільтрується за `user_id` або активним зв'язком ([SRS-NFR-SEC-02](srs.md#srs-nfr-sec-02)) |
| Infrastructure adapters | Outbound | Підписування S3-посилань (SigV4), провайдер Anthropic і локальний `rules` без мережі, лімітер на Redis, кешований JWKS Apple |

Залежності спрямовані всередину: Controllers → Services → Ports ← Adapters. Сервіси реєструються в контейнері залежностей Vapor (`app.storage`) і в тестах замінюються фіктивними реалізаціями портів (наприклад, `RulesProvider` замість LLM, SQLite у пам'яті замість PostgreSQL).

## 2.4. Проєктування безпеки (AppSec)

Модель загроз побудовано для трьох поверхонь атаки: публічний API, pre-signed URL сховища, виклики LLM-провайдера. Вимоги відповідають OWASP ASVS 4.0 рівня 1 ([SRS-NFR-SEC-06](srs.md#srs-nfr-sec-06)) та OWASP API Security Top 10 (2023).

| Загроза (OWASP API Top 10) | Механізм захисту | Де реалізовано |
|---|---|---|
| API1 Broken Object Level Authorization (IDOR) | Кожен запит до ресурсу фільтрується за `user_id` або активним зв'язком тренер–спортсмен; чужий об'єкт → `404` | Запити Fluent у сервісах ([SRS-NFR-SEC-02](srs.md#srs-nfr-sec-02)) |
| API2 Broken Authentication | Apple identity token перевіряється за JWKS, `iss`, `aud`, `exp`, `nonce`; access JWT 15 хв; refresh-токен одноразовий, зберігається як SHA-256, повторне використання відкликає ланцюжок | `AuthController`, `Tokens` ([SRS-NFR-SEC-01](srs.md#srs-nfr-sec-01)) |
| API3 Broken Object Property Level Authorization (mass assignment) | Окремі DTO для запиту і відповіді; поля `user_id`, `coachId`, `status`, `revision` сервера з тіла не приймаються; `PATCH /v1/me` дозволяє лише ролі `athlete` / `coach` | Контролери, `Validatable` |
| API4 Unrestricted Resource Consumption | Ліміт тіла запиту 1 МБ у застосунку і 10 МБ на проксі; трек ≤ 8 МБ із перевіркою розміру об'єкта; `limit ≤ 100` у списках; 30 запитів/хв з IP на `/v1/auth/*`; 10 запитів LLM/год і бюджети витрат | `configure.swift`, `IPRateLimitMiddleware`, `FeedbackController` ([SRS-NFR-SEC-04](srs.md#srs-nfr-sec-04)) |
| API5 Broken Function Level Authorization | `RoleGuard` на групах маршрутів тренера та адміністратора | `RoleGuard` ([SRS-FUN-12](srs.md#srs-fun-12)) |
| API8 Security Misconfiguration | Помилки без стеку викликів; `AUTH_DEV_LOGIN` заборонено в production (перевірка під час старту); `/metrics` не публікується через проксі | `ErrorMiddleware`, `AppConfig` |
| API10 Unsafe Consumption of APIs | Відповідь LLM обробляється як текст без виконання; у промпт ідуть лише агреговані метрики без персональних даних | `FeedbackController` ([SRS-FUN-21](srs.md#srs-fun-21)) |

**Автентифікація та авторизація.** Ланцюжок обробки запиту: `RequestId` → `Tracing` → `Error` → `BearerAuthenticator` (підпис HS256, `exp`, `iss`, `aud`) → `RoleGuard` → контролер → перевірка власника в запиті до БД. Ролі: `athlete` (за замовчуванням), `coach` (обирає сам користувач), `admin` (призначає лише адміністратор). Ресурсна модель доступу: спортсмен бачить лише власні записи; тренер — свої плани та записи спортсменів з активним зв'язком; адміністратор — список користувачів, роль і блокування, але не записи тренувань.

**Валідація вхідних даних.** Усі DTO декодуються строго за типами (`UUID`, `Date`, перелічення) і проходять перевірку `Validatable` (довжини рядків, діапазони чисел, формат `sha256`). Запити до БД параметризовані (Fluent / PostgresKit), конкатенація SQL відсутня.

**Pre-signed URL.** Посилання дозволяє лише `PUT` одного ключа об'єкта, діє 10 хв і містить заголовки з розміром і контрольною сумою; після вивантаження сервер перевіряє фактичний розмір об'єкта (`HEAD`), інакше `422 upload_missing`.

**Журнал аудиту.** Події безпеки пишуться структурованим логом з `request-id`: створення користувача, відхилений Apple-токен, виявлене повторне використання refresh-токена, зміна ролі адміністратором, видалення акаунта. Персональні дані (ім'я, токени) у лог не потрапляють — лише ідентифікатори.

**Секрети.** `JWT_SECRET` (≥ 32 байти, перевірка під час старту), ключ LLM, облікові дані БД і сховища передаються змінними середовища ([SRS-NFR-SEC-05](srs.md#srs-nfr-sec-05)); ключ LLM ніколи не потрапляє в мобільний клієнт.

**Ланцюг постачання.** Образи збираються багатоетапним Dockerfile з мінімальним runtime-образом; CI сканує образ Trivy і зупиняє збирання при вразливостях рівня `CRITICAL`; залежності SwiftPM зафіксовано у `Package.resolved`.

## 2.5. Специфікація API-контрактів

Контракт описано у форматі OpenAPI 3.0.3 (Contract-first): файл [api/openapi.yaml](api/openapi.yaml) є джерелом правди, обробники пишуться під нього, а CI валідує файл на кожному коміті. Контракт містить 42 операції в 11 групах і пройшов перевірку `openapi-spec-validator`.

**Загальні угоди контракту.**

| Аспект | Рішення |
|---|---|
| Версіонування | Префікс `/v1`; зміни в межах версії — лише додавання полів і операцій |
| Автентифікація | `securitySchemes.bearerAuth`: JWT HS256, 15 хв, заявки `sub`, `role`, `iss`, `aud`, `iat`, `exp`, `jti`; публічні операції позначено `security: []` |
| Формат помилок | Єдина схема `Error` з машинним кодом (`ErrorCode`, 17 значень), повідомленням, `requestId` і списком `details` для помилок валідації |
| Пагінація | Курсорна: `limit` (1–100, за замовчуванням 20) і непрозорий `cursor`; відповідь `{ items, nextCursor }` |
| Ідемпотентність | Записи синхронізації — `PUT` за ідентифікатором клієнта; `POST` з побічними ефектами приймають `Idempotency-Key` (24 год); той самий ключ з іншим тілом — `422 idempotency_key_reused` |
| Кешування контенту | `ETag` від SHA-256 канонічного JSON каталогу, `If-None-Match` → `304`, `Cache-Control: public, max-age=60` |
| Обмеження | `429 rate_limited` / `budget_exceeded` із `Retry-After`; `413 payload_too_large` для треку понад 8 МБ |

**Коди відповідей.**

| Код | Значення в контракті |
|---|---|
| 200 / 201 / 202 / 204 | Успіх; `201` — створено, `202` — завдання поставлено в чергу, `204` — без тіла |
| 304 | Контент не змінився (`If-None-Match`) |
| 400 | Некоректний запит або помилка валідації (`validation_failed` з `details`) |
| 401 | Немає токена, токен недійсний або прострочений (`token_expired`, `token_reused`) |
| 403 | Роль не дозволяє дію |
| 404 | Об'єкт не існує або не належить користувачу (існування не розкривається) |
| 409 | Конфлікт стану: `sync_conflict` із серверною копією запису, повторний зв'язок |
| 413 | Заявлений розмір треку перевищує ліміт |
| 422 | Семантично неприпустимий запит: об'єкт відсутній у сховищі (`upload_missing`), повторне використання ключа ідемпотентності |
| 429 | Перевищено ліміт запитів або витрат |
| 503 | Залежність недоступна (`provider_unavailable`, `/readyz`) |

**Основні ресурси.**

| Група | Операції | Призначення |
|---|---|---|
| auth | `POST /v1/auth/apple`, `/refresh`, `/logout` | Вхід через Apple, ротація та відкликання токенів |
| me | `GET`, `PATCH`, `DELETE /v1/me` | Профіль, вибір ролі, видалення акаунта |
| links | `POST /v1/coach/invites`, `GET`/`POST /v1/links`, `DELETE /v1/links/{id}`, `GET /v1/athletes/{id}/workouts` | Запрошення, зв'язки, перегляд тренувань спортсмена тренером |
| plans, assignments | `GET`/`POST /v1/plans`, `POST /v1/plans/{id}/assignments`, `GET /v1/assignments`, `POST /v1/assignments/{id}/completion` | Плани тренера, призначення та їх виконання |
| sync | `GET /v1/workouts`, `PUT /v1/workouts/{id}`, `GET`/`PUT /v1/video-analyses/{id}` | Двобічна синхронізація історії та результатів аналізу |
| pose-tracks | `POST /v1/pose-tracks`, `POST /v1/pose-tracks/{id}/complete`, `GET /v1/pose-tracks/{id}` | Трикрокове вивантаження треку та статус аналізу |
| feedback | `POST /v1/feedback`, `GET /v1/feedback/{id}` | LLM-фідбек за метриками |
| content | `GET /v1/content/manifest`, `/categories`, `/programs`, `/drills` | Публічний каталог з ETag |
| admin, ops | `GET`/`PATCH /v1/admin/users`, `/healthz`, `/readyz`, `/metrics` | Адміністрування, перевірки стану, метрики |

Приклад запиту реєстрації треку пози (крок 1 з 3):

```http
POST /v1/pose-tracks HTTP/1.1
Authorization: Bearer eyJhbGciOiJIUzI1NiJ9...
Idempotency-Key: 6f1c2a9e-3b7d-4c1e-9a55-0d2f8b1e7c40
Content-Type: application/json

{ "id": "0b8f…", "kind": "smash", "hand": "right", "focalPixels": 1450.5,
  "byteSize": 412398, "sha256": "9c1e…" }
```

Відповідь `201` містить трек зі статусом `awaiting_upload` і об'єкт `upload` (`url`, `method: PUT`, `headers`, `expiresAt`). Клієнт вивантажує файл безпосередньо в сховище (крок 2) і підтверджує вивантаження (крок 3), після чого отримує `202` зі статусом `queued`.

**Матриця топології маршрутів.** Скорочення: J — потрібен JWT; R — роль; O — перевірка власника або зв'язку; L — обмеження частоти; I — ідемпотентність.

| Метод і шлях | J | R | O | L | I | Ліміт тіла |
|---|---|---|---|---|---|---|
| `POST /v1/auth/apple`, `/refresh`, `/logout` | — | — | — | 30/хв з IP | так (повтор → новий вхід) | 1 МБ |
| `GET`, `PATCH`, `DELETE /v1/me` | так | будь-яка | власний акаунт | — | `PATCH`, `DELETE` | 1 МБ |
| `POST /v1/coach/invites` | так | coach | — | — | ні (новий код) | — |
| `GET`, `POST /v1/links`; `DELETE /v1/links/{id}` | так | будь-яка | сторона зв'язку | — | `POST` — один зв'язок на пару | 1 МБ |
| `GET /v1/athletes/{id}/workouts` | так | coach | активний зв'язок | — | — | — |
| `GET`, `POST`, `DELETE /v1/plans…` | так | coach | автор плану | — | `DELETE` | 1 МБ |
| `POST /v1/plans/{id}/assignments` | так | coach | автор плану + зв'язок з кожним спортсменом | — | `UNIQUE (plan_id, athlete_id)` | 1 МБ |
| `GET /v1/assignments`; `POST …/completion` | так | athlete | адресат призначення | — | так | 1 МБ |
| `GET`, `PUT /v1/workouts/{id}`, `/v1/video-analyses/{id}` | так | будь-яка | власник запису | — | `PUT` за ревізією | 1 МБ |
| `POST /v1/pose-tracks`, `…/complete`; `GET …/{id}` | так | будь-яка | власник треку | — | `Idempotency-Key`; `complete` безпечний для повтору | 1 МБ; трек ≤ 8 МБ — напряму в S3 |
| `POST /v1/feedback`; `GET …/{id}` | так | будь-яка | власник об'єкта фідбеку | 10/год + бюджет | `Idempotency-Key`, кеш за об'єктом і мовою | 1 МБ |
| `GET /v1/content/*` | — | — | — | — | `ETag` / `304` | — |
| `GET`, `PATCH /v1/admin/users…` | так | admin | — | — | `PATCH` | 1 МБ |
| `GET /healthz`, `/readyz`, `/metrics` | — | — | — | — | — | — (лише внутрішня мережа для `/metrics`) |

**Потоки даних (Data Flows).**

| Потік | Канал і формат | Обмеження та контроль |
|---|---|---|
| Клієнт → API | HTTPS через nginx, JSON, `Authorization: Bearer` | TLS 1.2+; тіло ≤ 10 МБ на проксі, ≤ 1 МБ у застосунку (`413`); CORS не вмикається — API призначене для нативного клієнта, браузерні походження не дозволені |
| Клієнт → об'єктне сховище | HTTPS `PUT` за pre-signed URL, бінарний `.pose` | Лише один ключ, 10 хв, розмір ≤ 8 МБ і SHA-256 задекларовано наперед |
| API → PostgreSQL, worker → PostgreSQL | SQL / TCP у внутрішній мережі Compose | Окремий користувач БД з правами лише на схему застосунку |
| API → Redis | RESP / TCP | Лише лічильники з TTL; персональних даних немає |
| API → LLM-провайдер | HTTPS, JSON | Лише агреговані метрики; тайм-аут, повтори, бюджет |
| Списки | Курсорна пагінація `limit` ≤ 100 | Курсор непрозорий і не містить ідентифікаторів інших користувачів |
| Помилки | Схема `Error` з `requestId` | Без стеку викликів і внутрішніх ідентифікаторів; чужі об'єкти — `404` (без витоку існування) |

## 2.6. Моделювання сценаріїв використання (Use Cases)

Діаграму варіантів використання побудовано в CASE-засобі StarUML за специфікацією [uml/use-cases.md](uml/use-cases.md) (рис. 2.3).

![Рис. 2.3. Діаграма варіантів використання](img/use-cases.png)
 Актори: Спортсмен, Тренер, Адміністратор контенту (основні); Sign in with Apple, LLM-провайдер, Analysis worker (другорядні). Нижче специфіковано три сценарії, що проходять через критичні вузли системи.

**Таблиця 2.1. UC-01. Синхронізувати тренування**

| Поле | Зміст |
|---|---|
| Основний актор | Спортсмен |
| Мета | Передати на сервер записи тренувань, виконані офлайн, без дублікатів і втрат |
| Продуктові передумови | Користувач увійшов через Sign in with Apple; на пристрої є несинхронізовані записи |
| Інфраструктурні передумови | API і PostgreSQL доступні (`/readyz` = ok); refresh-токен дійсний |
| Тригер | Поява мережі або завершення тренування |
| Основний сценарій | 1. Клієнт вибирає записи з черги вивантаження. 2. Для кожного надсилає `PUT /v1/workouts/{id}` з ревізією. 3. Сервер виконує алгоритм 2.8.3 і повертає `201` або `200`. 4. Клієнт позначає запис синхронізованим. 5. Клієнт запитує `GET /v1/workouts?updatedSince=…` і зливає зміни з інших пристроїв |
| Альтернативні сценарії | AF-1 (крок 3): повтор того самого запису після обриву → `200` без змін. AF-2 (крок 2): access-токен прострочений → `401 token_expired`, клієнт оновлює токени і повторює запит |
| Винятки | EF-1: `409 sync_conflict` → клієнт замінює локальну копію серверною і показує позначку. EF-2: мережа, `429` або `5xx` → повтор із затримкою 1, 2, 4, 8, 16 с; після 5 спроб запис лишається в черзі до наступного циклу. EF-3: `401 token_reused` → вихід з акаунта, дані на пристрої зберігаються |
| Постумови | Серверна копія збігається з локальною за ревізією та `contentHash` |
| Вимоги | [SRS-FUN-17](srs.md#srs-fun-17), [SRS-NFR-REL-03](srs.md#srs-nfr-rel-03), [SRS-NFR-OFF-01](srs.md#srs-nfr-off-01) |

**Таблиця 2.2. UC-02. Отримати серверний аналіз удару**

| Поле | Зміст |
|---|---|
| Основний актор | Спортсмен; другорядний — Analysis worker |
| Мета | Перевірити аналіз удару на сервері тим самим ядром `TrainerCore` і зберегти результат для тренера |
| Продуктові передумови | Запис проаналізовано на пристрої, відео видалено, трек пози збережено |
| Інфраструктурні передумови | API, MinIO, PostgreSQL і хоча б один worker працюють |
| Тригер | Спортсмен натискає «Надіслати тренеру» |
| Основний сценарій | 1. Клієнт надсилає `POST /v1/pose-tracks` з розміром і SHA-256. 2. Сервер створює трек `awaiting_upload` і повертає pre-signed URL. 3. Клієнт вивантажує файл у сховище. 4. Клієнт надсилає `POST …/complete`. 5. Сервер перевіряє об'єкт і в одній транзакції ставить трек і завдання в чергу (`202`). 6. Worker бере завдання (`SKIP LOCKED`), виконує `VideoAnalyzer`, зберігає результат, статус `done`. 7. Клієнт отримує результат через `GET /v1/pose-tracks/{id}` |
| Альтернативні сценарії | AF-1 (крок 1): повтор з тим самим `Idempotency-Key` → той самий трек і нове посилання. AF-2 (крок 4): повторне підтвердження → `202` з поточним статусом |
| Винятки | EF-1: заявлений розмір > 8 МБ → `413`. EF-2: об'єкта немає або розмір не збігається → `422 upload_missing`. EF-3: посилання прострочене → клієнт повторює крок 1. EF-4: помилка аналізу → повтор з експоненційною затримкою, після 5 спроб статус `failed` з `lastError` |
| Постумови | Результат серверного аналізу збережено і доступний тренеру зі зв'язком |
| Вимоги | [SRS-FUN-18…20](srs.md#srs-fun-18), [SRS-NFR-PERF-03](srs.md#srs-nfr-perf-03), [SRS-NFR-PRIV-01](srs.md#srs-nfr-priv-01) |

**Таблиця 2.3. UC-03. Призначити план спортсменам**

| Поле | Зміст |
|---|---|
| Основний актор | Тренер |
| Мета | Скласти план заняття і призначити його спортсменам як домашнє завдання |
| Продуктові передумови | Користувач має роль `coach`; є активні зв'язки зі спортсменами |
| Інфраструктурні передумови | API і PostgreSQL доступні; каталог вправ завантажено |
| Тригер | Тренер обирає «Новий план» |
| Основний сценарій | 1. Тренер задає рівень, вік, тривалість і фокус. 2. Сервер будує план спільним `SessionBuilder` і зберігає його з версією контенту (`201`). 3. Тренер обирає спортсменів і дату. 4. Сервер перевіряє зв'язок з кожним і створює призначення (`201`). 5. Спортсмен бачить завдання в `GET /v1/assignments` |
| Альтернативні сценарії | AF-1 (крок 2): тренер передає готовий план замість параметрів. AF-2 (крок 4): спортсмену план уже призначено → наявне призначення не дублюється |
| Винятки | EF-1: роль не `coach` → `403`. EF-2: хоча б з одним спортсменом немає зв'язку → `404` для всього запиту, призначення не створюються. EF-3: план не можна скласти з наявним обладнанням → `422` |
| Постумови | Призначення зі статусом `assigned` створено для кожного обраного спортсмена |
| Вимоги | [SRS-FUN-13…16](srs.md#srs-fun-13), [SRS-NFR-SEC-02](srs.md#srs-nfr-sec-02) |

## 2.7. Проєктування моделі даних

Логічну модель серверної бази даних наведено на ER-діаграмі. Модель відповідає схемам контракту; фізична схема створюється міграціями Fluent. Записи синхронізації зберігаються як `jsonb` у тому самому форматі `Codable`, що й у файлах застосунку: сервер не дублює структуру записів тренування реляційними таблицями, а індексує лише поля, за якими виконуються вибірки.

**Рис. 2.4.** Ідентичність і взаємодія тренер–спортсмен (`WORKOUTS` показано скорочено, повністю — на рис. 2.5).

```mermaid
erDiagram
    USERS ||--o{ REFRESH_TOKENS : "має"
    USERS ||--o{ INVITES : "створює (тренер)"
    USERS ||--o{ COACH_LINKS : "тренер"
    USERS ||--o{ COACH_LINKS : "спортсмен"
    USERS ||--o{ PLANS : "складає (тренер)"
    PLANS ||--o{ ASSIGNMENTS : "призначається"
    USERS ||--o{ ASSIGNMENTS : "виконує (спортсмен)"
    WORKOUTS |o--o{ ASSIGNMENTS : "підтверджує"

    USERS {
        uuid id PK
        text apple_sub UK "sub з Apple identity token"
        text role "athlete | coach | admin"
        text display_name "до 80 символів"
        text locale "en | uk"
        bool disabled
        timestamptz created_at
    }
    REFRESH_TOKENS {
        uuid id PK
        uuid user_id FK
        text token_hash UK "SHA-256, hex"
        uuid family_id "ланцюжок ротації"
        timestamptz expires_at
        timestamptz used_at
        timestamptz revoked_at
    }
    INVITES {
        text code PK "8 символів"
        uuid coach_id FK
        timestamptz expires_at "+7 днів"
        timestamptz used_at
    }
    COACH_LINKS {
        uuid id PK
        uuid coach_id FK
        uuid athlete_id FK
        text status "active | revoked"
        timestamptz created_at
    }
    PLANS {
        uuid id PK
        uuid coach_id FK
        text title "1-120 символів"
        jsonb plan "SessionPlan"
        int total_minutes
        text content_version
        timestamptz created_at
    }
    ASSIGNMENTS {
        uuid id PK
        uuid plan_id FK
        uuid athlete_id FK
        uuid workout_id FK "nullable"
        text status "assigned | completed"
        timestamptz due_at
        text note
        smallint rating "1-5"
        text comment
        timestamptz completed_at
    }
    WORKOUTS {
        uuid id PK
        uuid user_id FK
    }
```

**Рис. 2.5.** Синхронізація, аналіз треків і фідбек (`USERS` показано скорочено).

```mermaid
erDiagram
    USERS ||--o{ WORKOUTS : "синхронізує"
    USERS ||--o{ VIDEO_ANALYSES : "синхронізує"
    USERS ||--o{ POSE_TRACKS : "вивантажує"
    VIDEO_ANALYSES |o--o| POSE_TRACKS : "має трек"
    POSE_TRACKS ||--o| ANALYSIS_JOBS : "аналізується"
    USERS ||--o{ FEEDBACK : "отримує"
    USERS ||--o{ LLM_USAGE : "витрачає"
    USERS ||--o{ IDEMPOTENCY_KEYS : "надсилає"

    USERS {
        uuid id PK
        text role
    }
    WORKOUTS {
        uuid id PK "генерує клієнт"
        uuid user_id FK
        int revision
        text content_hash "SHA-256"
        jsonb record "WorkoutRecord"
        timestamptz server_updated_at
    }
    VIDEO_ANALYSES {
        uuid id PK "генерує клієнт"
        uuid user_id FK
        int revision
        text content_hash
        jsonb record "VideoAnalysisRecord"
        timestamptz server_updated_at
    }
    POSE_TRACKS {
        uuid id PK "генерує клієнт"
        uuid user_id FK
        uuid analysis_id FK "nullable"
        text kind
        text hand
        float focal_pixels
        int byte_size "до 8 МБ"
        text sha256
        text object_key
        text status "awaiting_upload ... failed"
        jsonb result "VideoAnalysisResult"
        timestamptz created_at
    }
    ANALYSIS_JOBS {
        uuid id PK
        uuid track_id FK,UK
        text status "queued | processing | done | failed"
        int attempts
        timestamptz next_attempt_at
        timestamptz locked_at
        text last_error
        timestamptz finished_at
    }
    FEEDBACK {
        uuid id PK
        uuid user_id FK
        text subject_type "video_analysis | workout"
        uuid subject_id
        text locale
        text text
        text provider
        timestamptz created_at
    }
    LLM_USAGE {
        uuid id PK
        uuid user_id FK
        int input_tokens
        int output_tokens
        bigint cost_micros "1 USD = 10^6"
        timestamptz created_at
    }
    IDEMPOTENCY_KEYS {
        uuid user_id PK,FK
        text key PK
        text request_hash
        int status_code
        jsonb response_body
        timestamptz created_at "TTL 24 год"
    }
```

**Специфікація обмежень та індексів.**

| Таблиця | Обмеження | Індекси | Призначення індексу |
|---|---|---|---|
| `users` | `UNIQUE (apple_sub)`; `CHECK (role IN ('athlete','coach','admin'))` | унікальний `apple_sub` | Пошук користувача під час входу |
| `refresh_tokens` | `UNIQUE (token_hash)`; `ON DELETE CASCADE` від `users` | `token_hash`; `family_id` | Перевірка токена; відкликання всього ланцюжка |
| `coach_links` | `UNIQUE (coach_id, athlete_id)`; `CHECK (coach_id <> athlete_id)` | `(athlete_id, status)` | Перевірка доступу тренера до даних спортсмена |
| `plans` | `ON DELETE CASCADE` від `users` | `(coach_id, created_at DESC)` | Список планів тренера з курсорною пагінацією |
| `assignments` | `UNIQUE (plan_id, athlete_id)`; `CHECK (rating BETWEEN 1 AND 5)` | `(athlete_id, status)` | Список домашніх завдань спортсмена |
| `workouts`, `video_analyses` | `PRIMARY KEY (id)`; `CHECK (revision >= 1)` | `(user_id, server_updated_at, id)` | Інкрементна вибірка `updatedSince` і стабільний курсор |
| `pose_tracks` | `CHECK (byte_size BETWEEN 16 AND 8388608)` | `(user_id, created_at)` | Список треків користувача |
| `analysis_jobs` | `UNIQUE (track_id)` | частковий `(next_attempt_at) WHERE status = 'queued'` | Вибірка готового завдання worker без сканування завершених |
| `feedback` | `UNIQUE (user_id, subject_type, subject_id, locale)` | унікальний індекс | Повернення збереженого фідбеку без повторного виклику LLM |
| `llm_usage` | — | `(user_id, created_at)`; `(created_at)` | Сума витрат за місяць на користувача та за добу глобально |
| `idempotency_keys` | `PRIMARY KEY (user_id, key)` | `(created_at)` | Видалення ключів, старших за 24 год |

Видалення акаунта ([SRS-FUN-22](srs.md#srs-fun-22)) виконується каскадно (`ON DELETE CASCADE` від `users`), а об'єкти треків видаляються зі сховища за списком `object_key` до видалення рядків.

## 2.8. Алгоритми роботи критичних вузлів

Нижче формалізовано три алгоритми, від яких залежить коректність метрик і даних: детекція ударів, підрахунок повторень і ідемпотентна синхронізація запису. Позначення: `:=` — присвоєння, `AND`, `OR`, `NOT` — логічні операції, `v[i]` — значення ряду в кадрі `i`, `t[i]` — час кадру в секундах.

### 2.8.1. Алгоритм детекції ударів за треком пози

Вхід: трек пози з `N` кадрів, ударна рука. Вихід: список ударів з моментом контакту, піковою швидкістю зап'ястя, кутом ліктя та висотою зап'ястя над головою. Швидкість вимірюється в довжинах торса за секунду, що робить пороги незалежними від відстані до камери. Параметри налаштовано на еталонних відео 240 fps (12 з 12 ударів): вікно швидкості ±15 мс, поріг `floor = 6` (≈ 3 м/с), `relative = 0,45` від максимуму, `maxPlausible = 45` (≈ 23 м/с), мінімальний інтервал між ударами `minGap = 1,0` с.

```mermaid
flowchart TD
    A(["Початок: трек пози, рука"]) --> B["x[i], y[i] := медіанний фільтр координат зап'ястя"]
    B --> C["s[i] := |p(t[i]+0,015) − p(t[i]−0,015)| / Δt"]
    C --> D["T[i] := середня довжина торса за ±1,5 с"]
    D --> E{"T[i] > 5 px AND s[i] / T[i] ≤ maxPlausible?"}
    E -- Так --> F["v[i] := s[i] / T[i]"]
    E -- Ні --> G["v[i] := ∅ (збій трекінгу)"]
    F --> H["θ := max(floor, relative · max(v))"]
    G --> H
    H --> I["P := локальні максимуми v[i] ≥ θ з інтервалом ≥ 0,2 с"]
    I --> J["k := 1; S := ∅"]
    J --> K{"k ≤ |P|?"}
    K -- Так --> L{"S ≠ ∅ AND t[P[k]] − t[last(S)] #lt; minGap?"}
    L -- Так --> M["додати P[k] до останньої групи S"]
    L -- Ні --> N["створити нову групу S з P[k]"]
    M --> O["k := k + 1"]
    N --> O
    O --> K
    K -- Ні --> Q["для кожної групи g: C := {i ∈ g : v[i] ≥ 0,85 · max v[g]}"]
    Q --> R["контакт := argmax висоти зап'ястя над головою серед C"]
    R --> S2["обчислити кут ліктя, inAir := ∃ стрибок: takeoff ≤ t ≤ landing"]
    S2 --> Z(["Кінець: список ударів"])
```

Групування піків вирішує проблему кількох максимумів швидкості в одному ударі (замах, контакт, проводка): з кандидатів, що мають ≥ 85 % найбільшої швидкості групи, контактом вважається кадр з найвищою позицією зап'ястя. Для економії обчислень алгоритм виконується двічі: оглядовий прохід на 60 fps із послабленими порогами (`floor = 3`, `relative = 0,3`) знаходить вікна, детальний прохід на повній частоті кадрів працює лише в цих вікнах.

### 2.8.2. Алгоритм підрахунку повторень з гістерезисом

Вхід: потік кадрів із кутом колінного суглоба `a[i]` (кут «стегно–коліно–гомілка»). Вихід: лічильник повторень. Два пороги (`θ_down = 110°`, `θ_up = 150°`) утворюють гістерезис: коливання кута біля одного значення не дає подвійного рахунку. Пороги налаштовано для Apple Vision 2D і не переносяться на інші рушії.

```mermaid
flowchart TD
    A(["Кадр i: t[i], a[i]"]) --> B["W := W \ {j : t[i] − t[j] > 0,12 с}"]
    B --> C{"a[i] визначено?"}
    C -- Ні --> R0(["Повернути false"])
    C -- Так --> D["W := W ∪ {(t[i], a[i])}; ā := середнє a в W"]
    D --> E{"NOT down AND ā #lt; θ_down?"}
    E -- Так --> F["down := true; t₀ := t[i]"]
    F --> R0
    E -- Ні --> G{"down AND ā > θ_up?"}
    G -- Ні --> R0
    G -- Так --> H["down := false"]
    H --> I{"t[i] − t₀ ≥ 0,2 с?"}
    I -- Ні --> R0
    I -- Так --> J["count := count + 1"]
    J --> R1(["Повернути true"])
```

Ковзне середнє за 0,12 с прибирає одиночні збої оцінки пози, а мінімальна тривалість нижньої фази 0,2 с відкидає шум, що лише на мить перетинає нижній поріг. Для вправ на кожну ногу (`countsBothSides`) цільова кількість подвоюється. Коректність перевіряється на еталонних відео IMG_4575–4577 (по 4 повторення) утилітою `spike/rep_check`.

### 2.8.3. Алгоритм ідемпотентної синхронізації запису

Вхід: `PUT /v1/workouts/{id}` з ревізією `r` і записом `rec` від користувача `u`. Вихід: `201`, `200` або `409` з серверною копією. Ідентифікатор генерує клієнт, тому повторне надсилання того самого запису після обриву з'єднання не створює дублікат.

```mermaid
flowchart TD
    A(["PUT id, r, rec від u"]) --> B["h := SHA-256(канонічний JSON rec)"]
    B --> C["BEGIN; s := SELECT … WHERE id = :id FOR UPDATE"]
    C --> D{"s = ∅?"}
    D -- Так --> E["INSERT (id, u, r, h, rec, now())"] --> E1(["COMMIT; 201 Created"])
    D -- Ні --> F{"s.user_id ≠ u?"}
    F -- Так --> F1(["ROLLBACK; 404 Not Found"])
    F -- Ні --> G{"r > s.revision?"}
    G -- Так --> H["UPDATE revision := r, content_hash := h, record := rec, server_updated_at := now()"] --> H1(["COMMIT; 200 OK"])
    G -- Ні --> I{"r = s.revision AND h = s.content_hash?"}
    I -- Так --> I1(["COMMIT; 200 OK (повтор, без змін)"])
    I -- Ні --> J(["ROLLBACK; 409 sync_conflict + серверна копія s"])
```

Клієнт обробляє відповіді так: `200`/`201` — запис позначається синхронізованим; `409` — клієнт замінює локальну копію серверною; помилка мережі, `429` або `5xx` — повтор із затримкою `d(n) = min(2^(n−1), 16)` с для спроби `n = 1…5` ([SRS-NFR-REL-03](srs.md#srs-nfr-rel-03)), з урахуванням `Retry-After`. Чужий запис з тим самим `id` повертає `404`, а не `409`, щоб не розкривати факт існування об'єкта ([SRS-NFR-SEC-02](srs.md#srs-nfr-sec-02)).

## 2.9. Аудит інтеграційної цілісності

Перевірено узгодженість чотирьох артефактів: SRS, діаграм C4, ER-моделі та контракту OpenAPI. Метод — зіставлення ідентифікаторів вимог з операціями контракту, сутностей ER-моделі зі схемами контракту і контейнерів C4 із сервісами розгортання; синтаксис контракту перевірено `openapi-spec-validator` (результат: OK).

| № | Перевірка | Результат | Дія |
|---|---|---|---|
| 1 | Кожна серверна функціональна вимога SRS-FUN-10…22 має операцію в контракті | Виконано для 12 з 13; для SRS-FUN-23 (експорт даних у JSON) операції немає | Додати `GET /v1/me/export` у контракт і реалізацію (етап 6) |
| 2 | Кожна сутність ER-моделі має схему в контракті або є службовою | Виконано: `refresh_tokens`, `invites`, `llm_usage`, `idempotency_keys` — службові таблиці без прямого представлення в API | — |
| 3 | Стан треку в ER-моделі та контракті збігається | Виконано: `awaiting_upload → queued → processing → done / failed` | — |
| 4 | Ліміт загальної частоти запитів (SRS-NFR-SEC-04, 100 запитів/хв) відображено в контракті | Не виконано: `429` описано лише для входу та фідбеку | Додати `429` до решти автентифікованих операцій |
| 5 | Відповіді `5xx` задокументовано | Частково: `503` — для фідбеку і `/readyz`; загальну `500 internal` не описано | Додати спільну відповідь `InternalError` до всіх операцій |
| 6 | Межі розміру узгоджені між проксі, контрактом і SRS | Виконано: тіло запиту до API ≤ 10 МБ (проксі), трек ≤ 8 МБ (`byteSize`, `413`), SRS-NFR-DATA-01 оновлено | — |
| 7 | Захист від IDOR відображено в контракті | Виконано: операції з ідентифікатором у шляху повертають `404` для чужих об'єктів | — |
| 8 | Контейнери C4 відповідають сервісам розгортання | Виконано: nginx, API, worker, PostgreSQL, Redis, MinIO, профіль `observability` | — |
| 9 | Ендпоінт `/metrics` не доступний ззовні | Вимога до конфігурації проксі; у контракті позначено `security: []` | Перевірити конфігурацію nginx на етапі 7 |
| 10 | Рішення ADR відображено в C4 та SRS | Виконано після перегляду ADR-003: черга `analysis_jobs` у PostgreSQL замість Redis Streams | — |

| 11 | Тайм-аут виклику LLM відповідає SRS-NFR-PERF-04 (15 с) | Не виконано: у реалізації 30 с | Зменшити тайм-аут або переглянути вимогу |
| 12 | Загальний ліміт 100 запитів/хв на користувача (SRS-NFR-SEC-04) реалізовано | Частково: реалізовано 30/хв з IP для входу та ліміт LLM; загального ліміту немає | Додати `RateLimitMiddleware` на групу автентифікованих маршрутів |

Виявлені розбіжності 1, 4, 5, 11 і 12 передано в беклог серверної частини; вони не змінюють структуру моделі даних і не потребують перегляду архітектурних рішень.

## Висновки до розділу 2

Обґрунтовано архітектуру системи як модульного моноліту з окремим процесом асинхронної обробки та офлайн-першим мобільним клієнтом, що виконує аналіз рухів на пристрої. Рішення зафіксовано в трьох ADR: серверний стек Swift 6 + Vapor 4 зі спільним ядром `TrainerCore`, рушій оцінки пози Apple Vision 2D за абстракцією `BodyJoints`, черга завдань у PostgreSQL з вибіркою `FOR UPDATE SKIP LOCKED`. Вирішальним критерієм вибору стеку стала одна реалізація алгоритмів аналізу для клієнта і сервера.

Архітектуру описано моделлю C4 на трьох рівнях, специфікацією вимог за ISO/IEC/IEEE 29148 (23 функціональні та 24 нефункціональні вимоги з методами верифікації), логічною моделлю даних із 13 сутностей та контрактом OpenAPI 3.0 з 42 операцій. Формалізовано алгоритми критичних вузлів: детекцію ударів за швидкістю зап'ястя, нормованою на довжину торса, підрахунок повторень з гістерезисом 110°/150° та ідемпотентну синхронізацію з оптимістичним контролем конкурентності. Безпеку спроєктовано за OWASP API Security Top 10: перевірка власника об'єкта з відповіддю `404`, ротація refresh-токенів з виявленням повторного використання, обмеження частоти й витрат, ізоляція ключа LLM на сервері.

Аудит інтеграційної цілісності підтвердив узгодженість SRS, C4, моделі даних і контракту та виявив п'ять розбіжностей, що не змінюють архітектури і передані в беклог реалізації. Результати розділу є вихідними даними для розділу 3: реалізації серверних модулів за контрактом, контейнеризації, конвеєра CI/CD і інструментального аудиту якості.

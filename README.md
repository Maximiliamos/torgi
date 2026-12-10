# BankrotAI

## Production status update — 2026-12-10, 19:43 UTC

> This update supersedes the older 2026-12-08 evidence snapshot below where they differ. Main branch state is not the same as deployed production state.

- Current main SHA: `d9b52adcaffff96f24af932f07d89a36feefd15d`. PRs #1371, #1373, #1374, #1376 and #1380 are merged. PR #1376 corrected the Reliability false-positive for DB/API map delivery; PR #1380 restored automatic Home runner diagnostics.
- Exact-SHA production deployment is **not confirmed** for this main SHA. Home deploy [run 48629820133](https://github.com/Maximiliamos/torgi/actions/runs/48629820133) failed closed because nationwide ingestion run `381549cc-fd80-461c-a3db-d289e168e370` was still active. No worker replacement or database migration was performed. Cloudflare/REG.RU deployment and downstream acceptance did not complete successfully on this SHA.
- Verified backup [run #101](https://github.com/Maximiliamos/torgi/actions/runs/48626594120): isolated PostgreSQL restore passed; schema `4ef5a6b7c8d9`, UTF8/en_US.utf8 match, restored row counts match the dump snapshot, SHA-256 verified, map storage anomaly=false. The 1.186 GB dump is on D:\BankrotAI\dr-backups. Legacy C: backup roots were removed only after restore and checksum verification.
- Home runner diagnostics [run 48629832738](https://github.com/Maximiliamos/torgi/actions/runs/48629832738): healthy=true, service Running, failed endpoints=0, route interference=false; snapshot persisted.
- P16, date-repair queue v4, source inventory and GEO read-only runs were skipped because Home deployment was blocked. Therefore the 2026-12-08 P16 counts below are historical and must not be presented as current.
- Consolidated PR [#1386](https://github.com/Maximiliamos/torgi/pull/1386) is open. It restores automatic P11 exact-SHA acceptance, correct DB/API vs S3 map validation, S5 re-trigger after Production reliability, and stable Ubuntu 24.04 Python/PG CI runners.
- Point-by-point repair status: [REPAIR_EXECUTION_2026-12-10.md](docs/REPAIR_EXECUTION_2026-12-10.md).

BankrotAI — desktop-приложение и web-сервис для сбора, поиска, геокодирования и предварительного AI-анализа лотов банкротных и публичных торгов.

Production WEB доступен по адресу [https://sterdez.online](https://sterdez.online).
`www.sterdez.online` перенаправляется на основной домен, `api.sterdez.online` используется
для API, а `bankrotai.pages.dev` остаётся техническим адресом Cloudflare Pages.


## Production evidence snapshot — 2026-12-08, 16:10 UTC

> Point-in-time production evidence. A read-only probe is not source acceptance, and an empty observation is not proof that a date is absent.

- Verified application SHA at snapshot: \`a7c5d2e3a0188c8e2b308d721202d465b3f8a640\`. PRs [#1358](https://github.com/Maximiliamos/torgi/pull/1358), [#1359](https://github.com/Maximiliamos/torgi/pull/1359) and [#1360](https://github.com/Maximiliamos/torgi/pull/1360) are merged; each had 9/9 mandatory CI jobs successful.
- Exact-SHA deployments succeeded: [Home](https://github.com/Maximiliamos/torgi/actions/runs/48096832212), [Cloudflare](https://github.com/Maximiliamos/torgi/actions/runs/48096832270), [REG.RU](https://github.com/Maximiliamos/torgi/actions/runs/48096832090). [Public WEB smoke](https://github.com/Maximiliamos/torgi/actions/runs/48097904005), [Production functional reliability](https://github.com/Maximiliamos/torgi/actions/runs/48097904009) and [Production reliability](https://github.com/Maximiliamos/torgi/actions/runs/48096831933) also passed on that SHA.
- [P16 read-only baseline](https://github.com/Maximiliamos/torgi/actions/runs/48097426010), 15:51 UTC: 21 configured auction-date sources, 18 sources with published map rows, 33,502 map points, zero missing projection rows and no active ingestion.
- Latest date run \`e305149b-ae71-4800-82af-31741c5ffbeb\` finished \`partial\` at 15:06:57 UTC. The post-deploy queue returned \`already_submitted\` for its existing v3 idempotency marker; it did not start a new run. No lease, circuit or manual pause was reset. The 12-hour per-lot cooldown remains in force.
- P16 totals: 23,950 applicable timings complete; 9,552 unresolved (6,013 without an exact receipt, 35 error receipts, 1,277 empty observations and 2,227 partial observations). There are 6,078 missing-date candidates not recently checked and 80 start-only candidates. Public-offer periods without an auction (2,181) are counted separately; missing \`auction_at\` alone is not a defect for those procedures.
- Read-only ETP evidence: 22/22 registered profiles probed, but no source was certified for production ingestion; manual QA covered 21 profiles, 89 candidates and 7 mapped candidates with zero database/map writes. M-ETS pagination covered five pages and 100 unique IDs; 10 exact details were validated with zero rejects. These are bounded samples, not full source coverage.
- PR [#1363](https://github.com/Maximiliamos/torgi/pull/1363) contains dynamic source-access gates and the S5 completion-trigger fix. Its 9/9 mandatory CI jobs passed; merge and post-merge deployment were still pending at this snapshot.

Per-source P16 counts, access blockers, exact-card regression fixtures and the next safe checks are recorded in [the ETP parser stage checklist](docs/ETP_PARSER_STAGE_CHECKLIST.md) and [the roadmap](docs/ROADMAP.md).

## Публичные торги Федресурса

В WEB откройте **Поиск → Федресурс**. Доступны поиск, регион (код либо название),
диапазон начальной цены, действующие/архивные торги и импорт отдельного лота.
Лоты всех видов имущества показываются раздельно, в том числе внутри одних торгов.
При импорте карточка повторно проверяется у Федресурса с сохранением сроков,
площадки, номера сообщения ЕФРСБ и исходных данных.

Публичный коннектор `FedresursBiddingsConnector` использует `/backend/biddings`,
`/backend/biddings/{guid}` и вложенный `/lots`. Идентификатор лота — GUID торгов
и номер лота. `FedresursBiddingsFilters.from_url(...)` принимает ссылку каталога;
`regionNumber` из ссылки переводится в `regionCode` публичного API. Регион
каталога не записывается как регион имущества: он может отличаться от адреса
и кадастрового номера конкретного лота.

Пагинация онлайн-поиска продолжает состав текущих торгов, затем переходит к следующим.
Штатный и операторский режимы используют полный активный каталог: пакетная
выборка процедур по 15, все вложенные страницы лотов, контроль общего числа
и повторов. При ограничении национального счётчика используются все регионы
справочника, а при ограничении региона — отдельные типы торгов. Региональный
обход не выдаётся за доказанный полный национальный реестр. Длительный проход
разбивается на возобновляемые части с контрольной точкой после записи лотов;
следующий штатный цикл или source-only continuation продолжает работу.
В расписание 09:00/21:00 МСК добавлен Федресурс (20 штатных источников;
21 общая спецификация, включая отдельно учитываемый Т-Банкрот).
Первичное обследование Home: 90 регионов, сумма 69 807 процедур по региональным
счётчикам, национальная выдача ограничена 10 000. Сумма не доказывает число
уникальных процедур. Полный первичный импорт и интервал обновления деталей
ещё требуют приёмки.
Для ЕФРСБ включены доли в собственности и объекты культурного наследия;
аренда и права аренды исключаются. Поиск, импорт и карта используют один
критерий продажи недвижимости. GEO и проверки качества карты обязательны.
Исчезновение из активного каталога не является доказательством завершения
продажи; архивирование отсутствующих записей запрещено. Текущая цена
публичного предложения не подменяется начальной, если не подтверждена.
Кодовая готовность не подтверждает production-приёмку: полный проход,
время, покрытие, цены, GEO и карта требуют отдельной живой проверки.
Старый платный клиент сохранён в `connectors/registry/fedresurs.py` для явного подключения.
Исправления нормализации, общий бюджет запросов, восстановление сохранённых данных
и актуальные ограничения доступа описаны в [аудите ЕФРСБ от 06.12.2026](docs/FEDRESURS_RELIABILITY_2026-12-06.md).

## ЭТП: текущий инженерный handoff (06.11.2026)

Работа по исправлению и read-only диагностике **НИСТП и ЦДТ** зафиксирована
в [агентском handoff](docs/ETP_NISTP_CDTRF_AGENT_HANDOFF_2026-11-06.md),
[чеклисте этапов](docs/ETP_PARSER_STAGE_CHECKLIST.md)
и [ROADMAP](docs/ROADMAP.md).

Кратко: **НИСТП — 9/10** свежих индивидуальных деталей, ещё семь
высоких номеров процедуры `502379` достоверно найдены в каталоге, но
индивидуальные разделы отсутствуют; активная выдача содержит 43
терминальных статуса ([#1115](https://github.com/Maximiliamos/torgi/issues/1115),
[#1116](https://github.com/Maximiliamos/torgi/issues/1116)).
**ЦДТ — 10/10** свежих индивидуальных деталей, два расхождения
HTML/Nuxt заголовков сохранены как review flags. Это **результаты
bounded QA**, не source-wide production acceptance. PR #1105–#1114
составляют проверяемую цепочку ещё не объединённых изменений; новые
QA-пробы ничего не писали в production БД, не архивировали и не публиковали
карту. Следующий инженерный источник: **CenterR**, затем **Sistematorg**.

Ниже оставлен исторический deployment-срез от 02.11.2026; его метрики
нельзя автоматически переносить на новые неслитые PR.

## Текущий статус внедрения ЭТП

На 2 ноября 2026 проект находится на этапе **завершения и production-приёмки
CDTRF**, а не на этапе готовности всех новых ЭТП. Production-записи сейчас есть
у CDTRF, МЭТС и Sistematorg; последний общий проход успешно завершил только два
из 16 запускаемых новых источников. CDTRF сохранил 1 408 активных лотов, 861 из
них имеют координаты, но последний полный проход остановился на 33/34 странице;
исправление уже развернуто и ожидает повторного import → GEO → map. У
Sistematorg выявлен критичный пробел цены: 18 из 3 361 активной записи.

Точные метрики, evidence, критерии завершения CDTRF и следующий план работ:
[`docs/ETP_ROLLOUT_STATUS_2026-11-02.md`](docs/ETP_ROLLOUT_STATUS_2026-11-02.md).

## Источники на карте и прямые ЭТП

Система различает **штатные и исторические источники** (ГИС Торги, Lot-online/РАД,
Т-Банкрот, BidExpert, Торги России) и **пилотные прямые коннекторы ЭТП**.
Фактическая свежесть и режим paused/circuit каждого штатного источника требуют
проверки в production; наличие кода не доказывает регулярную загрузку.
В реестре представлены **22 целевых профиля ЭТП**, включая штатный Lot-online.
Историческое утверждение о нулевых записях МЭТС/ЦДТ больше не актуально:
production-записи и точки карты существуют, но CDTRF ещё не прошёл полный
повторный acceptance, а остальные источники требуют отдельной проверки.
Отдельные первые страницы и 5-страничные диагностики **не подтверждают полный
обход, регулярное обновление или вывод на карту**.
Для остальных профилей нужны отдельные договоры данных/карточек и S0–S7 приёмка.
ЕФРСБ пока не принят как production sync. См. [единый ROADMAP](docs/ROADMAP.md).

На карте доступен фильтр **«Источники ЭТП»** под «Субъект РФ».
Можно одновременно отметить Lot-online и РТС-тендер: выбирается объединение
публикаций обеих площадок (логическое ИЛИ), а сопоставленные дубли отображаются
**одной канонической меткой**. В API это параметры `sources` у
`GET /api/map/lots` и `GET /api/map/filtered-tiles/{version}/{z}/{x}/{y}`,
а список вариантов доступен из `GET /api/map/sources`. Отбор по площадкам,
региону и цене выполняется на сервере; без фильтра браузер продолжает читать
опубликованные REG.RU S3 bundles. Если пилотная ЭТП ещё не была импортирована,
её выбор вернёт пустые результаты, а не вымышленные лоты.

**Важное ограничение:** фильтр работает только по уже сохранённым источникам.
Пилотные и диагностические коннекторы нельзя считать принятыми по наличию
реестра, use of HTML preview или зелёному CI; их нельзя включать в массовый
Celery import, архивирование отсутствующих лотов или публикацию новой карты
до полноценной S0–S7 приёмки. Этот пакет добавляет только **read-only**
обследование 22 профилей и ограниченную пагинацию МЭТС/ЦДТ.
См. [R6–R11 и журнал внедрения](docs/ROADMAP.md).

## Архитектура

### Текущий production

- **Домашний Windows-PC — основной production origin и источник данных.** На нём работают
  локальный PostgreSQL, Redis, Photon, FastAPI и раздельные Celery workers для ingestion,
  geocoding и map publication. Там же работает Celery beat.
- **Cloudflare обслуживает внешний вход, но не хранит данные карты.** `sterdez.online`
  проходит через `WEB/edge-proxy/`: статический WEB берётся из Cloudflare Pages, API —
  через отдельный `WEB/api-proxy/` Worker.
- **Primary API origin** идёт через защищённый home relay/tunnel на REG.RU к домашнему
  FastAPI. REG.RU direct origin используется как дополнительный маршрут, но в текущей
  конфигурации он также в основном ведёт к домашнему origin и не является независимой
  копией PostgreSQL/API на случай полного отключения домашнего ПК.
- **Карта заранее строится на домашнем ПК** и публикуется в bucket `sterdez-map` в
  REG.RU S3. Обычный просмотр карты загружает уже готовые Yandex FeatureCollection tiles
  напрямую **браузер → REG.RU S3**, без массовой передачи точек через API.
- Production layout карты — `regional-bundles-v1`: логические tiles объединяются в
  content-addressed immutable bundles и index shards. Неизменившиеся bundles
  переиспользуются между версиями dataset.
- Фильтрованные tiles (регион/цена) пока обслуживаются authenticated API через
  `/api/map/filtered-tiles/...`; это отдельный путь от прямого S3 hot-path.
- Cloudflare R2 **не используется в hot-path карты**. Возврат CDN/R2 для map-data не
  требуется для корректности текущей схемы и может рассматриваться только как отдельная
  будущая оптимизация.
- Версия map pipeline хранится в `MAP_DATASET_REVISION`. Если меняется семантика
  отбора/публичного payload карты, revision увеличивается; deployment не принимает
  dataset старой revision и сначала строит/проверяет новый публичный S3 manifest.
- Production deploy fail-closed: home/REG.RU/Cloudflare gates проверяют health, SHA релиза,
  авторизацию и готовность S3 dataset до переключения канонического пути.
- Rollout выполняется по зависимости **home → REG.RU → Cloudflare**: при смене
  `MAP_DATASET_REVISION` публичные deploy-gates ждут завершения полной пересборки и
  публикации revision-compatible S3 dataset; прежний dataset остаётся current до успешной
  атомарной promotion, поэтому длительная пересборка не должна переключать пользователей
  на частично опубликованную карту.

### Основные компоненты репозитория

- `src/bankrotai/gui.py` — PySide6 desktop-интерфейс, импорт файлов и Excel-экспорт.
- `src/bankrotai/api.py` — FastAPI API, healthchecks и постановка массовых задач.
- `src/bankrotai/tasks.py` — Celery workers/beat: retries, GEO, публикация карты и фоновые операции.
- `src/bankrotai/db.py`, `alembic/` — SQLAlchemy и единая цепочка миграций SQLite/PostgreSQL.
- `src/bankrotai/ai.py`, `src/bankrotai/geo.py` — строгая проверка AI-ответов и геокодирование.
- `src/bankrotai/connectors/` — SDK и реестр источников; клиенты ГИС «Торги», TBankrot и РАД / ЛОТ-ОНЛАЙН подключены адаптерами, ЕФРСБ использует публичный каталог индивидуальных лотов; отдельный Publications API требует подключения оператора.
- `src/bankrotai/services/map_builder.py` — построение immutable map dataset.
- `src/bankrotai/services/map_bundle_store.py` — REG.RU S3 regional bundles/index shards.
- `src/bankrotai/services/map_dataset_version.py` — revision-контракт map pipeline.
- `WEB/` — React/Vite web-клиент и Cloudflare edge/API proxy.
- `docker-compose.yml` — локальный/production-подобный PostgreSQL, Redis, миграции, API, worker, beat и web.

Закрытые лоты не удаляются: они получают `is_archived=true`, дату архивации и остаются доступны для аудита. Каждая смена статуса записывается в `lot_status_history`.

`CanonicalLot` представляет физический объект, а `SourceLot` — карточку/процедуру в конкретном реестре или ЭТП. Сочетание `(source_system, external_id)` уникально только внутри источника. Параметры процедуры (ЭТП, извещение, задаток, сроки, шаг и график публичного предложения) хранятся в отдельных индексируемых полях. Документы имеют неизменяемые версии по SHA-256.

Desktop-поиск работает только с продажей недвижимости и исключает аренду, доли и
доли в праве, объекты культурного наследия и ансамбли, транспорт, ценные бумаги и
другое движимое имущество. Используемые категории источников:

- ГИС Торги: «Земельный участок со зданием», «Недвижимость» и «Земельные участки»
  (API-коды `903`, `8`, `9`, `10`, `11`, `12`, `2`);
- TBankrot: «Недвижимость жилая», «Недвижимость коммерческая» и
  «Земельные участки» (подкатегории `3`, `4`, `5` родительской категории `2`);
- РАД / ЛОТ-ОНЛАЙН: «Недвижимое имущество» (категория `1`).

**Важный известный P0-риск:** историческая общая дедупликация допускает объединение
**разных продаж одного объекта** по кадастровому номеру или по совпадению адреса и
цены. Это не доказательство идентичности одной продажи. [PR #987](https://github.com/Maximiliamos/torgi/pull/987)
готовит консервативную source/sale-идентичность с 9/9 CI; **до объединения и
production-приёмки считать проблему закрытой нельзя**. Исторические связи нужно
проверять read-only аудитом P0/P16, а затем исправлять контролируемо с backup
и rollback; массовый автоматический split запрещён.

## Эксплуатация production

Краткий operational runbook, release checklist, rollback и аварийное восстановление
зафиксированы в [docs/phase4-lite-operations.md](docs/phase4-lite-operations.md).
Актуальная схема production и отличие от исторических Neon/Cloudflare инструкций:
[docs/current-production-architecture.md](docs/current-production-architecture.md).
Phase 3 backup/restore thresholds и значения alert-классов остаются в
[docs/phase3-lite-recovery.md](docs/phase3-lite-recovery.md).

TBankrot работает как изолированный authenticated source: основной сценарий
авторизации теперь выполняется внутри вкладки **TBankrot** в Web UI, а правила
проверки сессии, хранения cookies и source-only reconciliation описаны в
[docs/p5-tbankrot-auth-center.md](docs/p5-tbankrot-auth-center.md).

Для текущего масштаба (до четырёх пользователей) приоритет — воспроизводимый
fail-closed deploy и проверяемое восстановление, а не дополнительный enterprise-слой.
После production reconciliation отдельный P1-контур сверяет текущие координаты и
путь **PostgreSQL → MapDataset → REG.RU S3 manifest**. Исторический GEO snapshot
не считается координатой карты, если `current_geo_*` не заполнен. GEO backlog
классифицируется по наличию адреса/кадастрового номера, retry-состоянию и terminal
ошибкам; автоматическая цепочка обработки ограничена восемью batch подряд, после
чего управление возвращается Celery beat.

P2-контур ежедневно выполняет ограниченное обслуживание home production:
контролирует свободное место (warning <15%, hard fail <10%), ротацию Docker-логов
`20 MB × 5`, 14-дневное хранение backup/health-логов и безопасный retention старых
MapDataset. Для `regional-bundles-v1` удаляются только manifests выбывших версий;
общие content-addressed bundles/index shards сохраняются.

## Локальная установка

Требуется Python 3.11+.

```bash
python -m venv .venv
python -m pip install -e ".[dev,desktop]"
```

Для запуска только API desktop-зависимости не нужны:

```bash
python -m pip install -r requirements.lock
python -m pip install --no-deps -e .
```

Для полного набора инструментов разработки и desktop-тестов используйте
`requirements-dev.lock`.

Основные настройки окружения:

```env
DATABASE_URL=sqlite:///./bankrotai.db
REDIS_URL=redis://localhost:6379/0
APP_ENV=development
ALLOW_LOCAL_TASK_FALLBACK=false
CORS_ORIGINS=http://localhost:8080
FEDRESURS_BASE_URL=https://bank-publications-prod.fedresurs.ru
FEDRESURS_LOGIN=
FEDRESURS_PASSWORD=
```

AI-провайдер задаётся через `AI_PROVIDER` и соответствующие ключ, URL и модель. Автоматический переход на другой провайдер выключен; фактически использованные provider/model сохраняются в БД.

Результат AI — только предварительная машинная гипотеза, а не независимая оценка
имущества и не инвестиционная рекомендация. Любая цена, риск и вывод требуют
проверки оценщиком, юристом и техническим специалистом. API-ключи AI читаются
только из переменных окружения/secret manager и не сохраняются в `app_settings`.

## Desktop и API

Desktop 0.3.10 организован вокруг четырёх процессов: «Поиск», «Реестр», «Карта» и «Сделка».
Проверка запуска собранного приложения выполняется без открытия рабочего окна:

```powershell
.\START_TORGI.bat --check
.\scripts\desktop-package-smoke.ps1 -ExePath app\BankrotAI.exe
```

Резервное копирование SQLite выполняется консистентно через SQLite backup API:

```powershell
python -m bankrotai.cli backup-db --destination backups
python -m bankrotai.cli verify-backup backups\bankrotai-daily-YYYYMMDDTHHMMSSZ.db
python -m bankrotai.cli restore-db backups\bankrotai-daily-YYYYMMDDTHHMMSSZ.db --confirm
```

Desktop автоматически создаёт не более одной ежедневной копии и хранит последние 14. Перед
восстановлением создаётся отдельная safety-копия текущей базы.

Windows EXE:

```powershell
.\START_TORGI.bat
.\START_TORGI.bat --check
```

В автоматическом nationwide ingestion поддерживаются четыре источника: ГИС Торги,
ЛОТ-ОНЛАЙН, «Торги России» и BidExpert — **только если источник разрешён,
не приостановлен и не заблокирован circuit breaker**. TBankrot отдельно изолирован
за интерактивной авторизацией и по умолчанию приостановлен; его архивные данные
не являются доказательством свежей выдачи. Отдельная задача #931 отслеживает
реальную проверку и безопасное восстановление «Торгов России».
Страницы сохраняются порциями, межисточниковые дубли не создают повторные метки,
а новые уникальные карточки передаются параллельному геокодеру.
Фильтры карты ограничивают метки по минимальной/максимальной цене и региону и
синхронизируются между Leaflet- и Яндекс-картой. **Требуемая публичная политика
P13–P17:** только актуальная продажа недвижимости, без аренды, транспорта,
закрытых/архивных торгов и неподтверждённых координат. Старые архивные записи
сохраняются для аудита, но не должны появляться на публичной карте.
Эта политика проходит реализацию и приёмку в PR #932: до её выпуска нельзя
утверждать, что все исторические некорректные метки исчезли.
Для Leaflet-карты мировой масштаб ограничен одной копией без циклического
повторения тайлов. Яндекс-карта использует исходные настройки масштаба своего API
и никогда не подменяется другой картой после успешной загрузки API.
В web-карте iframe и экземпляр Яндекс.Карт создаются один раз: выбор лота,
«светофор», фильтры и кадастровые слои обновляются командами без сброса центра и
масштаба. Лоты с одинаковыми координатами раскрываются в отдельный список, а в
карточке основной метки видны все объединённые публикации с индивидуальными
ссылками; администратор может отделить ошибочно присоединённую публикацию.
Если хотя бы один источник недоступен, приложение явно помечает результат как
неполный и показывает источник с причиной. Повторный запуск после отключения VPN
или восстановления сети безопасен: существующие карточки обновляются без дублей.

Единственный launcher находится в корне проекта. Он запускает
`app\BankrotAI.exe` с рабочей директорией проекта, чтобы использовать актуальную
`bankrotai.db`. Если EXE отсутствует, доступен source fallback через установленный
Python. Ключ `--check` проверяет запуск без открытия окна.

Сборка актуального EXE:

```powershell
python -m PyInstaller --noconfirm --clean --distpath app --workpath build_current BankrotAI.spec
```

В рабочей директории следует хранить только одну сборку — `app\BankrotAI.exe`.
Каталоги `build_current` и другие временные артефакты PyInstaller после успешной
сборки удаляются.

### Состав рабочей директории

Актуальная установка содержит:

- `src/`, `alembic/`, `WEB/`, `tests/`, `scripts/` — исходники, миграции и проверки;
- `docs/`, `README.md`, `SECURITY.md`, `CHANGELOG.md` — актуальную документацию;
- `app/BankrotAI.exe` — единственную локальную Windows-сборку (не хранится в Git);
- `bankrotai.db` и `.env` — локальные рабочие данные и секреты (не хранятся в Git);
- `START_TORGI.bat` — единственную точку запуска desktop-приложения.

Старые `dist*`, `build*`, тестовые базы, выгрузки, `node_modules`, кэши и
одноразовые скрипты в рабочей директории не хранятся. API-ключи разрешено задавать
только через `.env` или менеджер секретов; файлы с захардкоженными ключами запрещены.

```bash
python -m bankrotai.cli run-desktop
python -m bankrotai.cli run-api --host 0.0.0.0 --port 8000
```

SQLite используется по умолчанию. Перед стартом приложение применяет Alembic-миграции; `create_all()` и отключение foreign keys в production-пути не используются.

## Docker

Скопируйте `.env.example` в `.env` и замените все значения `replace-with-*`
независимыми случайными секретами. Compose откажется стартовать без пароля БД,
пароля Redis, API-ключа и WEB Basic Auth.

Полный production-подобный стек:

```bash
docker compose up -d --build
docker compose ps
docker compose down
```

WEB доступен на `http://localhost:8080` с Basic Auth. PostgreSQL, Redis и API
не публикуются на хост; nginx обращается к API по внутренней сети и передаёт
служебный API-ключ. По умолчанию WEB привязан к `127.0.0.1`; публичный bind
следует включать только за TLS reverse proxy. Миграции выполняются одноразовым
сервисом `migrate` до старта API/worker. Контейнеры приложения работают без root,
имеют healthchecks, restart policies и ограничения ресурсов.

Проверки состояния:

- `GET /health/live` — процесс API работает;
- `GET /health/ready` — конфигурация безопасна, БД/схема и Redis доступны;
- `GET /health` — совместимый alias readiness.

## Миграции

```bash
alembic upgrade head
alembic current
```

Для существующей базы сначала сделайте резервную копию, задайте её `DATABASE_URL`, затем выполните `alembic upgrade head`. Миграции сохраняют пользовательские лоты, настройки, watchlist и историю; PostgreSQL и SQLite проверяются отдельно.

## Фоновые задачи

Worker и beat локально:

```bash
celery -A bankrotai.tasks:celery_app worker --loglevel=INFO
celery -A bankrotai.tasks:celery_app beat --loglevel=INFO
```

Синхронный `GET /api/online/torgi-gov/lots` предназначен для ограниченного просмотра: `page_size` и `limit` ограничены API, массовый обход всех страниц через GET запрещён.

Массовая синхронизация:

```http
POST /api/online/torgi-gov/sync
Content-Type: application/json

{"search":"земельный участок","max_items":500}
```

Ответ содержит `task_id`. Прогресс и итог доступны по `GET /api/tasks/{task_id}`. Если Redis/Celery недоступны, production возвращает `503`; локальный thread fallback разрешается только явным `ALLOW_LOCAL_TASK_FALLBACK=true` вне production.

Текущий Celery beat автоматически выполняет завершение просроченных лотов, GEO-пакеты,
ограниченный IK12 recovery, пересчёт public-offer цен, публикацию dirty map dataset,
cleanup старых map versions и ежедневный quality report. **Nationwide/source sync не
включён в Celery beat**: он запускается через API/CLI либо внешним scheduler. Если production
должен обновлять источники полностью автоматически, внешний scheduler должен быть
явно настроен и контролироваться отдельно.

## Операционная модель сделки

- `GET /api/lots/{lot_id}/procedure` — нормализованные сроки, задаток, ЭТП и реквизиты процедуры;
- `POST /api/lots/{lot_id}/max-bid` — пессимистичный, базовый и оптимистичный расчёт максимальной ставки;
- `PUT /api/lots/{lot_id}/participation` — контроль аккредитации, ЭЦП, заявки, задатка и допуска.

Калькулятор требует заданную пользователем консервативную цену продажи и не подставляет неподтверждённую AI-цену. Формула учитывает ремонт, юридические и текущие расходы, налоги, комиссию, стоимость капитала, целевую прибыль и резерв риска.

Официальный коннектор ЕФРСБ требует выданные оператором логин и пароль. Тестовые учётные данные не встраиваются в приложение; CAPTCHA и юридически значимое подписание ЭЦП не автоматизируются.

План дальнейшего развития и критерии готовности: [`docs/ROADMAP.md`](docs/ROADMAP.md).

## Тесты и качество

Python/SQLite:

```bash
pytest
ruff check src tests
mypy src/bankrotai
```

PostgreSQL integration и миграции:

```bash
docker compose -f docker-compose.test.yml up -d postgres-test
$env:TEST_DATABASE_URL="postgresql+psycopg://postgres:postgres@localhost:55432/bankrotai_test"
pytest -m postgres
docker compose -f docker-compose.test.yml down -v
```

WEB:

```bash
npm --prefix WEB ci
npm --prefix WEB run typecheck
npm --prefix WEB run lint
npm --prefix WEB run test
npm --prefix WEB run build
```

Полный Docker smoke (Linux/Git Bash/CI; требует Docker, curl, Python, Node и установленный Chromium Playwright):

```bash
bash scripts/docker-smoke.sh
```

Сценарий поднимает чистый стек, проверяет миграции, liveness/readiness, API, Celery-задачу, WEB и Playwright, затем удаляет контейнеры и тестовые volumes.

## Надёжность AI и GEO

- AI JSON валидируется Pydantic-моделями с диапазонами и обязательными полями; некорректный ответ не записывается как успешный.
- В `valuation_runs` сохраняются provider, model, статус и диагностическая ошибка.
- Геокодер не создаёт фиктивные координаты. Неуспех остаётся явным отсутствием координат.
- TLS-проверка НСПД включена. Ошибки сертификата имеют отдельную диагностическую причину.
- Windows EXE использует системное хранилище доверенных сертификатов; недоступность НСПД не прерывает весь GEO worker.
- После сетевого таймаута НСПД или старого ПКК запросы к недоступному сервису приостанавливаются на 5 минут, поэтому VPN-блокировка не повторяет долгий таймаут для каждого лота; адресный fallback продолжает очередь.
- Для кратких карточек РАД без адреса GEO worker загружает детальную карточку и
  извлекает структурированные поля «Адрес» и «Кадастровый номер»; поддерживаются
  подписи `адрес:` и `Адрес (местоположение):`.
- Успешные результаты массового GEO кэшируются в PostgreSQL на 30 дней; одинаковый запрос внутри пакета выполняется один раз.
- Массовое GEO использует ограниченный параллелизм (`GEO_MAX_WORKERS=6`, `GEO_NSPD_CONCURRENCY=2` по умолчанию), сначала проверяет НСПД и локальный Photon и добавляет готовые точки на карту сразу после записи в БД.
- Медленные внешние fallback-провайдеры IK12 и Nominatim для bulk-прохода выключены по умолчанию (`GEO_BULK_IK12_FALLBACK=false`, `GEO_BULK_NOMINATIM_FALLBACK=false`), но остаются доступны для интерактивного поиска и могут быть явно включены.
- `GET /api/operations/progress` возвращает безопасные счётчики поиска и геокодирования для индикатора на карте; адреса и данные лотов в ответ не входят.

## CI

GitHub Actions запускается для push и pull request в `main`: Ruff/Mypy, SQLite tests, upgrade существующей БД, PostgreSQL integration/Alembic, WEB typecheck/lint/unit/build и Docker/Playwright smoke. Production deploy разделён на home, REG.RU и Cloudflare workflows; перед переключением они проверяют health, deployment SHA и текущую map pipeline revision. Production functional gate отдельно проверяет реальную карту и чтение REG.RU S3 bundles без bulk `/api/map/lots`. Отдельные scheduled reliability/smoke workflows проверяют канонический домен. Python и npm зависимости устанавливаются по lock-файлам.

## Ограничения

- Внешние TBankrot, torgi.gov.ru, catalog.lot-online.ru, НСПД, Nominatim и AI API могут быть недоступны или менять ответы; ошибки показываются явно и не подменяются вымышленными данными.
- Desktop использует отдельную optional-группу зависимостей и не входит в API Docker image.
- Production ЕФРСБ требует договор и credentials оператора; наличие коннектора не означает предоставленный доступ.
- `GET` не предназначен для массовой синхронизации; используйте Celery endpoint и проверку статуса.
- Домашний ПК остаётся основной точкой выполнения PostgreSQL/Redis/Photon/workers; при его полном отключении публичный WEB и уже опубликованные S3 map bundles могут оставаться доступными, но ingest/GEO/map refresh и основная API-функциональность не обновляются.
- Текущий REG.RU secondary route не следует считать независимой disaster-recovery копией production БД.


### Fedresurs bulk-access safety / production acceptance

Public catalogue diagnostics showed HTTP 403 during the later read-only probe.
Automatic background ingestion is fail-closed until the operator confirms
permitted automated access and its rate budget. Set the worker environment
`FEDRESURS_AUTOMATIC_ACCESS_APPROVED_AT` to the UTC ISO-8601 time of that
confirmation; do not set it solely to suppress a provider refusal. A subsequent
401/403 records a durable refusal and requires renewed confirmation. A failed
scheduled preflight prevents a second request during the same run. The source
retains committed resume checkpoints, does not archive missing records, and
does not disable healthy peers merely because bulk access has not been approved.
The interactive catalogue remains independent of automatic bulk ingestion.
No paid API or new infrastructure is introduced.

Regional completion and skipped overlapping procedure counts are recorded in
source checkpoints. A successful scan of the selected region scope does not
prove all national records or a 12-hour freshness SLA. Map source stage is
promoted only after persisted active records and a successful regional walk.

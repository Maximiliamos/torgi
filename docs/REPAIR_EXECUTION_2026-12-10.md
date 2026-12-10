# Журнал выполнения плана исправлений — 10.12.2026

Этот документ фиксирует фактические изменения и доказательства. Статус `OPEN` означает, что пункт не закрыт; `CI_GREEN` не означает production-приёмку. Запуски со статусом `skipped` не считаются успешными.

## Текущий baseline

- Репозиторий: `Maximiliamos/torgi`
- Main SHA на начало этого прохода: `cd2955910eaa74a0b42065fb7c4bc605c5c7ab4c`
- Последний deployment на момент записи: Home deploy для SHA `cd2955910eaa74a0b42065fb7c4bc605c5c7ab4c` завершился `failure` из-за единственного safety guard: `Refuse production redeploy while nationwide ingestion is active`. Это штатная защита от прерывания активного импорта, а не ошибка Docker.
- Backup run #101 (Actions run `48626594120`) распознал именно этот guard и безопасно перешёл к read-only backup/restore. Docker preflight и проверка свободного места успешны; на момент последней проверки шаг `Create verified backup and keep only the newest pair` ещё выполнялся; очистка C: backup roots ещё не запускалась.
- После merge PR #1376 запущен новый deployment SHA `01dc52d92bfdf6197bcffc05502bb5923691ac7a`: Home deploy ожидает runner, Cloudflare и REG.RU проходят свои jobs; production reliability выполняется. Downstream acceptance для этого SHA пока не подтверждён.
- PR #1374 уже в main: порядок acceptance изменён на REG.RU → Public WEB smoke → Production functional reliability → финальные acceptance gates. На SHA `cd2955910eaa74a0b42065fb7c4bc605c5c7ab4c` downstream runs вновь завершились `skipped`; полного end-to-end доказательства пока нет.

## Реестр ошибок и решений

### ERR-20261210-001 — Неподтверждённый backup/restore drill
- Приоритет: P0
- Симптом: предыдущие Phase 3 backup runs падали; run #100 остановился на ожидании Home deploy.
- Установленная причина run #100: Home deployment был заблокирован единственным guard активного общероссийского импорта. Run #101 безопасно выполнил read-only backup/restore. Текущий активный run ID `381549cc-fd80-461c-a3db-d289e168e370` ещё работал на момент снимка; deploy fail-closed сохраняется.
- Изменение в main: backup workflow теперь допускает read-only backup/restore после deploy, если единственный failure Home deploy — именно этот safety guard. Другие причины deployment failure по-прежнему блокируют backup.
- Текущая проверка: run #101 прошёл wait-home-deploy; Docker preflight и проверка свободного места успешны; isolated pg_dump/restore ещё выполняется.
- Статус: PROD_VERIFIED — Backup #101 (`48626594120`) завершился success. `restore_verification=passed`; source/restored schema `4ef5a6b7c8d9`; UTF8/en_US.utf8 совпадают; restored row counts совпали со снимком до pg_dump; SHA-256 `6656be05551ae2b62cf3fe878e36d3303359b1fbe04f4914fba83bb80d9a7131`; D: dump 1,186,150,250 bytes. C: legacy roots удалены только после restore+checksum. Map storage anomaly=false.
- Safety: запрещено удалять старые backup roots без подтверждённого `restore_verification=passed` и совпадения SHA-256.

### ERR-20261210-002 — Runner diagnostics не запускалась после Home deploy
- Приоритет: P0
- Симптом: workflow имел schedule, но не было диагностического запуска в актуальной Actions-истории.
- Исправление предложено PR #1380: добавлен trigger `workflow_run` после завершения `Deploy home secondary origin`, schedule и manual trigger сохранены; добавлен regression test.
- PR #1380 объединён коммитом `de4915fd8ccbbf2d175c91c04dad7455ed84e3c1`; CI прошёл 9/9. После Home deploy завершился runner diagnostics run `48629832738`: `healthy=true`, service `Running`, failed endpoints `0`, route interference `false`; snapshot записан.
- Статус: FIX_IN_PR — CI выполняется; требуется merge и подтверждение нового runner snapshot в Reliability.

### ERR-20261210-003 — Ложное S3-предупреждение при DB/API delivery
- Приоритет: P0 Reliability
- Симптом: production использует `MAP_OBJECT_STORE_ENABLED=false`, карта выдаётся через DB/API, но Reliability трактовала непроверенный S3 manifest как дефект.
- Исправление предложено PR #1376: явный `delivery_mode=database_api`, S3 manifest помечается `not_applicable`, `public_ok` остаётся null, UI объясняет, что manifest не используется. Для включённого object store fail-closed поведение сохранено.
- PR #1376 объединён коммитом `01dc52d92bfdf6197bcffc05502bb5923691ac7a` после 9/9 CI jobs. Production acceptance пока не завершена: Home deploy блокируется активным nationwide ingestion.
- Предыдущий полный CI на предыдущем head прошёл все 9 jobs; новый CI после перебазирования выполняется.
- Статус: MERGED — deployment для SHA `01dc52d92bfdf6197bcffc05502bb5923691ac7a` запущен; production-проверка ещё не завершена.

### ERR-20261210-004 — Production acceptance sequencing
- Приоритет: P0
- Исправление: PR #1374 объединён; smoke и functional acceptance перенесены после завершения REG.RU rollout, S5 запускается после финальных acceptance gates.
- Наблюдение: на SHA `cd2955910eaa74a0b42065fb7c4bc605c5c7ab4c` downstream runs Public WEB smoke, Production functional reliability и ETP S5 были `skipped`.
- Статус: DEPLOYED_NOT_VERIFIED — требуется один успешный exact-SHA end-to-end run graph без раннего старта и без циклических зависимостей.

### ERR-20261210-005 — Queue v4 восстановления дат не подтверждена
- Приоритет: P0
- Исправление кода: PR #1373 объединён; marker очереди переведён на v4.
- Наблюдение: queue run после SHA `cd2955910eaa74a0b42065fb7c4bc605c5c7ab4c` был `skipped`; accepted/completed outcomes не подтверждены.
- Статус: OPEN — получить queue artifact/status и post-repair P16 на том же deployed SHA.

### ERR-20261210-006 — Торги России: крупный хвост дат
- Приоритет: P0
- Последний зафиксированный показатель в PR #1373: 5 821 кандидат без точного receipt.
- Первопричина: UNKNOWN; разделить отсутствие карточки, access error, schema mismatch, отсутствие даты в первоисточнике и parser miss.
- Исправление: выборка реальных карточек, raw evidence, fixtures по каждому формату дат, ограниченный detail fetch только после проверки контракта.
- Статус: OPEN — текущий P16 и результаты v4 ещё не получены.

### ERR-20261210-007 — Lot-online: пустые/непроверенные карточки
- Приоритет: P1
- Ранее PR #1373 зафиксировал 45 непроверенных кандидатов; более крупные значения из предыдущего P16 не считаются текущими без свежего артефакта.
- Исправление: конечные outcome-коды `not_attempted`, `detail_empty`, `schema_mismatch`, `date_absent_at_source`, `access_error`; хранить schema fingerprint и receipt.
- Статус: OPEN.

### ERR-20261210-008 — М-ЭТС: полнота полного каталога не доказана
- Приоритет: P1
- Код извлечения дат и диагностики улучшался в PR #1367/#1371; свежий bounded pagination run после последнего deploy был skipped.
- Исправление: подтвердить first/middle/last page, cursor, duplicate rate и advertised-vs-observed count.
- Статус: OPEN.

### ERR-20261210-009 — Freshness и complete snapshot coverage источников
- Приоритет: P1
- Исторический Reliability snapshot 09.12 показывал отсутствие свежих полных снимков; это не текущая метрика.
- Исправление: раздельные SLA для last_attempt, last_success, last_complete_success; partial import не заменяет complete snapshot.
- Статус: OPEN — требуется новый Reliability JSON и source inventory artifact.

### ERR-20261210-010 — 22-source inventory смешан с production readiness
- Приоритет: P1/P2
- Исправление: этапы discovered → catalogue_verified → detail_verified → parser_tested → canary_ready → production_enabled/paused/retired.
- Статус: OPEN — нужен актуальный inventory artifact; кандидаты не включать в production автоматически.

### ERR-20261210-011 — Parser/access failure смешан с circuit cooldown
- Приоритет: P1
- Исправление: отдельные machine-readable outcomes для access failure, schema failure, data disagreement и cooldown; cooldown закрывать только после bounded probe.
- Статус: OPEN — нужен свежий source inventory и run evidence.

### ERR-20261210-012 — GEO evidence/provenance
- Приоритет: P1 после backup
- Исправление: восстановить цепочку GEO → source record → raw address/cadastre evidence → normalized region; stale/неразрешённые источники не использовать для автоматической перезаписи.
- Статус: OPEN — массовый backfill запрещён до успешного backup/restore и доказательства provenance.

### ERR-20261210-013 — Orphan source/processed links
- Приоритет: P1
- Исторические значения: 1 230 source_without_processed и 445 processed_without_source в Reliability snapshot 09.12; это не актуальная оценка.
- Исправление: read-only reconciliation по source, age, status и reference; никакого массового удаления.
- Статус: OPEN — нужен свежий census и классификация.

### ERR-20261210-014 — Date/status invariants
- Приоритет: P1
- PR #1371 улучшил диагностику, но не является ремонтом самих production records.
- Исправление: новый P16 exact deployed SHA; классифицировать каждый invariant; repair только с первичным source evidence и before/after export.
- Статус: OPEN.

### ERR-20261210-015 — Quality KPI не учитывает применимость полей
- Приоритет: P2
- Исправление: считать applicable_missing с denominator по категории/типу/контракту; неприменимые кадастр/адрес/цена не должны завышать дефект.
- Статус: OPEN.

## Правила дальнейшего выполнения

1. Сначала дождаться завершения run #101 и проверить metadata, restore verification, schema, counts и checksum.
2. Не очищать старые backup roots, пока все проверки backup не успешны.
3. Довести PR #1376 и #1380 до полного CI green, merge и подтверждения в production.
4. После безопасного Home deploy получить свежие Reliability, P16, queue v4, source inventory, GEO и acceptance artifacts на одном exact SHA.
5. Для каждого source/date defect сохранять первичный URL, observed_at, receipt и outcome.
6. Все массовые записи выполнять только после проверенного backup, dry-run, bounded batch и rollback plan.
7. Каждый пункт закрывать только при наличии CI, deployed SHA и production evidence. `skipped` не является success.

## Формат обновления каждой записи

Дата; симптом; приоритет; run/artifact; deployed SHA; первопричина (или UNKNOWN); изменение/PR/commit; CI evidence; production evidence; before/after; rollback/safety; остаточный риск; статус.

### ERR-20261210-016 — CI PostgreSQL job ломается на установке libegl1
- Приоритет: P1 CI
- Симптом: main CI run `48627948522`, job `PostgreSQL integration tests`, завершился до запуска pytest: после трёх попыток apt package index не предоставил `libegl1`; вывод показывал только Microsoft package index.
- Первопричина: Ubuntu `ubuntu-latest` runner перешёл на 26.04; используемая mirror+file конфигурация не предоставила Ubuntu package index. Это environment/dependency provisioning failure, не ошибка PostgreSQL тестов.
- Исправление предложено PR #1384: закрепить только SQLite и PostgreSQL jobs на Ubuntu 24.04, обычная установка libegl1; проверки не отключаются.
- Статус: FIX_IN_PR — CI ожидается.

### ERR-20261210-017 — P11 push acceptance был пропущен временным QA условием
- Приоритет: P0 acceptance
- Симптом: P11 workflow объявлял push trigger, но job `wait-home-deploy` имел условие `if: github.event_name == 'workflow_dispatch'`; зависимый `accept` поэтому пропускался при каждом push.
- Исправление предложено PR #1383: убрать временное условие с wait-job. На push он ожидает успешный Home deploy того же SHA; на manual dispatch wait-step пропускается, job завершается успешно. Restart drill остаётся ручным opt-in; push acceptance read-only.
- Статус: FIX_IN_PR — CI ожидается; после merge проверить P11/S5 run graph.

### ERR-20261210-018 — P11/S5 acceptance prerequisites были внутренне противоречивы
- Приоритет: P0 acceptance
- Симптомы: P11 push job был выключен условием workflow_dispatch-only; P11 map check всегда требовал S3 manifest несмотря на DB/API mode; S5 workflow verifier проверял Production reliability, но trigger list его не содержал.
- Исправление включено в consolidated PR #1386: P11 push waits exact-SHA Home deploy; P11 map check calls `map_delivery_reconciliation_report` and respects `MAP_OBJECT_STORE_ENABLED`; S5 also triggers after Production reliability. Restart drill остаётся только ручным opt-in.
- Статус: FIX_IN_PR — ждёт полного CI.

### ERR-20261210-019 — Ubuntu 26.04 apt package index не содержит libegl1
- Приоритет: P1 CI
- Симптом: main run `48627948522` провалился до pytest, потому что apt cache не видел libegl1 после трёх update retries.
- Исправление включено в PR #1386: SQLite и PostgreSQL jobs закреплены на Ubuntu 24.04; зависимости по-прежнему устанавливаются, тесты не пропускаются.
- Статус: FIX_IN_PR — ждёт полного CI.

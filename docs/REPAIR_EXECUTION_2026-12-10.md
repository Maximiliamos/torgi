# Журнал выполнения плана исправлений — 10.12.2026



## Статусная сверка на 11.12.2026 — агент №1 / координация

Этот блок является актуальной сверкой на 11 декабря и имеет приоритет над более ранними снимками статусов ниже. Проверка GitHub выполнена по фактическим refs и Actions; `skipped` и `cancelled` не считаются успешными проверками.

### Текущий baseline
- Текущий `main` на момент сверки: `d9b52adcaffff96f24af932f07d89a36feefd15d`.
- PR #1386 открыт, head `3792a3ea47bb6159bb1b7dead10d044cceb9a9ac`, run #5457 — 9/9 success. PR #1387: code/runtime-test head `f5c7ba75719de2e48c8e9ccb8396d7b715066584` прошёл run #5488 9/9; текущий report-only head `11364bf051856d9c1e836ce68897e3e697ba9753`, run #5537 queued.
- PR #1388 head `1b0674e233769f94a422420eba45c0bb0e9bca9a`, run #5535 queued; PR #1389 head `377a39a049dc4d14694c538251c0ccc3fa421c9c`, Draft, run #5539 pending; PR #1390 head `4d60e07075efbe4749efa4b19264da76a296db75`, Draft, run #5533 in progress; PR #1391 head `6b4ef2e26d6b9a3e84a9d69467536b3e5be8bc19`, run #5536 queued.
- Все PR #1386–#1391 открыты и не объединены в main. Для PR #1388–#1391 текущие runs ещё не являются итоговой приёмкой. Production deployment на изменениях этих PR не подтверждён.

### ERR-20261210-001 — Backup / Restore: подтверждено
- Run #101: [48626594120](https://github.com/Maximiliamos/torgi/actions/runs/48626594120), conclusion `success`.
- Job `backup` завершился success; шаги backup, isolated restore, проверка checksum и удаление superseded C: roots после верификации прошли.
- Custom-format dump: 1,186,150,250 bytes; source/restored schema `4ef5a6b7c8d9`; encoding `UTF8`; collation/ctype `en_US.utf8`; `restore_verification=passed`.
- SHA-256: `6656be05551ae2b62cf3fe878e36d3303359b1fbe04f4914fba83bb80d9a7131`.
- В GitHub Actions загружен metadata artifact `phase3-backup-48626594120` размером 714 bytes; сам dump не загружен как GitHub artifact, он был записан на self-hosted runner в `D:\BankrotAI\dr-backups\bankrotai-20261210-222117.dump`. Наличие и SHA проверялись в backup job после restore. Повторная независимая проверка файла на диске после завершения job не выполнялась.
- Статус: `PROD_VERIFIED_AT_RUN_TIME` для backup/restore drill #101. Не трактовать это как гарантию сохранности файла после будущей очистки/замены runner.

### ERR-20261210-002 — Runner diagnostics: триггер подтверждён, serialization fix ожидает production
- Run #3: [48630867978](https://github.com/Maximiliamos/torgi/actions/runs/48630867978), conclusion `success`: service `Running`, DNS/TCP 443/HTTPS успешны, failed endpoints 0, snapshot persistence без warning.
- Снимок до исправления сохранял `source_address` как `MSFT_NetIPAddress (...)` вместо scalar IP. Это фактический дефект данных, обнаруженный в логе run #3.
- PR #1387 исправляет преобразование CIM `IPAddress` в строку, сохраняет source/remote IP и делает overall health зависимым от состояния Runner service. Дополнительно добавлен Windows PowerShell runtime test, который извлекает фактическую функцию из скрипта и проверяет CIM-like, .NET IPAddress, scalar string и null.
- Code/runtime-test head `f5c7ba75719de2e48c8e9ccb8396d7b715066584` прошёл run #5488 [48659916170](https://github.com/Maximiliamos/torgi/actions/runs/48659916170), 9/9. Текущий report-only head `11364bf051856d9c1e836ce68897e3e697ba9753`; run #5537 in progress.
- Статус: `CODE_CI_GREEN_AWAITING_OWNER_REVIEW_AND_POST_DEPLOY_SNAPSHOT`. Новое production значение IP после фикса пока не подтверждено, поскольку PR не объединён и повторного deployment не было.

### ERR-20261210-003 / 018 / 019 — Acceptance и CI
- PR #1386 code head `3792a3ea47bb6159bb1b7dead10d044cceb9a9ac` прошёл run #5457 [48659162650](https://github.com/Maximiliamos/torgi/actions/runs/48659162650), 9/9. Текущий documentation head `352a52bb91190e62a2e2b84ff7283e2720ac162f`; run #5543 queued.
- PR #1386 восстанавливает push P11 exact-SHA gate, учитывает DB/API vs configured S3 map delivery, добавляет Production reliability как триггер S5 и закрепляет SQLite/PostgreSQL jobs на Ubuntu 24.04 без отключения EGL/test coverage.
- Статус: `CI_GREEN_AWAITING_OWNER_REVIEW_AND_MERGE`. Production acceptance не подтверждена.

### Production deployment: последний известный статус
- Последний проверенный Home deploy для main SHA `d9b52adcaffff96f24af932f07d89a36feefd15d`: run #529 [48629820133](https://github.com/Maximiliamos/torgi/actions/runs/48629820133) остановлен fail-closed guard `Refuse production redeploy while nationwide ingestion is active`. На момент этого запуска durable ingestion имел активный heartbeat и неистёкший lease.
- Cloudflare [48629820106](https://github.com/Maximiliamos/torgi/actions/runs/48629820106) и REG.RU [48629820173](https://github.com/Maximiliamos/torgi/actions/runs/48629820173) не завершили rollout; Public WEB #1155 [48630880147](https://github.com/Maximiliamos/torgi/actions/runs/48630880147), Production functional #847 [48630897608](https://github.com/Maximiliamos/torgi/actions/runs/48630897608), P11 #250 [48629820720](https://github.com/Maximiliamos/torgi/actions/runs/48629820720) и S5 #798 [48630935616](https://github.com/Maximiliamos/torgi/actions/runs/48630935616) были `skipped`.
- Нового deployment run для main после этого запуска в проверенной Actions-истории не обнаружено. Текущее состояние ingestion lease не подтверждено повторной проверкой; не писать, что импорт до сих пор активен.
- Статус: `DEPLOYMENT_NOT_VERIFIED / SAFETY_RECHECK_REQUIRED`. Не обходить guard, не останавливать ingestion и не выполнять deployment без отдельного разрешения владельца.

### Межагентная координация — последний снимок
| Агент | PR | Последний проверенный результат | Следующий блокер |
|---|---|---|---|
| №1 | #1386, #1387 | #1386 code head #5457 9/9, docs head #5543 queued; #1387 code head #5488 9/9, report head #5537 in progress | owner review/merge; после #1386 — rebase #1387 из-за общего `ci.yml`; затем safe deployment |
| №2 | #1390 | head `3a546543`; run #5551 queued; Draft. Предыдущий #5533 выявил syntax error в UTF-8 bytes fixture | подтвердить исправление fixture, detail_empty не должен увеличивать operational circuit failures; date-only и receipts |
| №3 | #1391 | head `c7743caa`; run #5550 queued. Предыдущий #5499 выявил MyPy error в source_resilience.py:480 | подтвердить MyPy fix; catalogue stage только для discovered; production требует registered+configured+evidence |
| №4 | #1389 | head `e2a10340`; run #5555 queued; Draft | field_evidence_sha256 теперь пересчитывается; уточнить, что digest тела первоисточника остаётся pointer, если сам payload недоступен; не переоценивать provenance |
| №5 | #1388 | head `4deeb3c8`; run #5556 queued | дождаться полного CI; проверить applicability/Invalid и интеграцию с #1391 |

Агент №1 не изменял чужие ветки, не объединял PR и не выполнял production deployment. Межагентные замечания и порядок интеграции зафиксированы в комментариях PR. Порядок после owner approval: #1386 → rebase/merge #1387; #1391 → rebase/merge #1388; #1390 согласовать с обновлённым source-resilience контрактом #1391; #1389 отдельно после подтверждения provenance. Все PR требуют повторного полного CI после rebase. Merge остаётся за владельцем проекта.

### Следующие действия агента №1
1. Держать #1386 и #1387 готовыми к owner review; не merge самостоятельно.
2. Следить за CI и прогрессом #1388–#1391, проверять, что исправления не нарушают общие контракты.
3. После owner merge получить точный новый main SHA.
4. Только после отдельного разрешения и повторной проверки ingestion guard выполнить exact-SHA deployment.
5. На одном SHA получить Home, Cloudflare, REG.RU, Public WEB, Production functional, P11 и S5 evidence.
6. После rollout повторно проверить Runner scalar IP и `runner_service_healthy`, DB/API map delivery, backup/restore и интеграционные артефакты.


Этот документ фиксирует фактические изменения и доказательства. Статус `OPEN` означает, что пункт не закрыт; `CI_GREEN` не означает production-приёмку. Запуски со статусом `skipped` не считаются успешными.

## Текущий baseline

- Репозиторий: `Maximiliamos/torgi`
- Исторический Main SHA на начало прохода 10.12: `cd2955910eaa74a0b42065fb7c4bc605c5c7ab4c`. Последний проверенный Main SHA на 11.12: `d9b52adcaffff96f24af932f07d89a36feefd15d`.
- Последний deployment на момент записи: Home deploy для SHA `cd2955910eaa74a0b42065fb7c4bc605c5c7ab4c` завершился `failure` из-за единственного safety guard: `Refuse production redeploy while nationwide ingestion is active`. Это штатная защита от прерывания активного импорта, а не ошибка Docker.
- Backup run #101 (Actions run `48626594120`) распознал именно этот guard и безопасно выполнил read-only backup/restore. Backup job завершился success; isolated restore, checksum и очистка superseded C: roots после проверки завершились успешно. Подробные доказательства — в ERR-20261210-001 и статусной сверке 11.12.
- Deployment SHA `01dc52d92bfdf6197bcffc05502bb5923691ac7a` был промежуточным запуском после merge PR #1376. Последний проверенный deployment для актуального main SHA `d9b52adcaffff96f24af932f07d89a36feefd15d` остановлен safety guard активного импорта; downstream acceptance для актуального SHA не подтверждён.
- PR #1374 уже в main: порядок acceptance изменён на REG.RU → Public WEB smoke → Production functional reliability → финальные acceptance gates. На SHA `cd2955910eaa74a0b42065fb7c4bc605c5c7ab4c` downstream runs вновь завершились `skipped`; полного end-to-end доказательства пока нет.

## Реестр ошибок и решений

### ERR-20261210-001 — Неподтверждённый backup/restore drill
- Приоритет: P0
- Симптом: предыдущие Phase 3 backup runs падали; run #100 остановился на ожидании Home deploy.
- Установленная причина run #100: Home deployment был заблокирован единственным guard активного общероссийского импорта. Run #101 безопасно выполнил read-only backup/restore. Текущий активный run ID `381549cc-fd80-461c-a3db-d289e168e370` ещё работал на момент снимка; deploy fail-closed сохраняется.
- Изменение в main: backup workflow теперь допускает read-only backup/restore после deploy, если единственный failure Home deploy — именно этот safety guard. Другие причины deployment failure по-прежнему блокируют backup.
- Проверка завершена: run #101 прошёл wait-home-deploy, Docker preflight и проверку свободного места; dump 1,186,150,250 bytes восстановлен в изолированный PostgreSQL; schema/encoding/critical row counts совпали с pre-dump snapshot; SHA-256 проверен; `restore_verification=passed`.
- Статус: PROD_VERIFIED — Backup #101 (`48626594120`) завершился success. `restore_verification=passed`; source/restored schema `4ef5a6b7c8d9`; UTF8/en_US.utf8 совпадают; restored row counts совпали со снимком до pg_dump; SHA-256 `6656be05551ae2b62cf3fe878e36d3303359b1fbe04f4914fba83bb80d9a7131`; D: dump 1,186,150,250 bytes. C: legacy roots удалены только после restore+checksum. Map storage anomaly=false.
- Safety: запрещено удалять старые backup roots без подтверждённого `restore_verification=passed` и совпадения SHA-256.

### ERR-20261210-002 — Runner diagnostics не запускалась после Home deploy
- Приоритет: P0
- Симптом: workflow имел schedule, но не было диагностического запуска в актуальной Actions-истории.
- Исправление предложено PR #1380: добавлен trigger `workflow_run` после завершения `Deploy home secondary origin`, schedule и manual trigger сохранены; добавлен regression test.
- PR #1380 объединён коммитом `de4915fd8ccbbf2d175c91c04dad7455ed84e3c1`; CI прошёл 9/9. После Home deploy завершился runner diagnostics run `48629832738`: `healthy=true`, service `Running`, failed endpoints `0`, route interference `false`; snapshot записан.
- Статус: `PROD_VERIFIED` для триггера и snapshot run #3 [48630867978](https://github.com/Maximiliamos/torgi/actions/runs/48630867978): service Running, endpoints healthy, failed endpoints 0, snapshot persisted. Отдельный дефект сериализации source IP выявлен в run #3 и исправляется PR #1387; post-fix production snapshot ожидает merge/deployment.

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

1. Backup #101 уже прошёл metadata, isolated restore, schema, counts и checksum; повторно проверять наличие файла на D: можно только отдельным безопасным read-only run.
2. Не очищать backup roots без нового restore-verified backup и совпадения SHA-256.
3. PR #1376 и #1380 уже merged и CI-green; требуется post-deployment подтверждение на актуальном exact SHA.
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

## Integration snapshot — 11.12.2026
All six original PR heads passed their full standalone CI: #1386 (b6204de, #5559), #1387 (11364bf, #5537), #1388 (c6c7f34, #5567), #1389 (83bfabf, #5639), #1390 (d134b5b, #5590), #1391 (ad77293, #5599). The integration branch combines all six heads and resolves their four shared-file overlaps against the common main baseline. It additionally separates empty detail from circuit failures, requires registered/configured source and exact deployed SHA for production readiness, distinguishes internally verified GEO lineage from independent original source verification, and makes P2 fail closed with a JSON report when Docker is unavailable. A read-only post-Home workflow collects integrity and quality evidence on the same verified worker image.
Standalone CI is not combined CI, and neither is production acceptance. The last inspected deployment was blocked by the active ingestion lease; the most recent P2 run failed to connect to Docker Desktop. Current host state and backup-file persistence must be rechecked. Do not bypass guards or perform bulk repairs. Backup #101 is verified at run time, not an independent current disk check; a second verified restore and exact-SHA production acceptance remain required.

# Reliability monitoring — 10.12.2026

- `last_attempt`: последняя попытка и её результат.
- `last_success`: последняя успешная попытка, включая частичную.
- `last_complete_success` / `last_full_snapshot`: последний успешный полный проход.
- `freshness`: возраст последнего успешного прохода.
- `snapshot completeness`: полнота последней попытки; partial не становится complete из-за наличия предыдущего полного снимка.

Реестр 22 ETP-профилей должен отображаться независимо от наличия истории БД, регистрации коннектора и production-конфигурации. Этапы: discovered, catalogue_verified, detail_verified, parser_tested, canary_ready, production_enabled, paused, retired. Регистрация коннектора не является доказательством тестирования парсера. Стадии detail/parser/canary требуют timestamped evidence и ссылки на артефакт.

Gate-блокировки (ручная пауза, circuit cooldown, retry cooldown, недоступный access guard) должны быть отделены от наблюдаемых отказов провайдера. Skipped workflow не является успешной production-проверкой.

Production-данные в рамках этого изменения не изменяются.
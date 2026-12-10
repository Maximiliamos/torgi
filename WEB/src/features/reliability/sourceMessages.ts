import type { ReliabilitySource } from "./api";

/** Keep transport and parser implementation details in the expanded source row. */
export function sourceProblemMessage(source: ReliabilitySource): string | null {
  const gate = source.last_gate_block_category;
  if (gate) {
    const gateMessages: Record<string, string> = {
      manual_pause: "Источник приостановлен вручную",
      global_circuit_cooldown: "Действует общая сетевая пауза",
      source_circuit_cooldown: "Действует защитная пауза источника",
      retry_cooldown: "Ожидание следующей разрешённой попытки",
      access_guard_unavailable: "Проверка разрешения доступа временно недоступна",
      access_limited: "Автоматический доступ ограничен политикой источника",
    };
    return gateMessages[gate] || "Обращение к источнику временно заблокировано";
  }

  const category = source.last_error_category?.toLocaleLowerCase("ru-RU");
  if (category) {
    const categoryMessages: Record<string, string> = {
      dns: "Ошибка DNS при обращении к источнику",
      tls: "Не удалось подтвердить безопасное соединение",
      connect_timeout: "Не удалось установить соединение с источником",
      read_timeout: "Источник не ответил вовремя",
      network_failure: "Сетевая ошибка при обращении к источнику",
      http_429: "Источник ограничил частоту запросов",
      http_5xx: "Сервер источника вернул ошибку",
      authentication: "Требуется проверить доступ к источнику",
      access_limited: "Доступ ограничен политикой источника",
      schema_mismatch: "Изменилась структура каталога или карточки",
      parser_contract: "Нарушен контракт разбора данных источника",
      data_disagreement: "Данные карточки расходятся с каталогом",
      validation: "Проверка данных источника не пройдена",
      internal_error: "Внутренняя ошибка обработки BankrotAI",
      coverage_guard: "Сработала защита от неполного снимка",
    };
    if (categoryMessages[category]) return categoryMessages[category];
  }

  const error = source.current_error?.toLocaleLowerCase("ru-RU");
  if (error) {
    if (/cookie|session|unauthorized|http 401|http 403/.test(error)) return "Требуется проверить доступ к источнику";
    if (/429|too many requests/.test(error)) return "Источник ограничил частоту запросов";
    if (/certificate|ssl|tls/.test(error)) return "Не удалось подтвердить безопасное соединение";
    if (/timeout|timed out|connection|dns|resolve/.test(error)) return "Источник недоступен или не ответил вовремя";
    if (/schema mismatch|schema changed|selector missing/.test(error)) return "Изменилась структура каталога или карточки";
    return "Сбой получения или обработки данных. Откройте подробности";
  }
  return source.retry_overdue ? "Повторная попытка просрочена" : null;
}

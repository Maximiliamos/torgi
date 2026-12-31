import type { Procedure } from "../../lib/api";

const labels: Record<string, string> = {
  AUCTION_OPEN: "Открытый аукцион", AUCTION_CLOSED: "Закрытый аукцион",
  AUCTION_DUTCH: "Голландский аукцион", PUBLIC_OFFER: "Публичное предложение",
  PUBLIC_OFFER_CLOSED: "Закрытое публичное предложение", COMPETITION: "Конкурс",
  DIRECT_SALE: "Прямая продажа", MINIMUM_PRICE: "Продажа по минимально допустимой цене",
  SEALED_BIDS: "Закрытая форма подачи предложений", OWN_PRICE: "Своя цена", NOTICE: "Сообщение о предоставлении имущества",
};
const directions: Record<string, string> = { ASCENDING: "Повышение", DESCENDING: "Снижение" };
const openness: Record<string, string> = { OPEN: "Открытая", CLOSED: "Закрытая" };
const fmtMoney = (value: unknown) => typeof value === "number" && Number.isFinite(value)
  ? new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB", maximumFractionDigits: 2 }).format(value)
  : "Не указана";
const textValue = (value: unknown) => typeof value === "string" && value.trim() ? value : null;

// Procedure clocks are Moscow-local when offsetless, per backend contract.
// Explicit timestamps are converted once; invalid values never display as dates.
export function formatProcedureDate(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const parts = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(?:[zZ]|[+-]\d\d:\d\d)?$/.exec(value);
  if (!parts) return null;
  const [year, month, day, hour, minute, second] = parts.slice(1, 7).map(Number);
  const maxDay = [31, year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0) ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1];
  if (!maxDay || day < 1 || day > maxDay || hour > 23 || minute > 59 || (second || 0) > 59) return null;
  const explicit = /(?:[zZ]|[+-]\d\d:\d\d)$/.test(value) ? value : `${value}+03:00`;
  const time = new Date(explicit);
  return Number.isFinite(time.getTime()) ? `${new Intl.DateTimeFormat("ru-RU", { timeZone: "Europe/Moscow", dateStyle: "medium", timeStyle: "short" }).format(time)} МСК` : null;
}

export function TradeFormEvidence({ procedure, loading, unavailable }: { procedure: Procedure | null; loading?: boolean; unavailable?: boolean }) {
  const p = procedure || {};
  const verifiedLabel = p.trade_type_verified === true && typeof p.trade_type === "string" && Object.prototype.hasOwnProperty.call(labels, p.trade_type) ? labels[p.trade_type] : undefined;
  const original = textValue(p.trade_type_original) || textValue(p.auction_type);
  return <div className="tradeFormEvidence">
    {loading ? <p role="status">Загрузка сведений о процедуре…</p> : <>
      <p><strong>{verifiedLabel || "Форма торгов требует проверки"}</strong></p>
      {unavailable && <p role="status">Сведения о процедуре недоступны.</p>}
      {p.trade_type_source === "conflicting_native_forms" && <p role="status">Площадка указала противоречивые формы торгов. Требуется проверка.</p>}
      {original && <p>Форма по данным площадки: {original}</p>}
      {verifiedLabel && formatProcedureDate(p.trade_type_checked_at) && <p>Форма проверена: {formatProcedureDate(p.trade_type_checked_at)}</p>}
    </>}
  </div>;
}

export function LotProcedureCard({ procedure, loading = false, unavailable = false, startPrice, currentPrice }:
  { procedure: Procedure | null; loading?: boolean; unavailable?: boolean; startPrice?: number | null; currentPrice?: number | null }) {
  const p = procedure || {};
  const verifiedLabel = p.trade_type_verified === true && typeof p.trade_type === "string" && Object.prototype.hasOwnProperty.call(labels, p.trade_type) ? labels[p.trade_type] : undefined;
  const unverified = Array.isArray(p.unverified_auction_fields) ? p.unverified_auction_fields : [];
  const date = (field: string) => unverified.includes(field) ? "Требует проверки на площадке" : formatProcedureDate(p[field]) || "Не указана";
  const periods = Array.isArray(p.public_offer_schedule) ? p.public_offer_schedule : [];
  // A checked source price may not be the same price as the registry projection.
  // Require the value itself to match before displaying a verification clock.
  const priceEvidence = (field: "start_price" | "current_price", value: number | null) => {
    if (value == null) return null;
    const checked = value === p[field] ? formatProcedureDate(p[`${field}_checked_at`]) : null;
    return <small style={{ display: "block" }}>{checked ? `Проверена на ${checked}` : "Актуальность цены не подтверждена"}</small>;
  };
  return <section className="detailSection" aria-label="Процедура торгов">
    <h3>Процедура торгов</h3>
    <TradeFormEvidence procedure={procedure} loading={loading} unavailable={unavailable} />
    <dl>
      {startPrice !== undefined && <div><dt>Начальная цена</dt><dd>{fmtMoney(startPrice)}{priceEvidence("start_price", startPrice)}</dd></div>}
      {currentPrice !== undefined && <div><dt>Текущая цена</dt><dd>{fmtMoney(currentPrice)}{priceEvidence("current_price", currentPrice)}</dd></div>}
      {verifiedLabel && typeof p.bidding_direction === "string" && Object.prototype.hasOwnProperty.call(directions, p.bidding_direction) && <div><dt>Направление цены</dt><dd>{directions[p.bidding_direction]}</dd></div>}
      {verifiedLabel && typeof p.price_submission_type === "string" && Object.prototype.hasOwnProperty.call(openness, p.price_submission_type) && <div><dt>Подача ценовых предложений</dt><dd>{openness[p.price_submission_type]}</dd></div>}
      {verifiedLabel && typeof p.participation_type === "string" && Object.prototype.hasOwnProperty.call(openness, p.participation_type) && <div><dt>Участие</dt><dd>{openness[p.participation_type]}</dd></div>}
      {procedure && <>
        <div><dt>Начало приёма заявок</dt><dd>{date("application_start_at")}</dd></div>
        <div><dt>Окончание приёма заявок</dt><dd>{date("application_deadline")}</dd></div>
        <div><dt>Проведение торгов</dt><dd>{date("auction_at")}</dd></div>
        {p.auction_end_at != null && <div><dt>Окончание торгов</dt><dd>{date("auction_end_at")}</dd></div>}
        <div><dt>Шаг аукциона</dt><dd>{fmtMoney(p.auction_step_amount)}</dd></div>
        <div><dt>Задаток</dt><dd>{fmtMoney(p.deposit_amount)}</dd></div>
        {p.deposit_deadline != null && <div><dt>Срок внесения задатка</dt><dd>{date("deposit_deadline")}</dd></div>}
        {p.next_interval_price != null && <div><dt>Следующая цена</dt><dd>{fmtMoney(p.next_interval_price)}</dd></div>}
        {p.next_price_reduction_at != null && <div><dt>Следующее изменение цены</dt><dd>{date("next_price_reduction_at")}</dd></div>}
        {([["source_system", "Источник"], ["platform_name", "Площадка"], ["procedure_number", "Номер процедуры"], ["notice_number", "Номер извещения"], ["organizer_name", "Организатор"], ["bankruptcy_case_number", "Дело о банкротстве"], ["efresb_message_number", "Сообщение ЕФРСБ"], ["document_completeness", "Полнота документов"], ["inspection_procedure", "Порядок ознакомления"]] as const).map(([field, label]) => textValue(p[field]) && <div key={field}><dt>{label}</dt><dd>{textValue(p[field])}</dd></div>)}
      </>}
    </dl>
    {periods.length > 0 && <details><summary>График изменения цены ({periods.length})</summary><ol>{periods.map((item, index) => {
      const period = item && typeof item === "object" && !Array.isArray(item) ? item as Record<string, unknown> : {};
      return <li key={index}>{formatProcedureDate(period.starts_at) || "Начало не указано"} — {formatProcedureDate(period.ends_at) || "Конец не указан"}: {fmtMoney(period.price)}</li>;
    })}</ol></details>}
  </section>;
}

import type { Procedure } from "../../lib/api";

const labels: Record<string, string> = {
  AUCTION: "Аукцион",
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
function parseProcedureDate(value: unknown): Date | null {
  if (typeof value !== "string") return null;
  const parts = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(?:[zZ]|[+-]\d\d:\d\d)?$/.exec(value);
  if (!parts) return null;
  const [year, month, day, hour, minute, second] = parts.slice(1, 7).map(Number);
  const maxDay = [31, year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0) ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1];
  if (!maxDay || day < 1 || day > maxDay || hour > 23 || minute > 59 || (second || 0) > 59) return null;
  const explicit = /(?:[zZ]|[+-]\d\d:\d\d)$/.test(value) ? value : `${value}+03:00`;
  const time = new Date(explicit);
  return Number.isFinite(time.getTime()) ? time : null;
}

const displayProcedureDate = (time: Date) => `${new Intl.DateTimeFormat("ru-RU", { timeZone: "Europe/Moscow", dateStyle: "medium", timeStyle: "short" }).format(time)} МСК`;
export function formatProcedureDate(value: unknown): string | null {
  const time = parseProcedureDate(value);
  return time === null ? null : displayProcedureDate(time);
}

// Accept native decimal strings, never coerce whitespace, exponents, currency
// symbols, booleans, negative numbers or malformed values into a stage price.
function canonicalStageMoney(value: unknown): string | null {
  if (typeof value !== "number" && typeof value !== "string") return null;
  const raw = String(value);
  if (raw.length > 64 || !/^(?:0|[1-9]\d*)(?:\.\d+)?$/.test(raw) || !Number.isFinite(Number(raw))) return null;
  const [whole, fraction] = raw.split(".");
  const trimmed = fraction?.replace(/0+$/, "") || "";
  return trimmed ? `${whole}.${trimmed}` : whole;
}

function displayStageMoney(value: string): string {
  const [whole, fraction] = value.split(".");
  return `${whole.replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0")}${fraction ? `,${fraction}` : ""}\u00a0₽`;
}

function exactAliased<T>(period: Record<string, unknown>, keys: string[], parse: (value: unknown) => T | null, equal: (a: T, b: T) => boolean) {
  const values = keys.filter(key => period[key] != null).map(key => parse(period[key]));
  if (!values.length) return { value: null, invalid: false };
  const first = values[0];
  return first !== null && values.every(value => value !== null && equal(first, value))
    ? { value: first, invalid: false } : { value: null, invalid: true };
}

function ProcedurePricePeriod({ period }: { period: Record<string, unknown> }) {
  const start = exactAliased(period, ["starts_at", "application_start_at"], parseProcedureDate, (a, b) => a.getTime() === b.getTime());
  const end = exactAliased(period, ["ends_at", "application_deadline"], parseProcedureDate, (a, b) => a.getTime() === b.getTime());
  const reversed = start.value !== null && end.value !== null && start.value > end.value;
  const price = canonicalStageMoney(period.price);
  const deposit = exactAliased(period, ["deposit_amount", "deposit"], canonicalStageMoney, (a, b) => a === b);
  const hasStage = period.stage_number != null;
  const stage = typeof period.stage_number === "number" || typeof period.stage_number === "string" ? String(period.stage_number) : "";
  const validStage = /^[1-9]\d{0,8}$/.test(stage);
  const invalidCurrency = period.source_currency != null && period.source_currency !== "RUB";
  return <li>
    {hasStage && <strong>{validStage ? `Этап ${stage}: ` : "Номер этапа требует проверки. "}</strong>}
    {start.invalid || end.invalid || reversed
      ? <span role="status">Даты этапа требуют проверки.</span>
      : <>{start.value ? displayProcedureDate(start.value) : "Начало не указано"} — {end.value ? displayProcedureDate(end.value) : "Конец не указан"}</>}
    {": "}{invalidCurrency || period.price != null && price === null
      ? <span role="status">Цена этапа требует проверки.</span>
      : price !== null ? displayStageMoney(price) : "Цена этапа не указана"}
    {(deposit.invalid || deposit.value !== null) && <>{" · "}{deposit.invalid || invalidCurrency
      ? <span role="status">Задаток этапа требует проверки.</span> : `Задаток: ${displayStageMoney(deposit.value!)}`}</>}
  </li>;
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
      return <ProcedurePricePeriod key={index} period={period} />;
    })}</ol></details>}
  </section>;
}

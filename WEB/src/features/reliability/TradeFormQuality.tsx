import type { TradeFormSnapshot } from "./api";
import { moscowTimestamp } from "./format";

const n = new Intl.NumberFormat("ru-RU");

export function TradeFormQuality({ snapshot }: { snapshot?: TradeFormSnapshot }) {
  const totals = snapshot?.totals;
  const state = snapshot?.status;
  const fresh = state === "checked" && !!totals;
  const status = state === "error" ? "Ошибка обновления проверки форм"
    : state === "stale" ? "Проверка форм устарела"
    : !fresh ? "Формы торгов ещё не проверены"
    : snapshot?.quality_status === "review_required" ? "Формы торгов требуют проверки"
    : snapshot?.quality_status === "verified" ? "Формы торгов подтверждены"
    : "Недостаточно данных для подтверждения форм";
  const warning = !fresh || snapshot?.quality_status !== "verified";

  return <details>
    <summary className={warning ? "rel-textWarn" : undefined}>
      {status}{totals ? " · требуют проверки " + n.format(totals.review_required) : " · число неизвестно"}
    </summary>
    <p className="rel-footnote">22 источника, только активные публикации, без TBankrot и ЕФРСБ.
      {snapshot?.as_of ? " Снимок: " + moscowTimestamp(snapshot.as_of) + "." : ""}
      {!fresh && totals ? " Показаны данные последнего сохранённого аудита, не текущие." : ""}
      {" "}Число непроверенных форм не означает количество поставленных в очередь задач.
    </p>
    {totals && <div className="rel-kv">
      <div>Активные публикации <b>{n.format(totals.active)}</b></div>
      <div>Подтверждены <b>{n.format(totals.verified)}</b></div>
      <div>Требуют проверки <b>{n.format(totals.review_required)}</b></div>
      <div>Не определена форма <b>{n.format(totals.unknown)}</b></div>
    </div>}
    {snapshot?.by_source && <details>
      <summary>Распределение по источникам</summary>
      <div className="rel-kv">{Object.entries(snapshot.by_source).map(([source, counts]) =>
        <div key={source}>{source}<b>{n.format(counts.review_required)} / {n.format(counts.active)}</b></div>)}</div>
    </details>}
  </details>;
}

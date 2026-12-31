import { useState } from "react";
import { ArrowDown, ArrowUp, Building2, Download, Search } from "lucide-react";
import type { ReliabilitySource, SaleCounts, SalesSnapshot } from "./api";
import { moscowTimestamp, timestampEpoch } from "./format";
import "./salesPanel.css";

type Item = SalesSnapshot["items"][number];
const metrics: Array<[keyof SaleCounts, string]> = [
  ["active", "Продажи"], ["start_missing", "Без начала заявок"], ["end_missing", "Без конца заявок"],
  ["auction_missing", "Аукционы без даты"], ["geo_missing", "Без координат"],
  ["unknown_no_clock", "Неизвестны тип и дата"], ["input_missing", "Нет адреса и номера"],
  ["geo_no_match", "Адрес не найден"], ["geo_validation", "Координаты отклонены"],
  ["geo_network", "Ожидают сети"], ["geo_terminal", "Попытки исчерпаны"], ["geo_pending", "Прочие без координат"],
  ["price_missing", "Нет положительной начальной цены"],
  ["notice_zero", "Из них ноль в сообщении BidExpert"], ["price_unchecked", "Из них цена BidExpert не проверена"], ["cadastre_missing", "Нет кадастрового номера"],
  ["address_missing", "Без адреса"], ["date_conflict", "Конфликт дат при сверке"],
  ["date_unobserved", "При сверке найдены не все даты"],
  ["offer", "Публичные предложения"], ["inverted", "Обратный интервал"],
];
const columns = [["source", "Площадка"], ["status", "Загрузка"], ["run_at", "Старт сбора"], ["trigger", "Тип запуска"], ["coverage", "Полнота прохода"], ...metrics, ["last_complete", "Последний полный проход"], ["pages", "Страниц"], ["added", "Добавлено"], ["seen", "Просмотрено"], ["rejected", "Отсеяно"], ["quarantined", "В карантине"], ["errors", "Ошибки"]] as Array<[keyof SaleCounts | "run_at" | "trigger" | "coverage" | "rejected" | "quarantined" | "source" | "last_complete" | "pages" | "added" | "seen" | "errors" | "status", string]>;
type Key = typeof columns[number][0];
const number = new Intl.NumberFormat("ru-RU");
const labels: Record<string, string> = {
  success: "Завершена", running: "В работе", queued: "В очереди", failed: "Ошибка",
  interrupted: "Прервана", blocked: "Заблокирована", paused: "На паузе", partial: "Частично",
  preflight_failed: "Сбой предварительной проверки", unknown: "Нет данных", skipped: "Пропущена",
};
const trouble = new Set(["blocked", "paused", "failed", "partial", "interrupted", "preflight_failed"]);
function acceptedCatalogue(row: Item) {
  return ["zakazrf.ru", "utender.ru", "akosta.info"].includes(row.source) && row.status === "success"
    && row.acceptance_catalogue_complete && row.catalogue_scanned && !row.complete && !row.errors && !row.quarantined;
}
function value(row: Item, key: Key) {
  if (key === "coverage" && acceptedCatalogue(row)) return "Приём заявок: пройден";
  if (key === "coverage" && row.catalogue_scanned && !row.complete) return "Обход без сверки";
  if (key === "coverage") return row.complete ? "Подтверждена" : row.status === "running" ? "Проверяется" : "Не подтверждена";
  if (key === "rejected" || key === "quarantined") return row[key] ?? null;
  if (key === "status") return labels[row.status] || "Нет данных";
  if (key === "trigger") return row.trigger ? ({
    scheduled_incr: "Плановый", scheduled_retry: "Повтор", scheduled_full: "Плановый полный",
    scheduled_fast: "Плановый быстрый", manual_full: "Ручной полный", manual_fast: "Ручной быстрый",
    manual_source_full: "По площадке · полный", manual_source_incr: "По площадке · обновление", manual_fogsoft: "FogSoft · приём заявок",
  } as Record<string, string>)[row.trigger] || row.trigger : null;
  if (key === "run_at") return row.run_at ? moscowTimestamp(row.run_at) : null;
  if (key === "last_complete") return row.last_complete ? moscowTimestamp(row.last_complete) : null;
  if (key === "pages" || key === "added" || key === "source" || key === "errors" || key === "seen") return row[key];
  if ((key === "notice_zero" || key === "price_unchecked") && row.source !== "bidexpert.ru") return null;
  return row.counts?.[key] ?? null;
}
function download(rows: Item[]) {
  const csv = [columns.map(c => c[1]), ...rows.map(row => columns.map(([key]) => value(row, key)))];
  const text = csv.map(line => line.map(v => '"' + String(v ?? "").replace(/"/g, '""') + '"').join(";")).join("\r\n");
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob(["\uFEFF", text], {type: "text/csv;charset=utf-8"}));
  link.download = "real-estate-sales.csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
export function SalesPanel({ snapshot, sources }: { snapshot?: SalesSnapshot; sources: ReliabilitySource[] }) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const [section, setSection] = useState("summary");
  const [sort, setSort] = useState<{ key: Key; asc: boolean }>({ key: "active", asc: false });
  if (!snapshot) return null;
  const visible = columns.filter(([key]) => {
    if (section === "all" || key === "source") return true;
    if (section === "load") return !metrics.some(([metric]) => metric === key);
    if (section === "geo") return key.startsWith("geo_") || ["active", "input_missing", "address_missing", "cadastre_missing"].includes(key);
    if (section === "prices") return ["active", "price_missing", "notice_zero", "price_unchecked"].includes(key);
    if (section === "dates") return ["active", "start_missing", "end_missing", "auction_missing", "unknown_no_clock", "offer", "date_conflict", "date_unobserved", "inverted"].includes(key);
    return ["active", "status", "run_at", "coverage", "start_missing", "end_missing", "auction_missing", "geo_missing", "price_missing", "notice_zero", "price_unchecked"].includes(key);
  });
  const registry = new Map(sources.map(s => [s.canonical_id, s]));
  const rows = snapshot.items.map(row => {
    const source = registry.get(row.source);
    const paused = source?.paused || source?.circuit_state === "open";
    return paused && row.status === "unknown" ? { ...row, status: "paused" } : row;
  }).filter(row => {
    const name = registry.get(row.source)?.display_name_ru ?? "";
    if (!(row.source + " " + name).toLowerCase().includes(query.trim().toLowerCase())) return false;
    if (filter === "scan") return row.catalogue_scanned && !row.complete;
    if (filter === "full") return row.complete;
    if (filter === "incomplete") return !row.complete;
    if (filter === "running") return row.status === "running";
    if (filter === "bad") return trouble.has(row.status) || Boolean(row.errors || row.quarantined);
    if (filter === "empty") return row.counts?.active === 0;
    if (filter === "prices") return Boolean(row.counts && (row.counts.price_missing || row.counts.price_unchecked));
    if (filter === "dates") return Boolean(row.counts && (row.counts.start_missing || row.counts.end_missing || row.counts.auction_missing || row.counts.unknown_no_clock || row.counts.inverted || row.counts.date_conflict || row.counts.date_unobserved));
    return filter === "all" || Boolean(row.counts?.geo_missing);
  }).sort((a, b) => {
    const x = sort.key === "last_complete" || sort.key === "run_at" ? a[sort.key] : value(a, sort.key);
    const y = sort.key === "last_complete" || sort.key === "run_at" ? b[sort.key] : value(b, sort.key);
    if (x == null || y == null) return Number(x == null) - Number(y == null);
    return (sort.asc ? 1 : -1) * (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), "ru"));
  });
  const ready = Boolean(snapshot.as_of) && rows.every(r => r.counts);
  return <section className="rel-card rel-sales" aria-label="Продажи недвижимости">
    <div className="rel-cardTitle">
      <h2><Building2 size={19}/>Продажи недвижимости</h2>
      <button className="rel-action" type="button" disabled={!rows.length || !ready} onClick={() => download(rows)}><Download size={15}/>Скачать CSV</button>
    </div>
    <p>Срез на {snapshot.as_of ? moscowTimestamp(snapshot.as_of) : "стадии расчёта"} · Последний запуск каталога {moscowTimestamp(snapshot.run_at)} · {labels[snapshot.run_status || "unknown"] || "Нет данных"}</p>
    {snapshot.scheduled_pause_at && <p>Последняя пропущенная плановая попытка: {moscowTimestamp(snapshot.scheduled_pause_at)} · {snapshot.scheduled_pause_reason === "catalogue_discovery_paused" ? "из-за паузы поиска новых лотов" : "из-за паузы обхода каталогов"}</p>}
    {snapshot.as_of && Date.now() - timestampEpoch(snapshot.as_of) > 600_000 &&
      <p className="rel-textWarn" role="status">Срез продаж устарел. С момента расчёта прошло более 10 минут.</p>}
    <p>Для каждой площадки показан её последний запуск каталога. Проверки отдельных карточек сюда не входят.</p>
    {snapshot.error ? <p role="alert">Не удалось обновить показатели. {snapshot.as_of ? "Показан предыдущий срез." : "Расчёт повторится автоматически."}</p>
      : snapshot.refreshing && <p role="status">{snapshot.as_of ? "Пересчёт продаж. Показаны предыдущие значения." : "Первый расчёт продаж занимает несколько минут. Числа появятся автоматически."}</p>}
    <div className="sales-switch" aria-label="Ход общероссийской загрузки" role="group">
      {([["full", "Полный проход", snapshot.items.filter(r => r.complete).length],
         ["running", "В работе", snapshot.items.filter(r => r.status === "running").length],
         ["incomplete", "Полнота не подтверждена", snapshot.items.filter(r => !r.complete).length]] as const)
        .map(([id, title, count]) => <button key={id} type="button" aria-pressed={filter === id}
          onClick={() => setFilter(filter === id ? "all" : id)}>{title} · {count}</button>)}
    </div>
    <div className="sales-metrics">{metrics.slice(0, 5).map(([key, title]) =>
      <div key={key}><span>{title}</span><strong>{ready && rows.length ? number.format(rows.reduce((n,r) => n + (r.counts?.[key] ?? 0), 0)) : "—"}</strong></div>)}</div>
    <div className="rel-toolbar">
      <label className="rel-search"><Search size={16}/><input aria-label="Площадка продажи" value={query} placeholder="Площадка или домен" onChange={e => setQuery(e.target.value)}/></label>
      <label className="rel-sort"><select aria-label="Фильтр продаж" value={filter} onChange={e => setFilter(e.target.value)}>
        <option value="prices">Проблемы с ценами</option><option value="all">Все площадки</option><option value="dates">Проблемы с датами</option>
        <option value="geo">Нет координат</option><option value="empty">Нет продаж в срезе</option>
        <option value="full">Полный проход</option><option value="running">В работе</option>
        <option value="scan">Обход без сверки</option>
        <option value="incomplete">Полнота не подтверждена</option>
        <option value="bad">Ошибки и ограничения</option>
      </select></label>
      <span aria-live="polite">Показано {rows.length} из {snapshot.items.length}</span>
    </div>
    <div className="sales-switch" role="group" aria-label="Столбцы отчёта">
      {[["summary","Сводка"],["load","Загрузка"],["dates","Даты"],["prices","Цены"],["geo","География"],["all","Все столбцы"]].map(([id, title]) =>
        <button key={id} type="button" aria-pressed={section === id} onClick={() => {
          setSection(id);
          setSort({ key: id === "load" ? "seen" : "active", asc: false });
        }}>{title}</button>)}
    </div>
    <div className="sales-table" tabIndex={0} role="region" aria-label="Показатели по площадкам">
      <table><thead><tr>{visible.map(([key, title]) =>
        <th key={key} scope="col" aria-sort={sort.key !== key ? "none" : sort.asc ? "ascending" : "descending"}>
          <button type="button" onClick={() => setSort({key, asc: key === sort.key ? !sort.asc : key === "source" || key === "status"})}>{title}
          {sort.key === key && (sort.asc ? <ArrowUp size={13}/> : <ArrowDown size={13}/>)}</button>
        </th>)}</tr></thead>
        <tbody>{rows.map(row => <tr key={row.source}>{visible.map(([key]) => {
          const v = value(row, key);
          return <td key={key} className={key === "status" && trouble.has(row.status) ? "sales-alert" : key === "coverage" && acceptedCatalogue(row) ? "sales-catalogue-ok" : ""}>
            {typeof v === "number" ? number.format(v) : v ?? (!row.counts && metrics.some(([metric]) => metric === key) ? (snapshot.error ? "Нет данных" : "Расчёт…") : "—")}</td>;
        })}</tr>)}</tbody>
      </table>
      {!rows.length && <p>Площадок с такими условиями нет.</p>}
    </div>
    <p>Полный проход означает, что загрузчик обошёл каталог без ошибок и карантина и выполнил сверку пропавших лотов. «Обход без сверки» означает, что загрузчик дошёл до конца каталога, но пропавшие лоты автоматически не архивируются. В CSV входят все столбцы выбранных строк. Итоги по выбранным площадкам включают активные продажи без дублей. Пустая ячейка или прочерк означает отсутствие данных. Число просмотренных записей относится ко всем категориям последней загрузки и не подтверждает полноту охвата. Публичные предложения без отдельного аукциона не входят в число аукционов без даты.</p>
  </section>;
}

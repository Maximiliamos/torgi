import { useEffect, useState } from "react";
import type { PublicationFieldGroup, PublicationFieldItem } from "./api";
import { moscowTimestamp } from "./format";

const PAGE_SIZE = 25;
const number = new Intl.NumberFormat("ru-RU");
const itemsList = (items: PublicationFieldItem[]) => <ul>{items.map(item => <li key={item.source_lot_id}>
  {item.lot_url && /^https?:\/\//i.test(item.lot_url) ? <a href={item.lot_url} target="_blank" rel="noreferrer">{item.external_id}</a> : item.external_id}
</li>)}</ul>;

export function PublicationFieldPages({ group, snapshotAt }: {group: PublicationFieldGroup; snapshotAt?: string}) {
  const [page, setPage] = useState(0);
  useEffect(() => { setPage(0); }, [snapshotAt]);
  if (!group.open) return <p>Причина отсутствия подтверждена; отдельной проверки не требуется.</p>;
  const items = group.page_items;
  // Backward-compatible summary: cannot claim a sample is the complete list.
  if (!Array.isArray(items)) return group.sample?.length ? <><p>Примеры проблемных лотов: {number.format(group.sample.length)} из {number.format(group.count)} (не полный список).</p>{itemsList(group.sample)}</> : <p>Примеры ещё не доступны в сохранённом снимке.</p>;
  const complete = group.page_items_complete === true && items.length === group.count;
  const pages = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
  const current = Math.min(page, pages - 1);
  return <div>
    <p>{complete ? "Полный список" : "Ограниченный список"}: {number.format(items.length)} из {number.format(group.count)}. {snapshotAt && <>Снимок: {moscowTimestamp(snapshotAt)}.</>}</p>
    {!complete && <p role="status">Часть записей не помещается в безопасный объём снимка. Счётчик включает все найденные проблемы.</p>}
    {!items.length ? <p>В этом снимке нет доступных записей для раскрытия.</p> : <>
      {itemsList(items.slice(current * PAGE_SIZE, (current + 1) * PAGE_SIZE))}
      {pages > 1 && <div aria-label="Страницы проблемных лотов" className="pagination">
        <button type="button" disabled={current === 0} onClick={() => setPage(current - 1)}>Назад</button>
        <span aria-live="polite">{current + 1} / {pages}</span>
        <button type="button" disabled={current >= pages - 1} onClick={() => setPage(current + 1)}>Далее</button>
      </div>}
    </>}
  </div>;
}

import React from "react";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { SalesPanel } from "./SalesPanel";
import type { SalesSnapshot } from "./api";

afterEach(cleanup);

function snapshot(): SalesSnapshot {
  return {
    as_of: "2026-12-13T04:00:00", refreshing: false, error: false, run_at: null, run_status: null,
    items: ["first.ru", "second.ru"].map((source, i) => ({
      source, seen: 10, pages: 1, added: 2, last_complete: null, errors: i, status: "running",
      counts: { active: i + 1, start_missing: 0, end_missing: 0, auction_missing: 0, unknown_no_clock: 0,
        offer: 0, geo_missing: i, input_missing: 0, inverted: 0, price_missing: 0, notice_zero: 0, price_unchecked: 0, cadastre_missing: 0, address_missing: 0, date_conflict: 0, date_unobserved: 0,
        geo_no_match: i, geo_validation: 0, geo_network: 0, geo_terminal: 0, geo_pending: 0 },
    })),
  };
}

it("sorts sales and combines search and quality filters", () => {
  render(<SalesPanel snapshot={snapshot()} sources={[]} />);
  const rows = () => screen.getAllByRole("row").slice(1);
  expect(within(rows()[0]).getByText("second.ru")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Продажи" }));
  expect(within(rows()[0]).getByText("first.ru")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Фильтр продаж"), { target: { value: "geo" } });
  expect(rows()).toHaveLength(1);
  fireEvent.change(screen.getByLabelText("Площадка продажи"), { target: { value: "FIRST" } });
  expect(rows()).toHaveLength(0);
  expect(screen.getByText("Скачать CSV")).toBeDisabled();
});

it("distinguishes an unfinished count from zero sales", () => {
  const data = snapshot();
  data.as_of = null;
  data.refreshing = true;
  data.items.forEach(row => { row.counts = null; });
  render(<SalesPanel snapshot={data} sources={[]} />);
  expect(screen.getByRole("status")).toBeTruthy();
  expect(screen.getAllByText("Расчёт…").length).toBeGreaterThan(0);
  expect(screen.getByText("Скачать CSV")).toBeDisabled();
});


it("separates successful scans from confirmed full passes", () => {
  const data = snapshot();
  data.items[0].complete = true;
  data.items.forEach(row => { row.status = "success"; });
  render(<SalesPanel snapshot={data} sources={[]} />);
  fireEvent.click(screen.getByText("Полнота не подтверждена · 1"));
  expect(screen.queryByText("first.ru")).toBeNull();
  expect(screen.getByText("second.ru")).toBeTruthy();
  fireEvent.click(screen.getByText("Даты"));
  expect(screen.getByText("Обратный интервал")).toBeTruthy();
  fireEvent.click(screen.getByText("География"));
  expect(screen.getByText("Ожидают сети")).toBeTruthy();
});


it("filters completed scans without claiming missing-lot reconciliation", () => {
  const data = snapshot();
  Object.assign(data.items[0], {status: "success", complete: false, catalogue_scanned: true});
  Object.assign(data.items[1], {status: "success", complete: true, catalogue_scanned: true});
  render(<SalesPanel snapshot={data} sources={[]} />);
  fireEvent.change(screen.getByLabelText("Фильтр продаж"), {target: {value: "scan"}});
  expect(screen.getByText("first.ru")).toBeTruthy();
  expect(screen.queryByText("second.ru")).toBeNull();
  expect(screen.getByRole("cell", { name: "Обход без сверки" })).toBeTruthy();
});

it("marks stale counts separately from the latest catalogue run", () => {
  const data = snapshot();
  data.as_of = new Date(Date.now() - 700_000).toISOString();
  data.items[0].trigger = "manual_full";
  render(<SalesPanel snapshot={data} sources={[]} />);
  expect(screen.getByText(/Срез продаж устарел/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Загрузка", pressed: false }));
  expect(screen.getByText("Ручной полный")).toBeTruthy();
});


it("marks a proven acceptance catalogue without claiming full reconciliation", () => {
  const data = snapshot();
  Object.assign(data.items[0], {source: "zakazrf.ru", status: "success", complete: false, catalogue_scanned: true, acceptance_catalogue_complete: true, errors: 0});
  Object.assign(data.items[1], {source: "utender.ru", status: "partial", complete: false, catalogue_scanned: false});
  render(<SalesPanel snapshot={data} sources={[]}/>);
  expect(screen.getByText("Приём заявок: пройден")).toHaveClass("sales-catalogue-ok");
  expect(screen.getByText("Не подтверждена")).toBeTruthy();
});

it("shows a skipped scheduled attempt without replacing the real catalogue or source states", () => {
  const data = snapshot();
  data.run_status = "running";
  data.run_at = "2026-12-13T04:00:00";
  data.scheduled_pause_at = "2026-12-13T06:00:00";
  data.scheduled_pause_reason = "catalogue_discovery_paused";
  render(<SalesPanel snapshot={data} sources={[]}/>);
  expect(screen.getByText(/Последняя пропущенная плановая попытка:.*из-за паузы поиска новых лотов/)).toBeTruthy();
  expect(screen.getByText(/Последний запуск каталога/)).toBeTruthy();
  expect(screen.getByText("В работе · 2")).toBeTruthy();
});

it("filters sources with unresolved prices without treating a zero-price notice as a defect", () => {
  const data = snapshot();
  data.items[0].counts!.notice_zero = 4;
  data.items[1].counts!.price_unchecked = 3;
  render(<SalesPanel snapshot={data} sources={[]} />);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "prices" } });
  expect(screen.queryByText("first.ru")).toBeNull();
  expect(screen.getByText("second.ru")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /^Цены$/ }));
  expect(screen.getAllByRole("columnheader")).toHaveLength(5);
});

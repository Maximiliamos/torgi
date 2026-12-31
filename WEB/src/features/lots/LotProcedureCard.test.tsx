import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { LotProcedureCard, formatProcedureDate } from "./LotProcedureCard";

afterEach(cleanup);

describe("LotProcedureCard", () => {
  it("shows verified form and distinct prices and clocks", () => {
    render(<LotProcedureCard procedure={{ trade_type: "PUBLIC_OFFER", trade_type_verified: true,
      auction_type: "public_offer", bidding_direction: "DESCENDING", application_start_at: "2026-12-25T15:00:00",
      application_deadline: "2027-01-20T17:00:00+03:00", auction_at: null,
      next_interval_price: 750000, next_price_reduction_at: "2027-01-05T00:00:00+03:00",
      public_offer_schedule: [{ starts_at: "2027-01-05T00:00:00+03:00", ends_at: "2027-01-10T00:00:00+03:00", price: 750000 }]
    }} startPrice={1000000} currentPrice={900000} />);
    expect(screen.getByText("Публичное предложение", {exact: true})).toBeInTheDocument();
    expect(screen.getByText("Начальная цена")).toBeInTheDocument();
    expect(screen.getByText("Текущая цена")).toBeInTheDocument();
    expect(screen.getByText("Следующая цена")).toBeInTheDocument();
    expect(screen.getByText("График изменения цены (1)")).toBeInTheDocument();
    expect(screen.getByText(/15:00 МСК/)).toBeInTheDocument();
  });
  it("never upgrades an unverified form or manufactures a date or price from absence", () => {
    render(<LotProcedureCard procedure={{ trade_type: "PUBLIC_OFFER", trade_type_verified: false,
      trade_type_source: "conflicting_native_forms", auction_at: "2027-01-10T00:00:00", unverified_auction_fields: ["auction_at"] }} startPrice={1000000} currentPrice={null} />);
    expect(screen.getByText("Форма торгов требует проверки")).toBeInTheDocument();
    expect(screen.queryByText("Публичное предложение")).not.toBeInTheDocument();
    expect(screen.getByText(/противоречивые формы торгов/)).toBeInTheDocument();
    expect(screen.getByText("Требует проверки на площадке")).toBeInTheDocument();
    expect(screen.getAllByText("Не указана").length).toBeGreaterThan(0);
  });
  it("shows verification only for the same exact stored value", () => {
    render(<LotProcedureCard procedure={{ start_price: 1000, start_price_checked_at: "2026-12-31T09:00:00Z", current_price: 900, current_price_checked_at: "2026-12-31T09:00:00Z" }} startPrice={1000} currentPrice={800} />);
    expect(screen.getByText(/Проверена на .*12:00 МСК/)).toBeInTheDocument();
    expect(screen.getByText("Актуальность цены не подтверждена")).toBeInTheDocument();
  });
  it("converts explicit offset once and guards invalid dates", () => {
    expect(formatProcedureDate("2027-01-01T10:00:00Z")).toContain("13:00");
    expect(formatProcedureDate("2027-01-01T10:00:00")).toContain("10:00");
    expect(formatProcedureDate("not a date")).toBeNull();
    expect(formatProcedureDate("2027-02-30T12:00:00")).toBeNull();
  });
});

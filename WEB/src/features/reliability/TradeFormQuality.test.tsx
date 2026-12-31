import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import type { TradeFormSnapshot } from "./api";
import { TradeFormQuality } from "./TradeFormQuality";

afterEach(cleanup);

const snapshot: TradeFormSnapshot = {
  scope: "audited_22_active_publications",
  review_state: "unverified_count_not_durable_jobs",
  status: "checked",
  quality_status: "review_required",
  as_of: "2026-12-31T12:00:00+00:00",
  totals: { active: 10, verified: 7, review_required: 3, unknown: 2, recognized: 8 },
  by_source: { "test": { active: 10, verified: 7, review_required: 3, unknown: 2, recognized: 8 } },
};

it("marks missing count unknown instead of zero", () => {
  render(<TradeFormQuality />);
  expect(screen.getByText(/Формы торгов ещё не проверены/)).toHaveTextContent("число неизвестно");
  expect(screen.queryByText("Требуют проверки 0")).toBeNull();
});

it("shows the verified and unresolved counts as separate from task queue", () => {
  render(<TradeFormQuality snapshot={snapshot} />);
  expect(screen.getByText(/Формы торгов требуют проверки/)).toHaveTextContent("требуют проверки 3");
  expect(screen.getByText(/Число непроверенных форм не означает/)).toBeInTheDocument();
});

it("exposes stale and error status with last checked counts", () => {
  const { rerender } = render(<TradeFormQuality snapshot={{ ...snapshot, status: "stale", quality_status: "unknown" }} />);
  expect(screen.getByText(/Проверка форм устарела/)).toHaveTextContent("требуют проверки 3");
  expect(screen.getByText(/Показаны данные последнего сохранённого аудита/)).toBeInTheDocument();
  rerender(<TradeFormQuality snapshot={{ ...snapshot, status: "error", quality_status: "unknown" }} />);
  expect(screen.getByText(/Ошибка обновления проверки форм/)).toBeInTheDocument();
});

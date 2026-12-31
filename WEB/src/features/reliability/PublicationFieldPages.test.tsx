import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { PublicationFieldPages } from "./PublicationFieldPages";
import type { PublicationFieldGroup } from "./api";
afterEach(cleanup);
const group: PublicationFieldGroup = { source: "source.ru", field: "price", reason: "review", count: 60, open: true,
  page_items_complete: true, page_items: Array.from({length: 60}, (_, index) => ({source_lot_id: index, external_id: `lot-${index}`, lot_url: null})) };

it("pages all exact lot identities in a single snapshot and resets on a new snapshot", () => {
  const ui = render(<PublicationFieldPages group={group} snapshotAt="2026-12-31T14:00:00Z"/>);
  expect(screen.getByText(/Полный список: 60 из 60/)).toBeInTheDocument();
  expect(screen.getByText("lot-0")).toBeInTheDocument();
  expect(screen.queryByText("lot-25")).toBeNull();
  fireEvent.click(screen.getByRole("button", {name: "Далее"}));
  expect(screen.getByText("lot-25")).toBeInTheDocument();
  expect(screen.queryByText("lot-0")).toBeNull();
  fireEvent.click(screen.getByRole("button", {name: "Далее"}));
  expect(screen.getByText("lot-59")).toBeInTheDocument();
  expect(screen.getByRole("button", {name: "Далее"})).toBeDisabled();
  ui.rerender(<PublicationFieldPages group={group} snapshotAt="2026-12-31T14:01:00Z"/>);
  expect(screen.getByText("lot-0")).toBeInTheDocument();
});

it("never claims a capped or contradictory list is complete", () => {
  render(<PublicationFieldPages group={{...group, page_items: group.page_items!.slice(0, 3)}}/>);
  expect(screen.getByText(/Ограниченный список: 3 из 60/)).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Счётчик включает все найденные проблемы");
  expect(screen.queryByRole("button", {name: "Далее"})).toBeNull();
});

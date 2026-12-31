import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { fetchProcedure, type Procedure } from "../../lib/api";
import { SelectedLotTradeForm } from "./SelectedLotTradeForm";
vi.mock("../../lib/api", () => ({ fetchProcedure: vi.fn() }));
afterEach(() => { cleanup(); vi.clearAllMocks(); });
it("does not call on a marker-only preview and ignores late procedure results", async () => {
  let resolve!: (value: Procedure) => void;
  vi.mocked(fetchProcedure).mockImplementation(id => id === 1 ? new Promise(r => resolve = r) : Promise.resolve({trade_type: "COMPETITION", trade_type_verified: true}));
  const { rerender } = render(<SelectedLotTradeForm lotId={1} enabled={false}/>);
  expect(fetchProcedure).not.toHaveBeenCalled();
  rerender(<SelectedLotTradeForm lotId={1} enabled/>);
  await waitFor(() => expect(fetchProcedure).toHaveBeenCalledWith(1));
  rerender(<SelectedLotTradeForm lotId={2} enabled/>);
  expect(await screen.findByText("Конкурс")).toBeInTheDocument();
  await act(async () => resolve({trade_type: "PUBLIC_OFFER", trade_type_verified: true}));
  expect(screen.queryByText("Публичное предложение")).toBeNull();
});

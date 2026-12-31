import { useEffect, useState } from "react";
import { fetchProcedure, type Procedure } from "../../lib/api";
import { TradeFormEvidence } from "./LotProcedureCard";

export function SelectedLotTradeForm({ lotId, enabled }: { lotId: number; enabled: boolean }) {
  const [result, setResult] = useState<{ id: number; value: Procedure | null; error: boolean } | null>(null);
  useEffect(() => {
    let cancelled = false;
    setResult(null);
    if (!enabled) return;
    fetchProcedure(lotId).then(value => {
      if (!cancelled) setResult({ id: lotId, value, error: false });
    }).catch(() => {
      if (!cancelled) setResult({ id: lotId, value: null, error: true });
    });
    return () => { cancelled = true; };
  }, [lotId, enabled]);
  if (!enabled) return null;
  const current = result?.id === lotId ? result : null;
  return <TradeFormEvidence procedure={current?.value ?? null} loading={!current} unavailable={!!current?.error || !!current && !current.value} />;
}

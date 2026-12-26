import { ApiError, fetchMapLotDetail, type MapLot } from "../../lib/api";
import { abortableDelay } from "../../lib/abortableDelay";
import { publicationSources } from "./mapPublications";

export function loadSelectedLot(
  selectedLotId: number, selectedPublicationIds: number[], display: (value: MapLot) => void,
  setDetailError: (message: string) => void, setDetailLoading: (loading: boolean) => void,
) {
    const controller = new AbortController();
    const { signal } = controller;
    const primary = fetchMapLotDetail(selectedLotId, undefined, signal).catch(async error => {
      if (signal.aborted || !(error instanceof ApiError) || error.status !== 429) throw error;
      setDetailError("Лимит запросов. Повторим загрузку автоматически.");
      await abortableDelay((error.retryAfter || 60) * 1000, signal);
      signal.throwIfAborted();
      setDetailError("");
      return fetchMapLotDetail(selectedLotId, undefined, signal);
    });
    primary.then(async value => {
        if (signal.aborted) return;
        display(value);
        const copies: MapLot[] = [];
        for (const id of selectedPublicationIds) {
          if (signal.aborted) return;
          if (id === selectedLotId) continue;
          try { copies.push(await fetchMapLotDetail(id, "grouping", signal)); }
          catch { /* The selected lot is still available. */ }
        }
        // A transport may resolve concurrently with cancellation, including
        // the final publication. Never replace the subsequently selected card.
        if (!signal.aborted && copies.length) display(publicationSources(value, copies));
      })
      .catch((err) => {
        if (!signal.aborted)
          setDetailError(
            err instanceof ApiError && err.status === 404
              ? "Лот больше не доступен. На карте осталась метка предыдущей версии."
              : err instanceof Error
              ? `Не удалось загрузить полную карточку: ${err.message}`
              : "Не удалось загрузить полную карточку",
          );
      })
      .finally(() => { if (!signal.aborted) setDetailLoading(false); });
    return () => controller.abort();
}

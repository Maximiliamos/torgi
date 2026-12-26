import { ApiError, fetchMapLotDetail, type MapLot } from "../../lib/api";
import { publicationSources } from "./mapPublications";

export function loadSelectedLot(
  selectedLotId: number, selectedPublicationIds: number[], display: (value: MapLot) => void,
  setDetailError: (message: string) => void, setDetailLoading: (loading: boolean) => void,
) {
    let cancelled = false;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    const primary = fetchMapLotDetail(selectedLotId).catch(async error => {
      if (cancelled || !(error instanceof ApiError) || error.status !== 429) throw error;
      setDetailError("Лимит запросов. Повторим загрузку автоматически.");
      await new Promise(resolve => { retryTimer = setTimeout(resolve, (error.retryAfter || 60) * 1000); });
      if (cancelled) throw error;
      setDetailError("");
      return fetchMapLotDetail(selectedLotId);
    });
    primary.then(async value => {
        if (cancelled) return;
        display(value);
        const copies: MapLot[] = [];
        for (const id of selectedPublicationIds) {
          if (cancelled) return;
          if (id === selectedLotId) continue;
          try { copies.push(await fetchMapLotDetail(id, "grouping")); }
          catch { /* The selected lot is still available. */ }
        }
        if (copies.length) display(publicationSources(value, copies));
      })
      .catch((err) => {
        if (!cancelled)
          setDetailError(
            err instanceof ApiError && err.status === 404
              ? "Лот больше не доступен. На карте осталась метка предыдущей версии."
              : err instanceof Error
              ? `Не удалось загрузить полную карточку: ${err.message}`
              : "Не удалось загрузить полную карточку",
          );
      })
      .finally(() => { if (!cancelled) setDetailLoading(false); });
    return () => { cancelled = true; clearTimeout(retryTimer); };
}

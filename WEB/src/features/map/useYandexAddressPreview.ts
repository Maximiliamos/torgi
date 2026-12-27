import { useEffect, useRef } from "react";

type AddressPreview = { address: string } | null | undefined;

/** Deliver one explicit address preview, after the existing map reports readiness. */
export function useYandexAddressPreview(
  active: boolean,
  addressPreview: AddressPreview,
  readyRevision: number,
  postCommand: (type: string, payload?: Record<string, unknown>) => void,
  onAddressSearchError: () => void,
) {
  const consumedAddressPreview = useRef<AddressPreview>(null);
  useEffect(() => {
    if (!active || !addressPreview || consumedAddressPreview.current === addressPreview) return;
    if (readyRevision) {
      consumedAddressPreview.current = addressPreview;
      postCommand("preview-address", { address: addressPreview.address });
    } else {
      const timeout = window.setTimeout(onAddressSearchError, 15_000);
      return () => window.clearTimeout(timeout);
    }
  }, [active, addressPreview, readyRevision, postCommand, onAddressSearchError]);
}

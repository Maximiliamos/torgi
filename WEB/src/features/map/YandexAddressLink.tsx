import { ExternalLink } from "lucide-react";

/** User-initiated viewing only: no API key, coordinates or provider data in BankrotAI. */
export function yandexBuildingSearchText(address?: string | null): string | null {
  const value = address?.trim().replace(/\s+/gu, " ");
  if (!value || value.length > 500 || !/[\p{L}\p{N}]/u.test(value) || /^(?:адрес не указан|не указан|нет данных|неизвестно)$/iu.test(value)) return null;
  // Search the building, not a private apartment/room number. Keep house/corpus
  // numbers intact; do not infer missing components or append a conflicting region.
  const building = value.replace(/,\s*(?:кв\.?|квартира|пом\.?|помещение|комната|офис)\s*(?:№\s*)?[\w\p{L}/-]+\s*$/iu, "").trim();
  if (!building || !/[\p{L}\p{N}]/u.test(building)) return null;
  return building;
}

export function yandexAddressSearchUrl(address?: string | null): string | null {
  const building = yandexBuildingSearchText(address);
  if (!building) return null;
  const url = new URL("https://yandex.ru/maps/");
  url.searchParams.set("text", building);
  return url.toString();
}

export function YandexAddressLink({ address, onPreview }: { address?: string | null; onPreview?: (query: string) => void }) {
  const href = yandexAddressSearchUrl(address);
  if (!href) return null;
  return (
    <div className="yandexAddressActions">
    {onPreview && <button type="button" className="yandexAddressLink" onClick={() => {
      const query = yandexBuildingSearchText(address);
      if (query) onPreview(query);
    }} title="Временный результат поиска, не координаты лота">Показать адрес на этой карте</button>}
    <a className="yandexAddressLink" href={href} target="_blank" rel="noopener noreferrer"
      title="Поиск адреса на карте Яндекса. Не подтверждает кадастровый объект и не меняет координаты лота.">
      <ExternalLink size={14} aria-hidden="true" /> Проверить адрес в Яндекс Картах
    </a>
    </div>
  );
}

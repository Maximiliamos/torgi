import { X } from "lucide-react";

type CoincidentLot = {
  id: number;
  title: string;
  address?: string | null;
  current_price?: number | null;
  start_price?: number | null;
  review_status?: string | null;
};

export function CoincidentLotsPanel({ lots, selectedLotId, onSelect, onClose }: {
  lots: CoincidentLot[];
  selectedLotId: number | null;
  onSelect: (id: number) => void;
  onClose: () => void;
}) {
  return (
    <section className="coincidentLotsPanel" aria-label="Лоты в выбранной точке">
      <header>
        <div>
          <strong>Лоты в этой точке: {lots.length}</strong>
          <span>Выберите объект для открытия карточки</span>
        </div>
        <button type="button" title="Закрыть список" onClick={onClose}><X size={17} /></button>
      </header>
      <div>
        {lots.map((lot, index) => {
          const price = lot.current_price ?? lot.start_price;
          const room = lot.title.match(/помещ(?:ение|ения|\.)?\s*(?:№\s*)?\d+[\dа-яa-z/-]*/i)?.[0];
          return (
            <button type="button" key={lot.id} data-lot-id={lot.id}
              className={lot.id === selectedLotId ? "active" : ""}
              onClick={() => onSelect(lot.id)}>
              <span data-review={lot.review_status || "none"}>{index + 1}</span>
              <div>
                <strong title={lot.title}>{lot.title}</strong>
                <small>{[room, lot.address || `Лот №${lot.id}`].filter(Boolean).join(" · ")}</small>
              </div>
              <b>{price == null ? "—" : new Intl.NumberFormat("ru-RU", {
                style: "currency", currency: "RUB", maximumFractionDigits: 0,
              }).format(price)}</b>
            </button>
          );
        })}
      </div>
    </section>
  );
}

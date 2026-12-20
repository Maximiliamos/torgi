import type { MapLot } from "../../lib/api";

type Relation = "reference" | "same-event" | "repeat" | "series" | "separate" | "unknown";

const tokens = (s: string) => (s || "").toLowerCase().replace(/ё/g, "е")
  .replace(/^\(?(?:первичные|повторные) торги\)?[.,]?\s*/u, "")
  .replace(/\s+/gu, " ").trim();

function sameText(a: string, b: string) {
  const compact = (value: string) => tokens(value).replace(/(?<!\d)\s|\s(?!\d)/gu, "");
  const x = compact(a), y = compact(b);
  return x.length >= 55 && /\d/.test(x) && x === y;
}

function rights(lot: MapLot) {
  const text = tokens(lot.title + " " + lot.description);
  const fractions = [...new Set(text.match(/\d+\s*\/\s*\d+(?=\s*(?:дол|част))|(?:доля|собственность)\s+\d+\/\d+/gu) || [])].sort();
  return JSON.stringify([fractions, /прав[оае] аренды|договор[а]? аренды|в аренду/.test(text)]);
}

export function compareSales(a: MapLot, b: MapLot): Relation {
  const x = a.sale_evidence, y = b.sale_evidence;
  if (!x || !y || a.id === b.id || a.is_archived !== b.is_archived) return "unknown";
  const sameAsset = x.assets.length > 0 && x.assets.join("|") === y.assets.join("|");
  const conflict = x.assets.length && y.assets.length && !sameAsset;
  const sameDeadline = x.deadline && x.deadline === y.deadline;
  if (x.gis && x.gis === y.gis) return "reference";
  const procedure = x.procedure && x.procedure === y.procedure;
  if (procedure && x.lot_number && y.lot_number && x.lot_number !== y.lot_number) return "separate";
  if (conflict) return x.assets.some(c => y.assets.includes(c)) ? "unknown" : "separate";
  if (x.rad && y.rad && x.rad === y.rad && sameAsset) return "reference";
  // Catalogue cards can all link to the first RAD lot of a procedure.
  // Require the entire native lot description, including its cadastral ID.
  if (x.rad && y.rad && x.rad !== y.rad && sameDeadline) {
    const [native, mirror] = a.source === "lot-online.ru" ? [a, b] : [b, a];
    const body = tokens(native.description);
    return native.source === "lot-online.ru" && mirror.source === "torgi-russia.ru" &&
      sameAsset && x.assets.every(id => body.includes(id)) && body.length >= 80 &&
      tokens(mirror.description).includes(body) && Number(x.price) > 0 && Number(x.price) === Number(y.price)
      ? "same-event" : "unknown";
  }
  if (x.gis && y.gis) {
    if (!sameAsset || sameDeadline || x.gis.split("_")[0] === y.gis.split("_")[0]) return "separate";
  }
  // Catalogue entries can describe multiple GIS lots with identical terms.
  // Wait for the native lot link or the existing unique server lookup.
  if ([a.source, b.source].includes("bidexpert.ru") && [a.source, b.source].includes("torgi.gov.ru")
      && (!x.gis || !y.gis)) return "unknown";
  const priced = Number(x.price) > 0 && Number(y.price) > 0;
  const sameDescription = sameText(a.description, b.description);
  const sameTitle = sameText(a.title, b.title);
  const roundedCatalogue = [a.source, b.source].includes("bidexpert.ru") && sameAsset && sameDescription;
  const samePrice = priced && Math.abs(Math.round(Number(x.price) * 100) - Math.round(Number(y.price) * 100)) <= (roundedCatalogue ? 50 : 1);
  const compatible = rights(a) === rights(b);
  const prefix = tokens(a.description).slice(0, 120);
  const heading = (lot: MapLot) => tokens(lot.title).replace(/^лот\s*№\s*\d+[,.: -]+/u, "").slice(0, 70);
  const sharedHeading = heading(a).length === 70 && /\d/.test(heading(a)) && heading(a) === heading(b);
  const corresponding = sameDescription || sameTitle || sharedHeading || (prefix.length === 120 && /\d/.test(prefix) && tokens(b.description).startsWith(prefix));
  if (sameDescription && sameAsset && x.auction && x.auction === y.auction && sameDeadline &&
      a.source !== b.source && (a.etp_url === b.source_url && !!a.etp_url || b.etp_url === a.source_url && !!b.etp_url)) return "same-event";
  if (!x.deadline || !y.deadline) {
    return a.source !== b.source && sameAsset && sameDescription && samePrice && compatible ? "series" : "unknown";
  }
  const days = Math.abs(Date.parse(x.deadline + "Z") - Date.parse(y.deadline + "Z")) / 86400000;
  if (sameAsset && sameDescription && compatible && samePrice && days < 1 && a.source !== b.source) return "same-event";
  // An entire individually owned apartment can lack a cadastral number.
  // Never apply address-only history to shares or to different platforms.
  if (days >= 5 && sameDescription && samePrice && compatible && !x.assets.length && !y.assets.length &&
      x.procedure?.startsWith("cdtrf:") && y.procedure?.startsWith("cdtrf:") && !procedure &&
      a.source !== b.source && (!x.auction || x.auction !== y.auction) &&
      /площадью\s+\d+[.,]?\d*\s*кв\.\s*м.*адрес.*дом\s+\d+.*квартира\s+\d+.*вид собственности:\s*индивидуальная/u.test(tokens(a.description)) &&
      !/дол[яиею]|\d+\s*\/\s*\d+/u.test(tokens(a.description + " " + b.description))) return "repeat";
  if (days >= 5 && sameAsset && (sameDescription || sameTitle) && compatible) {
    // Separate rounds need independent sale dates, not a rescheduled clock.
    if (x.auction && x.auction === y.auction) return "unknown";
    if (a.source === b.source && a.external_id === b.external_id) return "reference";
    return "repeat";
  }
  if (!sameDeadline || a.source === b.source) return "unknown";
  if (procedure && sameAsset && samePrice && compatible &&
      (!x.auction || !y.auction || x.auction === y.auction)) return "same-event";
  const sameClock = x.auction && x.auction === y.auction;
  const mirror = [a.source, b.source].some(s => ["torgi-russia.ru", "fedresurs.ru", "bidexpert.ru", "lot-online.ru"].includes(s));
  if ((!mirror && !sameDescription) || (!sameAsset && !sameDescription)) return "unknown";
  const linked = [a, b].some(lot => {
    const native = lot === a ? b : a;
    if (lot.source !== "torgi-russia.ru" || !lot.etp_url || !native.source_url) return false;
    try {
      const link = new URL(lot.etp_url);
      return link.protocol === "https:" && link.host === new URL(native.source_url).host &&
        /\/(?:auctions|public-offers)\/view\/\d+\/?$|\/o(?:tpp|aof)\/\d+\/?$/.test(link.pathname);
    } catch { return false; }
  });
  if (sameAsset && samePrice && compatible && (corresponding || sameClock || linked)) return "same-event";
  if (sameDescription && samePrice && compatible) return "same-event";
  if (sameAsset && sameDescription && !priced && compatible) return "same-event";
  return "unknown";
}

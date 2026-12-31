# P0 document fallback evidence: AuctionCenter / Fabrikant (2026-12-31)

Base `459b32ba`; exact price-review IDs from `fields-lots.csv` (17:17 MSK audit). A bounded read-only database join at 17:40 MSK (approximately) found all 32 AuctionCenter and 13 Fabrikant source rows, all with absent initial price; **0 linked LotDocument, 0 LotDocumentVersion, 0 raw evidence/document/attachment keys** for these targets. The technical audit directories `facts26`, `facts27`, `recovery27`, `crawl30`, `source_samples`, `artifacts` were searched for these exact IDs in saved documents/HTML/text/JSON (bounded to files under 8 MB, no other directories). Only two matching HTML captures occurred; this is not proof no documents exist elsewhere.

## Source observations and fix

* AuctionCenter `101257943`: `facts26/a.html` (26 Dec), SHA-256 `0b1b45cfc8c7020da0b8682dda8c57a54e91fffbb1b64225f5aea00d64a3cffb`; general procedure page, `discover_lot_numbers` returned `()`. One document-like link was seen but not downloaded; no exact individual lot evidence. Do not attach a procedure price/document to a legacy alias.
* Fabrikant `WaTr0FXoYj6NAbPnaafm3w:AM5H4FEXPXlG2c8aVyR7zg`: `facts26/f.html` (26 Dec), SHA-256 `86b0e66ba03e5ccc36d3e30f31f4a70ec7b00b9e6433a29b244e941392999126`; exact stage tables (7), 04.12.2026 12:00 through 16.01.2027 12:00 Moscow; first/last prices 1,899,000 / 759,600 RUB. The current source status was paused; no top-level initial/current price existed. Before the change `public_offer_schedule` was absent. After the change all seven native stages are preserved, including deposits and clocks verified against hidden UNIX instants, and the exact case-sensitive lot URL and native lot panel data-lot-idc. Top-level prices, next price and auction time remain unset, stage-derived automatic pricing not authorized, status stays paused. The minimized fixture retains native stage labels, numbers, hidden inputs and prices; personal information and unrelated HTML omitted. One document-like link identified but not retrieved.

No production writes or provider requests. No missing-price record has been declared resolved. The following exact evidence is still needed for each target; for AuctionCenter obtain native individual lot index and lot-bound initial/current price and timing documentation plus independently evidenced historical identity before proposing any reconciliation; for Fabrikant obtain exact individual lot card/document with explicit sale-level price (not a stage price) or explicit evidence that the separate field is genuinely absent/applicable. A valid source price from an exact card may be captured in a later authorized, bounded verification.

| Source ID | Required evidence |
|---|---|
| [aukcioncenter.ru:101257943](https://aukcioncenter.ru/trade/view/purchase/general.html?id=101257943) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:101262951](https://aukcioncenter.ru/trade/view/purchase/general.html?id=101262951) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:101313658](https://aukcioncenter.ru/trade/view/purchase/general.html?id=101313658) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:101364928](https://aukcioncenter.ru/trade/view/purchase/general.html?id=101364928) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:101619056](https://aukcioncenter.ru/trade/view/purchase/general.html?id=101619056) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:101912887](https://aukcioncenter.ru/trade/view/purchase/general.html?id=101912887) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:102088738](https://aukcioncenter.ru/trade/view/purchase/general.html?id=102088738) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:102323961](https://aukcioncenter.ru/trade/view/purchase/general.html?id=102323961) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:102406550](https://aukcioncenter.ru/trade/view/purchase/general.html?id=102406550) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:102725739](https://aukcioncenter.ru/trade/view/purchase/general.html?id=102725739) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:102785193](https://aukcioncenter.ru/trade/view/purchase/general.html?id=102785193) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:102918822](https://aukcioncenter.ru/trade/view/purchase/general.html?id=102918822) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103012857](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103012857) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103013893](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103013893) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103422502](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103422502) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103466482](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103466482) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103469774](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103469774) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103507645](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103507645) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103529725](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103529725) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103532040](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103532040) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103537913](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103537913) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103537933](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103537933) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103539309](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103539309) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103541591](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103541591) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103541709](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103541709) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103544284](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103544284) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103550270](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103550270) | Exact individual lot index + source price/timing document |
| [aukcioncenter.ru:103550873](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103550873) | Exact individual lot index + price/document; parser error in audit |
| [aukcioncenter.ru:103551601](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103551601) | Exact individual lot index + price/document; parser error in audit |
| [aukcioncenter.ru:103556129](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103556129) | Exact individual lot index + price/document; parser error in audit |
| [aukcioncenter.ru:103556954](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103556954) | Exact individual lot index + price/document; parser error in audit |
| [aukcioncenter.ru:103556972](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103556972) | Exact individual lot index + price/document; parser error in audit |
| [fabrikant.ru:5uKdJDoCYg3z7oelH3ltYQ:qvcvawenf0zfkV28w_zxBg](https://www.fabrikant.ru/v2/trades/procedure/lot/view/5uKdJDoCYg3z7oelH3ltYQ/qvcvawenf0zfkV28w_zxBg) | Exact lot card + sale-level price/document |
| [fabrikant.ru:KpBfpeX7zBtK3XQNtUcjrg:dFJR7TF_a7bBVPb63A6N8Q](https://www.fabrikant.ru/v2/trades/procedure/lot/view/KpBfpeX7zBtK3XQNtUcjrg/dFJR7TF_a7bBVPb63A6N8Q) | Exact lot card + sale-level price/document |
| [fabrikant.ru:WOyNSLwZ98UVrvpssvnVbA:8KAlsfC2mWLRH9fufecWgQ](https://www.fabrikant.ru/v2/trades/procedure/lot/view/WOyNSLwZ98UVrvpssvnVbA/8KAlsfC2mWLRH9fufecWgQ) | Exact lot card + sale-level price/document |
| [fabrikant.ru:WaTr0FXoYj6NAbPnaafm3w:AM5H4FEXPXlG2c8aVyR7zg](https://www.fabrikant.ru/v2/trades/procedure/lot/view/WaTr0FXoYj6NAbPnaafm3w/AM5H4FEXPXlG2c8aVyR7zg) | Exact lot card + sale-level price/document |
| [fabrikant.ru:bhVeHvMxxb3BF0DAgilE1w:_4sHRHzY0IUAoMyLkFmK4w](https://www.fabrikant.ru/v2/trades/procedure/lot/view/bhVeHvMxxb3BF0DAgilE1w/_4sHRHzY0IUAoMyLkFmK4w) | Exact lot card + sale-level price/document |
| [fabrikant.ru:gIg0lnw7GgLx4PARVya6XQ:-li_y4zVCz0rFSbwKV06pQ](https://www.fabrikant.ru/v2/trades/procedure/lot/view/gIg0lnw7GgLx4PARVya6XQ/-li_y4zVCz0rFSbwKV06pQ) | Exact lot card + sale-level price/document |
| [fabrikant.ru:q6bwpjAOzlju2Aa3WK976Q:jI3CMi-TYJ-TxKoqFC2Tnw](https://www.fabrikant.ru/v2/trades/procedure/lot/view/q6bwpjAOzlju2Aa3WK976Q/jI3CMi-TYJ-TxKoqFC2Tnw) | Exact lot card + sale-level price/document |
| [fabrikant.ru:xD8NzY15adD3ohRXKi5oQg:J2KQcblDEEv_qblfmSZfig](https://www.fabrikant.ru/v2/trades/procedure/lot/view/xD8NzY15adD3ohRXKi5oQg/J2KQcblDEEv_qblfmSZfig) | Exact lot card + sale-level price/document |
| [fabrikant.ru:xD8NzY15adD3ohRXKi5oQg:K_Dv3PcnHVeHURHajUenTw](https://www.fabrikant.ru/v2/trades/procedure/lot/view/xD8NzY15adD3ohRXKi5oQg/K_Dv3PcnHVeHURHajUenTw) | Exact lot card + sale-level price/document |
| [fabrikant.ru:xD8NzY15adD3ohRXKi5oQg:YdJFiGjWyZ9uwMQr7YLieA](https://www.fabrikant.ru/v2/trades/procedure/lot/view/xD8NzY15adD3ohRXKi5oQg/YdJFiGjWyZ9uwMQr7YLieA) | Exact lot card + sale-level price/document |
| [fabrikant.ru:xD8NzY15adD3ohRXKi5oQg:eDuEwlQcoPD54wG0BxWKTQ](https://www.fabrikant.ru/v2/trades/procedure/lot/view/xD8NzY15adD3ohRXKi5oQg/eDuEwlQcoPD54wG0BxWKTQ) | Exact lot card + sale-level price/document |
| [fabrikant.ru:xD8NzY15adD3ohRXKi5oQg:kS6-vfhEdFJG5swTQH_xGA](https://www.fabrikant.ru/v2/trades/procedure/lot/view/xD8NzY15adD3ohRXKi5oQg/kS6-vfhEdFJG5swTQH_xGA) | Exact lot card + sale-level price/document |
| [fabrikant.ru:zJgMD32RyuCCl3XGB2DRuA:SwlqVsi1Olg0wpTkMWdvxQ](https://www.fabrikant.ru/v2/trades/procedure/lot/view/zJgMD32RyuCCl3XGB2DRuA/SwlqVsi1Olg0wpTkMWdvxQ) | Exact lot card + sale-level price/document |

# Exact date observations: SistemaTorg and Auction Center

Base: `b1ad20250d304538a1d84188756b57912e2f3a01`. Read-only public requests, no authentication or production writes.

| Source evidence | Base behavior | Candidate |
|---|---|---|
| [SistemaTorg catalogue page 1](https://sistematorg.com/tradelist.php) | Drops start/deadline even though labelled columns are present | Both timestamps present for 20/20 parsed procedures; scope by labelled columns, not by dates in descriptions |
| [SistemaTorg 68253](https://sistematorg.com/trade_view.php?trade_nid=68253) | Exact detail already reports all three dates | Dates preserved: 21 Dec 2026 10:00, 3 Feb 2027 19:00, 5 Feb 2027 12:00 Moscow |
| [SistemaTorg 68241](https://sistematorg.com/trade_view.php?trade_nid=68241) | Public offer with four exact lot periods | 21 Dec 2026 10:00 and 25 Jan 2027 10:00 Moscow; no separate auction |
| [SistemaTorg 68200](https://sistematorg.com/trade_view.php?trade_nid=68200) | Exact closed-auction detail already reports all three dates | Dates preserved: 23 Dec 2026 10:00, 8 Feb 2027 10:00, 9 Feb 2027 10:00 Moscow |
| [Auction Center 103570806:1](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103570806&lotNumber=1) | Exact inner lot returned no clocks; procedure page displays all three | 18 Dec 2026 10:00, 2 Feb 2027 10:00, 4 Feb 2027 **11:00** Moscow. **12:00** is the result time, never an auction fallback |
| [Auction Center 103570139:1](https://aukcioncenter.ru/trade/view/purchase/general.html?id=103570139&lotNumber=1) | Procedure page read only; exact inner request timed out, not retried | Public offer exposes application window and result time, not an auction. No exact joined live claim for this lot |

The exact date refresh path joins the Auction Center general table only after finding the expected individual lot. The requested URL, rendered referer and visible lot-grid initialization must agree on procedure and lot. A lot's own timetable prevails over shared bounds; malformed existing lot schedules and unidentified tables cannot be replaced with speculative dates. Dates in the register come only from the actual columns; descriptive prose is not used. Explicit midnight is valid; date-only entries are not converted to midnight.

The live Auction Center general records explicitly say «по Московскому времени» / «время мск». For canonical structured server-time fields the operator also [announced the transition to Moscow time from 15 November 2018](https://aukcioncenter.ru/messaging/forum/newspage.html?fullscreen=true&page=9). Manual prose is not used as a clock; explicit competing local or numeric UTC-offset evidence fails closed. SistemaTorg’s observed catalogue columns and date rows explicitly display «Время московское».

No Torgi Russia requests were made after the known automated access refusal. The previously saved exact lot 7241377 already supplies all three values on the base version; it is not representative of the no-date cohort. New owner-saved exact HTML for 7241279 (or another genuinely affected lot) is needed to distinguish absent dates from a provider shape we do not parse. No access guard was changed.

These are a bounded verification, not counts of corrected production rows.

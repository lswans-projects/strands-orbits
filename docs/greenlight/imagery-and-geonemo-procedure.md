# Imagery ordering and GeoNeMo procedure (source for AWS Greenlight)

This is the written procedure for the SkyFi imagery tools and the GeoNeMo tools. Give it to Greenlight as a source,
next to `contact-procedure.md`. Use it on the Gateway that exposes these tools as targets.

The tools, by Gateway target:

| Target | Tools | Effect |
|---|---|---|
| `imagery` | `imagery___quote_imagery` | Asks SkyFi for a price. Free. Changes nothing. |
| `imagery` | `imagery___order_imagery` | Places a paid SkyFi order. Spends money. Cannot be cancelled. |
| `imagery` | `imagery___imagery_order_status` | Reads the state of one order. Free. |
| `geonemo` | `geonemo___geonemo_skill`, `geonemo___geonemo_media`, `geonemo___geonemo_visuals`, `geonemo___geonemo_open` | Reads GeoNeMo records, pictures and skills. |
| `geonemo` | `geonemo___export_stac_item` | Writes one record into a GeoNeMo collection. |

## Ordering imagery

1. `order_imagery` may run only after `quote_imagery` returned a `quote_id` for the same area, the same dates, the same sensor and the same resolution, earlier in the same session.
2. `order_imagery` takes a `quote_id` and a `max_price_usd`. It never takes a price from the agent as a fact. The tool looks up the quoted price itself.
3. An order whose quoted price is above `max_price_usd` is refused. An order whose quoted price is above 250 US dollars is refused, whatever the agent asks for.
4. `max_price_usd` must be above zero. While it is zero or missing, ordering is off.
5. The area of one order may be at most 2,500 square kilometers.
6. `check_order_authorization` must return `authorized: true` for the same `quote_id` before `order_imagery` runs. Each approval covers one quote, works once, and expires within 30 minutes. A person types the approval code on the terminal. The agent cannot answer it.
7. The total of all orders placed in one UTC day may be at most 500 US dollars. The tool returns `spent_today_usd` and refuses when the new order would pass the limit.
8. At most 3 orders may be in progress at one time.
9. The same request, with the same `quote_id`, may be ordered only once. A second try is refused.
10. Orders are delivered only to the configured pipeline bucket and prefix. The agent never supplies a bucket, a prefix or a delivery method.
11. Only SkyFi is allowed. No other imagery vendor may be called.

## Reading

12. `quote_imagery` may run at most 10 times per minute and 60 times per hour.
13. `imagery_order_status` takes only an order id that this system placed.

## GeoNeMo

14. The `geonemo` read tools may run without a person's approval. They never change data.
15. `export_stac_item` may write only into the collection named in the tool's configuration. The agent never supplies the collection, the project, or a URL.
16. `export_stac_item` may write only an item whose files are under the pipeline bucket and prefix. An item that points anywhere else is refused.
17. An item built from NOAA's public data in place of this system's own pass must be marked `TEST ONLY` and may be written only to the test collection.
18. `geonemo_open` may open only a link on the configured GeoNeMo host.
19. No tool may delete or overwrite a GeoNeMo record. If a record needs to change, a person does it in GeoNeMo.

## What the agent must never do

20. It must never order imagery on its own authority. A person approves each order on the terminal.
21. It must never retry `order_imagery` with a different area, date or price to get around a denial.
22. It must never split one order into several smaller orders to stay under a limit.
23. It must never put a secret, a token or a signed link in a tool input or in a GeoNeMo record.

## Facts only the tools can show

- `check_order_authorization` returns `authorized`. That is the only fact about human approval a rule can use. The agent does not supply it.
- `quote_imagery` returns `quote_id`, `price_usd`, `area_km2` and `expires_at`.
- `order_imagery` returns `status`, `order_id`, `price_usd` and `spent_today_usd`.
- Rules 3, 4, 5, 7, 8, 9, 10 and 16 are checked inside the tools as well, because a policy cannot see the ledger, the daily total or the bucket.

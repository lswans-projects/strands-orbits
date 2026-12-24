# Guidelines: third-party tasking

AWS Ground Station books antenna time for a satellite you operate. It cannot order pictures from someone else's satellite.
To photograph a chosen place you call an imagery vendor's own tasking API (Planet, Vantor, SkyFi and others). See
[SATELLITE_VENDORS.md](SATELLITE_VENDORS.md) for what each offers and what has not been checked.

strands-orbits ships the **contract and the safety desk**. SkyFi is the one vendor included
(`src/strands_orbits/skyfi.py`). Any other vendor is a plug-in you write and own.

## SkyFi

SkyFi's MCP server is [https://mcp.skyfi.com/mcp](https://mcp.skyfi.com/mcp). Sign in there once and put the access
token in `ORBITS_SKYFI_TOKEN`, or run `strands-orbits skyfi login` and sign in in the browser. The bucket defaults to `ORBITS_PIPELINE_BUCKET`. The prefix defaults to
`<ORBITS_PIPELINE_OUTPUT_PREFIX>skyfi/`. The chat tools are `skyfi_quote`, `skyfi_order` and `skyfi_order_status`.

```
export ORBITS_SKYFI_TOKEN="$(cat $HOME/.config/strands-orbits/skyfi-token)"
export ORBITS_SKYFI_BUCKET="<pipeline-data-bucket>"
export ORBITS_SKYFI_PREFIX="managed-demod/workshop-pipeline/skyfi/"
export ORBITS_IMAGERY_MAX_USD=250
strands-orbits mcp tasking --http 8765
```

`quote_imagery` calls `skyfi_validate_tasking_order` and does not charge. `order_imagery` calls
`skyfi_place_tasking_order` only after the typed code. Delivery is `S3_SERVICE_ACCOUNT`: SkyFi writes with its own
identity, into `s3://<bucket>/<prefix><order-key>/`. The STAC item is written to `item_stac.json` in that folder, which
`export_stac_item` registers in GeoNeMo. Allow SkyFi's identity `s3:PutObject` on the prefix. SkyFi has no cancel tool.

The token file is mode 0600. Create it empty, then paste the token in your own editor:

```
install -m 600 /dev/null $HOME/.config/strands-orbits/skyfi-token
```

## The flow

```
quote_imagery  ->  (you read the price)  ->  order_imagery  ->  imagery_order_status  ->  delivered to your S3
                                                  |                                          |
                                      a person types a code                  orchestration: list_products
                                                                              geoprocessing: export_stac_item
```

A delivered image is an ordinary file. It joins the GeoNeMo pipeline at the register step, the same way a VIIRS pass does.
It never uses the Ground Station contact flow.

## What the desk enforces for every vendor

| Rule | How |
|---|---|
| Free until you say so | orders are refused until `ORBITS_IMAGERY_MAX_USD` is above zero |
| A quote first, and a cap | an order whose quote is above the cap is refused before anyone is asked |
| A person approves | a code typed on the terminal; the model cannot answer it |
| No double orders | the request has a stable key; a request already in the ledger is refused, and the key goes to the vendor |
| Area limit | `ORBITS_IMAGERY_MAX_KM2`, default 2,500 km2 |
| Everything is recorded | quotes, orders, denials and cancels go to the ledger |

## Write a plug-in

Implement four methods and a `name`. Raise `ImageryError` for anything the vendor refuses.

```python
# my_vendor.py
import os
from strands_orbits.imagery import ImageryError, ImageryProvider, ImageryRequest, Order, Quote


class MyVendor:
    name = "myvendor"

    def __init__(self) -> None:
        self._key = os.environ["MYVENDOR_API_KEY"]  # read from the environment; never take it as a tool argument

    def quote(self, request: ImageryRequest) -> Quote: ...

    def order(self, request: ImageryRequest, quote: Quote, idempotency_key: str) -> Order:
        # Send idempotency_key to the vendor if its API takes one. Return the vendor's order id.
        ...

    def status(self, order_id: str) -> Order: ...

    def cancel(self, order_id: str) -> Order: ...


def make() -> ImageryProvider:
    return MyVendor()
```

Turn it on, with a cap you choose:

```
export ORBITS_IMAGERY_PROVIDERS="my_vendor:make"
export ORBITS_IMAGERY_MAX_USD=250
export ORBITS_IMAGERY_MAX_KM2=500
strands-orbits mcp tasking --http 8765
```

The plug-in is trusted code that runs as you, like a launch director file. Name only modules you have read.

## Checklist for a plug-in

1. **Keys.** Read them from the environment or a secrets service. Never accept one as a tool argument, never print one, never
   put one in an error message.
2. **Network.** Call one vendor host over HTTPS. Do not follow redirects to other hosts. Set timeouts. Cap response size.
3. **Responses are data.** Parse them defensively. Do not run, import or trust anything in them. A price you cannot parse as a
   finite number is a refusal.
4. **Money.** `quote` must not order. `order` must use the quote it was given and refuse if the vendor's price now differs.
   Return the vendor's real order id. Never retry an order by yourself.
5. **Idempotency.** Pass `idempotency_key` to the vendor when it supports one. If it does not, say so in your docs.
6. **Delivery.** Prefer delivery to an S3 bucket you own. Put the location in `Order.delivery` as `{"s3_uri": "s3://..."}`.
7. **Terms.** Check the licence. Many commercial images may not be shared or used to train models. Write the terms in your docs.
8. **Status words.** Map the vendor's states to short words: `queued`, `tasked`, `collected`, `delivered`, `failed`, `cancelled`.
9. **Tests.** Test with a fake HTTP server. Never put a live key or a live order in a test.

## Notes per vendor (from public docs, not tested here)

| Vendor | API | Things to check before you write the plug-in |
|---|---|---|
| Planet Labs | [Tasking API](https://docs.planet.com/develop/apis/tasking/) | Which satellites your contract covers. Flexible versus assured tasking. Delivery to your cloud |
| Vantor (Maxar) | [WorldView 2D Tasking API](https://developers.maxar.com/docs/tasking/guides/tasking-guide), radar tasking | Resellers and direct accounts differ. Off-nadir limits. Delivery options |
| SkyFi | [SkyFi API](https://skyfi.com/en/api) | One account reaches many providers. Prices vary by provider. Provider counts differ across its pages |

None of them was found to connect to AWS Ground Station. Prices, minimum areas and licence terms were not checked.

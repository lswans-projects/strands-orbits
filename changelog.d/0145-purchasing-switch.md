# Purchasing switch and price warning

- New `strands-orbits purchasing on|off|status`. Nothing that costs money runs while the switch is off. It is off by default and turns itself off after at most four hours.
- Reserving a contact and ordering imagery check the switch before anyone is asked, and again at the moment of purchase. A purchase with no known price is refused.
- Ground Station contacts take their price from `ORBITS_GS_RATE_USD_PER_MIN` (or `ContactRateUsdPerMinute` for the gateway). The approval prompt starts its cost line with `COST WARNING` and the price.
- Greenlight sees the switch through the grants table item `purchasing-enabled`. `check_authorization` returns `purchasing_enabled` and `price_usd`. `reserve_contact` returns `price_usd`.
- New `purchasing` agent skill. New rules 29 to 36 in the proposed Greenlight policy.

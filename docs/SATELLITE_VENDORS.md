# Satellite imagery vendors and AWS Ground Station

Checked 2026-12-21. Sources are search results and vendor documentation summaries, not full reads of each vendor's terms.
Prices, order terms and delivery options were not checked.

## Short answer

AWS Ground Station books antenna time for a satellite **you operate** (onboarded to your account). It does not task someone
else's imager. To get new pictures of a chosen place, order from an imagery vendor's own tasking service.

| Company | Takes tasking orders | Through AWS Ground Station |
|---|---|---|
| Planet Labs | Yes, [Tasking API](https://docs.planet.com/develop/apis/tasking/) (Pelican and SkySat, by contract). Flexible tasking and assured tasking. | Not found |
| Vantor (formerly Maxar) | Yes, [WorldView 2D Tasking API](https://developers.maxar.com/docs/tasking/guides/tasking-guide) and [WorldView radar tasking](https://developers.maxar.com/docs/tasking/guides/radar-guide) | Not found |
| SkyFi | Yes. strands-orbits calls [SkyFi MCP](https://mcp.skyfi.com/mcp): validate, then order into your pipeline bucket | Not found |

"Not found" means no sign of a Ground Station link in the pages checked. It is not proof that none exists.

## How an order works

1. Send an area of interest and a time window to the vendor's API.
2. The vendor's satellites and ground network collect it.
3. The vendor delivers the image to you (download, or to your cloud storage).

AWS Ground Station is not a step a customer touches.

## What AWS Ground Station is for

- Commercial imagers such as Capella Space and Satellogic use it as their own antenna network.
- You can command and receive data only from a satellite onboarded to your account.
- Onboarding is manual: a questionnaire, then AWS applies for radio licences at each site you plan to use.
  See [Onboard satellite](https://docs.aws.amazon.com/ground-station/latest/ug/getting-started.step1.html).
- Ground-station-as-a-service partners (for example KSAT, Skynopy) add antenna locations for operators.

## Free and public data on AWS

- [Vantor Open Data Program](https://aws.amazon.com/marketplace/pp/prodview-zlvr7xpcpgv6g): pre and post event high-resolution
  imagery for emergencies. Archive only, no tasking.
- NOAA public data, including VIIRS from JPSS-1 / NOAA-20, which strands-orbits receives through Ground Station.

## JPSS-1 (NOAA-20) is not taskable

VIIRS scans all the time on a fixed orbit. It is a radiometer, not a camera. You choose when and where you listen
(a pass over a station), not where it looks. About 375 m best pixel size, about 3,000 km swath, twice a day for any place.

## How a delivered image reaches GeoNeMo

A tasked image arrives as an ordinary file. It joins the GeoNeMo pipeline at the register step, the same way a VIIRS
GeoTIFF does. It does not use the Ground Station contact flow.

## Open questions

- Whether Planet or Vantor use AWS Ground Station for their own satellites.
- Order prices, minimum areas, delivery to Amazon S3, and licence terms for each vendor.
- Which vendors can be ordered through AWS Marketplace rather than their own site.
- SkyFi's provider counts differ between its own pages (50+, 300+). Treat them as rough.

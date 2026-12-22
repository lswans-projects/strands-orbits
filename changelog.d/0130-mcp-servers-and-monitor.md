### Added

- Three MCP servers, run with `strands-orbits mcp tasking|geoprocessing|orchestration` (stdio, or `--http PORT` on 127.0.0.1). **tasking**: AWS Ground Station planning, reservation, status and cancel (plus authorize and check with the Greenlight guard), and third-party imagery tools (`quote_imagery`, `order_imagery`, ...). **geoprocessing**: `geonemo_status`, `geonemo_search`, `geonemo_get_record`, `geonemo_list_layers`, `export_stac_item`, `export_record` and `highway_buffer`. It calls a GeoNeMo you already run over HTTP and never installs or imports GeoNeMo. **orchestration**: `check_contact_complete`, `start_processing`, `check_processing`, `list_products`, `run_ledger` and the monitor tools. Every tool is annotated read, write or spends-money.
- `strands_orbits.imagery`: the contract for third-party imagery vendors and a desk that keeps them safe. Orders are off until `ORBITS_IMAGERY_MAX_USD` is set, need a quote under the cap and a code typed on the terminal, and never repeat. No vendor code ships. See `docs/third-party-tasking.md`.
- The `monitor_downlink` skill and `strands-orbits monitor install|run|list|cancel`. Cron entries timed 5 minutes before the contact starts and 5 and 20 minutes after it ends check that data landed, start a stopped receiver, and start the GeoNeMo pipeline only if a person allowed it for that contact. `strands-orbits skill list|show|install` copies the skill to an agent's skills folder. See `docs/monitor-downlink.md`.
- A local run ledger (`~/.local/state/strands-orbits/ledger.jsonl`) of exports, orders, processing starts and monitor checks.

### Security

- Starting processing runs once per contact, only for a finished contact with captured data, and needs approval (or an approval given for that contact when the monitor was installed). The monitor's agent cannot reserve, cancel, order or schedule.
- The GeoNeMo URL must be loopback. Exports read only from named S3 buckets or plain files in the working folder.

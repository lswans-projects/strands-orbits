# The three MCP servers

strands-orbits ships its tools as three separate MCP servers. Each runs as its own process, so an agent, an editor or a
policy can allow one and not another. All three start with nothing configured: a tool that needs AWS or GeoNeMo answers
`{"status": "unavailable", "reason": ...}` and says what to set.

| Server | Job | Needs |
|---|---|---|
| `tasking` | Ask for data from a satellite. AWS Ground Station passes, and third-party imagery vendors. | live tasking switched on, AWS credentials |
| `geoprocessing` | Work with geospatial data and send it to a GeoNeMo you already run. | a GeoNeMo URL (loopback) |
| `orchestration` | Move data between them, one stage per tool, and watch the downlink. | AWS credentials and the pipeline settings |

GeoNeMo itself is never installed or imported. The geoprocessing server only calls its HTTP API, so you can use the rest of
strands-orbits with no GeoNeMo on the machine.

```
strands-orbits mcp tasking                 # stdio, for a client that starts the server
strands-orbits mcp geoprocessing --http 8765     # HTTP on 127.0.0.1:8765, for a client that connects
strands-orbits mcp orchestration
```

HTTP serving binds to `127.0.0.1` only.

## Connect a client

```json
{
  "mcpServers": {
    "orbits-tasking": { "command": "strands-orbits", "args": ["mcp", "tasking"] },
    "orbits-geoprocessing": { "command": "strands-orbits", "args": ["mcp", "geoprocessing"] },
    "orbits-orchestration": { "command": "strands-orbits", "args": ["mcp", "orchestration"] }
  }
}
```

Reservations, imagery orders and processing starts wait for you to type a code on a terminal. A server that an editor
starts has no terminal, so those calls are denied (they fail closed). To approve, run the server yourself in a terminal
with `--http PORT` and connect the client to `http://127.0.0.1:PORT/mcp`. The prompt then appears in that terminal.

## Tools

### tasking

| Tool | Does | Marked |
|---|---|---|
| `tasking_describe` | stations, caps, whether a reservation needs approval | read |
| `plan_passes` | real Ground Station windows that should see a box | read |
| `reserve_pass` | reserve one planned pass. A person types a code first | spends money |
| `pass_status` | contact state, pipeline run, GeoNeMo record | read |
| `cancel_pass` | cancel a contact this system reserved | write |
| `authorize_pass`, `check_authorization` | only with the Greenlight guard on: approval is a separate step | write, read |
| `list_imagery_providers`, `quote_imagery`, `imagery_order_status` | third-party vendors | read |
| `order_imagery` | order new imagery. Off until a spending cap is set. A person types a code first | spends money |
| `cancel_imagery_order` | ask the vendor to cancel | write |

Downlink only: nothing here can send a command to a satellite. Third-party vendors: see
[third-party-tasking.md](third-party-tasking.md).

### geoprocessing

| Tool | Does | Marked |
|---|---|---|
| `geonemo_status` | is a GeoNeMo reachable, which collections | read |
| `geonemo_search`, `geonemo_get_record`, `geonemo_list_layers` | read the catalog | read |
| `geonemo_inspect`, `geonemo_preview`, `geonemo_window` | describe a picture, or save a preview or a window | read |
| `export_stac_item` | add one pass to GeoNeMo from its STAC item (S3 in an allowed bucket, or a file in the working folder) | write, safe to repeat |
| `export_record` | add one record: id, text, optional geometry and metadata | write, safe to repeat |

### Open-ended geospatial requests

This server does not run buffers, joins, raster math or other analysis. Ask a GeoNeMo agent. GeoNeMo can do this when its
agent has the right tool or skill. A buffer is a normal Shapely operation, but GeoNeMo's stock tools are catalog, layers,
GKB and retrieval, not a general geoprocessing tool. For a request like the one below, add a small tool family or a
skill to GeoNeMo (see `docs/extend/mcp-tool-family.md` in the GeoNeMo checkout), then prompt its agent:

> Reserve the best Ohio pass tomorrow. After the GeoTIFF is registered, create a 1 km Euclidean buffer around the
> main highways in the pass, using OpenStreetMap data with ODbL attribution, and add it to the map.

That keeps the analysis in GeoNeMo, where the data and the user's question are. strands-orbits does not ship a
hard-coded highway tool.

Settings: `ORBITS_GEONEMO_URL` (loopback only), `ORBITS_GEONEMO_TOKEN` (default `local`, the development stack accepts any),
`ORBITS_EXPORT_BUCKETS` (comma list; `ORBITS_PIPELINE_BUCKET` is allowed too).

### orchestration

The pipeline, one stage per tool, so each hand-off can be watched, approved or blocked:

```
check_contact_complete -> start_processing -> check_processing -> list_products -> (geoprocessing) export_stac_item
```

| Tool | Does | Marked |
|---|---|---|
| `orchestration_describe` | settings in use and which are missing | read |
| `check_contact_complete` | did the contact finish, did data land in the capture folder | read |
| `start_processing` | start the run for one finished contact. Once per contact. Needs approval | spends money |
| `check_processing` | running, succeeded, failed, or not started | read |
| `list_products` | what each run wrote: the STAC item and the science GeoTIFFs | read |
| `run_ledger` | what the servers did, newest last | read |
| `schedule_monitor`, `list_monitors`, `cancel_monitor`, `monitor_check` | watch the downlink. See [monitor-downlink.md](monitor-downlink.md) | write, read |

`start_processing` refuses a contact that is not `COMPLETED` or that has no captured data, and never starts a second run for a
contact that has one running or finished.

Settings: `ORBITS_PIPELINE_BUCKET`, `ORBITS_PIPELINE_CAPTURE_PREFIX`, `ORBITS_PIPELINE_OUTPUT_PREFIX`,
`ORBITS_GS_PIPELINE_STATE_MACHINE_ARN`, `ORBITS_PIPELINE_PHASE3` (`nodd`, `cspp` or `none`), `ORBITS_GS_RECEIVER_INSTANCE_ID`,
`ORBITS_PIPELINE_MIN_CAPTURE_BYTES` (default 1,000,000).

## Why separate servers

- **Policy.** Allow geoprocessing and orchestration reads for an analyst. Keep tasking, which spends money, for a person.
- **Greenlight.** Each paid hand-off is a tool call, so a policy can say "start processing only after the contact completed"
  (see [greenlight-setup.md](greenlight-setup.md)). The tool annotations say which tools read, write or spend.
- **Install size.** Nothing here needs GeoNeMo, a GPU or a database.

## Safety rules all three follow

- A refusal is a result, not a crash.
- Anything that spends money waits for a code you type on a terminal. The model cannot answer it.
- The same request never spends twice: reservations are keyed, imagery orders are keyed, processing runs are checked.
- Every export, order and processing start is written to the ledger (`~/.local/state/strands-orbits/ledger.jsonl`).

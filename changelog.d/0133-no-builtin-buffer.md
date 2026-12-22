### Removed

- The built-in highway-buffer feature and its `geo` extra. `strands-orbits setup` no longer offers "Highway buffers", and the geoprocessing MCP server no longer exposes `highway_buffer`. Open-ended geospatial work (a highway buffer, a join, raster math) belongs in a GeoNeMo agent with the right tool or skill, not in a hard-coded tool here. `docs/mcp-servers.md` has a prompt example and the extension path. The launch-director template now points geospatial analysis at GeoNeMo tools when they are connected.

### Changed

- `strands-orbits` no longer installs or imports Shapely or pyproj. A saved `geo` feature in an old `features.toml` is ignored.

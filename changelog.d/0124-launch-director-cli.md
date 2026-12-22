### Added

- `strands-orbits chat --launch-director agent.py --msg "..."`: one command that loads a user-written launch-director file and sends it one request. Also `strands-orbits plan --region=W,S,E,N` (read-only) and `strands-orbits init-director agent.py` (writes a starter file). `orbits-chat` still works.
- `strands_orbits.highways`: a Euclidean buffer (default about 1 km) around OpenStreetMap motorways and trunk roads, built in the local UTM plane and saved as GeoJSON with ODbL attribution. Needs the `geo` extra. Optional publish to a loopback GeoNeMo.

### Security

- The launch-director file is trusted Python and runs with your rights. The terminal approval code protects against model actions, not against code you wrote. A director cannot replace the `orbits_ground_station` tool or the base safety prompt.

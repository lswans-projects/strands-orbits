### Added

- `strands_orbits.groundstation`: plan real AWS Ground Station windows over a region, reserve one after a person types a one-time code on the terminal, schedule the receiver start and stop, and follow the contact, the pipeline run and the GeoNeMo record. Off unless `ORBITS_GS_LIVE=true`.
- Contact windows come from `ListContacts` (an external source, D45). Region coverage is a model estimate from the SGP4 backend and a nominal swath; it names the model, the TLE age and the error range.
- `templates/ground-station-tasking.yaml` (scoped operator policy, scheduler role, schedule group) and the `orbits-chat` terminal chat.

### Security

- Refuse any mission profile with an uplink path or an unreviewed config type. Allow only reviewed public-broadcast satellites (NORAD 43013). Cap contact length and pending contacts, and roll a reservation back if its setup fails.
- Keep `ORBITS_GROUND_STATION_MODE=sim`: the simulation config still refuses a live mode.

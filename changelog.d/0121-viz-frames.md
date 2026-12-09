### Added

- `strands_orbits.viz`: render-frame data for a 2D map and orbit canvas, built from `Simulation.observe`.
- Each frame carries the ECI position, a WGS84 sub-satellite point, and the model, TLE age and error range from `PositionEstimate`.
- Ground track and `find_passes` markers; frame count capped at 5000; JSON output refuses NaN.

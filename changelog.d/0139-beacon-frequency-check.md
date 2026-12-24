# Beacon frequency deconfliction in the simulator

- Satellites in a simulation can carry a beacon frequency (`beacon_frequency_hz`).
- Commands and actions are denied while two satellites share a frequency, or a frequency has more than two
  records in the reference database. They resume once the discrepancy is fixed. `hold` is always allowed.
- The check runs in `Simulation.act` and in `CommandGate.submit`, and denials are logged in `safety_log`.

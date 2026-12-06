# Strands agent tools

- Added `Simulation.tool`, `Satellite.tool`, and `CommandGate.tool` using the Strands tool decorator.
- Simulation and satellite tools expose only describe, observe, plan, and pass search.
- The gate tool submits through the existing command gate and accepts human-signed approval JSON. It does not expose approval, e-stop clearance, or direct service access.
- Added tool metadata, direct invocation, and Strands stream tests.

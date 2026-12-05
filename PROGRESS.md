# Strands Orbits progress

## Cycle 1 — 2026-12-05

### Phase 0: scaffold and baseline

- Read `DECISIONS.md`, `evals/attack-evals.md`, and the aerospace review rules.
- Baseline before edits: no tests existed (`Ran 0 tests`, exit 5).
- Wrote `tests/test_package.py` before the package code and saw it fail with `ModuleNotFoundError`.
- Added Python 3.12 `src` layout, Hatch/uv packaging, Apache-2.0 license, CI, changelog fragment rules, README honesty limits, and `QUESTIONS.md`.
- `bsk==2.12.2` installed in a scratch Python 3.12 environment. `import bsk` fails, but `import Basilisk` works and `SimulationBaseClass.SimBaseClass()` ran. Scratch path: `/tmp/strands-orbits-bsk.38eZnt`.
- `uv pip install --dry-run -e ".[all,dev]"`: passed; all extras and the editable package resolve.
- `hatch run lint` and `hatch run test`: passed (2 tests).
- Local commit `43efd20`, no push.

### Phase 1: simulation interfaces and backends

- Ran the phase baseline first: 2 tests passed.
- Wrote phase 1 and F1-F4 tests first, then saw collection fail on the missing interface.
- Added `Simulation`, `Satellite`, `Policy`, `Observation`, `Action`, `TLE`, and a backend registry.
- Added sgp4 (`TEME`) and Skyfield (`GCRS`) backends. Skyfield uses built-in leap-second data and no network download.
- Added optional Basilisk point-mass backend behind `ORBITS_ENABLE_BASILISK`. It supports forward and backward propagation.
- Every position answer carries model name, TLE epoch, TLE age, frame, and a demo error range. Stale TLEs fail closed for both observe and plan.
- Added cross-model anomaly reports and elevation-masked pass search. Coarse steps are reported and refined so short passes are not dropped.
- SGP4-to-GCRS position and velocity match Skyfield exactly in the check script.
- F1-F4 acceptance tests pass. Full suite: 18 tests passed. `hatch run lint` passed (ruff, format, mypy).
- Independent Orekit comparison is pending: no JVM in this environment. Recorded in `QUESTIONS.md`; do not treat Skyfield agreement as independent truth.

### Next

- Phase 2: feed hook and strict TLE/OMM parser, source registry, no redirects, private-address blocking, address pinning. Evals A1-A5 and B1-B3.
- All other attack evals remain pending. No release claim is allowed.

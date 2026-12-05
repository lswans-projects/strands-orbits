# Strands Orbits progress

## Cycle 1 — 2026-12-05

### Phase 0: scaffold and baseline

- Read `DECISIONS.md`, `evals/attack-evals.md`, and the aerospace review rules.
- Baseline before edits: no tests existed (`Ran 0 tests`, exit 5).
- Wrote `tests/test_package.py` before the package code and saw it fail with `ModuleNotFoundError`.
- Added Python 3.12 `src` layout, Hatch/uv packaging, Apache-2.0 license, CI, changelog fragment rules, README honesty limits, and `QUESTIONS.md`.
- `bsk==2.12.2` installed in a scratch Python 3.12 environment. `import bsk` fails, but `import Basilisk` works and `SimulationBaseClass.SimBaseClass()` ran. Scratch path: `/tmp/strands-orbits-bsk.38eZnt`.
- `uv pip install --dry-run -e ".[all,dev]"`: passed; all extras and the editable package resolve.
- `hatch run lint`: passed (`ruff check`, `ruff format --check`, `mypy`).
- `hatch run test`: passed (2 tests).
- Local git commit only, no push.

### Next

- Start phase 1 only after phase 0 is recorded: `Simulation`, `Satellite`, and `Policy` interfaces, with sgp4 and Skyfield behind the common backend interface.
- Keep Basilisk optional until the same interface and F3 eval are built.
- All 37 attack evals remain pending. No release claim is allowed.

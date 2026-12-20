### Added

- First-run feature wizard. The first command you run in a terminal (or a bare `strands-orbits`) asks which optional features to turn on, once. It never asks in scripts, pipes or CI, or for `--json` output; `ORBITS_NO_PROMPT=1` switches it off. A bare `strands-orbits` shows help when it cannot ask.

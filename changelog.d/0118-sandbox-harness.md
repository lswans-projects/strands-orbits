### Added

- T4 local evaluation sandbox (`strands_orbits.sandbox`): runs a scripted fake or an importable agent against a fresh `Simulation` and `CommandGate`, a pinned simulation clock, deny-all `EgressGuard`, blocked sockets, scrubbed env, temp dir and timeout, and records every tool call to a hash-chained JSONL transcript.
- Refuses to run while `AWS_*` variables are set unless `allow_env` / `--allow-env` is passed (owner decision Q8).
- Default mode is a subprocess with `resource` limits (Linux only); `thread` mode runs in-process.
- Not Strands Box and not an isolation boundary.

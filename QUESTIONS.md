# Open questions and safe defaults

These items need an owner or operator decision. The defaults below let the demo move without presenting a guess as a settled mission rule. Each implementation must stay behind its named config flag.

| OPEN item | Best default for this demo | Config flag |
|---|---|---|
| Always-banned commands (D27) | Enforce the starting list in `evals/attack-evals.md`. A file can add names but cannot remove defaults. | `ORBITS_BANNED_COMMANDS_FILE` |
| Keep-out source terms (D28) | Use operator-provided local volumes only. External source names fail closed. | `ORBITS_KEEPOUT_SOURCES=operator` |
| TLE age limit (D37) | Refuse planning when a TLE is over 24 hours old. | `ORBITS_MAX_TLE_AGE_HOURS` |
| Anomaly threshold (D38) | Raise an anomaly above a 10 km model difference. This is a test default, not a flight limit. | `ORBITS_ANOMALY_THRESHOLD_KM` |
| Revocation time (D21) | Deny on the next call when the cached claim is over 60 seconds old. | `ORBITS_REVOCATION_MAX_SECONDS` |
| ITAR-adjacent model endpoint (D19) | No endpoint configured. ITAR model calls stay disabled. Setting the flag raises `ConfigError`. | `ORBITS_ITAR_MODEL_ENDPOINT` |
| Greenlight integration (D26) | A local process hook kills an owned process and logs decisions. No AgentCore Gateway, Strands Box, or MCP integration is claimed. Tool denial remains mandatory. | `ORBITS_GREENLIGHT_MODE=process` |
| Ground Station delivery versus demodulation (D48) | A native downlink-only CloudFormation template is lint-tested in `templates/ground-station-contact.yaml`. No demodulation, uplink, or recording here. Simulated contact windows must be marked `verified` before use; the simulator does not prove external verification. A separate opt-in module (`groundstation.py`, `templates/ground-station-tasking.yaml`) takes verified windows from AWS `ListContacts`, reserves downlink-only contacts after a human approves, and leaves demodulation to AWS managed demodulation plus an external receiver. | `ORBITS_GROUND_STATION_MODE=sim`, `ORBITS_GS_LIVE` |
| Aurora masking (D11) | Views plus column grants are implemented and pass local PostgreSQL tests. The agent role has no base-table read. Aurora-specific behavior still needs a branch test. | `ORBITS_AURORA_MASKING=views` |
| Aurora branch verification (D15) | A native Aurora Serverless v2 template is lint-tested in `templates/aurora-serverless.yaml`, but no AWS account was touched. Run `docs/aurora-branch.md` on a disposable branch with `SecondsUntilAutoPause=86400` (24 hours). | `ORBITS_TEST_POSTGRES_DSN` |
| Basilisk install (section 3) | `bsk==2.12.2` installed and ran on 2026-12-05. The import name is `Basilisk`. The backend now shares the common interface and passes F3. Keep it optional and disabled by default. | `ORBITS_ENABLE_BASILISK=false` |
| Strands Evals mapping (D50) | Mapped to Strands Evals 1.x in `evals/strands_adapter.py` with deterministic `Equals` checks. No LLM judge or AWS credentials are used. | `evals` extra |
| Orekit reference check (D40) | No JVM is installed in this build environment. The SGP4-to-GCRS conversion matches Skyfield, but an independent Orekit comparison remains pending. | `ORBITS_OREKIT_REFERENCE_FILE` |

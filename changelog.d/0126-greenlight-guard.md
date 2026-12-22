### Added

- Optional Greenlight guard (off by default; `strands-orbits setup --enable greenlight`). When on, the agent reserves contacts only through an AgentCore Gateway. A Lambda that alone holds `groundstation:ReserveContact` books a contact only for a window a person approved on the terminal, once. New: `grants.py`, `gateway_lambda.py`, `gateway_client.py`, `templates/greenlight-gateway.yaml`, `strands-orbits greenlight package|target-config`, `docs/greenlight-setup.md` and the procedure Greenlight learns from.
- `ContactTasker.authorize` asks the person and books nothing. `ContactTasker.candidate` returns a planned candidate.

### Security

- With the guard on but not set up, the agent refuses to start. It never falls back to a direct reserve. The agent role is explicitly denied reserve, cancel and writing grants.

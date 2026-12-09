### Security

- Remove the `live` argument from the `orbits_command_gate` agent tool.
- `command_gate_tool` takes an optional `IdentityService`; with it, submit needs a valid token and `requested_by` is the token subject.
- Deny a submit whose approver is the requester.
- Deny every submit when `ORBITS_REQUIRE_IDENTITY` is on and no identity service is given. Off by default for the demo.

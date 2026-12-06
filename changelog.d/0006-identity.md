### Added

- HMAC demo token signer, identity verifier, revocation store, and identity-bound data tools.
- US-person claim check on every data-tool call, with revocation checked on every call.
- `ORBITS_REVOCATION_MAX_SECONDS` config, default 60 seconds.
- Acceptance tests for D1-D4.

### Security

- Tokens must carry `us_person: true`; expired, malformed, and revoked tokens are denied.
- A caller-supplied `user_id` cannot replace the token subject. `act_as` for another user is denied.
- The HMAC signer is a demo only. A real deployment must use a vetted IdP and real US-person verification.

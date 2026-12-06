# IMDS token codec hardening

- Return `IMDSv2Required` when a token response is not valid UTF-8.
- Keep malformed metadata responses on the fail-closed path.
- Add the regression to the B5 attack-eval mapping.

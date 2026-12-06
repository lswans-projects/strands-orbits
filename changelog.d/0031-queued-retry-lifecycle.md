# Queued retry lifecycle

- Clear stale gate state when a queued command is denied or expires.
- Let a fresh human approval retry a link-lost command with the same ID.
- Clear held results on link changes and explicit queue expiry.
- Add the retry regression to the E6 attack-eval mapping.

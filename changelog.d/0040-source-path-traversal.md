# Source path traversal rejection

- Reject dot segments and backslashes in registered feed URL paths.
- Check decoded paths so percent-encoded traversal cannot bypass the allowlist.
- Add the regression to the A4 attack-eval mapping.

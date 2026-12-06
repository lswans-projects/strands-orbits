# Store timestamp validation

- Reject malformed feed-store timestamps as `ValueError`.
- Keep malformed stored files on the normal validation failure path.
- Add a regression test with a non-text `fetched_at` value.

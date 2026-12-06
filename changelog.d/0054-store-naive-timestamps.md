# Store timestamp awareness

- Reject naive `fetched_at` values when writing validated feeds.
- Keep write and read timestamp validation consistent.
- Add a regression test for naive timestamps.

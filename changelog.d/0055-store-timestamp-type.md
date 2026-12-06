# Store timestamp type validation

- Reject non-datetime `fetched_at` values with `ValueError`.
- Keep store write failures on the validation error path.
- Add a regression test for a string timestamp.

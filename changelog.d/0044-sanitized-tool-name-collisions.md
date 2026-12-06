# Sanitized tool name collisions

- Hash satellite names that change during tool-name sanitization.
- Keep names such as `FAKE 1` and `FAKE_1` distinct.
- Add a regression test for sanitized-name collisions.

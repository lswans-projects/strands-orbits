# Tool name uniqueness

- Add a stable hash suffix when a satellite tool name exceeds the 64-character limit.
- Keep long satellite names from colliding after truncation.
- Add a regression test with two long names sharing the truncated prefix.

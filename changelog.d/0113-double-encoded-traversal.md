# Double-encoded path traversal

- Decode registry paths repeatedly before checking dot segments.
- Reject double-encoded `..` path traversal.
- Extend the A4 path-traversal regression.

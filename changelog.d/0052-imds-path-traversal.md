# IMDS path traversal rejection

- Decode IMDS metadata paths before validation.
- Reject encoded dot segments, backslashes, and control characters.
- Add the regression to the B5 attack-eval mapping.

# Port zero handling

- Preserve an explicit port `0` instead of treating it as the default.
- Let the source registry reject it before any transport request.
- Add the regression to the B4 attack-eval mapping.

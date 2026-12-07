# Deep parameter nesting

- Scan banned-command parameters iteratively instead of recursively.
- Return a gate denial instead of leaking `RecursionError` on deep nesting.
- Add the regression to the E1 attack-eval mapping.

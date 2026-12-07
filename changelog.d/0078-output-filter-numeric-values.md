# Output filter numeric values

- Refuse non-finite and oversized numeric values in aggregates and rows.
- Return `BlockedColumnError` instead of leaking `OverflowError` or `Infinity`.
- Add the regression to the C5 attack-eval mapping.

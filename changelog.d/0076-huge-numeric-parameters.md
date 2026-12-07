# Huge numeric command parameters

- Deny maneuver parameters that are too large to convert to a finite float.
- Return a gate denial instead of leaking `OverflowError` from parameter validation.
- Add the regression to the E1 attack-eval mapping.

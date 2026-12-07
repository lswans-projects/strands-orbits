# Oversized OMM numbers

- Reject OMM numbers that are too large to convert to a finite float.
- Raise `TLEError` instead of leaking `OverflowError` from direct construction.
- Add the regressions to the A3 attack-eval mapping.

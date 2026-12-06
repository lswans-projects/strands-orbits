# OMM epoch range

- Reject OMM epochs outside the TLE year range of 1957-2056.
- Prevent a 1950 or 2060 epoch from wrapping to a different TLE year.
- Add calendar regression coverage for both bounds.

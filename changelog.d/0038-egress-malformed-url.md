# Malformed egress URL logging

- Drop malformed URLs through the egress guard instead of leaking a parser error.
- Record the drop in the flow log with a placeholder host.
- Add the regression to the B4 attack-eval mapping.

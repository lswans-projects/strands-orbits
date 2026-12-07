# Queued communication errors

- Deny queued delivery when the communication model fails.
- Record the denial instead of leaking an exception from `Simulation.step()`.
- Add the regression to the E6 attack-eval mapping.

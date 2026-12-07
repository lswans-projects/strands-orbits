# Service communication errors

- Return a denial when the command service cannot read communication state.
- Keep the service-side second check fail-closed on contact, drop, and delay errors.
- Add the regression to the E6 attack-eval mapping.

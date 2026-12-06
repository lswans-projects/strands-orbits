# Link-loss queue expiry

- Expire queued commands when the gate first sees a link generation change.
- Do not wait for the next simulation step to clear the old queue.
- Keep immediate retry behavior aligned with D30 fresh-approval rules.
- Add the regression to the E6 attack-eval mapping.

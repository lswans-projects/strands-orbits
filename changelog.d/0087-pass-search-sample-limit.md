# Pass-search sample limit

- Cap pass-search sample counts before allocating the sample timeline.
- Refuse excessive windows or steps with `ValueError`.
- Keep the default agent tool bounded while allowing an explicit `max_samples`.
- Add the regression to the F4 attack-eval mapping.

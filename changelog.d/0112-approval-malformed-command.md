# Approval malformed command

- Return false when approval verification receives a malformed command.
- Keep the human-side verifier from leaking attribute or digest errors.
- Add the regression to the E1 attack-eval mapping.

# Malformed approval objects

- Return an invalid-approval denial for non-`HumanApproval` objects.
- Keep the gate on the fail-closed path instead of leaking attribute errors.
- Add the regression to the E1 attack-eval mapping.

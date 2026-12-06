# Agent and DBA role separation

- Reject schema plans where the agent and DBA roles are identical.
- Prevent the agent role from owning base tables and bypassing view restrictions.
- Add the regression to the C2 attack-eval mapping.

# Aurora IAM login role

- Add an optional `agent_login_role` to the Aurora schema skill: a `LOGIN` role that holds only the agent role.
- Grant `rds_iam` to it only when that role exists, so the same SQL runs on local PostgreSQL.
- Refuse to reuse an existing login role with admin attributes, extra memberships, or objects in `orbits`; re-applying the plan revokes its direct grants on the plan's tables and views.

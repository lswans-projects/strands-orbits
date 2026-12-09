### Added

- Add deployment-only `deployment.TwinSchema`, a reviewed `twin` schema migration (`deployment/twin_migrations/001_twin_status.sql`) with DBA-only base tables and non-ITAR agent views.
- Add `deployment.twin_repository.TwinRepository`, a Postgres-backed satellite status store whose `apply_confirmed` checks the command ID and version, locks the row, and commits once or rolls back.

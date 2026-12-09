### Added

- Add read-only dashboard routes `GET /api/plan` and `GET /api/twins` via `route_table(DashboardView(...))`. Plan rows carry task metadata and a failure code only, never failure messages, task parameters, or target names. Twin rows hide mode, battery, storage, and image count until a command is confirmed.

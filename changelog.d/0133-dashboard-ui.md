### Added

- Add a no-build static dashboard UI at `/` that shows plan and twin rows from `/api/plan` and `/api/twins` as text only, labelled SIMULATION ONLY. `static_routes(directory)` in `dashboard/static_files.py` (the only dashboard module that reads files) serves a fixed allowlist (`STATIC_ROUTES`) of three files behind the existing Host, Origin, CSRF, and CSP checks. No request path ever reaches the filesystem.

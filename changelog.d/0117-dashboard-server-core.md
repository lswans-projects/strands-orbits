### Security

- Add the dashboard server core: a stdlib `ThreadingHTTPServer` with a JSON route table and no UI.
- Bind only `127.0.0.1` or `::1` on ports 1024-65535, including when set from `ORBITS_DASHBOARD_HOST` and `ORBITS_DASHBOARD_PORT`.
- Return 421 for a wrong `Host` header, 403 for a write without the per-start CSRF token or with a foreign `Origin`, 413 for bodies over 64 KB, and 404 for unknown paths.
- Send `Content-Security-Policy: default-src 'self'` and `X-Content-Type-Options: nosniff` on every response, and no CORS headers.

### Added

- A Strands-branded terminal session: `strands-orbits` (or `strands-orbits chat`) opens a splash (a globe with one satellite orbiting, in Strands green), a header that says what the session can do, a prompt, slash commands (`/help`, `/features`, `/tools`, `/verbose`, `/new`, `/clear`, `/quit`), and one line per tool call with its arguments and a one-line result. Without live tasking the session is simulation only. See `docs/cli.md`.
- `ORBITS_NO_ANIMATION` stops the splash animation. `NO_COLOR`, pipes and `TERM=dumb` give plain text.

### Changed

- `strands-orbits chat` without live tasking now opens a simulation session instead of failing. A launch director still needs live tasking.
- The `aws` extra now includes `botocore[crt]`, which `aws login` sign-ins need.
- Tests no longer read your saved feature choices.

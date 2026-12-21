### Changed

- Greenlight setup is fail-closed. Turning Greenlight on now needs a Gateway URL and grants table, and `strands-orbits setup` calls `GetGateway`: the Gateway must be `READY`, have a policy engine, and be in `ENFORCE` mode. If any of that is missing, setup turns off both Greenlight and live Ground Station tasking (and returns 2 in scripted setup) instead of running an unguarded downlink. The check runs again at the start of a live session, so a policy engine back in `LOG_ONLY` blocks the guard. `awssetup.verify_greenlight` also backs this.

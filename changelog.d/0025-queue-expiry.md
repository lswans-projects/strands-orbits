# Delivery queue expiry

- Make `CommandGate.expire_pending()` remove queued commands from the simulated delivery queue.
- Record expired queue entries as stale so later simulation steps cannot execute them.
- Add a regression test for explicit queue expiry.

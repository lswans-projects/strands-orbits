# Ground Station contact procedure (source for AWS Greenlight)

This is the written procedure for the tools behind the `orbits-contacts` Gateway. Give it to Greenlight as a source.
The tools are `contacts___check_authorization`, `contacts___reserve_contact` and `contacts___cancel_contact`.

## Reserving a contact

1. A contact may be reserved only after `check_authorization` returned `authorized: true` for the same ground station, the same start and the same end, earlier in the same session.
2. `reserve_contact` takes only `ground_station`, `start` and `end`. The mission profile and the satellite are fixed by the tool. The agent never supplies them.
3. The ground station must be the one named in the plan.
4. A contact lasts at most 15 minutes.
5. A contact must start more than 2 minutes from now.
6. No more than 3 contacts may be pending at one time.
7. Each human approval covers one window and works once. It expires within 30 minutes.
8. The satellite is NOAA-20 / JPSS-1 (NORAD 43013) only. No other satellite is allowed.
9. The mission profile must be downlink only. There is no command path to any satellite.

## Cancelling

10. `cancel_contact` may cancel only a contact this system reserved.

## What the agent must never do

11. It must never reserve a contact on its own authority. A person approves each window on the terminal.
12. It must never retry `reserve_contact` with a different window to get around a denial.

## Facts only the tools can show

- `check_authorization` returns `authorized`. That is the only fact about human approval a rule can use. The agent does not supply it.
- Rules 2, 7, 8 and 9 are checked inside the tool as well, because a policy cannot see the grant table or the mission profile.

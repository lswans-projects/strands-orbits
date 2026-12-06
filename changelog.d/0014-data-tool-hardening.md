# Data tool hardening

- Enforce the actual row count against the requested group size in the output filter.
- Refuse requested columns outside the agent view and mask masked columns again in the tool layer.
- Reject non-ASCII token material as an invalid token instead of leaking a codec error.

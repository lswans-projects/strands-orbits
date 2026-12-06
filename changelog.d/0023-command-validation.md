# Command structure validation

- Reject commands with non-mapping parameters, non-text parameter names, empty identity fields, or naive timestamps.
- Normalize command timestamps to UTC before digest and approval binding.
- Deny a corrupted command at the gate instead of leaking a type error.

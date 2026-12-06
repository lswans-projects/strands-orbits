# Direct OMM record validation

- Validate OMM classification, numeric ranges, and integer fields in `OMMRecord.__post_init__`.
- Keep direct construction consistent with the JSON parser.
- Prevent invalid fields from silently producing a different TLE.
- Add regression coverage for direct construction.

# Token TTL range

- Reject token TTLs whose expiry cannot be represented as a datetime.
- Return `TokenInvalid` instead of leaking datetime overflow from verification.
- Add the regression to the D3 attack-eval mapping.

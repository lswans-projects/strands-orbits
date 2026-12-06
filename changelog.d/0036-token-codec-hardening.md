# Token codec hardening

- Return `TokenInvalid` for token strings that cannot be UTF-8 encoded.
- Keep malformed identity input on the normal access-denied path.
- Add a regression test with an unpaired surrogate token.

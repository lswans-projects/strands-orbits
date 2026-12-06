# Queued command integrity

- Store the approved command digest with each queued delivery.
- Recheck the digest at delivery and deny commands changed after approval.
- Add the queued-mutation regression to the E1 attack-eval mapping.

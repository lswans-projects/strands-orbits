# Approval and link-generation binding

- Bind human approvals to the full command digest so a same-ID command cannot be substituted.
- Require a gate-only token for receipt issuance and bind receipts to the simulation link generation.
- Reject replayed command receipts and invalidate queued commands after a link generation change.
- Add communication evidence and Playwright checks for queued delivery and link-loss invalidation.

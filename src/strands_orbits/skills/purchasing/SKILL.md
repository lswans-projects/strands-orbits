---
name: purchasing
description: The purchasing switch. Use before any step that costs money, such as reserving an AWS Ground Station contact, ordering satellite imagery, or starting paid compute. Also use when someone asks to turn purchasing on or off, or gets "purchasing is off".
---

# purchasing

Nothing that costs money runs while the purchasing switch is off. The switch is off by default and turns itself off
after at most four hours.

## What counts as a purchase

- Reserving a Ground Station contact (`reserve_contact`, `strands_orbits_reserve`).
- Ordering imagery (`order_imagery`, `skyfi_order`).
- Any tool that starts paid compute outside the EC2 receiver and model inference.

Quotes, status reads, planning and simulation are free. They never need the switch.

## What you do, in order

1. Run `strands-orbits purchasing status`. If it says off, stop. Tell the person the price you expect and what they run
   to turn it on. Do not try another way.
2. Before any purchase, tell the person in plain words: what it buys, the price in US dollars, and that it cannot be
   refunded here. If you do not know the price, say so and stop. A purchase with no known price does not happen.
3. Ask for the purchase tool only after step 2. The tool shows the person its own cost warning and asks for a typed
   approval for that one purchase.
4. If a purchase is refused, report the refusal. Do not retry with other values and do not split one purchase into
   smaller ones.

## What you never do

- Never turn the switch on. Only the person does, with their own profile: `strands-orbits purchasing on --minutes 60`.
- Never edit `~/.config/strands-orbits/purchasing.json` or the grants table.
- Never describe a price as an estimate you invented. Use the price a tool returned or a rate the person set.

## How it is detected

- Strands tools read the local file `~/.config/strands-orbits/purchasing.json` before they ask for approval.
- AWS Greenlight sees the same switch through the gateway tools. `check_authorization` returns `purchasing_enabled`
  and `price_usd`. The gateway tool reads the switch from the grants table, which the agent's credentials cannot write.
- `strands-orbits purchasing on` and `off` set both at once.

## Commands

```
strands-orbits purchasing status
strands-orbits purchasing on --minutes 60
strands-orbits purchasing off
```

Turning it on is not an approval. Each purchase still needs its own price and its own typed approval.

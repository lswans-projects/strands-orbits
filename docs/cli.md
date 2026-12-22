# The strands-orbits terminal

Type `strands-orbits` and you are in a session, like kiro-cli or Claude Code. Ask in plain words. The screen
shows every tool the agent calls, what it passed in, and what came back, so you always see what it is doing.

```
strands-orbits                      # the session (asks which features you want the first time)
strands-orbits chat --msg "when does NOAA-20 pass over Ohio tomorrow?"    # one question, one answer
strands-orbits chat --launch-director agent.py --msg "..."                # your own director file (live mode)
```

## What you see

| Line | Meaning |
|---|---|
| `❯ ...` | what you typed |
| `● orbits_ground_station action=plan region=[...]` | the agent is calling a tool, with the arguments it chose |
| `✓ 3 passes. Best: Ohio 1 ...` | what the tool returned, in one line (`/verbose` shows all of it) |
| `✗ ...` | a tool failed. The message says why |
| `◆ Waiting for you.` | a reservation needs the code on this terminal |
| `● ...` (white text) | the agent's answer |

The header shows the mode (simulation or live), the stations, the Region, whether the Greenlight guard is on, and the model.
Without live tasking the session is simulation only: no AWS call and no reservation path.

## Slash commands

They run here and never reach the model.

| Command | What it does |
|---|---|
| `/help` | list commands |
| `/features` | which optional features are on, and what each costs |
| `/tools` | the tools the agent can call |
| `/verbose` | show or hide the full result of each tool call |
| `/new` | forget the conversation and start a new policy session |
| `/clear` | clear the screen |
| `/quit` | leave. Ctrl-D works too |

## Look and feel

Strands brand: Strands Green `#00CC5F` for the wordmark, prompt and marks, bright green `#00FF77` for the satellite only,
white and grays for text, no other colors (an error is bold white with a `✗`). The splash is a globe with one satellite on
its orbit. It comes to rest after about a second.

- `NO_COLOR=1`, a pipe or `TERM=dumb`: plain text, no escape codes.
- `ORBITS_NO_ANIMATION=1`: the splash does not move.
- A terminal without UTF-8 gets an ASCII header instead of the globe.

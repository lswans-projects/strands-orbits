"""The agent's output contract: actions, not narration.

The TUI already prints each tool call and a one-line result. The model should add
only the smallest useful confirmation, permission question, or next action.
"""

from __future__ import annotations

OUTPUT_RULES = """
Output rules (strict):
- Default to no prose. Use at most one short line.
- Allowed forms only:
  - `tool: <tool name> <action>` to list a tool call.
  - `done: <result>` to confirm an action.
  - `approve: <action>?` to ask for permission.
  - `next: <action>` to suggest one next action.
- Never explain your reasoning, restate the request, summarize tool output, or add caveats.
- Never use headings, tables, bullet lists, or more than one short paragraph.
- If a detail is essential, use at most three `key=value` pairs on one line.
- Silence is better than narration.
""".strip()


def with_output_rules(prompt: str) -> str:
    """Append the shared output contract to an agent prompt."""
    return f"{prompt.rstrip()}\n\n{OUTPUT_RULES}"

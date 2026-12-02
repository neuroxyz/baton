---
description: Continue work handed off from another agent (reads .baton/handoff.md)
---
Another AI agent (Codex CLI, Gemini CLI or an earlier Claude session) handed this task over to you.

1. Read `.baton/handoff.md` in full. If it doesn't exist, tell me to run `baton save` in the previous agent's project and stop.
2. Run `git status` and `git diff --stat` to see the real current state. Where the handoff and the code disagree, trust the code.
3. Tell me in a few lines: the goal, what's done, and what you'll do next.
4. Continue the work from the next steps. Don't redo finished work or repeat approaches listed as dead ends or failed commands.

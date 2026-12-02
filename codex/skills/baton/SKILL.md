---
name: baton
description: Hand coding work to or from another AI agent (Claude Code, Gemini CLI). Use when the person says "handoff", "baton", "save a handoff", "I'm switching to Claude/Gemini", or "continue from the handoff" / "resume the handoff", or when .baton/handoff.md exists and they ask to pick up previous work.
---

# Baton

Baton passes a coding session between agents through `.baton/handoff.md` in the project root.

## When the person wants to hand off (save)

Write (or overwrite) the file `.baton/notes.md` in the project root, in this exact structure, based on our whole conversation so far. Be specific and short; another AI agent with no access to this conversation will read it.

```
## Goal
<one or two sentences: what the person ultimately wants>

## Done
- <finished pieces of work, with file names>

## Decisions
- <choices made and why, including things the person asked for or ruled out>

## Dead ends
- <approaches tried that failed, and why, so they are not repeated>

## Next steps
1. <the very next concrete action>
2. <...>

## Watch out for
- <gotchas, flaky tests, env setup, anything surprising>
```

Then run `baton save --from codex` in the project. If `baton` isn't installed, skip that step (Codex's Baton hook saves automatically at the end of the turn when installed). Tell the person the handoff is ready and that they can continue with `baton resume --to claude` or `baton resume --to gemini`.

## When the person wants to continue (resume)

1. Read `.baton/handoff.md` in full. If it's missing, ask them to run `baton save` in the other agent first.
2. Run `git status` and `git diff --stat`. Where the handoff and the code disagree, trust the code.
3. Summarize in a few lines: goal, what's done, what you'll do next.
4. Continue from the next steps. Don't redo finished work or repeat dead ends and failed commands.

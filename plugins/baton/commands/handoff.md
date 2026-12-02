---
description: Write handoff notes so Codex or Gemini CLI can continue this work
---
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

Only write that one file. When you finish this turn, Baton automatically combines your notes with the session log and git state into `.baton/handoff.md`.

Then tell me in one line that the handoff is ready, and that I can continue with `baton resume --to codex` or `baton resume --to gemini` (or by running `/baton:resume` in Gemini CLI, or asking Codex to "resume the baton handoff").

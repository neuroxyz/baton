# Baton

**Pass your coding session between Claude Code, Codex CLI and Gemini CLI.**

When you hit a usage limit in the middle of a task, you lose more than time: the next agent doesn't know the goal, what's already done, what failed, or what you decided along the way. Baton fixes that. It keeps a handoff file up to date in your project, and any of the three agents can pick the work up from it.

```
Claude Code hits its limit
        │
        ▼
.baton/handoff.md   ← goal · notes · where it stopped · files changed · commands (ok/failed) · git state
        │
        ▼
baton resume --to codex      (or --to gemini, --to claude)
```

## How it works

1. **Auto-save.** A hook in each agent runs after every turn (and before context compaction) and rebuilds `.baton/handoff.md` from that agent's own session log plus `git status`. No LLM call and no tokens used. It works even when you run out of quota mid-task, because the last finished turn is already saved.
2. **Optional notes.** Run `/baton:handoff` (Claude Code, Gemini CLI) or ask Codex to "save a baton handoff". The agent writes `.baton/notes.md`: goal, what's done, decisions, dead ends, next steps. Baton folds it into the handoff.
3. **Resume anywhere.** `baton resume --to codex` starts Codex in your project with a prompt telling it to read the handoff. Inside an agent you can also run `/baton:resume`. When a new agent starts in a project that has a handoff from a *different* agent, Baton tells it the handoff exists.
4. **Chains.** If Codex continues Claude's work and later hands off to Gemini, the original goal and the earlier handoff carry along.

## What's in a handoff

| Section | Source |
|---|---|
| Goal | First request of the session. Kept from the earlier handoff when the session was started from one, or when it only ran Baton commands such as `/baton:handoff` |
| Notes from the previous agent | `.baton/notes.md`, if the agent wrote it |
| Where it stopped | The agent's last message |
| Recent requests | Your last 5 prompts |
| Files changed | Edit/Write/apply_patch/write_file calls in the session |
| Commands run | Shell commands, each marked ok / FAILED |
| Git state | Branch, HEAD, `git status`, `git diff --stat` |
| Code excerpt | A truncated `git diff HEAD` plus the first lines of a few new files, so the next agent sees the actual changes |
| Earlier handoff | Summary of the previous agent in the chain |

Old handoffs are kept in `.baton/history/`. Baton adds `.baton/` to `.git/info/exclude`, so it never gets committed, and it doesn't touch your `.gitignore`.

## Install

Needs `python3` 3.8+ (standard library only) and git.

**1. The `baton` command (+ Codex skill and hooks)**

```bash
git clone https://github.com/neuroxyz/baton && cd baton
./install.sh                # or ./install.sh --no-codex
```

This links `baton` into `~/.local/bin`, installs the Codex skill to `~/.agents/skills/baton`, and adds Baton's hooks to `~/.codex/hooks.json` without changing your other hooks. Open `/hooks` in Codex once to trust them.

**2. Claude Code plugin**

```
/plugin marketplace add neuroxyz/baton
/plugin install baton@baton-marketplace
```

**3. Gemini CLI extension**

```bash
gemini extensions install https://github.com/neuroxyz/baton
```

## Usage

```bash
baton status                 # what's in the current handoff
baton save                   # rebuild it now from the most recent session (any agent)
baton save --from claude     # …from a specific agent's latest session
baton resume                 # print the handoff and the prompt to start with
baton resume --to codex      # launch Codex on it   (also: --to gemini, --to claude)
baton resume --to auto       # pick the first other agent found on your PATH (codex, gemini, claude)
baton resume --to codex --exec   # run it non-interactively and exit with its status (scripts, CI)
baton resume --to codex --exec --timeout 600   # stop a stuck agent after 600s (default 1800, 0 = no limit; exit code 124)
baton doctor                 # check hooks, agent CLIs and whether each session log can be read
```

**When you hit a usage limit:** the handoff is already saved after every finished turn. In Claude Code Baton also saves when a turn ends in an API error such as a rate limit (the `StopFailure` hook). Run `baton resume --to auto` to continue in another agent. An agent that is out of quota can't write notes, so run `/baton:handoff` earlier if you can see the limit coming.

In the agents:

| | Claude Code | Gemini CLI | Codex CLI |
|---|---|---|---|
| Write handoff notes | `/baton:handoff` | `/baton:handoff` | "save a baton handoff" |
| Continue from a handoff | `/baton:resume` | `/baton:resume` | "resume the baton handoff" |
| Auto-save hooks | Stop, PreCompact, SessionEnd | AfterAgent, PreCompress, SessionEnd | Stop, PreCompact |

## Where Baton reads sessions from

| Agent | Session logs |
|---|---|
| Claude Code | `~/.claude/projects/<project>/<session>.jsonl` (respects `CLAUDE_CONFIG_DIR`) |
| Codex CLI | `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`, matched by `cwd` (respects `CODEX_HOME`) |
| Gemini CLI | `~/.gemini/tmp/<project>/chats/session-*.jsonl` (and older `.json`), matched by `.project_root` or project hash |

Hooks pass Baton the exact transcript path. `baton save` from your terminal finds the newest session for the current git project.

## Privacy

Everything stays on your machine. The handoff contains snippets of your prompts, the agent's last message, command lines and a code excerpt. Long text is truncated, and Baton redacts common secrets before writing: API keys and tokens (OpenAI/Anthropic, GitHub, AWS, Google, Slack), JWTs, `Bearer` headers, passwords and `KEY=value` style assignments, credentials in URLs and private key blocks. Redaction is pattern based, so it can miss an unusual secret; check `.baton/handoff.md` before sharing it. `.baton/` is excluded from git by default.

## Limits

- Session log formats are internal to each CLI and can change between versions. If a parser breaks, `baton save` says it found nothing rather than writing garbage.
- Without notes, "next steps" is inferred by the next agent from the last message and the diff. Notes make handoffs much better.
- Subagent/sidechain traffic is ignored.
- The next agent starts a fresh session with the handoff, not your full chat history.
- Codex only runs hooks you have trusted: open `codex`, type `/hooks` and trust Baton's three hooks, otherwise Codex sessions won't save automatically. `baton doctor` reminds you.

## Tests

```bash
python3 -m pytest tests
```

## License

MIT

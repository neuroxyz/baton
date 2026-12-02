#!/usr/bin/env bash
# Baton installer: puts `baton` on your PATH and wires it into Codex CLI.
# Claude Code and Gemini CLI install through their own plugin/extension commands (see README).
#
#   ./install.sh            # baton command + Codex skill and hooks
#   ./install.sh --no-codex # only the baton command
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$REPO/plugins/baton/scripts/baton.py"
BIN_DIR="${BATON_BIN_DIR:-$HOME/.local/bin}"
CODEX_HOME="${CODEX_HOME:-$HOME/.codex}"

command -v python3 >/dev/null || { echo "baton needs python3 on your PATH" >&2; exit 1; }

# 1. baton command
mkdir -p "$BIN_DIR"
chmod +x "$SCRIPT"
ln -sf "$SCRIPT" "$BIN_DIR/baton"
echo "✓ linked $BIN_DIR/baton"
case ":$PATH:" in *":$BIN_DIR:"*) ;; *) echo "  ! $BIN_DIR is not on your PATH. Add it, e.g.: export PATH=\"$BIN_DIR:\$PATH\"";; esac

[ "${1:-}" = "--no-codex" ] && exit 0

# 2. Codex skill (user level, available in every repo)
SKILL_DIR="$HOME/.agents/skills/baton"
mkdir -p "$SKILL_DIR"
cp "$REPO/codex/skills/baton/SKILL.md" "$SKILL_DIR/SKILL.md"
echo "✓ installed Codex skill → $SKILL_DIR"

# 3. Codex hooks: merge into ~/.codex/hooks.json without touching existing hooks
mkdir -p "$CODEX_HOME"
python3 - "$CODEX_HOME/hooks.json" "$REPO/codex/hooks.json" <<'PY'
import json, sys, os
target, source = sys.argv[1], sys.argv[2]
new = json.load(open(source))["hooks"]
cur = {}
if os.path.exists(target):
    try:
        cur = json.load(open(target))
    except json.JSONDecodeError:
        sys.exit(f"  ! {target} isn't valid JSON; add Baton's hooks from codex/hooks.json by hand")
hooks = cur.setdefault("hooks", {})
added = 0
for event, groups in new.items():
    existing = json.dumps(hooks.get(event, []))
    for g in groups:
        if g["hooks"][0]["command"] not in existing:
            hooks.setdefault(event, []).append(g)
            added += 1
json.dump(cur, open(target, "w"), indent=2)
print(f"✓ Codex hooks: {added} added to {target}" if added else f"✓ Codex hooks already present in {target}")
PY
echo
echo "  ! ACTION NEEDED for Codex: it ignores new hooks until you trust them."
echo "    Open \`codex\`, type /hooks, and trust the three Baton hooks. Until then Codex sessions are not saved automatically."
echo
echo "Check your setup any time with:  baton doctor"
echo
echo "Next:"
echo "  Claude Code:  /plugin marketplace add neuroxyz/baton  then  /plugin install baton@baton-marketplace"
echo "  Gemini CLI:   gemini extensions install https://github.com/neuroxyz/baton   (or: gemini extensions link $REPO)"

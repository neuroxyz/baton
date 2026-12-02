#!/usr/bin/env python3
"""Baton: hand a coding session from one AI agent CLI to another.

Reads the latest session log of Claude Code, Codex CLI or Gemini CLI for the
current project, combines it with git state and your notes, and writes
.baton/handoff.md. Any other agent can then pick the work up from that file.

    baton save   [--from auto|claude|codex|gemini] [--transcript PATH]
    baton resume [--to claude|codex|gemini|auto|print] [--exec [--timeout SECONDS]]
    baton status
    baton doctor
    baton hook        --agent NAME   (used by agent hooks; reads hook JSON on stdin)
    baton hook-start  --agent NAME   (SessionStart hook: tells the agent a handoff exists)

Standard library only. Python 3.8+.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone

VERSION = "0.2.2"
AGENTS = ("claude", "codex", "gemini")
RESUME_MARKER = "[baton-resume]"
BATON_DIR = ".baton"
DEFAULT_EXEC_TIMEOUT = 1800  # seconds; --timeout 0 disables
BATON_COMMAND = re.compile(r"^\s*/?baton(?:[:\s]|$)", re.I)

MAX_GOAL = 1500
MAX_PROMPT = 400
MAX_LAST_MSG = 2500
MAX_COMMANDS = 15
MAX_FAILURES = 6
MAX_DIFF = 6000
MAX_UNTRACKED_FILES = 3
MAX_UNTRACKED_LINES = 30


# ==========================================================================
# Normalized session model
# ==========================================================================
def new_session(agent, path, session_id=None):
    return {
        "agent": agent,
        "path": path,
        "session_id": session_id,
        "prompts": [],          # real user prompts, in order
        "last_assistant": "",   # last text the agent wrote
        "actions": [],          # {"kind": "edit"|"cmd", "path"|"command", "ok": True/False/None}
    }


def _text_of(content):
    """Flatten common content shapes (str, list of blocks/parts) to text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for c in content:
            if isinstance(c, str):
                out.append(c)
            elif isinstance(c, dict):
                if "text" in c and isinstance(c["text"], str):
                    out.append(c["text"])
                elif "content" in c:
                    out.append(_text_of(c["content"]))
        return "\n".join(x for x in out if x)
    if isinstance(content, dict):
        return _text_of(content.get("text") or content.get("content") or content.get("output"))
    return str(content)


def _read_jsonl(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
    except OSError:
        pass
    return out


NOISE_PROMPT = re.compile(
    r"^\s*(<local-command|<command-message>|Caveat: The messages below|<environment_context>|"
    r"<user_instructions>|# AGENTS\.md|<system-reminder>|Stop hook feedback|<user_shell_command>)",
    re.I,
)


def _clean_prompt(text):
    text = (text or "").strip()
    if not text or NOISE_PROMPT.match(text):
        return ""
    m = re.search(r"<command-name>(.*?)</command-name>.*?<command-args>(.*?)</command-args>", text, re.S)
    if m:  # a slash command: keep "/name args"
        text = f"{m.group(1).strip()} {m.group(2).strip()}".strip()
    return text


# ==========================================================================
# Secret redaction (handoffs are plain files inside the project folder)
# ==========================================================================
_SECRET_KEYS = (r"password|passwd|secret|token|api[_-]?key|apikey|access[_-]?key|"
                r"private[_-]?key|client[_-]?secret|credential")
SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
     "[REDACTED PRIVATE KEY]"),
    (re.compile(r"\bsk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_\-]{16,}"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"), "[REDACTED]"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"), "[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[REDACTED JWT]"),
    (re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=\-]{16,}", re.I), r"\1 [REDACTED]"),
    (re.compile(r"(\b[A-Za-z][A-Za-z0-9+.\-]*://)[^/\s:@]+:[^/\s@]+@"), r"\1[REDACTED]@"),
    (re.compile(r"(?i)(\b[A-Za-z0-9_.\-]*(?:" + _SECRET_KEYS + r")[A-Za-z0-9_.\-]*)(\s*[=:]\s*)(['\"]?)([^\s'\"&;,]{6,})"),
     r"\1\2\3[REDACTED]"),
]
_NO_REDACT_KEYS = {"transcript", "project", "session_id", "saved_at", "version", "agent"}


def redact(text):
    if not isinstance(text, str):
        return text
    for pat, repl in SECRET_PATTERNS:
        text = pat.sub(repl, text)
    return text


def redact_obj(obj, key=None):
    if key in _NO_REDACT_KEYS:
        return obj
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, list):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v, k) for k, v in obj.items()}
    return obj


# ==========================================================================
# Parsers
# ==========================================================================
CLAUDE_EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def parse_claude(path):
    events = _read_jsonl(path)
    s = new_session("claude", path)
    pending = {}
    for e in events:
        s["session_id"] = s["session_id"] or e.get("sessionId")
        if e.get("isSidechain"):
            continue  # subagent traffic
        msg = e.get("message") or {}
        content = msg.get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else [
            b for b in (content or []) if isinstance(b, dict)]
        if e.get("type") == "user":
            results = [b for b in blocks if b.get("type") == "tool_result"]
            for b in results:
                a = pending.pop(b.get("tool_use_id"), None)
                if a is not None:
                    a["ok"] = not bool(b.get("is_error"))
            if not results and not e.get("isMeta"):
                p = _clean_prompt(" ".join(b.get("text", "") for b in blocks if b.get("type") == "text"))
                if p:
                    s["prompts"].append(p)
        elif e.get("type") == "assistant":
            for b in blocks:
                if b.get("type") == "text" and b.get("text", "").strip():
                    s["last_assistant"] = b["text"].strip()
                elif b.get("type") == "tool_use":
                    inp = b.get("input") or {}
                    a = None
                    if b.get("name") in CLAUDE_EDIT_TOOLS:
                        a = {"kind": "edit", "path": inp.get("file_path") or inp.get("notebook_path") or "", "ok": None}
                    elif b.get("name") == "Bash":
                        a = {"kind": "cmd", "command": inp.get("command", ""), "ok": None}
                    if a:
                        s["actions"].append(a)
                        if b.get("id"):
                            pending[b["id"]] = a
    return s


def _codex_exit_ok(output):
    if output is None:
        return None
    if isinstance(output, dict):
        meta = output.get("metadata") or {}
        if "exit_code" in meta:
            return meta["exit_code"] == 0
        output = output.get("output") or output.get("content") or ""
    text = output if isinstance(output, str) else json.dumps(output)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return _codex_exit_ok(parsed)
    except (json.JSONDecodeError, TypeError):
        pass
    m = re.search(r"(?:Process exited with code|Exit code:?)\s*(-?\d+)", text)
    if m:
        return int(m.group(1)) == 0
    if re.search(r"\b(error|failed|rejected)\b", text[:200], re.I):
        return False
    return None


def _patch_files(patch):
    return re.findall(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", patch or "", re.M)


def parse_codex(path):
    events = _read_jsonl(path)
    s = new_session("codex", path)
    pending, fallback_prompts = {}, []
    for e in events:
        t, p = e.get("type"), e.get("payload") or {}
        if t == "session_meta":
            s["session_id"] = p.get("id") or s["session_id"]
            continue
        if t == "event_msg" and p.get("type") == "user_message":
            fp = _clean_prompt(p.get("message", ""))
            if fp:
                fallback_prompts.append(fp)
            continue
        if t != "response_item":
            continue
        pt = p.get("type")
        if pt == "message":
            text = _text_of(p.get("content"))
            if p.get("role") == "user":
                cp = _clean_prompt(text)
                if cp:
                    s["prompts"].append(cp)
            elif p.get("role") == "assistant" and text.strip():
                s["last_assistant"] = text.strip()
        elif pt in ("function_call", "custom_tool_call"):
            name = p.get("name", "")
            raw = p.get("arguments") if pt == "function_call" else p.get("input")
            args = raw
            if isinstance(raw, str):
                try:
                    args = json.loads(raw)
                except json.JSONDecodeError:
                    args = raw
            new = []
            if name == "apply_patch":
                patch = args.get("input", "") if isinstance(args, dict) else (args or "")
                new = [{"kind": "edit", "path": f.strip(), "ok": None} for f in _patch_files(patch)]
            elif name in ("shell", "exec_command", "local_shell", "container.exec", "shell_command"):
                cmd = ""
                if isinstance(args, dict):
                    c = args.get("command", args.get("cmd", ""))
                    if isinstance(c, list):
                        cmd = c[-1] if len(c) >= 3 and c[0] in ("bash", "sh", "zsh") and c[1] in ("-lc", "-c") else " ".join(c)
                    else:
                        cmd = str(c)
                files = _patch_files(cmd) if "*** Begin Patch" in cmd else []
                new = ([{"kind": "edit", "path": f.strip(), "ok": None} for f in files]
                       or [{"kind": "cmd", "command": cmd, "ok": None}])
            s["actions"].extend(new)
            if p.get("call_id") and new:
                pending[p["call_id"]] = new
        elif pt in ("function_call_output", "custom_tool_call_output"):
            for a in pending.pop(p.get("call_id"), []):
                a["ok"] = _codex_exit_ok(p.get("output"))
    if not s["prompts"]:
        s["prompts"] = fallback_prompts
    return s


GEMINI_EDIT_TOOLS = {"write_file", "replace", "edit", "edit_file", "smart_edit", "write_todos_file"}
GEMINI_SHELL_TOOLS = {"run_shell_command", "shell"}


def _load_gemini_messages(path):
    if path.endswith(".json"):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data.get("sessionId"), data.get("messages") or []
        except (OSError, json.JSONDecodeError):
            return None, []
    session_id, order, by_id = None, [], {}
    for rec in _read_jsonl(path):
        if not isinstance(rec, dict):
            continue
        if "$rewindTo" in rec:
            rid = rec["$rewindTo"]
            if rid in order:
                cut = order.index(rid)
                for gone in order[cut:]:
                    by_id.pop(gone, None)
                order = order[:cut]
            continue
        if "$set" in rec:
            continue
        if "sessionId" in rec and "type" not in rec:
            session_id = rec.get("sessionId")
            continue
        mid = rec.get("id") or f"_{len(order)}"
        if mid not in by_id:
            order.append(mid)
        by_id[mid] = rec
    return session_id, [by_id[i] for i in order if i in by_id]


def parse_gemini(path):
    session_id, messages = _load_gemini_messages(path)
    s = new_session("gemini", path, session_id)
    for m in messages:
        t = m.get("type")
        text = _text_of(m.get("content"))
        if t == "user":
            p = _clean_prompt(text)
            if p:
                s["prompts"].append(p)
        elif t in ("gemini", "model", "assistant"):
            if text.strip():
                s["last_assistant"] = text.strip()
            for tc in m.get("toolCalls") or []:
                name, args = tc.get("name", ""), tc.get("args") or {}
                status = (tc.get("status") or "").lower()
                ok = True if status == "success" else False if status in ("error", "cancelled", "canceled") else None
                if name in GEMINI_EDIT_TOOLS:
                    s["actions"].append({"kind": "edit", "path": args.get("file_path") or args.get("absolute_path") or args.get("path") or "", "ok": ok})
                elif name in GEMINI_SHELL_TOOLS:
                    res = json.dumps(tc.get("result") or "")
                    m2 = re.search(r"Exit Code:\s*(-?\d+)", res)
                    if m2 and ok is not False:
                        ok = int(m2.group(1)) == 0
                    s["actions"].append({"kind": "cmd", "command": args.get("command", ""), "ok": ok})
    return s


PARSERS = {"claude": parse_claude, "codex": parse_codex, "gemini": parse_gemini}


# ==========================================================================
# Locating the latest session for a project
# ==========================================================================
def _real(p):
    return os.path.realpath(os.path.expanduser(p)) if p else ""


def _related(a, b):
    """True when one path is the other or contains it."""
    a, b = _real(a), _real(b)
    if not a or not b:
        return False
    return a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep)


def find_claude(project):
    base = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "projects")
    guess = os.path.join(base, re.sub(r"[^A-Za-z0-9]", "-", _real(project)))
    files = glob.glob(os.path.join(guess, "*.jsonl"))
    if not files:  # fall back: scan recent transcripts for a matching cwd
        for f in sorted(glob.glob(os.path.join(base, "*", "*.jsonl")), key=os.path.getmtime, reverse=True)[:300]:
            for e in _read_jsonl_head(f, 30):
                if e.get("cwd"):
                    if _related(e["cwd"], project):
                        files.append(f)
                    break
    return max(files, key=os.path.getmtime) if files else None


def _read_jsonl_head(path, n):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for _ in range(n):
                line = fh.readline()
                if not line:
                    break
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    except OSError:
        pass
    return out


def find_codex(project):
    home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    files = glob.glob(os.path.join(home, "sessions", "**", "rollout-*.jsonl"), recursive=True)
    for f in sorted(files, key=os.path.getmtime, reverse=True)[:300]:
        for e in _read_jsonl_head(f, 5):
            if e.get("type") == "session_meta":
                if _related((e.get("payload") or {}).get("cwd"), project):
                    return f
                break
    return None


def find_gemini(project):
    home = os.environ.get("GEMINI_CLI_HOME") or os.path.expanduser("~")
    tmp = os.path.join(home, ".gemini", "tmp")
    proj = _real(project)
    hashes = {hashlib.sha256(proj.encode()).hexdigest(), hashlib.sha256(project.encode()).hexdigest()}
    files = []
    for d in glob.glob(os.path.join(tmp, "*")):
        if not os.path.isdir(d):
            continue
        match = os.path.basename(d) in hashes
        if not match:
            try:
                with open(os.path.join(d, ".project_root"), encoding="utf-8") as fh:
                    match = _related(fh.read().strip(), proj)
            except OSError:
                pass
        if match:
            files += glob.glob(os.path.join(d, "chats", "session-*.json")) + glob.glob(os.path.join(d, "chats", "session-*.jsonl"))
    return max(files, key=os.path.getmtime) if files else None


FINDERS = {"claude": find_claude, "codex": find_codex, "gemini": find_gemini}


def locate(project, agent="auto"):
    """Return (agent, path) of the most recent session for this project."""
    agents = AGENTS if agent == "auto" else (agent,)
    found = []
    for a in agents:
        try:
            p = FINDERS[a](project)
        except Exception:
            p = None
        if p:
            found.append((os.path.getmtime(p), a, p))
    if not found:
        return None, None
    _, a, p = max(found)
    return a, p


def detect_agent_from_path(path):
    p = path.replace("\\", "/")
    if "/.codex/" in p or os.path.basename(p).startswith("rollout-"):
        return "codex"
    if "/.gemini/" in p or "/chats/session-" in p:
        return "gemini"
    return "claude"


# ==========================================================================
# Git + project helpers
# ==========================================================================
def git(project, *args):
    try:
        r = subprocess.run(["git", "-C", project, *args], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def project_root(start=None):
    start = start or os.getcwd()
    top = git(start, "rev-parse", "--show-toplevel")
    return top or _real(start)


def git_state(project):
    if not git(project, "rev-parse", "--git-dir"):
        return None
    return {
        "branch": git(project, "rev-parse", "--abbrev-ref", "HEAD") or "?",
        "head": git(project, "log", "-1", "--format=%h %s"),
        "status": "\n".join(l for l in git(project, "status", "--porcelain").splitlines()
                             if not l[3:].startswith(BATON_DIR))[:3000],
        "diffstat": git(project, "diff", "HEAD", "--stat")[:3000],
    }


def ensure_excluded(project):
    """Keep .baton/ out of git without touching the user's .gitignore."""
    gd = git(project, "rev-parse", "--absolute-git-dir")
    if not gd:
        return
    excl = os.path.join(gd, "info", "exclude")
    try:
        existing = open(excl, encoding="utf-8").read() if os.path.exists(excl) else ""
        if not re.search(r"^/?\.baton/?$", existing, re.M):
            os.makedirs(os.path.dirname(excl), exist_ok=True)
            with open(excl, "a", encoding="utf-8") as fh:
                fh.write(("\n" if existing and not existing.endswith("\n") else "") + ".baton/\n")
    except OSError:
        pass


# ==========================================================================
# Building the handoff
# ==========================================================================
def _short(text, n):
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _rel(path, project):
    if not path:
        return path
    try:
        rp = _real(path) if os.path.isabs(path) else path
        return os.path.relpath(rp, _real(project)) if os.path.isabs(rp) and _related(rp, project) else path
    except ValueError:
        return path


def diff_excerpt(project, edits):
    """A truncated diff against HEAD plus the head of a few new (untracked) files."""
    if not git(project, "rev-parse", "--git-dir"):
        return ""
    parts, used = [], 0
    diff = git(project, "diff", "HEAD", "--no-color", "--unified=2")
    if diff:
        parts.append(diff[:MAX_DIFF])
        used = len(parts[0])
    untracked = [f for f in git(project, "ls-files", "--others", "--exclude-standard").splitlines()
                 if f and not f.startswith((BATON_DIR + "/", ".claude/"))]
    wanted = [f for f in untracked if f in edits] or untracked
    for f in wanted[:MAX_UNTRACKED_FILES]:
        if used >= MAX_DIFF:
            break
        try:
            with open(os.path.join(project, f), "rb") as fh:
                raw = fh.read(8000)
            if b"\0" in raw:
                continue
            lines = raw.decode("utf-8", errors="replace").splitlines()
        except OSError:
            continue
        chunk = f"--- new file: {f}\n" + "\n".join(lines[:MAX_UNTRACKED_LINES])
        if len(lines) > MAX_UNTRACKED_LINES:
            chunk += "\n… (truncated)"
        parts.append(chunk[: MAX_DIFF - used])
        used += len(parts[-1])
    return "\n\n".join(parts)


def load_previous(project):
    try:
        with open(os.path.join(project, BATON_DIR, "handoff.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def build_handoff(session, project, previous=None):
    prompts = session["prompts"]
    resumed = bool(prompts) and prompts[0].startswith(RESUME_MARKER)
    real_prompts = [p for p in prompts if not p.startswith(RESUME_MARKER) and not BATON_COMMAND.match(p)]

    # Goal: inherited when this session was itself started from a handoff, or when it
    # holds no real request of its own (for example a session that only ran /baton:handoff).
    inherit = bool(previous and previous.get("goal")) and (resumed or not real_prompts)
    if inherit:
        goal = previous["goal"]
        if not real_prompts:
            real_prompts = list(previous.get("recent_prompts") or [])
    else:
        goal = _short(real_prompts[0], MAX_GOAL) if real_prompts else ""

    edits, seen = [], set()
    for a in session["actions"]:
        if a["kind"] == "edit" and a.get("path"):
            r = _rel(a["path"], project)
            if r not in seen:
                seen.add(r)
                edits.append(r)
    cmds = [a for a in session["actions"] if a["kind"] == "cmd" and a.get("command")]
    failures = [a for a in cmds if a.get("ok") is False]

    prev_summary = None
    if previous and previous.get("session_id") != session.get("session_id"):
        prev_summary = {k: previous.get(k) for k in ("agent", "session_id", "saved_at", "goal", "last_assistant", "files_changed")}
        prev_summary["last_assistant"] = _short(prev_summary.get("last_assistant") or "", 800)
    elif previous and previous.get("previous"):
        prev_summary = previous["previous"]  # same session saved again: keep the chain

    notes_path = os.path.join(project, BATON_DIR, "notes.md")
    notes = ""
    if os.path.exists(notes_path):
        try:
            notes = open(notes_path, encoding="utf-8").read().strip()
            notes = re.sub(r"^(#{1,5}) ", r"#\1 ", notes, flags=re.M)  # nest under our own heading
            written = datetime.fromtimestamp(os.path.getmtime(notes_path), timezone.utc).isoformat(timespec="minutes")
            notes = f"_(written {written})_\n\n" + notes
        except OSError:
            pass

    h = {
        "version": VERSION,
        "agent": session["agent"],
        "session_id": session.get("session_id"),
        "transcript": session["path"],
        "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "project": project,
        "goal": goal,
        "recent_prompts": [_short(p, MAX_PROMPT) for p in real_prompts[-5:]],
        "prompt_count": len(real_prompts),
        "last_assistant": _short(session["last_assistant"], MAX_LAST_MSG),
        "files_changed": edits,
        "commands": [{"command": _short(a["command"], 160), "ok": a.get("ok")} for a in cmds[-MAX_COMMANDS:]],
        "failures": [_short(a["command"], 160) for a in failures[-MAX_FAILURES:]],
        "git": git_state(project),
        "diff_excerpt": diff_excerpt(project, set(edits)),
        "notes": notes,
        "previous": prev_summary,
    }
    return redact_obj(h)


AGENT_NAMES = {"claude": "Claude Code", "codex": "Codex CLI", "gemini": "Gemini CLI"}


def render_markdown(h):
    L = []
    name = AGENT_NAMES.get(h["agent"], h["agent"])
    L.append("# Baton handoff")
    L.append("")
    L.append(f"> From **{name}** · session `{h.get('session_id') or '?'}` · saved {h['saved_at']}")
    L.append("> Next agent: read this whole file, check `git status` / `git diff`, then continue from **Next steps**.")
    L.append("> Don't redo work marked done. If something here conflicts with the code, trust the code.")
    L.append("")
    L.append("## Goal")
    L.append(h["goal"] or "_(no user prompt found)_")
    L.append("")
    if h.get("notes"):
        L.append("## Notes from the previous agent")
        L.append(h["notes"])
        L.append("")
    L.append("## Where it stopped")
    L.append("Last message from the previous agent:")
    L.append("")
    L.append("\n".join("> " + ln for ln in (h["last_assistant"] or "_(none)_").splitlines()))
    L.append("")
    if h["recent_prompts"]:
        L.append(f"## Recent requests ({h['prompt_count']} total)")
        for p in h["recent_prompts"]:
            L.append(f"- {p.replace(chr(10), ' ')}")
        L.append("")
    L.append("## Files changed in that session")
    L.extend([f"- `{f}`" for f in h["files_changed"]] or ["_(none recorded)_"])
    L.append("")
    if h["commands"]:
        L.append("## Commands run (most recent last)")
        for c in h["commands"]:
            mark = {True: "ok", False: "FAILED", None: "?"}[c["ok"]]
            L.append(f"- [{mark}] `{c['command'].replace(chr(10), ' ')}`")
        L.append("")
    if h["failures"]:
        L.append("## Failed commands (don't repeat blindly)")
        L.extend(f"- `{c.replace(chr(10), ' ')}`" for c in h["failures"])
        L.append("")
    g = h.get("git")
    if g:
        L.append("## Git state at handoff")
        L.append(f"- Branch: `{g['branch']}` · HEAD: {g['head'] or '?'}")
        if g["status"]:
            L.append("")
            L.append("```")
            L.append(g["status"])
            L.append("```")
        else:
            L.append("- Working tree clean")
        if g["diffstat"]:
            L.append("")
            L.append("```")
            L.append(g["diffstat"])
            L.append("```")
        L.append("")
    if h.get("diff_excerpt"):
        fence = "````" if "```" in h["diff_excerpt"] else "```"
        L.append("## Code excerpt (diff against HEAD, truncated)")
        L.append(fence + "diff")
        L.append(h["diff_excerpt"])
        L.append(fence)
        L.append("")
    p = h.get("previous")
    if p:
        L.append("## Earlier handoff in this chain")
        L.append(f"- From {AGENT_NAMES.get(p.get('agent'), p.get('agent'))} (session `{p.get('session_id') or '?'}`, {p.get('saved_at') or '?'})")
        if p.get("goal"):
            L.append(f"- Goal: {_short(p['goal'], 300)}")
        if p.get("files_changed"):
            L.append("- Files: " + ", ".join(f"`{f}`" for f in p["files_changed"][:15]))
        if p.get("last_assistant"):
            L.append(f"- Its last message: {p['last_assistant'].replace(chr(10), ' ')}")
        L.append("")
    L.append("## Next steps")
    L.append("If the notes above list next steps, follow them. Otherwise: work out what is left of the goal from the "
             "last message and the git diff, confirm with the person if it's unclear, and continue.")
    L.append("")
    L.append(f"<!-- baton {h['version']} · transcript: {h['transcript']} -->")
    return "\n".join(L) + "\n"


def save(project, agent="auto", transcript=None, quiet=False):
    if transcript:
        agent = agent if agent != "auto" else detect_agent_from_path(transcript)
        path = transcript
    else:
        agent, path = locate(project, agent)
    if not path:
        if not quiet:
            print("baton: no Claude Code, Codex or Gemini session found for this project.", file=sys.stderr)
        return None
    session = PARSERS[agent](path)
    if not session["prompts"] and not session["actions"]:
        if not quiet:
            print(f"baton: the latest {agent} session is empty; nothing to save.", file=sys.stderr)
        return None

    ensure_excluded(project)
    previous = load_previous(project)
    h = build_handoff(session, project, previous)
    d = os.path.join(project, BATON_DIR)
    os.makedirs(os.path.join(d, "history"), exist_ok=True)
    md = render_markdown(h)
    with open(os.path.join(d, "handoff.md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    with open(os.path.join(d, "handoff.json"), "w", encoding="utf-8") as fh:
        json.dump(h, fh, indent=2)
    sid = (h.get("session_id") or "unknown")[:8]
    with open(os.path.join(d, "history", f"{h['agent']}-{sid}.md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    ensure_excluded(project)
    if not quiet:
        print(f"baton: saved handoff from {AGENT_NAMES[h['agent']]} → {os.path.join(BATON_DIR, 'handoff.md')}")
        print(f"       goal: {_short(h['goal'], 90) or '?'}")
        print(f"       {len(h['files_changed'])} files changed, {len(h['commands'])} commands, {len(h['failures'])} failed")
    return h


# ==========================================================================
# Resume
# ==========================================================================
def resume_prompt(h):
    who = AGENT_NAMES.get(h.get("agent"), "another agent")
    return (f"{RESUME_MARKER} You're taking over a coding task that {who} started in this repository. "
            f"Read .baton/handoff.md in full, check `git status` and `git diff`, then briefly tell me what's done "
            f"and what's left, and continue the work from the next steps.")


LAUNCH = {
    "claude": lambda p: ["claude", p],
    "codex": lambda p: ["codex", p],
    "gemini": lambda p: ["gemini", "-i", p],
}


def _run_exec(cmd, project, timeout):
    """Run an agent to completion. A hung agent is killed (whole process group) after `timeout` seconds."""
    limit = timeout if timeout and timeout > 0 else None
    try:
        # stdin=DEVNULL: `codex exec` otherwise waits forever for extra input when stdin is an open pipe
        proc = subprocess.Popen(cmd, cwd=project, start_new_session=True, stdin=subprocess.DEVNULL)
    except OSError as exc:
        print(f"baton: couldn't start {cmd[0]}: {exc}", file=sys.stderr)
        return 1
    try:
        return proc.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        print(f"baton: {cmd[0]} didn't finish within {timeout}s; stopping it. "
              f"Re-run, or raise the limit with --timeout (0 = no limit).", file=sys.stderr)
        _kill_group(proc)
        return 124
    except KeyboardInterrupt:
        _kill_group(proc)
        return 130


def _kill_group(proc):
    import signal
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            break
        try:
            proc.wait(timeout=5)
            break
        except subprocess.TimeoutExpired:
            continue


LAUNCH_EXEC = {  # non-interactive: run the agent to completion and return
    "claude": lambda p: ["claude", "-p", p],
    "codex": lambda p: ["codex", "exec", p],
    "gemini": lambda p: ["gemini", "-p", p],
}


def pick_agent(h):
    """First installed agent that isn't the one that wrote the handoff."""
    for a in ("codex", "gemini", "claude"):
        if a != h.get("agent") and shutil.which(a):
            return a
    return None


def resume(project, to="print", run_exec=False, timeout=DEFAULT_EXEC_TIMEOUT):
    h = load_previous(project)
    if not h:
        print("baton: no handoff in this project. Run `baton save` first.", file=sys.stderr)
        return 1
    prompt = resume_prompt(h)
    if to == "auto":
        to = pick_agent(h)
        if not to:
            print("baton: no other agent CLI (codex, gemini, claude) found on your PATH.", file=sys.stderr)
            return 1
        print(f"baton: continuing in {AGENT_NAMES[to]}", file=sys.stderr)
    if to == "print":
        print(open(os.path.join(project, BATON_DIR, "handoff.md"), encoding="utf-8").read())
        print("---\nPrompt to start the next agent with:\n" + prompt)
        return 0
    cmd = (LAUNCH_EXEC if run_exec else LAUNCH)[to](prompt)
    if not shutil.which(cmd[0]):
        print(f"baton: `{cmd[0]}` isn't on your PATH. Start it yourself with this prompt:\n\n{prompt}", file=sys.stderr)
        return 1
    if run_exec:
        return _run_exec(cmd, project, timeout)
    os.chdir(project)
    os.execvp(cmd[0], cmd)  # replaces this process with the agent


def status(project):
    h = load_previous(project)
    if not h:
        print("baton: no handoff yet in this project.")
        return 0
    print(f"Handoff from {AGENT_NAMES.get(h['agent'], h['agent'])}, saved {h['saved_at']}")
    print(f"Goal: {_short(h['goal'], 200)}")
    print(f"Files changed: {len(h['files_changed'])} · commands: {len(h['commands'])} · failed: {len(h['failures'])}")
    if h.get("previous"):
        print(f"Continues an earlier handoff from {AGENT_NAMES.get(h['previous'].get('agent'), '?')}")
    notes = os.path.join(project, BATON_DIR, "notes.md")
    print("Notes: " + ("yes" if os.path.exists(notes) else "none (ask the agent to run its baton handoff command)"))
    return 0


# ==========================================================================
# Doctor
# ==========================================================================
def _read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _claude_plugin_installed(project):
    cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    files = [os.path.join(cfg, "settings.json"), os.path.join(cfg, "plugins", "installed_plugins.json"),
             os.path.join(project, ".claude", "settings.json"), os.path.join(project, ".claude", "settings.local.json")]
    return any("baton@" in _read_text(f) for f in files)


def doctor(project):
    problems = 0

    def good(msg):
        print(f"  ✓ {msg}")

    def warn(msg):
        print(f"  ! {msg}")

    def bad(msg):
        nonlocal problems
        problems += 1
        print(f"  ✗ {msg}")

    print(f"baton {VERSION} doctor · project {project}")
    if sys.version_info >= (3, 8):
        good(f"python {sys.version.split()[0]}")
    else:
        bad("python 3.8+ is required")
    good("`baton` is on your PATH") if shutil.which("baton") else warn(
        "`baton` isn't on your PATH (run ./install.sh); the agents' hooks call it by path or by name")
    if git(project, "rev-parse", "--git-dir"):
        good("project is a git repository")
        gd = git(project, "rev-parse", "--absolute-git-dir")
        if re.search(r"^/?\.baton/?$", _read_text(os.path.join(gd, "info", "exclude")), re.M):
            good(".baton/ is excluded from git")
        else:
            warn(".baton/ isn't in .git/info/exclude yet (it is added on the first save)")
    else:
        warn("not a git repository: handoffs won't include git state or a diff")

    home = os.path.expanduser("~")
    hooks = {
        "claude": (_claude_plugin_installed(project),
                   "install: /plugin marketplace add neuroxyz/baton, then /plugin install baton@baton-marketplace"),
        "codex": ("baton hook --agent codex" in _read_text(os.path.join(os.environ.get("CODEX_HOME") or os.path.join(home, ".codex"), "hooks.json")),
                  "install: run ./install.sh from the baton repo"),
        "gemini": (os.path.isdir(os.path.join(os.environ.get("GEMINI_CLI_HOME") or home, ".gemini", "extensions", "baton")),
                   "install: gemini extensions install https://github.com/neuroxyz/baton"),
    }
    for a in AGENTS:
        print(f"{AGENT_NAMES[a]}:")
        good(f"`{a}` found on PATH") if shutil.which(a) else warn(f"`{a}` isn't on your PATH")
        installed, how = hooks[a]
        good("baton hooks installed") if installed else warn(f"baton hooks not detected ({how})")
        try:
            path = FINDERS[a](project)
        except Exception:
            path = None
        if not path:
            warn("no session log for this project yet")
        else:
            try:
                sess = PARSERS[a](path)
                if sess["prompts"] or sess["actions"]:
                    good(f"session log readable ({len(sess['prompts'])} prompts, {len(sess['actions'])} actions)")
                else:
                    bad(f"session log found but nothing could be read from it ({path}); its format may have changed")
            except Exception as exc:
                bad(f"couldn't parse the session log: {exc}")
    if hooks["codex"][0]:
        warn("Codex only runs new hooks after you trust them: open `codex`, type /hooks and trust Baton's three hooks")

    print("Handoff:")
    h = load_previous(project)
    if not h:
        warn("no handoff saved yet (it is written after each agent turn, or run `baton save`)")
    else:
        good(f"handoff from {AGENT_NAMES.get(h['agent'], h['agent'])}, saved {h['saved_at']}")
        if os.path.exists(os.path.join(project, BATON_DIR, "notes.md")):
            good("agent notes present")
        else:
            warn("no agent notes yet (run /baton:handoff in the agent for the best handoff)")
    print("Everything looks fine." if not problems else f"{problems} problem(s) found.")
    return 1 if problems else 0


# ==========================================================================
# Hook entry points (never fail, never print to stdout unless intended)
# ==========================================================================
def _hook_input():
    try:
        data = sys.stdin.read() if not sys.stdin.isatty() else ""
        return json.loads(data) if data.strip() else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _hook_project(inp):
    start = (os.environ.get("CLAUDE_PROJECT_DIR") or os.environ.get("GEMINI_PROJECT_DIR")
             or inp.get("cwd") or os.getcwd())
    return project_root(start)


def hook_save(agent):
    inp = _hook_input()
    project = _hook_project(inp)
    transcript = inp.get("transcript_path")
    if transcript and not os.path.exists(transcript):
        transcript = None
    try:
        save(project, agent=agent, transcript=transcript, quiet=True)
    except Exception as exc:
        print(f"baton hook: {exc}", file=sys.stderr)
    if agent == "gemini":
        print("{}")  # Gemini expects JSON on stdout
    return 0


def hook_start(agent):
    inp = _hook_input()
    project = _hook_project(inp)
    h = load_previous(project)
    out = {}
    if h and h.get("agent") != agent:
        msg = (f"Baton: there is a handoff in .baton/handoff.md from {AGENT_NAMES.get(h['agent'], h['agent'])} "
               f"(saved {h['saved_at']}, goal: {_short(h['goal'], 160)}). If the person wants to continue that work, "
               f"read that file first.")
        event = "SessionStart"
        out = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": msg}}
    if out or agent == "gemini":
        print(json.dumps(out))
    return 0


# ==========================================================================
# CLI
# ==========================================================================
def main(argv=None):
    ap = argparse.ArgumentParser(prog="baton", description="Hand a coding session between Claude Code, Codex and Gemini CLI.")
    ap.add_argument("--version", action="version", version=f"baton {VERSION}")
    sub = ap.add_subparsers(dest="cmd")

    s = sub.add_parser("save", help="write .baton/handoff.md from the latest agent session")
    s.add_argument("--from", dest="agent", choices=("auto",) + AGENTS, default="auto")
    s.add_argument("--transcript", help="path to a specific session log")
    s.add_argument("--project", help="project folder (default: git root of the current folder)")

    r = sub.add_parser("resume", help="start another agent on the saved handoff")
    r.add_argument("--to", choices=("print", "auto") + AGENTS, default="print",
                   help="agent to start; auto picks the first other agent found on PATH")
    r.add_argument("--exec", dest="run_exec", action="store_true",
                   help="run the agent non-interactively (codex exec / claude -p / gemini -p) and exit when it finishes")
    r.add_argument("--timeout", type=int, default=DEFAULT_EXEC_TIMEOUT, metavar="SECONDS",
                   help=f"with --exec: stop the agent after this many seconds (default {DEFAULT_EXEC_TIMEOUT}, 0 = no limit)")
    r.add_argument("--project")

    dr = sub.add_parser("doctor", help="check hooks, agent CLIs and session logs for this project")
    dr.add_argument("--project")

    st = sub.add_parser("status", help="show the current handoff")
    st.add_argument("--project")

    for name in ("hook", "hook-start"):
        hp = sub.add_parser(name)
        hp.add_argument("--agent", choices=AGENTS, required=True)

    args = ap.parse_args(argv)
    if args.cmd in ("hook", "hook-start"):
        try:
            return hook_save(args.agent) if args.cmd == "hook" else hook_start(args.agent)
        except Exception as exc:  # hooks must never break the agent
            print(f"baton hook error: {exc}", file=sys.stderr)
            return 0
    project = project_root(getattr(args, "project", None))
    if args.cmd == "save":
        return 0 if save(project, args.agent, args.transcript) else 1
    if args.cmd == "resume":
        return resume(project, args.to, args.run_exec, args.timeout)
    if args.cmd == "doctor":
        return doctor(project)
    if args.cmd == "status":
        return status(project)
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())

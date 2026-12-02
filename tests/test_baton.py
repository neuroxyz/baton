import hashlib
import json
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "plugins", "baton", "scripts", "baton.py")
sys.path.insert(0, os.path.dirname(SCRIPT))
import baton  # noqa: E402


# --------------------------------------------------------------------------
# fixtures: a git project + fake homes for the three agents
# --------------------------------------------------------------------------
@pytest.fixture
def env(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    subprocess.run(["git", "init", "-q", str(proj)], check=True)
    subprocess.run(["git", "-C", str(proj), "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-q", "--allow-empty", "-m", "init"], check=True)
    (proj / "app.py").write_text("x = 1\n")
    homes = {"claude": tmp_path / "claude", "codex": tmp_path / "codex", "gemini": tmp_path / "ghome"}
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(homes["claude"]))
    monkeypatch.setenv("CODEX_HOME", str(homes["codex"]))
    monkeypatch.setenv("GEMINI_CLI_HOME", str(homes["gemini"]))
    for k in ("CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR"):
        monkeypatch.delenv(k, raising=False)
    return {"proj": str(proj), "homes": homes, "tmp": tmp_path}


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write("\n".join(json.dumps(r) for r in rows) + "\n")
    return str(path)


def claude_session(env, prompts=("Add a /health endpoint to app.py",), sid="c1a2b3c4-0000"):
    proj = env["proj"]
    d = os.path.join(env["homes"]["claude"], "projects", baton.re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(proj)))
    rows = []
    for p in prompts:
        rows.append({"type": "user", "sessionId": sid, "cwd": proj, "message": {"role": "user", "content": p}})
    rows += [
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<local-command-stdout>x</local-command-stdout>"}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Edit", "input": {"file_path": f"{proj}/app.py"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "pytest -q"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t2",
                                                  "content": "1 failed", "is_error": True}]}},
        {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "subagent noise"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text",
                                                       "text": "Added the route; one test still fails on JSON format."}]}},
    ]
    return _write_jsonl(os.path.join(d, f"{sid}.jsonl"), rows)


def codex_session(env, first_prompt, cwd=None):
    rows = [
        {"type": "session_meta", "payload": {"id": "cx-9999", "cwd": cwd or env["proj"]}},
        {"type": "response_item", "payload": {"type": "message", "role": "user",
                                              "content": [{"type": "input_text", "text": "<environment_context>cwd</environment_context>"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "user",
                                              "content": [{"type": "input_text", "text": first_prompt}]}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "shell", "call_id": "a",
                                              "arguments": json.dumps({"command": ["bash", "-lc", "pytest -q"]})}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "a",
                                              "output": json.dumps({"output": "2 passed", "metadata": {"exit_code": 0}})}},
        {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "apply_patch", "call_id": "b",
                                              "input": "*** Begin Patch\n*** Update File: app.py\n@@\n-x\n+y\n*** Add File: tests/test_health.py\n+ok\n*** End Patch"}},
        {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "b", "output": "Success"}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "exec_command", "call_id": "c",
                                              "arguments": json.dumps({"cmd": "npm run lint"})}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c",
                                              "output": "Process exited with code 1\nlint errors"}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                              "content": [{"type": "output_text", "text": "Fixed the JSON format; lint still complains."}]}},
    ]
    return _write_jsonl(os.path.join(env["homes"]["codex"], "sessions", "2026", "12", "02", "rollout-2026-12-02T10-00-00-cx.jsonl"), rows)


def gemini_session(env, legacy_hash_dir=False):
    proj = os.path.realpath(env["proj"])
    tmp = os.path.join(env["homes"]["gemini"], ".gemini", "tmp")
    d = os.path.join(tmp, hashlib.sha256(proj.encode()).hexdigest() if legacy_hash_dir else "proj")
    os.makedirs(os.path.join(d, "chats"), exist_ok=True)
    if not legacy_hash_dir:
        open(os.path.join(d, ".project_root"), "w").write(proj)
    rows = [
        {"sessionId": "gm-1234", "projectHash": "h", "startTime": "t", "kind": "main"},
        {"id": "m1", "type": "user", "content": [{"text": "Write docs for the health endpoint"}]},
        {"id": "m2", "type": "gemini", "content": "Working on it", "toolCalls": [
            {"id": "x", "name": "write_file", "args": {"file_path": f"{proj}/README.md"}, "status": "success"}]},
        {"id": "m3", "type": "user", "content": "actually never mind that"},
        {"$rewindTo": "m3"},
        {"id": "m2", "type": "gemini", "content": "Docs written.", "toolCalls": [
            {"id": "x", "name": "write_file", "args": {"file_path": f"{proj}/README.md"}, "status": "success"},
            {"id": "y", "name": "run_shell_command", "args": {"command": "make docs"}, "status": "success",
             "result": [{"functionResponse": {"response": {"output": "Exit Code: 2"}}}]}]},
        {"$set": {"lastUpdated": "t2"}},
    ]
    return _write_jsonl(os.path.join(d, "chats", "session-2026-12-02T10-00-gm.jsonl"), rows)


def run_cli(env, *args, stdin=None, extra_env=None):
    e = {**os.environ, **(extra_env or {})}
    return subprocess.run([sys.executable, SCRIPT, *args], input=stdin, capture_output=True,
                          text=True, cwd=env["proj"], env=e)


# --------------------------------------------------------------------------
# parsers
# --------------------------------------------------------------------------
def test_parse_claude(env):
    s = baton.parse_claude(claude_session(env))
    assert s["prompts"] == ["Add a /health endpoint to app.py"]
    assert s["last_assistant"].startswith("Added the route")
    assert {"kind": "edit", "path": f"{env['proj']}/app.py", "ok": True} in s["actions"]
    assert {"kind": "cmd", "command": "pytest -q", "ok": False} in s["actions"]
    assert s["session_id"] == "c1a2b3c4-0000"


def test_parse_codex(env):
    s = baton.parse_codex(codex_session(env, "Finish the health endpoint"))
    assert s["prompts"] == ["Finish the health endpoint"]  # environment_context filtered out
    cmds = {a["command"]: a["ok"] for a in s["actions"] if a["kind"] == "cmd"}
    assert cmds == {"pytest -q": True, "npm run lint": False}
    assert [a["path"] for a in s["actions"] if a["kind"] == "edit"] == ["app.py", "tests/test_health.py"]
    assert s["last_assistant"] == "Fixed the JSON format; lint still complains."


def test_parse_gemini_jsonl_with_rewind_and_upsert(env):
    s = baton.parse_gemini(gemini_session(env))
    assert s["prompts"] == ["Write docs for the health endpoint"]  # m3 removed by $rewindTo
    assert s["last_assistant"] == "Docs written."                    # m2 upserted
    assert {"kind": "cmd", "command": "make docs", "ok": False} in s["actions"]
    assert s["session_id"] == "gm-1234"


def test_codex_exit_code_variants():
    assert baton._codex_exit_ok('{"output":"x","metadata":{"exit_code":0}}') is True
    assert baton._codex_exit_ok("Exit code: 2\n...") is False
    assert baton._codex_exit_ok("Process exited with code 0") is True
    assert baton._codex_exit_ok("plain output") is None


# --------------------------------------------------------------------------
# locating sessions
# --------------------------------------------------------------------------
def test_locate_each_agent(env):
    c = claude_session(env)
    assert baton.locate(env["proj"], "claude") == ("claude", c)
    x = codex_session(env, "hi")
    assert baton.locate(env["proj"], "codex") == ("codex", x)
    g = gemini_session(env)
    assert baton.locate(env["proj"], "gemini") == ("gemini", g)


def test_locate_gemini_legacy_hash_dir(env):
    g = gemini_session(env, legacy_hash_dir=True)
    assert baton.locate(env["proj"], "gemini") == ("gemini", g)


def test_locate_auto_picks_most_recent(env):
    c = claude_session(env)
    x = codex_session(env, "hi")
    os.utime(c, (1, 1))
    assert baton.locate(env["proj"], "auto") == ("codex", x)


def test_codex_other_project_ignored(env):
    codex_session(env, "hi", cwd="/somewhere/else")
    assert baton.locate(env["proj"], "codex") == (None, None)


# --------------------------------------------------------------------------
# full handoff flow: Claude -> Codex
# --------------------------------------------------------------------------
def test_claude_to_codex_chain(env):
    claude_session(env)
    (env["tmp"] / "proj" / ".baton").mkdir()
    (env["tmp"] / "proj" / ".baton" / "notes.md").write_text("## Next steps\n1. Fix JSON format in /health")
    r = run_cli(env, "save", "--from", "claude")
    assert r.returncode == 0, r.stderr
    md = open(os.path.join(env["proj"], ".baton", "handoff.md")).read()
    assert "From **Claude Code**" in md
    assert "Add a /health endpoint" in md
    assert "Fix JSON format in /health" in md        # notes included
    assert "[FAILED] `pytest -q`" in md
    assert "`app.py`" in md                          # relative path
    assert "?? app.py" in md                         # git status
    exclude = open(os.path.join(env["proj"], ".git", "info", "exclude")).read()
    assert ".baton/" in exclude

    # resume prompt carries the marker; a Codex session started with it inherits the goal
    h = baton.load_previous(env["proj"])
    codex_session(env, baton.resume_prompt(h))
    r = run_cli(env, "save", "--from", "codex")
    assert r.returncode == 0, r.stderr
    h2 = baton.load_previous(env["proj"])
    assert h2["agent"] == "codex"
    assert h2["goal"] == "Add a /health endpoint to app.py"
    assert h2["previous"]["agent"] == "claude"
    md2 = open(os.path.join(env["proj"], ".baton", "handoff.md")).read()
    assert "Earlier handoff in this chain" in md2 and "[FAILED] `npm run lint`" in md2

    # saving the same Codex session again keeps the chain
    run_cli(env, "save", "--from", "codex")
    assert baton.load_previous(env["proj"])["previous"]["agent"] == "claude"
    assert len(os.listdir(os.path.join(env["proj"], ".baton", "history"))) == 2


def test_resume_print_and_status(env):
    claude_session(env)
    run_cli(env, "save")
    r = run_cli(env, "resume")
    assert r.returncode == 0 and "# Baton handoff" in r.stdout and baton.RESUME_MARKER in r.stdout
    r = run_cli(env, "status")
    assert "Handoff from Claude Code" in r.stdout


def test_resume_missing_agent_binary(env):
    claude_session(env)
    run_cli(env, "save")
    r = run_cli(env, "resume", "--to", "codex", extra_env={"PATH": "/nonexistent"})
    assert r.returncode == 1 and baton.RESUME_MARKER in r.stderr


def test_no_session_found(env):
    r = run_cli(env, "save")
    assert r.returncode == 1 and "no Claude Code" in r.stderr


# --------------------------------------------------------------------------
# hooks
# --------------------------------------------------------------------------
def test_hook_uses_transcript_path_and_is_quiet(env):
    t = claude_session(env)
    r = run_cli(env, "hook", "--agent", "claude",
                stdin=json.dumps({"transcript_path": t, "cwd": env["proj"], "hook_event_name": "Stop"}))
    assert r.returncode == 0 and r.stdout == ""
    assert baton.load_previous(env["proj"])["agent"] == "claude"


def test_hook_gemini_prints_json(env):
    t = gemini_session(env)
    r = run_cli(env, "hook", "--agent", "gemini", stdin=json.dumps({"transcript_path": t, "cwd": env["proj"]}))
    assert r.returncode == 0 and json.loads(r.stdout) == {}
    assert baton.load_previous(env["proj"])["agent"] == "gemini"


def test_hook_never_crashes(env):
    r = run_cli(env, "hook", "--agent", "codex", stdin="garbage")
    assert r.returncode == 0


def test_empty_new_session_does_not_overwrite(env, tmp_path):
    claude_session(env)
    run_cli(env, "save")
    empty = _write_jsonl(tmp_path / "empty.jsonl", [{"type": "session_meta", "payload": {"id": "z", "cwd": env["proj"]}}])
    run_cli(env, "hook", "--agent", "codex", stdin=json.dumps({"transcript_path": empty, "cwd": env["proj"]}))
    assert baton.load_previous(env["proj"])["agent"] == "claude"


def test_hook_start_notice_only_for_other_agent(env):
    claude_session(env)
    run_cli(env, "save")
    same = run_cli(env, "hook-start", "--agent", "claude", stdin=json.dumps({"cwd": env["proj"]}))
    assert same.stdout == ""
    other = run_cli(env, "hook-start", "--agent", "codex", stdin=json.dumps({"cwd": env["proj"]}))
    ctx = json.loads(other.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "Claude Code" in ctx and ".baton/handoff.md" in ctx

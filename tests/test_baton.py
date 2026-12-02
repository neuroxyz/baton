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


# --------------------------------------------------------------------------
# 0.2.0: secret redaction
# --------------------------------------------------------------------------
@pytest.mark.parametrize("secret", [
    "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUV",
    "sk-proj-abcdefghijklmnop1234567890",
    "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
    "github_pat_11ABCDEFG0abcdefghijkl_mnopqrstuvwxyz",
    "AKIAIOSFODNN7EXAMPLE",
    "AIzaSyA-abcdefghijklmnopqrstuvwxyz012345",
    "xoxb-1234567890-abcdefghij",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop",
])
def test_redact_known_token_shapes(secret):
    out = baton.redact(f"use {secret} here")
    assert secret not in out and "[REDACTED" in out


def test_redact_assignments_headers_urls_and_keys():
    text = ('export API_KEY=abcd1234efgh and password: "hunter2hunter2" '
            'curl -H "Authorization: Bearer abcdefghijklmnopqrstuvwx" https://user:s3cretpass@example.com/x\n'
            '-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----')
    out = baton.redact(text)
    for leaked in ("abcd1234efgh", "hunter2hunter2", "abcdefghijklmnopqrstuvwx", "s3cretpass", "MIIabc"):
        assert leaked not in out
    assert "example.com/x" in out  # host and path survive


def test_redact_leaves_normal_text_alone():
    text = "Run pytest -q; max_tokens=100; see src/auth.py line 42. The build uses 3 workers."
    assert baton.redact(text) == text


def test_handoff_never_contains_planted_secrets(env):
    claude_session(env, prompts=("Deploy with key sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUV and password=hunter2hunter2",))
    (env["tmp"] / "proj" / "app.py").write_text('SECRET_TOKEN = "zzzzTOPSECRETzzzz"\n')
    (env["tmp"] / "proj" / ".baton").mkdir()
    (env["tmp"] / "proj" / ".baton" / "notes.md").write_text("db url postgres://admin:hunter2pass@db/prod")
    assert run_cli(env, "save", "--from", "claude").returncode == 0
    d = os.path.join(env["proj"], ".baton")
    blob = "".join(open(os.path.join(d, n)).read() for n in ("handoff.md", "handoff.json"))
    for leaked in ("sk-ant-api03-ABCDEFGHIJ", "hunter2hunter2", "zzzzTOPSECRETzzzz", "hunter2pass"):
        assert leaked not in blob, leaked


# --------------------------------------------------------------------------
# 0.2.0: code excerpt
# --------------------------------------------------------------------------
def test_handoff_includes_diff_and_new_file_excerpt(env):
    proj = env["tmp"] / "proj"
    subprocess.run(["git", "-C", str(proj), "add", "app.py"], check=True)
    subprocess.run(["git", "-C", str(proj), "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "app"], check=True)
    (proj / "app.py").write_text("x = 2\n")
    (proj / "new_mod.py").write_text("def hello():\n    return 'hi'\n")
    (proj / "blob.bin").write_bytes(b"\x00\x01\x02")
    claude_session(env)
    assert run_cli(env, "save", "--from", "claude").returncode == 0
    md = open(os.path.join(env["proj"], ".baton", "handoff.md")).read()
    assert "## Code excerpt" in md and "+x = 2" in md
    assert "new file: new_mod.py" in md and "def hello" in md
    assert "blob.bin" not in md.split("## Code excerpt")[1]


def test_diff_excerpt_is_capped(env):
    proj = env["tmp"] / "proj"
    subprocess.run(["git", "-C", str(proj), "add", "app.py"], check=True)
    subprocess.run(["git", "-C", str(proj), "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "app"], check=True)
    (proj / "app.py").write_text("\n".join(f"line {i}" for i in range(5000)))
    assert len(baton.diff_excerpt(env["proj"], {"app.py"})) <= baton.MAX_DIFF


# --------------------------------------------------------------------------
# 0.2.0: goal survives a session that only ran /baton:handoff
# --------------------------------------------------------------------------
def test_goal_survives_baton_command_only_session(env):
    first = claude_session(env, sid="aaaa1111-0000")
    assert run_cli(env, "save", "--from", "claude").returncode == 0
    second = claude_session(env, prompts=("/baton:handoff",), sid="bbbb2222-0000")
    os.utime(first, (1, 1))
    assert run_cli(env, "save", "--from", "claude").returncode == 0
    h = baton.load_previous(env["proj"])
    assert h["session_id"] == "bbbb2222-0000"
    assert h["goal"] == "Add a /health endpoint to app.py"
    assert h["recent_prompts"] == ["Add a /health endpoint to app.py"]


def test_new_unrelated_session_gets_its_own_goal(env):
    first = claude_session(env, sid="aaaa1111-0000")
    run_cli(env, "save", "--from", "claude")
    claude_session(env, prompts=("Totally different task",), sid="cccc3333-0000")
    os.utime(first, (1, 1))
    run_cli(env, "save", "--from", "claude")
    assert baton.load_previous(env["proj"])["goal"] == "Totally different task"


# --------------------------------------------------------------------------
# 0.2.0: resume --to auto / --exec
# --------------------------------------------------------------------------
def _fake_agents(tmp_path, names, exit_code=0):
    bindir = tmp_path / "fakebin"
    bindir.mkdir(exist_ok=True)
    log = tmp_path / "calls.txt"
    for n in names:
        f = bindir / n
        f.write_text(f'#!/bin/sh\necho "{n} $@" >> "{log}"\nexit {exit_code}\n')
        f.chmod(0o755)
    gitdir = tmp_path / "gitonly"
    gitdir.mkdir(exist_ok=True)
    if not (gitdir / "git").exists():
        os.symlink(subprocess.check_output(["which", "git"], text=True).strip(), gitdir / "git")
    return f"{bindir}:{gitdir}", log  # isolated PATH: no real codex/gemini/claude can leak in


def test_resume_exec_runs_noninteractive_and_returns_exit_code(env):
    claude_session(env)
    run_cli(env, "save")
    path, log = _fake_agents(env["tmp"], ["codex"], exit_code=3)
    r = run_cli(env, "resume", "--to", "codex", "--exec", extra_env={"PATH": path})
    assert r.returncode == 3
    call = log.read_text()
    assert call.startswith("codex exec ") and baton.RESUME_MARKER in call


def test_resume_auto_skips_the_agent_that_wrote_the_handoff(env):
    claude_session(env)
    run_cli(env, "save")
    path, log = _fake_agents(env["tmp"], ["claude", "gemini"])
    r = run_cli(env, "resume", "--to", "auto", "--exec", extra_env={"PATH": path})
    assert r.returncode == 0 and "Gemini CLI" in r.stderr
    assert log.read_text().startswith("gemini -p ")


def test_resume_auto_with_no_other_agent(env):
    claude_session(env)
    run_cli(env, "save")
    onlygit = env["tmp"] / "onlygit"
    onlygit.mkdir()
    os.symlink(subprocess.check_output(["which", "git"], text=True).strip(), onlygit / "git")
    r = run_cli(env, "resume", "--to", "auto", extra_env={"PATH": str(onlygit)})
    assert r.returncode == 1 and "no other agent" in r.stderr


# --------------------------------------------------------------------------
# 0.2.0: doctor
# --------------------------------------------------------------------------
def test_doctor_reports_healthy_setup(env):
    claude_session(env)
    codex = env["homes"]["codex"]
    os.makedirs(codex, exist_ok=True)
    (codex / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"command": "baton hook --agent codex"}]}]}}))
    run_cli(env, "save")
    r = run_cli(env, "doctor")
    assert r.returncode == 0, r.stdout
    assert "session log readable" in r.stdout and "handoff from Claude Code" in r.stdout
    assert "trust Baton's three hooks" in r.stdout
    assert "no handoff saved yet" not in r.stdout


def test_doctor_flags_unreadable_session_log(env):
    d = os.path.join(env["homes"]["claude"], "projects", baton.re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(env["proj"])))
    _write_jsonl(os.path.join(d, "x.jsonl"), [{"type": "something-new", "payload": 1}])
    r = run_cli(env, "doctor")
    assert r.returncode == 1 and "format may have changed" in r.stdout


def test_doctor_on_empty_project_does_not_crash(env):
    r = run_cli(env, "doctor")
    assert r.returncode == 0 and "no handoff saved yet" in r.stdout


# --------------------------------------------------------------------------
# 0.2.0: compatibility + packaging
# --------------------------------------------------------------------------
def test_old_handoff_json_without_new_fields_still_works(env):
    claude_session(env)
    run_cli(env, "save")
    path = os.path.join(env["proj"], ".baton", "handoff.json")
    h = json.load(open(path))
    h.pop("diff_excerpt")
    h["version"] = "0.1.0"
    json.dump(h, open(path, "w"))
    assert "## Code excerpt" not in baton.render_markdown(h)
    assert run_cli(env, "status").returncode == 0
    assert run_cli(env, "resume").returncode == 0


def test_claude_hooks_cover_usage_limit_failures():
    root = os.path.join(HERE, "..")
    hooks = json.load(open(os.path.join(root, "plugins", "baton", "hooks", "hooks.json")))["hooks"]
    assert "StopFailure" in hooks and "hook --agent claude" in hooks["StopFailure"][0]["hooks"][0]["command"]


def test_versions_are_in_sync():
    root = os.path.join(HERE, "..")
    plugin = json.load(open(os.path.join(root, "plugins", "baton", ".claude-plugin", "plugin.json")))["version"]
    gem = json.load(open(os.path.join(root, "gemini-extension.json")))["version"]
    assert plugin == gem == baton.VERSION


# --------------------------------------------------------------------------
# 0.2.1: --exec timeout
# --------------------------------------------------------------------------
def _hanging_agent(tmp_path):
    bindir = tmp_path / "hangbin"
    bindir.mkdir()
    import shutil
    sleep, touch = shutil.which("sleep"), shutil.which("touch")
    (bindir / "codex").write_text(f'#!/bin/sh\n({sleep} 60; {touch} "{tmp_path}/child_survived") &\n{sleep} 60\n')
    (bindir / "codex").chmod(0o755)
    gitdir = tmp_path / "gitonly2"
    gitdir.mkdir()
    os.symlink(subprocess.check_output(["which", "git"], text=True).strip(), gitdir / "git")
    return f"{bindir}:{gitdir}"


def test_exec_timeout_kills_hung_agent_and_its_children(env):
    import time
    claude_session(env)
    run_cli(env, "save")
    path = _hanging_agent(env["tmp"])
    t0 = time.time()
    r = run_cli(env, "resume", "--to", "codex", "--exec", "--timeout", "2", extra_env={"PATH": path})
    assert r.returncode == 124 and "didn't finish within 2s" in r.stderr
    assert time.time() - t0 < 30
    r2 = subprocess.run(["pgrep", "-f", f"{env['tmp']}/child_survived"], capture_output=True, text=True)
    assert r2.stdout.strip() == ""  # the background child was killed with the group


def test_exec_default_timeout_is_set_and_zero_means_unlimited(env):
    assert baton.DEFAULT_EXEC_TIMEOUT == 1800
    assert baton._run_exec(["true"], env["proj"], 0) == 0
    assert baton._run_exec(["sh", "-c", "exit 4"], env["proj"], 5) == 4


def test_exec_does_not_hand_the_agent_an_open_stdin(env):
    """Regression: `codex exec` printed "Reading additional input from stdin..." and hung when stdin was an open pipe."""
    import shutil
    claude_session(env)
    run_cli(env, "save")
    bindir = env["tmp"] / "stdinbin"
    bindir.mkdir()
    (bindir / "codex").write_text(f'#!/bin/sh\n{shutil.which("cat")} > /dev/null\nexit 0\n')  # blocks while stdin is open
    (bindir / "codex").chmod(0o755)
    gitdir = env["tmp"] / "gitonly3"
    gitdir.mkdir()
    os.symlink(subprocess.check_output(["which", "git"], text=True).strip(), gitdir / "git")
    p = subprocess.Popen([sys.executable, SCRIPT, "resume", "--to", "codex", "--exec", "--timeout", "10"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         cwd=env["proj"], env={**os.environ, "PATH": f"{bindir}:{gitdir}"})
    try:
        p.wait(timeout=20)  # not communicate(): that would close our stdin pipe and hide the bug
    except subprocess.TimeoutExpired:
        p.kill()
        pytest.fail("agent blocked on stdin")
    finally:
        err = p.stderr.read()
        p.stdin.close()
    assert p.returncode == 0, err

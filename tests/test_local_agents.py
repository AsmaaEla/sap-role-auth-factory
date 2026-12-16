"""Local coding agents (Claude Code, Codex, Copilot CLI) as the AI: the tool endpoint and the CLI contract.

A fake ``claude`` executable stands in for the real CLI: it reads the MCP config the factory passes,
connects to the one-off endpoint over MCP, and calls tools the way the model would.
"""

import json
import os
import stat
import sys
import textwrap

import pytest

from raf.agent import llm, local
from raf.agent.base import Diagnosis
from raf.agent.llm import SUBMIT_TOOL, StationError

FAKE = textwrap.dedent('''
    import asyncio, json, os, sys
    from mcp import Client

    args = sys.argv[1:]
    if args == ["--version"]:
        print("9.9.9 (Claude Code)"); sys.exit(0)
    if args[:2] == ["auth", "status"]:
        print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "subscriptionType": "pro",
                          "orgName": "Personal", "email": "me@example.com",
                          "keyEnv": bool(os.environ.get("ANTHROPIC_API_KEY"))})); sys.exit(0)
    with open(os.environ.get("FAKE_ENV_LOG", os.devnull), "w") as f:
        f.write(os.environ.get("ANTHROPIC_API_KEY", ""))
    cfg = json.load(open(args[args.index("--mcp-config") + 1]))
    url = cfg["mcpServers"]["raf"]["url"]
    sys.stdin.read()
    scenario = os.environ["FAKE_SCENARIO"]
    log = open(os.environ["FAKE_LOG"], "a")

    async def main():
        async with Client(url) as c:
            names = sorted(t.name for t in (await c.list_tools()).tools)
            print(json.dumps({"tools": names}), file=log, flush=True)
            if scenario == "silent":
                return
            r = await c.call_tool("get_user", {"user_id": "RAF_AP01"})
            print(json.dumps({"get_user": r.content[0].text, "error": r.is_error}), file=log, flush=True)
            r = await c.call_tool("assign_role", {"user_id": "RAF_AP01", "role": "Z_X"})
            print(json.dumps({"assign_role_error": r.is_error, "text": r.content[0].text}), file=log, flush=True)
            if scenario in ("retry", "ok"):
                if scenario == "retry":
                    r = await c.call_tool("submit_diagnosis", {"outcome": "nonsense"})
                    print(json.dumps({"first_submit_error": r.is_error}), file=log, flush=True)
                r = await c.call_tool("submit_diagnosis", {"outcome": "hand_over", "diagnosis": "needs a person",
                                                           "handover_reason": "other"})
                print(json.dumps({"result": {"type": "result", "result": r.content[0].text, "total_cost_usd": 0}}))

    asyncio.run(main())
''')


class FakeTools:
    def __init__(self):
        self.calls = []

    async def list_tools(self, names=None):
        tools = [{"name": "get_user", "description": "Read a user",
                  "input_schema": {"type": "object", "properties": {"user_id": {"type": "string"}, "ticket_id": {"type": "string"}}}},
                 {"name": "assign_role", "description": "write", "input_schema": {"type": "object"}}]
        return [t for t in tools if names is None or t["name"] in names]

    async def call_raw(self, name, args):
        self.calls.append((name, args))
        return True, json.dumps({"user": args["user_id"], "roles": []})


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "claude"
    exe.write_text(f"#!{sys.executable}\n{FAKE}")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin:/bin")
    for var in ("FLY_APP_NAME", "RAF_HOSTED", "RAF_LOCAL_AGENTS", "RAF_MODEL", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    return exe


async def run(agent, tools):
    return await agent.run(system="You diagnose.", content=[{"type": "text", "text": "Ticket 7"}], tools=tools,
                           tool_names=("get_user",), submit=SUBMIT_TOOL, validate=Diagnosis.model_validate,
                           ticket_id="7", max_turns=5)


def test_installed_agents_become_models(fake_claude, monkeypatch):
    assert local.model_ids() == ["local:claude", "local:claude:opus", "local:claude:sonnet", "local:claude:haiku"]
    assert llm.ai_available() and llm.available_models()[0] == "local:claude"  # no OpenRouter key: local first
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert llm.available_models()[0].startswith("~") and "local:claude" in llm.available_models()
    assert isinstance(llm.make_agent("local:claude:opus"), local.LocalAgent)


@pytest.mark.parametrize("env", ["FLY_APP_NAME", "RAF_HOSTED"])
def test_never_offered_on_a_hosted_site(fake_claude, monkeypatch, env):
    monkeypatch.setenv(env, "x")
    assert local.model_ids() == [] and not llm.ai_available()


def test_can_be_switched_off_or_narrowed(fake_claude, monkeypatch):
    monkeypatch.setenv("RAF_LOCAL_AGENTS", "0")
    assert local.model_ids() == []
    monkeypatch.setenv("RAF_LOCAL_AGENTS", "codex")
    assert local.model_ids() == []  # codex is not on PATH here


@pytest.mark.anyio
async def test_the_cli_gets_only_the_station_tools_and_submits(fake_claude, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_SCENARIO", "retry")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "fake.log"))
    tools = FakeTools()
    diag = await run(local.LocalAgent("local:claude"), tools)
    assert diag.outcome == "hand_over" and diag.diagnosis == "needs a person"
    err = (tmp_path / "fake.log").read_text()
    assert '"tools": ["get_user", "submit_diagnosis"]' in err      # the write tool is not on the endpoint
    assert '"assign_role_error": true' in err                       # and calling it anyway is refused
    assert '"first_submit_error": true' in err                      # an invalid submit goes back to the model
    assert tools.calls == [("get_user", {"user_id": "RAF_AP01", "ticket_id": "7"})]  # ticket id added


@pytest.mark.anyio
async def test_no_submit_is_a_station_error(fake_claude, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_SCENARIO", "silent")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "fake.log"))
    with pytest.raises(StationError, match="without a valid submit_diagnosis"):
        await run(local.LocalAgent("local:claude"), FakeTools())


@pytest.mark.anyio
async def test_missing_cli_is_a_station_error(fake_claude, monkeypatch):
    with pytest.raises(StationError, match="Codex is not installed"):
        await run(local.LocalAgent("local:codex"), FakeTools())


def test_cli_commands_switch_off_the_built_in_tools(tmp_path):
    c = local.claude_command("opus", "sys", tmp_path / "m.json")
    assert c[c.index("--tools") + 1] == "" and "--strict-mcp-config" in c and c[c.index("--model") + 1] == "opus"
    assert c[c.index("--allowedTools") + 1] == "mcp__raf"
    x = local.codex_command("", "http://127.0.0.1:1/t/mcp", tmp_path, [], tmp_path / "l")
    joined = " ".join(x)
    assert "features.shell_tool=false" in joined and 'approval_policy="never"' in joined and "--sandbox read-only" in joined
    assert '"approve"' in joined and "--ignore-user-config" in joined and x[-1] == "-"


def test_a_local_agent_is_offered_but_never_the_default(fake_claude, monkeypatch):
    from fastapi.testclient import TestClient

    from raf.web.app import create_app

    monkeypatch.delenv("RAF_WEB_PASSWORD", raising=False)
    with TestClient(create_app()) as c:
        c.post("/api/session")
        m = c.get("/api/meta").json()
        assert m["ai_available"] and m["agent"] == "rules" and "local:claude:opus" in m["models"]
        assert {"key": "claude", "label": "Claude Code", "ready": True} in m["agents"]
        assert c.post("/api/agent", json={"agent": "ai", "model": "local:claude:opus"}).json()["model"] == "local:claude:opus"


LOCAL = {"host": "localhost:8000", "X-RAF-Setup": "1"}


@pytest.fixture
def settings_client(fake_claude, monkeypatch):
    from fastapi.testclient import TestClient

    from raf.web import sap_setup
    from raf.web.app import create_app

    monkeypatch.delenv("RAF_WEB_PASSWORD", raising=False)
    monkeypatch.setattr(sap_setup, "LOOPBACK", sap_setup.LOOPBACK | {"testclient"})
    monkeypatch.setattr(sap_setup, "store_available", lambda: True)
    with TestClient(create_app()) as c:
        c.post("/api/session", headers=LOCAL)
        yield c


def test_settings_show_each_agent_and_its_login(settings_client):
    s = settings_client.get("/api/settings/agents", headers=LOCAL).json()
    assert s["allowed"] and not s["openrouter"]["configured"]
    claude = next(p for p in s["providers"] if p["key"] == "claude")
    assert claude["installed"] and claude["version"] == "9.9.9" and claude["connected"] and claude["auth"] == "cli"
    assert claude["login"] == {"method": "Claude account (Pro)", "organization": "Personal", "email": "me@example.com",
                               "provider": "Anthropic API"}
    assert not next(p for p in s["providers"] if p["key"] == "codex")["installed"]


def test_api_key_mode_gives_the_cli_the_saved_key(settings_client, no_local_agents, monkeypatch, tmp_path):
    c = settings_client
    r = c.post("/api/settings/agents/claude", headers=LOCAL, json={"auth": "api_key"}).json()
    assert r["auth"] == "api_key" and not r["connected"]
    assert "local:claude" not in c.get("/api/meta", headers=LOCAL).json()["models"]  # no key yet: not offered
    r = c.post("/api/settings/agents/claude", headers=LOCAL, json={"api_key": "sk-ant-personal"}).json()
    assert r["connected"] and r["key_saved"] and no_local_agents["agent:claude"] == "sk-ant-personal"
    assert local.child_env(local.PROVIDERS["claude"])["ANTHROPIC_API_KEY"] == "sk-ant-personal"
    c.post("/api/settings/agents/claude", headers=LOCAL, json={"auth": "cli"})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-the-shell")
    assert "ANTHROPIC_API_KEY" not in local.child_env(local.PROVIDERS["claude"])  # CLI login means its own login


def test_executable_path_must_exist(settings_client, fake_claude):
    c = settings_client
    assert c.post("/api/settings/agents/claude", headers=LOCAL, json={"path": "/nope/claude"}).status_code == 400
    assert c.post("/api/settings/agents/claude", headers=LOCAL, json={"path": str(fake_claude)}).json()["path"] == str(fake_claude)


def test_openrouter_key_from_the_settings_page(settings_client):
    c = settings_client
    assert c.post("/api/settings/agents/openrouter", headers=LOCAL, json={"api_key": "sk-or-1"}).json()["configured"]
    m = c.get("/api/meta", headers=LOCAL).json()
    assert m["openrouter"] and any(x.startswith("~") for x in m["models"])


def test_agent_settings_are_local_only(settings_client, monkeypatch):
    c = settings_client
    assert c.post("/api/settings/agents/claude", headers={"host": "localhost:8000"}, json={"auth": "api_key"}).status_code == 403
    monkeypatch.setenv("FLY_APP_NAME", "role-auth-factory")
    s = c.get("/api/settings/agents", headers=LOCAL).json()
    assert not s["allowed"] and "providers" not in s
    assert c.post("/api/settings/agents/openrouter", headers=LOCAL, json={"api_key": "x"}).status_code == 403


def test_effort_flags():
    from raf.agent import local
    c = local.claude_command("opus", "sys", "/tmp/m.json", effort="high")
    assert c[c.index("--effort") + 1] == "high"
    assert "--effort" not in local.claude_command("", "sys", "/tmp/m.json")
    x = local.codex_command("", "http://127.0.0.1:1/x", "/tmp", [], "/tmp/last", effort="low")
    assert 'model_reasoning_effort="low"' in x
    assert not any("model_reasoning_effort" in a for a in local.codex_command("", "http://127.0.0.1:1/x", "/tmp", [], "/tmp/last"))

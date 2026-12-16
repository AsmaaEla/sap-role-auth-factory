"""Model lists come from the agents: OpenRouter's list, Codex's own catalog, Claude Code's aliases or key."""

import json

import httpx
import pytest

from raf.agent import catalog, llm, local

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    catalog._cache.clear()
    for var in ("FLY_APP_NAME", "RAF_HOSTED", "RAF_MODELS", "RAF_MODEL"):
        monkeypatch.delenv(var, raising=False)


def mock_http(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(catalog.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


async def test_openrouter_lists_tool_calling_models(monkeypatch):
    seen = {}

    def handler(req):
        seen["params"] = dict(req.url.params)
        return httpx.Response(200, json={"data": [
            {"id": "openai/gpt-x", "name": "OpenAI: GPT X", "pricing": {"prompt": "0.000002"}},
            {"id": "acme/free", "name": "Acme Free", "pricing": {"prompt": "0"}}]})

    mock_http(monkeypatch, handler)
    r = await catalog.models("openrouter")
    assert seen["params"] == {"supported_parameters": "tools"}
    ids = [m["id"] for m in r["models"]]
    assert ids[0].startswith("~") and "openai/gpt-x" in ids and r["default"] == ids[0]
    assert next(m for m in r["models"] if m["id"] == "openai/gpt-x")["note"] == "$2.00 / M input tokens"
    assert "2 models" in r["source"]


async def test_openrouter_unreachable_falls_back_to_the_fixed_list(monkeypatch):
    mock_http(monkeypatch, lambda req: httpx.Response(503))
    r = await catalog.models("openrouter")
    assert [m["id"] for m in r["models"]] == llm.openrouter_models() and "fixed list" in r["source"]


async def test_codex_models_come_from_its_catalog(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": [
        {"slug": "gpt-b", "display_name": "GPT-B", "visibility": "list", "priority": 2},
        {"slug": "gpt-a", "display_name": "GPT-A", "visibility": "list", "priority": 1},
        {"slug": "internal", "display_name": "Hidden", "visibility": "hide", "priority": 0}]}))
    r = await catalog.models("codex")
    assert [m["id"] for m in r["models"]] == ["local:codex", "local:codex:gpt-a", "local:codex:gpt-b"]
    assert "catalog" in r["source"]


async def test_claude_login_gets_aliases_and_a_key_gets_its_model_list(monkeypatch, no_local_agents):
    r = await catalog.models("claude")
    assert [m["id"] for m in r["models"]] == ["local:claude", "local:claude:opus", "local:claude:sonnet", "local:claude:haiku"]

    local.save_config("claude", auth="api_key")
    no_local_agents["agent:claude"] = "sk-ant-x"
    seen = {}

    def handler(req):
        seen["key"] = req.headers["x-api-key"]
        return httpx.Response(200, json={"data": [{"id": "claude-new-1", "display_name": "Claude New 1"}]})

    mock_http(monkeypatch, handler)
    r = await catalog.models("claude")
    assert seen["key"] == "sk-ant-x" and "local:claude:claude-new-1" in [m["id"] for m in r["models"]]


def test_any_model_of_an_available_agent_is_allowed(monkeypatch):
    assert not llm.model_allowed("openai/gpt-x")            # no OpenRouter key
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert llm.model_allowed("openai/gpt-x") and llm.model_allowed("~anthropic/claude-sonnet-latest")
    assert not llm.model_allowed("bad model; rm -rf")
    assert not llm.model_allowed("local:codex:gpt-a")        # local agents are off in tests

"""The models each agent offers, read from the agent itself instead of a fixed list.

- OpenRouter: its public model list, the models that support tool calling (the agent needs tools).
- Claude Code: with an API key, Anthropic's model list for that key; with the CLI login, the aliases
  Claude Code resolves itself (opus, sonnet, haiku: always the latest of each).
- Codex: the catalog the Codex CLI keeps in ``$CODEX_HOME/models_cache.json`` (the models it lists
  in its own picker), else the catalog bundled with the binary. Read locally: nothing is sent.
- Copilot CLI: the choices its ``--model`` option accepts.

Each list is cached for a few minutes. When a source cannot be read, the fixed defaults are used
and ``source`` says so.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from raf.agent import llm, local

TTL = 600.0
_cache: dict[str, tuple[float, dict[str, Any]]] = {}

CLAUDE_ALIASES = [("", "Default", "the model Claude Code is set to use"), ("opus", "Opus", "always the latest Opus"),
                  ("sonnet", "Sonnet", "always the latest Sonnet"), ("haiku", "Haiku", "always the latest Haiku")]
SHORTCUTS = {"~anthropic/claude-sonnet-latest": "Claude Sonnet (latest)", "~openai/gpt-sol-latest": "GPT Sol (latest)",
             "~google/gemini-flash-latest": "Gemini Flash (latest)", "~deepseek/deepseek-flash-latest": "DeepSeek Flash (latest)"}


def _model(mid: str, label: str, note: str = "", group: str = "") -> dict[str, str]:
    return {"id": mid, "label": label, "note": note, "group": group}


async def models(provider: str, refresh: bool = False) -> dict[str, Any]:
    """{"provider", "models": [{id, label, note, group}], "source", "default"}"""
    key = provider + (":key" if provider in local.PROVIDERS and local.config(provider)["auth"] == "api_key" else "")
    hit = _cache.get(key)
    if hit and not refresh and time.monotonic() - hit[0] < TTL:
        return hit[1]
    if provider == "openrouter":
        out = await _openrouter()
    elif provider == "claude":
        out = await _claude()
    elif provider == "codex":
        out = await _codex()
    elif provider == "copilot":
        out = await _copilot()
    else:
        raise ValueError(f"unknown provider {provider!r}")
    out["provider"] = provider
    out.setdefault("default", out["models"][0]["id"] if out["models"] else "")
    _cache[key] = (time.monotonic(), out)
    return out


def known(model: str) -> bool:
    """A model id seen in a cached list (validation without a network call)."""
    return any(model in {m["id"] for m in out["models"]} for _, out in _cache.values())


# ---------------------------------------------------------------------------- OpenRouter
async def _openrouter() -> dict[str, Any]:
    shortcuts = [_model(m, SHORTCUTS.get(m, m), "always the newest version", "Always the latest")
                 for m in llm.openrouter_models()]
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{llm.OPENROUTER_URL}/models", params={"supported_parameters": "tools"})
            r.raise_for_status()
            data = r.json()["data"]
    except (httpx.HTTPError, ValueError, KeyError) as e:
        return {"models": shortcuts, "source": f"fixed list (OpenRouter's model list could not be read: {e})"}
    listed = []
    for m in sorted(data, key=lambda m: str(m.get("name") or m["id"]).lower()):
        vendor = m["id"].split("/")[0]
        price = (m.get("pricing") or {}).get("prompt")
        note = f"${float(price) * 1e6:.2f} / M input tokens" if price not in (None, "", "0") else "free"
        listed.append(_model(m["id"], str(m.get("name") or m["id"]), note, vendor))
    return {"models": shortcuts + listed, "source": f"OpenRouter, {len(listed)} models with tool calling",
            "default": shortcuts[0]["id"] if shortcuts else ""}


# ---------------------------------------------------------------------------- local agents
def _local(provider: str, slugs: list[tuple[str, str, str]]) -> list[dict[str, str]]:
    return [_model(local.PREFIX + provider + (f":{s}" if s else ""), label, note) for s, label, note in slugs]


async def _claude() -> dict[str, Any]:
    p = local.PROVIDERS["claude"]
    if local.config("claude")["auth"] == "api_key" and (key := local.saved_key(p)):
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get("https://api.anthropic.com/v1/models", params={"limit": 100},
                                headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
                r.raise_for_status()
                rows = r.json()["data"]
            slugs = [("", "Default", "the model Claude Code is set to use")]
            slugs += [(m["id"], str(m.get("display_name") or m["id"]), m["id"]) for m in rows]
            return {"models": _local("claude", slugs), "source": f"Anthropic API, {len(rows)} models for this key"}
        except (httpx.HTTPError, ValueError, KeyError) as e:
            return {"models": _local("claude", CLAUDE_ALIASES), "source": f"Claude Code aliases (the key's model list could not be read: {e})"}
    return {"models": _local("claude", CLAUDE_ALIASES), "source": "Claude Code's model aliases (its login has no model list)"}


def _codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME", "").strip() or Path.home() / ".codex")


async def _codex() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    source = ""
    try:
        rows = json.loads((_codex_home() / "models_cache.json").read_text()).get("models") or []
        source = "Codex's model catalog on this computer"
    except (OSError, ValueError, AttributeError):
        exe = local.executable(local.PROVIDERS["codex"])
        if exe:
            code, out = await local._out([exe, "debug", "models", "--bundled"], local.child_env(local.PROVIDERS["codex"]))
            try:
                rows = (json.loads(out).get("models") or []) if code == 0 else []
                source = "the catalog bundled with Codex" if rows else ""
            except (ValueError, AttributeError):
                rows = []
    listed = sorted((m for m in rows if m.get("visibility") == "list" and m.get("slug")), key=lambda m: m.get("priority", 99))
    slugs = [("", "Default", "the model Codex is set to use")]
    slugs += [(m["slug"], str(m.get("display_name") or m["slug"]), str(m.get("description") or "")[:90]) for m in listed]
    return {"models": _local("codex", slugs), "source": source or "default model only (no Codex catalog found)"}


async def _copilot() -> dict[str, Any]:
    exe = local.executable(local.PROVIDERS["copilot"])
    slugs = [("", "Default", "the model Copilot CLI is set to use")]
    source = "default model only"
    if exe:
        code, out = await local._out([exe, "--help"], local.child_env(local.PROVIDERS["copilot"]))
        if m := re.search(r"--model <model>.*?choices:\s*([^)]*)\)", out, re.S):
            names = re.findall(r'"([^"]+)"', m.group(1))
            slugs += [(n, n, "") for n in names]
            source = f"Copilot CLI, {len(names)} models"
    return {"models": _local("copilot", slugs), "source": source}

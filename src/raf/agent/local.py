"""The AI stations through a coding agent installed on this computer: Claude Code, Codex or GitHub Copilot CLI.

Same contract as the OpenRouter agent (LLMAgent.run): the model may call the station's allowed raf-mcp
tools, then must call the submit tool, whose arguments are validated. The difference is who runs the
loop: the CLI does, with the account it is logged in with (a subscription, no API key here).

How the CLI reaches the tools. For each station the factory serves a one-off MCP endpoint on
127.0.0.1 (random port, random path) with exactly the station's tools plus the submit tool, and
forwards each call to the factory's own raf-mcp client. The CLI's built-in tools (shell, files, web)
are switched off, so the model sees nothing but SAP reads and simulations and cannot write to SAP:
the write tools are never on the endpoint.

Model ids: ``local:claude``, ``local:claude:opus``, ``local:codex``, ``local:copilot`` (no model part:
the CLI's own default).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import secrets
import shutil
import socket
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from raf.agent.llm import LLMAgent, StationError
from raf.tools import RafTools

log = logging.getLogger(__name__)

PREFIX = "local:"
SERVER = "raf"  # the MCP server name the CLI sees


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    binary: str
    models: tuple[str, ...] = ("",)  # "" = the CLI's default model
    key_env: str = ""                # the API key variable the CLI reads instead of its login
    key_label: str = "API key"
    login: str = ""                  # what to run in a terminal to log in
    install: str = ""


PROVIDERS = {
    "claude": Provider("claude", "Claude Code", "claude", ("", "opus", "sonnet", "haiku"), "ANTHROPIC_API_KEY",
                       "Anthropic API key", "claude auth login", "https://docs.anthropic.com/en/docs/claude-code/setup"),
    "codex": Provider("codex", "Codex", "codex", ("",), "CODEX_API_KEY", "OpenAI API key", "codex login",
                      "https://developers.openai.com/codex/cli"),
    "copilot": Provider("copilot", "GitHub Copilot CLI", "copilot", ("",), "COPILOT_GITHUB_TOKEN",
                        "GitHub token (Copilot Requests permission)", "copilot  (then /login)",
                        "https://docs.github.com/en/copilot/how-tos/set-up/install-copilot-cli"),
}
CONFIG = "agents.json"


def enabled() -> bool:
    """Off on a hosted site (nobody's CLI login to borrow there) and with RAF_LOCAL_AGENTS=0."""
    from raf.localconfig import hosted

    if hosted():
        return False
    return os.environ.get("RAF_LOCAL_AGENTS", "").strip().lower() not in ("0", "false", "no", "off")


def config(key: str) -> dict[str, Any]:
    """Saved from the settings page: {"path": "", "auth": "cli" | "api_key"}."""
    from raf.localconfig import read_json

    c = read_json(CONFIG).get(key) or {}
    return {"path": str(c.get("path") or ""), "auth": "api_key" if c.get("auth") == "api_key" else "cli"}


def save_config(key: str, **changes: Any) -> None:
    from raf.localconfig import read_json, write_json

    data = read_json(CONFIG)
    data[key] = {**config(key), **changes}
    write_json(CONFIG, data)


def executable(p: Provider) -> str | None:
    """The path set on the settings page, else the one on PATH."""
    path = config(p.key)["path"]
    if path:
        return path if os.path.isfile(path) and os.access(path, os.X_OK) else None
    return shutil.which(p.binary)


def saved_key(p: Provider) -> str | None:
    from raf.localconfig import secret_get

    return secret_get(f"agent:{p.key}")


def usable(p: Provider) -> bool:
    return bool(executable(p)) and (config(p.key)["auth"] == "cli" or bool(saved_key(p)))


def installed() -> list[Provider]:
    if not enabled():
        return []
    wanted = os.environ.get("RAF_LOCAL_AGENTS", "").strip().lower()
    keys = [k.strip() for k in wanted.split(",")] if wanted and wanted not in ("1", "true", "yes", "on") else list(PROVIDERS)
    return [PROVIDERS[k] for k in keys if k in PROVIDERS and usable(PROVIDERS[k])]


def child_env(p: Provider) -> dict[str, str]:
    """The CLI's environment: with "API key" the saved key, with "CLI login" no key at all (so the login is used)."""
    env = dict(os.environ)
    env.pop(p.key_env, None)
    if config(p.key)["auth"] == "api_key" and (k := saved_key(p)):
        env[p.key_env] = k
    return env


async def _out(cmd: list[str], env: dict[str, str], timeout: float = 15) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT, env=env)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        return proc.returncode or 0, out.decode(errors="replace").strip()
    except (OSError, TimeoutError) as e:
        return -1, str(e)


async def status(p: Provider) -> dict[str, Any]:
    """What the settings page shows: installed, version, how it authenticates, who it is logged in as.

    Reads the CLI's own status commands (`claude auth status`, `codex login status`); sends no prompt."""
    cfg = config(p.key)
    exe = executable(p)
    st: dict[str, Any] = {
        "key": p.key, "label": p.label, "models": list(p.models), "auth": cfg["auth"], "path": cfg["path"],
        "system_path": shutil.which(p.binary), "executable": exe, "installed": bool(exe), "version": "",
        "key_saved": bool(saved_key(p)), "key_label": p.key_label, "login_command": p.login, "install_url": p.install,
        "connected": False, "login": {},
    }
    if not exe:
        return st
    env = child_env(p)
    code, out = await _out([exe, "--version"], env)
    st["version"] = out.splitlines()[0].replace("(Claude Code)", "").replace("codex-cli", "").strip() if code == 0 and out else ""
    if cfg["auth"] == "api_key":
        st["connected"] = st["key_saved"]
        st["login"] = {"method": p.key_label + (" (saved in the credential store)" if st["key_saved"] else " (not saved yet)")}
        return st
    if p.key == "claude":
        code, out = await _out([exe, "auth", "status", "--json"], env)
        with contextlib.suppress(ValueError):
            d = json.loads(out)
            method = {"claude.ai": "Claude account", "oauth": "Claude account", "apiKey": "API key"}.get(d.get("authMethod", ""),
                                                                                                    d.get("authMethod", ""))
            plan = str(d.get("subscriptionType") or "").capitalize()
            st["connected"] = bool(d.get("loggedIn"))
            st["login"] = {"method": f"{method} ({plan})" if plan else method, "organization": d.get("orgName") or "",
                           "email": d.get("email") or "",
                           "provider": {"firstParty": "Anthropic API", "bedrock": "Amazon Bedrock", "vertex": "Google Vertex AI",
                                        "foundry": "Microsoft Foundry"}.get(d.get("apiProvider") or "", d.get("apiProvider") or "")}
    elif p.key == "codex":
        code, out = await _out([exe, "login", "status"], env)
        st["connected"] = code == 0 and "not logged in" not in out.lower()
        st["login"] = {"method": out.splitlines()[-1] if out else ""}
    else:
        st["connected"] = None  # the Copilot CLI has no status command: shown as "not checked"
    return st


def model_ids() -> list[str]:
    return [PREFIX + p.key + (f":{m}" if m else "") for p in installed() for m in p.models]


def is_local(model: str) -> bool:
    return model.startswith(PREFIX)


def label(model: str) -> str:
    _, key, m = (model.split(":", 2) + [""])[:3]
    p = PROVIDERS.get(key)
    return f"{p.label if p else key} · {m or 'default model'}"


# ============================================================================ the tool endpoint
class ToolBridge:
    """A one-off MCP endpoint on 127.0.0.1 with the station's tools and the submit tool."""

    def __init__(self, tools: RafTools | None, mcp_tools: list[dict[str, Any]], submit: dict[str, Any],
                 validate: Callable[[dict[str, Any]], Any], ticket_id: str, max_calls: int):
        fn = submit["function"]
        self.submit_name = fn["name"]
        self.raf = tools
        self.allowed = {t["name"] for t in mcp_tools}
        self.takes_ticket = {t["name"] for t in mcp_tools if "ticket_id" in t["input_schema"].get("properties", {})}
        self.defs = [(t["name"], t["description"], t["input_schema"]) for t in mcp_tools]
        self.defs.append((fn["name"], fn["description"], fn["parameters"]))
        self.validate, self.ticket_id, self.max_calls = validate, ticket_id, max_calls
        self.calls = 0
        self.result: Any = None
        self.submitted = False
        self.last_error = ""
        self.url = ""
        self._server: Any = None
        self._task: asyncio.Task | None = None

    async def _call(self, name: str, args: dict[str, Any]) -> tuple[bool, str]:
        self.calls += 1
        if self.submitted:
            return True, "Already submitted. You are done: stop now."
        if name == self.submit_name:
            try:
                self.result = self.validate(args)
            except ValidationError as e:
                self.last_error = f"invalid {name}: {e.errors(include_url=False)}"
                return False, self.last_error
            except ValueError as e:
                self.last_error = str(e)
                return False, self.last_error
            self.submitted = True
            return True, "Accepted. You are done: stop now, without further text."
        if self.calls > self.max_calls:
            return False, f"Too many tool calls. Call {self.submit_name} now with what you have."
        if name not in self.allowed or self.raf is None:
            return False, f"{name} is not available here"
        if name in self.takes_ticket:
            args.setdefault("ticket_id", self.ticket_id)
        return await self.raf.call_raw(name, args)

    def _app(self, path: str) -> Any:
        import mcp_types as types
        from mcp.server.lowlevel import Server

        async def list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
            return types.ListToolsResult(tools=[types.Tool(name=n, description=d, input_schema=s) for n, d, s in self.defs])

        async def call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
            ok, text = await self._call(params.name, dict(params.arguments or {}))
            return types.CallToolResult(content=[types.TextContent(type="text", text=(text or "{}") if ok else f"ERROR: {text}")],
                                        is_error=not ok)

        server = Server("raf-station", on_list_tools=list_tools, on_call_tool=call_tool)
        return server.streamable_http_app(streamable_http_path=path, stateless_http=True, json_response=True,
                                          host="127.0.0.1")

    async def __aenter__(self) -> ToolBridge:
        import uvicorn

        path = f"/{secrets.token_urlsafe(24)}/mcp"
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(self._app(path), log_level="warning", lifespan="on", access_log=False)
        self._server = uvicorn.Server(config)
        self._server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._task = asyncio.create_task(self._server.serve(sockets=[sock]))
        for _ in range(200):
            if self._server.started:
                break
            if self._task.done():
                self._task.result()
            await asyncio.sleep(0.02)
        self.url = f"http://127.0.0.1:{port}{path}"
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._server:
            self._server.should_exit = True
        if self._task:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._task, 5)


# ============================================================================ the CLIs
def _prompt_text(system: str, content: list[dict[str, Any]], submit_name: str, with_system: bool) -> str:
    texts = [p["text"] for p in content if p.get("type") == "text"]
    lines = []
    if with_system:
        lines += ["<instructions>", system, "</instructions>", ""]
    lines += texts
    lines += ["", f"Use only the tools of the '{SERVER}' MCP server. Finish by calling {submit_name} exactly once."]
    return "\n".join(lines)


def _images(content: list[dict[str, Any]]) -> list[tuple[str, bytes]]:
    out = []
    for p in content:
        if p.get("type") == "image_url":
            url = p["image_url"]["url"]
            head, _, data = url.partition(",")
            media = head.removeprefix("data:").split(";")[0] or "image/png"
            out.append((media, base64.b64decode(data)))
    return out


def claude_command(model: str, system: str, mcp_config: Path, effort: str = "") -> list[str]:
    cmd = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
           "--no-session-persistence", "--tools", "", "--strict-mcp-config", "--mcp-config", str(mcp_config),
           "--allowedTools", f"mcp__{SERVER}", "--permission-mode", "dontAsk", "--setting-sources", "project",
           "--system-prompt", system]
    cmd += ["--effort", effort] if effort in ("low", "medium", "high", "xhigh", "max") else []
    return cmd + (["--model", model] if model else [])


def claude_input(system: str, content: list[dict[str, Any]], submit_name: str) -> bytes:
    blocks: list[dict[str, Any]] = []
    for media, data in _images(content):
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": media,
                                                   "data": base64.b64encode(data).decode()}})
    blocks.append({"type": "text", "text": _prompt_text(system, content, submit_name, with_system=False)})
    msg = {"type": "user", "message": {"role": "user", "content": blocks}}
    return (json.dumps(msg) + "\n").encode()


CODEX_OFF = ("shell_tool", "unified_exec", "apps", "plugins", "hooks", "browser_use", "browser_use_external",
             "computer_use", "in_app_browser", "view_image")


def codex_command(model: str, url: str, workdir: Path, images: list[Path], last: Path, effort: str = "") -> list[str]:
    cmd = ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules",
           "--sandbox", "read-only", "--cd", str(workdir), "--output-last-message", str(last),
           "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
           "-c", f"mcp_servers.{SERVER}.url={json.dumps(url)}",
           "-c", f'mcp_servers.{SERVER}.default_tools_approval_mode="approve"']
    for feature in CODEX_OFF:
        cmd += ["-c", f"features.{feature}=false"]
    if effort in ("minimal", "low", "medium", "high", "xhigh"):
        cmd += ["-c", f'model_reasoning_effort="{effort}"']
    for img in images:
        cmd += ["--image", str(img)]
    cmd += ["--model", model] if model else []
    return [*cmd, "-"]  # the prompt on stdin


def copilot_command(model: str, prompt: str, mcp_config: Path) -> list[str]:
    cmd = ["copilot", "-p", prompt, "--additional-mcp-config", f"@{mcp_config}", "--allow-tool", SERVER,
           "--deny-tool", "shell", "--deny-tool", "write"]
    return cmd + (["--model", model] if model else [])


class LocalAgent(LLMAgent):
    """An LLMAgent whose loop runs in a coding-agent CLI on this computer."""

    def __init__(self, model: str, timeout: float | None = None, effort: str | None = None, **_: Any):
        super().__init__(model=model, key="local", effort=effort)
        _, self.provider, *rest = model.split(":", 2)
        self.cli_model = rest[0] if rest else ""
        if self.provider not in PROVIDERS:
            raise ValueError(f"unknown local agent {self.provider!r}")
        self.timeout = timeout or float(os.environ.get("RAF_LOCAL_AGENT_TIMEOUT", "600"))

    async def run(self, *, system: str, content: list[dict[str, Any]], tools: RafTools | None,
                  tool_names: tuple[str, ...], submit: dict[str, Any], validate: Callable[[dict[str, Any]], Any],
                  ticket_id: str, max_turns: int | None = None) -> Any:
        p = PROVIDERS[self.provider]
        exe = executable(p)
        if not exe:
            raise StationError(f"{p.label} is not installed on this computer.")
        mcp_tools = await tools.list_tools(tool_names) if tools and tool_names else []
        submit_name = submit["function"]["name"]
        async with ToolBridge(tools, mcp_tools, submit, validate, ticket_id,
                              max_calls=3 * (max_turns or self.max_turns)) as bridge:
            with tempfile.TemporaryDirectory(prefix="raf-agent-") as tmp:
                work = Path(tmp)
                mcp_config = work / "mcp.json"
                server = {"type": "http", "url": bridge.url}
                if self.provider == "copilot":
                    server["tools"] = ["*"]
                mcp_config.write_text(json.dumps({"mcpServers": {SERVER: server}}))
                stdin: bytes | None = None
                last = work / "last.txt"
                if self.provider == "claude":
                    cmd = claude_command(self.cli_model, system, mcp_config, self.effort or "")
                    stdin = claude_input(system, content, submit_name)
                elif self.provider == "codex":
                    images = []
                    for i, (media, data) in enumerate(_images(content)):
                        f = work / f"attachment-{i}.{media.split('/')[-1]}"
                        f.write_bytes(data)
                        images.append(f)
                    cmd = codex_command(self.cli_model, bridge.url, work, images, last, self.effort or "")
                    stdin = _prompt_text(system, content, submit_name, with_system=True).encode()
                else:
                    cmd = copilot_command(self.cli_model, _prompt_text(system, content, submit_name, with_system=True),
                                          mcp_config)
                cmd[0] = exe
                out, err, code = await self._exec(cmd, stdin, work, child_env(p))
                self._account(out)
                if bridge.submitted:
                    return bridge.result
                said = (last.read_text() if last.exists() else "") or _claude_result(out) or err
        detail = bridge.last_error or " ".join(said.split())[-300:] or f"exit code {code}"
        raise StationError(f"{p.label} finished without a valid {submit_name} ({detail}).")

    async def _exec(self, cmd: list[str], stdin: bytes | None, cwd: Path, env: dict[str, str]) -> tuple[str, str, int]:
        log.info("local agent: %s", " ".join(c if len(c) < 80 else c[:77] + "..." for c in cmd))
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(stdin or b""), self.timeout)
        except TimeoutError as e:
            proc.kill()
            await proc.wait()
            raise StationError(f"{PROVIDERS[self.provider].label} did not finish within {int(self.timeout)} s.") from e
        return out.decode(errors="replace"), err.decode(errors="replace"), proc.returncode or 0

    def _account(self, out: str) -> None:
        self.usage["requests"] += 1
        for line in out.splitlines():
            if '"type":"result"' in line.replace(" ", ""):
                with contextlib.suppress(ValueError):
                    self.usage["cost"] += float(json.loads(line).get("total_cost_usd") or 0.0)


def _claude_result(out: str) -> str:
    for line in reversed(out.splitlines()):
        with contextlib.suppress(ValueError):
            d = json.loads(line)
            if isinstance(d, dict) and d.get("type") == "result":
                return str(d.get("result") or "")
    return ""

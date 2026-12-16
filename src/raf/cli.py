"""raf command line: server, orchestrator, eval, demo."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from dataclasses import asdict
from pathlib import Path

from raf.config import Settings


def _agent(name: str):
    if name == "ai":
        from raf.agent.llm import make_agent

        return make_agent(os.environ.get("RAF_MODEL") or None)
    from raf.agent.rules import RuleBasedAgent

    return RuleBasedAgent(namespace=Settings.from_env().role_namespace)


def cmd_server(a: argparse.Namespace) -> None:
    from raf.server import main

    main(a.transport, a.host, a.port)


async def _orchestrate(a: argparse.Namespace) -> None:
    from mcp import StdioServerParameters

    from raf.orchestrator.engine import Orchestrator
    from raf.orchestrator.state import StateStore
    from raf.server import make_board
    from raf.tools import RafTools

    settings = Settings.from_env()
    board = make_board(settings)
    target: StdioServerParameters | str
    if url := os.environ.get("RAF_MCP_URL"):
        target = url
    else:
        target = StdioServerParameters(command=sys.executable, args=["-m", "raf.cli", "server"], env=dict(os.environ))
    async with RafTools.connect(target) as tools:
        orch = Orchestrator(settings, board, tools, _agent(a.agent), StateStore(settings.orchestrator_db))
        while True:
            n = await orch.tick()
            logging.info("processed %d ticket(s)", n)
            if a.once:
                return
            await asyncio.sleep(a.interval)


def cmd_orchestrator(a: argparse.Namespace) -> None:
    asyncio.run(_orchestrate(a))


def cmd_eval(a: argparse.Namespace) -> None:
    from raf.eval import report, run_eval

    results, m = asyncio.run(run_eval(_agent(a.agent), Path(a.tickets), Path(a.seed), Path(a.sod), a.ticket or None))
    print(report(results, m, a.agent))
    if a.json:
        Path(a.json).write_text(json.dumps({"metrics": m, "results": [asdict(r) for r in results]}, indent=2, default=str))


def cmd_demo(a: argparse.Namespace) -> None:
    """Walk the two demo tickets through the pipeline on the invented system, printing the board."""
    import html
    import re

    from raf.eval import APPROVER, load_tickets, make_env
    from raf.orchestrator.engine import Orchestrator
    from raf.orchestrator.state import StateStore
    from raf.server import build_server, build_service
    from raf.store import AuditLog, ChangeStore
    from raf.tools import RafTools

    def text(body: str) -> str:
        body = re.sub(r"<pre>.*?</pre>", "[change spec JSON]", body, flags=re.S)
        return html.unescape(re.sub(r"\n{2,}", "\n", re.sub(r"<[^>]+>", "", body.replace("<li>", "\n  - ")))).strip()

    async def run() -> None:
        tickets = [t for t in load_tickets(Path(a.tickets)) if t.get("demo")]
        for t in tickets:
            settings, sap, board, item_id = make_env(t, Path(a.seed), Path(a.sod))
            service = build_service(settings, sap=sap, board=board, store=ChangeStore(":memory:"),
                                    audit=AuditLog(None, sap_user="RAF_TECH"))
            async with RafTools.connect(build_server(service)) as tools:
                orch = Orchestrator(settings, board, tools, _agent(a.agent), StateStore(":memory:"))
                print(f"\n=== {t['id']}: {t['title']} ({t['sap_user']}) ===")
                await orch.tick()
                item = board.get_item(item_id)
                assert item
                print(f"[board] status: {item.status}\n{text(item.updates[0].body)}\n", flush=True)
                await asyncio.sleep(a.pause)
                if item.status == settings.labels.awaiting_approval:
                    print(f"[consultant {APPROVER}] sets the status to Approved", flush=True)
                    await asyncio.sleep(a.pause / 2)
                    board.approve(item_id, APPROVER)
                    await orch.tick()
                    item = board.get_item(item_id)
                    assert item
                    print(f"[board] status: {item.status}\n{text(item.updates[0].body)}\n")
                    print(f"[SAP] ZRAF_LOG: {[(e['fm'], e['ticket_id']) for e in sap.log]}")
                print(f"[board] status trail: {' -> '.join(board.status_trail(item_id))}", flush=True)
                await asyncio.sleep(a.pause)

    asyncio.run(run())


def cmd_sap_check(a: argparse.Namespace) -> None:
    from raf.sap.check import run

    rep = run(Settings.from_env(), a.user, a.role)
    print(rep.render())
    sys.exit(0 if rep.ok else 1)


def cmd_web(a: argparse.Namespace) -> None:
    import uvicorn

    uvicorn.run("raf.web.app:app", host=a.host, port=a.port, proxy_headers=True, forwarded_allow_ips="*")


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=os.environ.get("RAF_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per SAP call is noise
    p = argparse.ArgumentParser(prog="raf", description="Role & Auth Factory")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("server", help="run raf-mcp")
    s.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.set_defaults(fn=cmd_server)

    c = sub.add_parser("sap-check", help="connect to a real SAP system and report what the factory can do (read-only)")
    c.add_argument("--user", help="SAP user to read (default: the technical user)")
    c.add_argument("--role", help="a role to read, e.g. Z_RAF_AP_CLERK")
    c.set_defaults(fn=cmd_sap_check)

    w = sub.add_parser("web", help="run the web interface (demo sandbox per visitor)")
    w.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    w.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    w.set_defaults(fn=cmd_web)

    o = sub.add_parser("orchestrator", help="poll the board and move tickets")
    o.add_argument("--agent", choices=["ai", "rules"], default="ai")
    o.add_argument("--interval", type=int, default=30)
    o.add_argument("--once", action="store_true")
    o.set_defaults(fn=cmd_orchestrator)

    for name, fn, helptext in (("eval", cmd_eval, "run the test tickets and compute metrics"),
                               ("demo", cmd_demo, "walk the demo tickets through the pipeline")):
        e = sub.add_parser(name, help=helptext)
        e.add_argument("--agent", choices=["ai", "rules"], default="rules")
        e.add_argument("--tickets", default="seed/tickets.yaml")
        e.add_argument("--seed", default="seed/sap_seed.yaml")
        e.add_argument("--sod", default="seed/sod_rules.yaml")
        if name == "demo":
            e.add_argument("--pause", type=float, default=0.0, help="seconds to wait between steps (for recordings)")
        if name == "eval":
            e.add_argument("--ticket", action="append", help="only this ticket (repeatable)")
            e.add_argument("--json", help="also write results as JSON")
        e.set_defaults(fn=fn)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()

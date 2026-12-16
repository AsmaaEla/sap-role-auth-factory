"""Run the stand-in SAP (tests/fake_sap.py) as an HTTPS-like SOAP-RFC endpoint for local demos.

    uv run python scripts/fake_sap_server.py --port 18300
    RAF_LIVE_SAP=1 RAF_SAP_BACKEND=standard RAF_SAP_BASE_URL=http://127.0.0.1:18300 \\
      RAF_SAP_SID=S4H RAF_SAP_CLIENT=100 RAF_SAP_USER=RAF_TECH RAF_SAP_PASSWORD=x uv run raf web

/fake/pfcg and /fake/transport play what a consultant does in PFCG. Never for production.
"""

import argparse
import sys
from pathlib import Path

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.fake_sap import FakeSap  # noqa: E402

fake = FakeSap(ROOT / "seed" / "sap_seed.yaml")


async def soap(request: Request) -> Response:
    req = httpx.Request("POST", str(request.url), content=await request.body(), headers=dict(request.headers))
    r = fake.handle(req)
    return Response(r.content, r.status_code, media_type="text/xml")


async def pfcg(request: Request) -> JSONResponse:
    b = await request.json()
    fake.add_auth(b["role"], b["object"], b["fields"])
    fake.generate()
    return JSONResponse({"ok": True})


async def transport(request: Request) -> JSONResponse:
    b = await request.json()
    fake.add_transport(b["trkorr"], b["roles"])
    return JSONResponse({"ok": True})


app = Starlette(routes=[Route("/sap/bc/soap/rfc", soap, methods=["POST"]),
                        Route("/fake/pfcg", pfcg, methods=["POST"]), Route("/fake/transport", transport, methods=["POST"])])

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=18300)
    uvicorn.run(app, host="127.0.0.1", port=p.parse_args().port, log_level="warning")


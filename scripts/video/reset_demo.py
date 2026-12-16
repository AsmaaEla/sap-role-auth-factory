"""Put Z_RAF_AP_CLERK back to the demo's starting point: Anna can enter supplier invoices in FB60, but the
company-code-level park activity (F_BKPF_BUK ACTVT 77) is missing, so FB60 hides its Park button.

    source scripts/video/live_env.sh && uv run python scripts/video/reset_demo.py
"""
import logging
from pathlib import Path

from raf.config import Settings
from raf.sap.base import RoleContent
from raf.server import make_sap
from raf.spec import AuthCheck

logging.disable(logging.WARNING)
before = RoleContent.model_validate_json((Path(__file__).parent / "z_raf_ap_clerk_before.json").read_text())
sap = make_sap(Settings.from_env())
after = sap.restore_role(before, "demo-reset")
park = sap.auth_test("RAF_AP01", [AuthCheck(object="F_BKPF_BUK", fields={"BUKRS": "1010", "ACTVT": "77"})], "demo-reset")[0]
print(after.role, after.tcodes, "| RAF_AP01 can park in 1010:", park.granted)

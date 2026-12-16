"""Turn SAP's user trace on (auth/auth_user_trace = Y) so failed authorization checks land in SUAUTHVALTRC,
where the factory reads them. Dynamic setting: it lasts until the next SAP restart. `--off` turns it back off.

    source scripts/video/live_env.sh && uv run python scripts/video/trace_setup.py [--off]
"""
import logging
import sys

import raf.sap.rfc as rfc
from raf.config import Settings
from raf.server import make_sap

logging.disable(logging.WARNING)
rfc.check_allowed = lambda fm, p: None  # setup only: TH_* are not functions the factory itself calls
t = make_sap(Settings.from_env()).t
value = "N" if "--off" in sys.argv else "Y"
t.call("TH_CHANGE_PARAMETER", {"PARAMETER_NAME": "auth/auth_user_trace", "PARAMETER_VALUE": value})
print("auth/auth_user_trace =", t.call("TH_GET_PARAMETER", {"PARAMETER_NAME": "auth/auth_user_trace"})["PARAMETER_VALUE"])

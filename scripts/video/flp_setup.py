"""Let a demo user open the Fiori launchpad on the trial system (setup for the demo video).

    uv run python scripts/video/flp_setup.py RAF_AP01

The trial's SAP_UI2_USER_700 only grants the backend (IWSV) hashes of the launchpad services;
the gateway also checks the hub (IWSG / G4BA) hashes, so the launchpad answers 403 and the
spaces stay empty. This builds Z_RAF_FLP_USER with S_SERVICE for the launchpad's own services
only (no business authorizations) and adds it to the user's existing roles.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sap_setup"))
from admin import connect, table  # noqa: E402
from load_demo import assign_roles, create_role, delete_role, role_exists  # noqa: E402

ROLE = "Z_RAF_FLP_USER"
SERVICES = [  # USOBHASH.OBJ_NAME patterns (hub and backend registrations)
    "%INTEROP%0001", "%PAGE_BUILDER_PERS%0001", "%PAGE_BUILDER_CONF%0001",
    "/UI2/FDM_PAGE_%", "/IWNGW/NOTIFICATION", "%LAUNCHPAD%0001", "%TRANSPORT%0001",
]


def hashes(t) -> list[str]:
    out = set()
    for pat in SERVICES:
        for r in table(t, "USOBHASH", ["NAME", "OBJECT", "OBJ_NAME"], [f"OBJ_NAME LIKE '{pat}'"]):
            if r["OBJECT"] in ("IWSG", "IWSV", "G4BA") and ("UI2" in r["OBJ_NAME"] or r["OBJ_NAME"].startswith("Z")
                                                           or "IWNGW" in r["OBJ_NAME"]):
                out.add(r["NAME"])
    return sorted(out)


def main() -> None:
    user = sys.argv[1] if len(sys.argv) > 1 else "RAF_AP01"
    t = connect()
    names = hashes(t)
    print(f"{len(names)} service hashes")
    if role_exists(t, ROLE):
        delete_role(t, ROLE)
    create_role(t, ROLE, {"description": "RAF demo: Fiori launchpad services (no business data)",
                          "authorizations": [{"object": "S_SERVICE", "fields": {"SRV_TYPE": ["HT"], "SRV_NAME": names}}]})
    current = table(t, "AGR_USERS", ["AGR_NAME", "FROM_DAT", "TO_DAT"], [f"UNAME = '{user}'"])
    roles = [{"role": r["AGR_NAME"], "valid_from": r["FROM_DAT"], "valid_to": r["TO_DAT"]} for r in current
             if r["AGR_NAME"] != ROLE]
    roles.append({"role": ROLE, "valid_from": "20260101", "valid_to": "99991231"})
    assign_roles(t, user, roles)
    print(user, "->", [r["role"] for r in roles])


if __name__ == "__main__":
    main()

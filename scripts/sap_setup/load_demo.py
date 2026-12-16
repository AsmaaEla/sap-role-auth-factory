"""Load the demo data from seed/sap_seed.yaml into the trial SAP system (client 100).

    uv run python scripts/sap_setup/load_demo.py            # create what is missing
    uv run python scripts/sap_setup/load_demo.py --recreate # drop and rebuild the Z_RAF_ roles

Roles: created empty, then PRGN_AUTO_GENERATE_PROFILE_NEW with the seed's values as manual
authorizations (S_TCODE included), then the menu transactions are added. That order keeps
the role to exactly what the seed says: adding the menu first makes the profile generator
merge every SU24 proposal of the transactions (150+ objects with open org levels).

Users: dialog users with a random initial password stored in the macOS Keychain
(service "SAP Factory demo users", account = user name); passwords are never printed.
Role assignments go through BAPI_USER_ACTGROUPS_ASSIGN with the seed's validity dates.
"""
import argparse
import secrets
import string
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))
from admin import connect, table  # noqa: E402

from raf.sap.base import SapError  # noqa: E402

SEED = Path(__file__).resolve().parents[2] / "seed" / "sap_seed.yaml"
KEYCHAIN_SERVICE = "SAP Factory demo users"
STANDARD = {"SAP_ALL", "SAP_BR_AP_ACCOUNTANT"}  # shipped by SAP, not created here


def manual_auths(role: dict) -> list[dict]:
    rows = [{"OBJECT": "S_TCODE", "LFDNR": "001", "FIELD": "TCD", "LOW": tc, "HIGH": ""} for tc in role.get("tcodes", [])]
    for n, auth in enumerate(role.get("authorizations", []), start=1):
        for field, values in auth["fields"].items():
            for v in values:
                low, _, high = str(v).partition("..")
                rows.append({"OBJECT": auth["object"], "LFDNR": f"{n:03d}", "FIELD": field, "LOW": low, "HIGH": high})
    return rows


def role_exists(t, name: str) -> bool:
    return bool(table(t, "AGR_DEFINE", ["AGR_NAME"], [f"AGR_NAME = '{name}'"], 1))


def delete_role(t, name: str) -> None:
    t.call("PRGN_ACTIVITY_GROUP_DELETE", {"ACTIVITY_GROUP": name, "SHOW_DIALOG": "", "ENQUEUE_AND_TRANSPORT": ""})


def create_role(t, name: str, role: dict) -> None:
    try:  # creates the role, then complains that it has no menu; that is expected
        t.call("PRGN_RFC_CREATE_ACTIVITY_GROUP", {"ACTIVITY_GROUP": name, "ACTIVITY_GROUP_TEXT": role["description"][:80],
                                                  "NO_DIALOG": "X"}, tables_out=("RETURN",))
    except SapError as e:
        if "NO_AUTH_DATA_SELECTED" not in str(e):
            raise
    if not role_exists(t, name):
        raise SapError(f"{name}: role was not created")
    t.call("PRGN_AUTO_GENERATE_PROFILE_NEW", {"ACTIVITY_GROUP": name, "MANUAL_AUTHS": manual_auths(role),
                                              "NO_DIALOG": "X", "GENERATE_PROFILE": "X"}, tables_out=("RETURN",))
    for tc in role.get("tcodes", []):
        t.call("PRGN_RFC_ADD_TRANSACTION", {"ACTIVITY_GROUP": name, "TCODE": tc, "NO_DIALOG": "X"}, tables_out=("RETURN",))


def user_exists(t, name: str) -> bool:
    return bool(table(t, "USR02", ["BNAME"], [f"BNAME = '{name}'"], 1))


def new_password() -> str:
    alphabet = string.ascii_letters + string.digits
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(14)) + secrets.choice("!#%+") + secrets.choice(string.digits)
        if any(c.islower() for c in pw) and any(c.isupper() for c in pw):
            return pw


def create_user(t, name: str) -> None:
    pw = new_password()
    res = t.call("BAPI_USER_CREATE1", {
        "USERNAME": name,
        "LOGONDATA": {"USTYP": "A", "GLTGV": "2026-01-01", "GLTGB": "9999-12-31"},
        "PASSWORD": {"BAPIPWD": pw},
        "ADDRESS": {"FIRSTNAME": "RAF demo", "LASTNAME": name},
    }, tables_out=("RETURN",))
    errors = [r for r in res.get("RETURN") or [] if r.get("TYPE") in ("E", "A")]
    if errors:
        raise SapError(f"{name}: " + "; ".join(r.get("MESSAGE", "") for r in errors))
    t.call("BAPI_TRANSACTION_COMMIT", {"WAIT": "X"})
    subprocess.run(["security", "add-generic-password", "-U", "-a", name, "-s", KEYCHAIN_SERVICE, "-w", pw], check=True)


def assign_roles(t, name: str, roles: list[dict]) -> None:
    res = t.call("BAPI_USER_ACTGROUPS_ASSIGN", {"USERNAME": name, "ACTIVITYGROUPS": [
        {"AGR_NAME": r["role"], "FROM_DAT": r["valid_from"], "TO_DAT": r["valid_to"]} for r in roles]}, tables_out=("RETURN",))
    errors = [r for r in res.get("RETURN") or [] if r.get("TYPE") in ("E", "A")]
    if errors:
        raise SapError(f"{name}: " + "; ".join(r.get("MESSAGE", "") for r in errors))
    t.call("BAPI_TRANSACTION_COMMIT", {"WAIT": "X"})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--recreate", action="store_true", help="drop and rebuild existing Z_RAF_ roles")
    args = ap.parse_args()
    seed = yaml.safe_load(SEED.read_text())
    t = connect()

    for name, role in seed["roles"].items():
        if name in STANDARD:
            continue
        if role_exists(t, name):
            if not args.recreate:
                print(f"role {name}: exists, skipped")
                continue
            delete_role(t, name)
        create_role(t, name, role)
        prof = table(t, "AGR_1016", ["PROFILE", "GENERATED"], [f"AGR_NAME = '{name}'"])
        print(f"role {name}: created, profile {prof[0]['PROFILE'] if prof else '-'}")

    for name, user in seed["users"].items():
        if user_exists(t, name):
            print(f"user {name}: exists")
        else:
            create_user(t, name)
            print(f"user {name}: created (password in Keychain)")
        assign_roles(t, name, user["roles"])
        print(f"user {name}: roles {', '.join(r['role'] + ' to ' + r['valid_to'] for r in user['roles'])}")


if __name__ == "__main__":
    main()

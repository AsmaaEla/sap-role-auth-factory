"""Log in to the trial's Fiori launchpad as a demo user (handles the first-logon password change).

Passwords come from / go to the macOS Keychain (service "SAP Factory demo users"); never printed.
"""
import secrets
import string
import subprocess

BASE = "https://34.38.139.250:44300"
FLP = f"{BASE}/sap/bc/ui2/flp?sap-client=100&sap-language=EN"
SERVICE = "SAP Factory demo users"


def keychain(user: str) -> str:
    return subprocess.run(["security", "find-generic-password", "-a", user, "-s", SERVICE, "-w"],
                          capture_output=True, text=True, check=True).stdout.strip()


def store(user: str, pw: str) -> None:
    subprocess.run(["security", "add-generic-password", "-U", "-a", user, "-s", SERVICE, "-w", pw], check=True)


def new_password() -> str:
    a = string.ascii_letters + string.digits
    while True:
        pw = "".join(secrets.choice(a) for _ in range(12)) + "#7"
        if any(c.islower() for c in pw) and any(c.isupper() for c in pw):
            return pw


def login(page, user: str, url: str = FLP) -> None:
    page.goto(url, wait_until="domcontentloaded")
    old = keychain(user)
    page.fill("#USERNAME_FIELD-inner", user)
    page.fill("#PASSWORD_FIELD-inner", old)
    page.click("#LOGIN_LINK")
    page.wait_for_timeout(4000)
    if page.locator("#NEW_PASSWORD_FIELD-inner").count():  # first logon: SAP asks for a new password
        pw = new_password()
        page.fill("#PASSWORD_FIELD-inner", old)
        page.fill("#NEW_PASSWORD_FIELD-inner", pw)
        page.fill("#CONFIRM_PASSWORD_FIELD-inner", pw)
        page.click("#CHANGE_PASSWORD_LINK")
        page.wait_for_timeout(5000)
        if page.locator("#NEW_PASSWORD_FIELD-inner").count():
            raise RuntimeError("password change was refused; Keychain left unchanged")
        store(user, pw)
        print("password changed and stored in Keychain")
    if page.locator("#PASSWORD_FIELD-inner").count():
        raise RuntimeError(f"logon as {user} failed")

"""Browser walkthrough of the real-SAP workspace against scripts/fake_sap_server.py (screenshots + optional video)."""

import argparse
import shutil
import sys
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base", default="http://127.0.0.1:8000")
    p.add_argument("--fake", default="http://127.0.0.1:18300")
    p.add_argument("--out", default=".context/ui-live")
    p.add_argument("--video", action="store_true")
    a = p.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    size = {"width": 1440, "height": 900}
    linger = 2200 if a.video else 300
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context(viewport=size, record_video_dir=str(out / "raw") if a.video else None, record_video_size=size)
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        def shot(n):
            page.wait_for_timeout(linger)
            page.screenshot(path=str(out / f"{n}.png"))
            print("  ", n)

        page.goto(a.base)
        page.get_by_role("button", name="Real SAP").click()
        expect(page.get_by_text("Connected to S4H client 100")).to_be_visible()
        page.locator('nav a[data-nav="sap"]').click()
        expect(page.get_by_text("read live through standard SAP functions")).to_be_visible(timeout=30_000)
        shot("01-real-sap-roles")
        page.locator('nav a[data-nav="new"]').click()
        page.fill("#f-title", "Cannot post vendor invoice in company code 1710")
        page.fill("#f-user", "RAF_AP01")
        page.fill("#f-desc", "FB60 says no authorization for company code 1710.")
        page.fill("#f-su53", "Transaction: FB60\nAuthorization object: F_BKPF_BUK\nField BUKRS value 1710\nField ACTVT value 01")
        shot("02-new-ticket")
        page.get_by_role("button", name="Submit ticket").click()
        expect(page.get_by_text("Your approval is needed")).to_be_visible(timeout=240_000)
        shot("03-proposal")
        page.get_by_role("button", name="✓ Approve change").click()
        expect(page.get_by_role("heading", name="Make the change in SAP").first).to_be_visible(timeout=60_000)
        page.evaluate("window.scrollTo(0, 0)")
        shot("04-make-change-in-sap")
        page.get_by_role("button", name="✓ Done in SAP, check it").click()
        expect(page.get_by_text("change not found in SAP yet")).to_be_visible(timeout=60_000)
        shot("05-not-found-yet")
        tid = page.url.rsplit("/", 1)[1]
        detail = page.evaluate(f"fetch('/api/tickets/{tid}').then(r => r.json())")
        httpx.post(f"{a.fake}/fake/pfcg", json={"role": detail["spec"]["role"], **detail["spec"]["authorization"]})
        page.get_by_role("button", name="✓ Done in SAP, check it").click()
        expect(page.get_by_role("heading", name="Transport").first).to_be_visible(timeout=60_000)
        shot("06-verified-enter-transport")
        httpx.post(f"{a.fake}/fake/transport", json={"trkorr": "S4HK900777", "roles": [detail["spec"]["role"]]})
        page.fill("#trkorr", "S4HK900777")
        page.get_by_role("button", name="✓ Check transport and close ticket").click()
        expect(page.get_by_text("The change is in place and the ticket is closed.")).to_be_visible(timeout=60_000)
        shot("07-done")
        video = page.video
        ctx.close()
        b.close()
        if a.video and video:
            shutil.move(video.path(), out / "live-walkthrough.webm")
            shutil.rmtree(out / "raw", ignore_errors=True)
    if errors:
        print("browser errors:", *errors, sep="\n  ")
        return 1
    print("ok, no browser errors")
    return 0


if __name__ == "__main__":
    sys.exit(main())

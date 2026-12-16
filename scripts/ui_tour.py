"""Drive the web interface through the demo script in a real browser.

Takes a screenshot at each step and, with --video, records the whole walkthrough.
Doubles as an end-to-end check: it fails on any browser console error or if a step
never reaches the expected state.

    uv run raf web --port 8000 &
    uv run python scripts/ui_tour.py --base http://127.0.0.1:8000 --out .context/ui --video
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base", default="http://127.0.0.1:8000")
    p.add_argument("--out", default=".context/ui")
    p.add_argument("--video", action="store_true", help="record a video of the walkthrough")
    p.add_argument("--pace", type=float, default=1.6, help="seconds to linger on each step (video only)")
    p.add_argument("--headed", action="store_true")
    p.add_argument("--password", default="", help="RAF_WEB_PASSWORD of the server, if set")
    p.add_argument("--agent", choices=["rules", "ai"], default="rules", help="which diagnosis to select in the sidebar")
    p.add_argument("--skip-results", action="store_true", help="skip running the test set (slow with the AI agent)")
    a = p.parse_args()

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    linger = int((a.pace if a.video else 0.2) * 1000)
    size = {"width": 1440, "height": 900}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not a.headed)
        ctx = browser.new_context(viewport=size, record_video_dir=str(out / "raw") if a.video else None,
                                  record_video_size=size,
                                  http_credentials={"username": "demo", "password": a.password} if a.password else None)
        page = ctx.new_page()
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))

        def shot(name: str, full: bool = False) -> None:
            page.wait_for_timeout(linger)
            text = page.inner_text("main")
            if re.search(r"(^|\n)\s*(null|undefined|NaN)\s*(\n|$)", text):
                errors.append(f"{name}: page shows a stray null/undefined")
            page.screenshot(path=str(out / f"{name}.png"), full_page=full)
            print("  ", name)

        def slow_scroll(page: Page, to: str) -> None:
            page.locator(to).first.scroll_into_view_if_needed()
            page.wait_for_timeout(linger // 2)

        print("tour:")
        page.goto(a.base)
        page.get_by_role("button", name="Reset my sandbox")  # sidebar rendered
        expect(page.get_by_text("No tickets yet")).to_be_visible()
        choice = page.locator(f'#agent-seg button[data-agent="{a.agent}"]')
        if choice.is_disabled():
            print(f"agent {a.agent} is not available on this server")
            return 1
        choice.click()
        expect(choice).to_have_class("on")
        shot("01-start")

        # --- demo ticket 1: fixed end to end
        page.get_by_role("button", name="Cannot post vendor invoice in company code 1710").first.click()
        expect(page.get_by_text("Your approval is needed")).to_be_visible(timeout=240_000)
        ticket_url = page.url
        shot("02-proposal")
        page.mouse.wheel(0, 500)
        shot("03-proposal-detail")
        page.get_by_role("button", name="✓ Approve change").click()
        expect(page.get_by_text("Tested. Ready to release")).to_be_visible(timeout=240_000)
        page.evaluate("window.scrollTo(0, 0)")
        shot("04-evidence")

        page.locator('nav a[data-nav="sap"]').click()
        expect(page.get_by_text("changed by RAF").first).to_be_visible()
        page.locator(".auth.new").first.scroll_into_view_if_needed()
        shot("05-sap-role-changed")
        page.get_by_role("button", name="Transports & log").click()
        shot("06-sap-transport")

        page.goto(ticket_url)
        expect(page.get_by_text("Tested. Ready to release")).to_be_visible()
        page.get_by_role("button", name="✓ Transport released, close ticket").click()
        expect(page.get_by_text("The change is in place and the ticket is closed.")).to_be_visible(timeout=30_000)
        shot("07-done")

        # --- demo ticket 2: refused (SoD)
        page.locator('nav a[data-nav="new"]').click()
        page.get_by_role("button", name="Payment clerk needs vendor maintenance").click()
        expect(page.get_by_text("Handed to a person").first).to_be_visible(timeout=240_000)
        shot("08-sod-handed-over")

        page.locator('nav a[data-nav="tickets"]').click()
        shot("09-ticket-list")

        # --- results
        if not a.skip_results:
            page.locator('nav a[data-nav="results"]').click()
            page.get_by_role("button", name="▶ Run the test set").click()
            expect(page.get_by_text("Correct first proposal")).to_be_visible(timeout=900_000)
            shot("10-results")

        # --- integrations: a ticket arriving through the generic webhook
        page.locator('nav a[data-nav="integrations"]').click()
        expect(page.get_by_text("Any system (generic webhook)")).to_be_visible()
        shot("12-integrations")
        page.get_by_role("button", name="Send test webhook").click()
        expect(page.get_by_text("created from the webhook")).to_be_visible(timeout=20_000)
        page.wait_for_timeout(600)
        page.locator('nav a[data-nav="integrations"]').click()
        expect(page.locator("td").get_by_text("created").first).to_be_visible()
        shot("13-webhook-received")
        page.locator('nav a[data-nav="tickets"]').click()
        expect(page.get_by_text("⇄ webhook").first).to_be_visible()
        shot("14-ticket-from-webhook")

        page.locator('nav a[data-nav="how"]').click()
        shot("11-how-it-works")

        video = page.video
        ctx.close()
        browser.close()
        if a.video and video:
            dest = out / "ui-walkthrough.webm"
            shutil.move(video.path(), dest)
            shutil.rmtree(out / "raw", ignore_errors=True)
            print("video:", dest)

    if errors:
        print("browser errors:", *errors, sep="\n  ")
        return 1
    print("ok, no browser errors")
    return 0


if __name__ == "__main__":
    sys.exit(main())

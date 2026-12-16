"""Record the "missing Park button" demo against the real trial SAP system, Linear and the local factory UI.

    source scripts/video/live_env.sh
    uv run python scripts/video/reset_demo.py                 # Anna's role without the park activity
    uv run raf web --port 8765 &                              # factory UI, Real SAP workspace
    cloudflared tunnel --url http://127.0.0.1:8765 &          # Linear's webhook reaches the factory
    uv run python scripts/video/record_park.py sap_before
    uv run python scripts/video/record_park.py story          # Linear issue -> factory -> Linear comments
    uv run python scripts/video/record_park.py sap_after

Clips land in videos/raf-tile-demo/assets/raw/<name>.webm, event times in markers.json. "story" really
changes Z_RAF_AP_CLERK in the DEV client and creates and releases a transport request.
"""
import os
import shutil
import sys
import time
from pathlib import Path

from playwright.sync_api import Frame, Page, sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
from record_clips import CURSOR, FACTORY, OUT, SIZE, Clip, smooth_scroll  # noqa: E402
from sap_login import FLP, login  # noqa: E402

AP_PAGE = FLP.split("#")[0] + "#Launchpad-openFLPPage?pageId=SAP_SFIN_PG_AP_OVR&spaceId=SAP_SFIN_SP_AP_ACC"
TILE = "Create Incoming Invoices"
LINEAR_PROFILE = Path.home() / ".raf-video" / "linear-chrome-profile"
# real Chrome without the automation flag: Google refuses sign-in in Playwright's test browser
CHROME = {"channel": "chrome", "ignore_default_args": ["--enable-automation"],
          "args": ["--disable-blink-features=AutomationControlled"]}
LINEAR_TEAM_URL = os.environ.get("RAF_LINEAR_TEAM_URL", "https://linear.app/nuzul-ai/team/KAM/active")
ISSUE_TITLE = "No Park button in Create Incoming Invoices"
ISSUE_TEXT = ("Hi! I enter supplier invoices in the Create Incoming Invoices app (company code 1010). "
              "Invoices above my limit have to be parked for approval, but there is no Park button for me: "
              "only Hold and Simulate. My colleagues have it.\n\nSAP user: RAF_AP01")


# ---------------------------------------------------------------- SAP: Anna in FB60
class SapClip(Clip):
    """FB60 runs in an iframe, which swallows mouse events, so the top-frame cursor is driven from here."""

    def __init__(self, pw, name: str):
        super().__init__(pw, name, sap=True)
        self.pos = (960.0, 540.0)

    def _cursor(self, x: float, y: float, js: str = "") -> None:
        self.page.evaluate("""([x, y, js]) => { const c = document.getElementById('__cur'); if (!c) return;
            c.style.left = x + 'px'; c.style.top = y + 'px';
            if (js === 'down') { c.style.transform = 'scale(.82)';
              const r = document.createElement('div');
              r.style.cssText = `position:fixed;left:${x-22}px;top:${y-22}px;width:44px;height:44px;border-radius:50%;border:3px solid rgba(79,70,229,.85);z-index:2147483646;pointer-events:none;transition:all .45s ease-out`;
              document.documentElement.appendChild(r);
              requestAnimationFrame(() => { r.style.transform = 'scale(1.8)'; r.style.opacity = '0'; });
              setTimeout(() => r.remove(), 600); }
            if (js === 'up') c.style.transform = ''; }""", [x, y, js])

    def move(self, x: float, y: float, steps: int = 25) -> None:
        ms = steps * 16
        self.page.evaluate("ms => { const c = document.getElementById('__cur'); if (c) c.style.transition = "
                           "`left ${ms}ms ease-in-out, top ${ms}ms ease-in-out, transform .08s`; }", ms)
        self._cursor(x, y)
        self.page.mouse.move(x, y, steps=steps)
        self.page.wait_for_timeout(max(0, ms - steps * 4))
        self.pos = (x, y)

    def click_at(self, x: float, y: float, pause: int = 350) -> None:
        self.move(x, y)
        self.page.wait_for_timeout(pause)
        self._cursor(x, y, "down")
        self.page.mouse.click(x, y)
        self._cursor(x, y, "up")


def open_tile(c: Clip) -> Frame:
    login(c.page, "RAF_AP01")
    c.page.wait_for_timeout(5000)
    c.page.goto(AP_PAGE)
    tile = c.page.locator(".sapMGT").filter(has_text=TILE).first
    tile.wait_for(timeout=60000)
    c.page.wait_for_timeout(4000)
    c.move(900, 700, 5)
    c.mark("launchpad_ready")
    c.page.wait_for_timeout(1500)
    c.mark("tile_click")
    c.click(tile, pause=700)
    end = time.time() + 60
    while time.time() < end:
        fr = next((f for f in c.page.frames if "webgui" in f.url), None)
        if fr and (fr.get_by_text("Enter Company Code").count() or fr.locator("input[title='Invoice Date in Document']").count()):
            break
        c.page.wait_for_timeout(500)
    else:
        raise TimeoutError("FB60 did not open from the tile")
    if fr.get_by_text("Enter Company Code").count():
        c.page.wait_for_timeout(900)
        c.page.keyboard.type("1010", delay=120)
        c.page.wait_for_timeout(400)
        c.page.keyboard.press("Enter")
    fr.locator("input[title='Invoice Date in Document']").wait_for(timeout=60000)
    c.page.wait_for_timeout(1200)
    c.mark("fb60_open")
    return fr


def fill_invoice(c: Clip, fr: Frame) -> None:
    def field(title: str, value: str) -> None:
        box = fr.locator(f"input[title='{title}']").first
        for _ in range(3):
            c.click(box, pause=250)
            c.page.keyboard.type(value, delay=70)
            c.page.wait_for_timeout(300)
            c.page.keyboard.press("Tab")  # closes the type-ahead list that covers the next field
            c.page.wait_for_timeout(500)
            if box.input_value().strip():
                return
            c.page.wait_for_timeout(1500)  # a server round trip redrew the screen; type again

    field("Account or Matchcode for the Next Line Item", "10300082")
    field("Invoice Date in Document", "12/13/2026")
    field("Reference Document Number", "INV-4711")
    field("Amount in document currency", "12,500.00")
    c.page.keyboard.press("Enter")
    c.page.wait_for_timeout(3000)
    for col, value in ((2, "65100000"), (5, "12,500.00"), (7, "V0")):
        for _ in range(3):
            cell = fr.locator(f'[id="M0:46:4:1[1,{col}]"]').first
            c.click(cell, pause=200)
            c.page.keyboard.type(value, delay=60)
            c.page.wait_for_timeout(300)
            got = cell.evaluate("e => (e.value ?? e.querySelector('input')?.value ?? e.textContent ?? '').trim()")
            if got:
                break
    # the cost center column is off-screen; Tab walks the row and the GUI scrolls the table along
    for _ in range(30):
        c.page.keyboard.press("Tab")
        c.page.wait_for_timeout(120)
        focused = fr.evaluate("() => { const a = document.activeElement; return a ? (a.id || '') + '|' + (a.title || '') + '|' + "
                              "(a.closest('[id*=\\'[1,\\']') || {}).id : '' }")
        if "[1,19]" in focused or "Cost Center" in focused:
            break
    c.page.wait_for_timeout(1200)
    c.page.keyboard.type("10101201", delay=60)
    c.page.wait_for_timeout(400)
    c.page.keyboard.press("Enter")
    c.page.wait_for_timeout(2500)
    c.page.keyboard.press("Enter")
    c.page.wait_for_timeout(2000)
    c.mark("filled")


def record_sap_before(pw) -> None:
    c = SapClip(pw, "sap_before")
    fr = open_tile(c)
    fill_invoice(c, fr)
    sim = fr.get_by_text("Simulate", exact=True).first.bounding_box()
    hold = fr.get_by_text("Hold", exact=True).first.bounding_box()
    c.move(hold["x"] + hold["width"] / 2, hold["y"] + hold["height"] / 2 + 4, 40)
    c.page.wait_for_timeout(900)
    c.move(sim["x"] + sim["width"] / 2, sim["y"] + sim["height"] / 2 + 4, 30)
    c.page.wait_for_timeout(700)
    c.move(sim["x"] + sim["width"] + 70, sim["y"] + sim["height"] / 2 + 4, 30)
    c.mark("no_park")  # the cursor looks for Park where colleagues have it
    c.page.wait_for_timeout(5000)
    c.mark("end")
    c.close()


def record_sap_after(pw) -> None:
    c = SapClip(pw, "sap_after")
    fr = open_tile(c)
    fill_invoice(c, fr)
    park = fr.get_by_text("Park", exact=True).first
    c.mark("park_visible")
    c.page.wait_for_timeout(1500)
    c.click(park, pause=800)
    fr.get_by_text("was parked").first.wait_for(timeout=60000)
    c.mark("parked")
    msg = fr.get_by_text("was parked").first.bounding_box()
    c.move(msg["x"] + msg["width"] / 2, msg["y"] - 40, 30)
    c.page.wait_for_timeout(4500)
    c.mark("end")
    c.close()


# ---------------------------------------------------------------- Linear (signed in once, see linear_login)
class LinearClip(Clip):
    """A recorded Linear tab in a persistent profile, so the sign-in survives between runs."""

    def __init__(self, pw, name: str):  # noqa: D107  (Clip.__init__ is replaced, not extended)
        self.name = name
        self.tmp = OUT / f".tmp-{name}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.browser = None
        self.ctx = pw.chromium.launch_persistent_context(str(LINEAR_PROFILE), **CHROME, viewport=SIZE, record_video_dir=str(self.tmp),
                                                         record_video_size=SIZE)
        self.ctx.add_init_script(CURSOR)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.t0 = time.time()
        self.marks = {}

    def close(self) -> None:
        video = self.page.video
        self.ctx.close()
        OUT.mkdir(parents=True, exist_ok=True)
        Path(video.path()).replace(OUT / f"{self.name}.webm")
        shutil.rmtree(self.tmp, ignore_errors=True)
        import json

        markers = json.loads((OUT / "markers.json").read_text()) if (OUT / "markers.json").exists() else {}
        markers[self.name] = self.marks
        (OUT / "markers.json").write_text(json.dumps(markers, indent=1))
        print("saved", OUT / f"{self.name}.webm")


def linear_login(pw) -> None:
    """Open a visible browser on Linear; sign in with your personal account, then close the window."""
    LINEAR_PROFILE.mkdir(parents=True, exist_ok=True)
    ctx = pw.chromium.launch_persistent_context(str(LINEAR_PROFILE), **CHROME, headless=False,
                                                viewport={"width": 1440, "height": 900})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto("https://linear.app/login")
    print("Sign in to Linear in the window that opened, then close it.")
    page.wait_for_event("close", timeout=0)
    ctx.close()


# ---------------------------------------------------------------- the story: Linear -> factory -> Linear
def ticket_status(p: Page) -> str:
    return p.evaluate("""async () => (await (await fetch('/api/tickets/' + location.hash.split('/').pop())).json()).status""")


def wait_ticket(p: Page, want: str, timeout: float = 240) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if ticket_status(p) == want:
            return
        p.wait_for_timeout(1000)
    raise TimeoutError(f"ticket never reached {want!r} (now {ticket_status(p)!r})")


def record_story(pw) -> None:
    lin = LinearClip(pw, "linear")
    fac = Clip(pw, "factory", sap=False)
    lp, fp = lin.page, fac.page

    # the factory UI waits on the Real SAP workspace's ticket list
    fp.goto(FACTORY)
    fp.get_by_text("Real SAP", exact=True).wait_for()
    fp.get_by_text("Real SAP", exact=True).click()
    fp.wait_for_timeout(2000)
    fac.mark("list_ready")

    # Anna writes the issue in Linear
    lp.goto(LINEAR_TEAM_URL)
    lp.get_by_text("New issue").first.wait_for(timeout=60000)
    lp.wait_for_timeout(3000)
    lin.move(1500, 300, 20)
    lin.mark("linear_ready")
    lin.click(lp.get_by_text("New issue").first, pause=500)
    title = lp.get_by_label("Issue title")
    title.wait_for()
    lp.wait_for_timeout(600)
    lin.click(title, pause=250)
    lp.keyboard.type(ISSUE_TITLE, delay=38)
    lin.click(lp.get_by_label("Issue description"), pause=250)
    for i, chunk in enumerate(ISSUE_TEXT.split("\n")):
        if i:
            lp.keyboard.press("Enter")
        lp.keyboard.type(chunk, delay=16)
    lp.wait_for_timeout(1000)
    lin.mark("submit")
    lin.click(lp.get_by_role("button", name="Create issue"), pause=600)
    lp.wait_for_timeout(2500)
    lin.mark("created")
    lin.click(lp.get_by_text(ISSUE_TITLE).first, pause=500)  # open it: the factory's comments arrive here live
    lp.wait_for_timeout(1500)
    lin.move(1200, 700, 25)
    lin.mark("issue_open")

    # the webhook creates the ticket; open it in the factory
    row = fp.locator("a.ticket-row").filter(has_text=ISSUE_TITLE).first
    row.wait_for(timeout=90000)  # the list refreshes itself every 1.2 s
    fac.mark("ticket_arrived")
    fp.wait_for_timeout(1500)
    href = row.get_attribute("href")
    fac.click(row, pause=600)
    fp.wait_for_timeout(1500)
    if not fp.evaluate("location.hash.startsWith('#/ticket/')"):  # the list re-rendered under the click
        fp.evaluate("h => { location.hash = h }", href)
    fp.wait_for_function("location.hash.startsWith('#/ticket/')")
    wait_ticket(fp, "Awaiting approval")
    fp.wait_for_timeout(2500)
    fac.mark("gate1")
    proposal = fp.get_by_text("RAF proposal: gate 1").first
    smooth_scroll(fac, proposal.evaluate("e => e.getBoundingClientRect().top + scrollY - 120"))
    fac.move(700, 520, 30)
    fp.wait_for_timeout(9000)
    fac.mark("proposal_read")
    smooth_scroll(fac, 0)
    fp.wait_for_timeout(800)
    fac.mark("approve_click")
    fac.click(fp.get_by_role("button", name="✓ Approve change"), pause=900)
    wait_ticket(fp, "Awaiting release")
    fac.mark("applied")
    fp.wait_for_timeout(3000)
    evidence = fp.get_by_text("RAF evidence: gate 2").first
    smooth_scroll(fac, evidence.evaluate("e => e.getBoundingClientRect().top + scrollY - 120"))
    fac.move(600, 640, 30)
    fp.wait_for_timeout(9000)
    fac.mark("evidence_read")
    smooth_scroll(fac, 0)
    fp.wait_for_timeout(800)
    fac.mark("release_click")
    fac.click(fp.get_by_role("button", name="✓ Approve release").first, pause=900)
    wait_ticket(fp, "Done")
    fp.wait_for_timeout(2500)
    fac.mark("done")
    done = fp.get_by_text("RAF: done").first
    smooth_scroll(fac, done.evaluate("e => e.getBoundingClientRect().top + scrollY - 160"))
    fp.wait_for_timeout(6000)
    fac.mark("end")

    # back in Linear: the factory's comments on Anna's issue, and the issue is Done
    lp.wait_for_timeout(4000)
    lin.mark("comments")
    lin.move(1100, 600, 25)
    for _ in range(8):
        lp.mouse.wheel(0, 400)
        lp.wait_for_timeout(1300)
    lp.wait_for_timeout(3000)
    lin.mark("end")
    fac.close()
    lin.close()


if __name__ == "__main__":
    which = sys.argv[1:] or ["sap_before"]
    with sync_playwright() as pw:
        for name in which:
            print("recording", name)
            {"sap_before": record_sap_before, "sap_after": record_sap_after, "story": record_story,
             "linear_login": linear_login}[name](pw)

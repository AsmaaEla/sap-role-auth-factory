"""Record the demo video's screen clips against the real trial SAP system and the local factory UI.

    source scripts/video/live_env.sh
    uv run raf web --port 8765 &                              # factory UI in Real SAP mode
    uv run python scripts/video/record_clips.py before|factory|after

Clips land in videos/raf-tile-demo/assets/raw/<name>.webm, with event times (seconds from the
start of each clip) in markers.json. "factory" really changes Z_RAF_AP_CLERK in the DEV client;
scripts/video/reset_demo.py undoes it.
"""
import json
import shutil
import sys
import time
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
from sap_login import BASE, FLP, login  # noqa: E402

OUT = Path(__file__).resolve().parents[2] / "videos" / "raf-tile-demo" / "assets" / "raw"
FACTORY = "http://127.0.0.1:8765/"
AP_PAGE = FLP.split("#")[0] + "#Launchpad-openFLPPage?pageId=SAP_SFIN_PG_AP_OVR&spaceId=SAP_SFIN_SP_AP_ACC"
SIZE = {"width": 1920, "height": 1080}

CURSOR = """
(() => { if (window.top !== window) return;
  const add = () => {
    const c = document.createElement('div'); c.id = '__cur';
    c.style.cssText = 'position:fixed;left:0;top:0;width:26px;height:26px;margin:-4px 0 0 -4px;z-index:2147483647;pointer-events:none;transition:transform .08s';
    c.innerHTML = '<svg width="26" height="26" viewBox="0 0 26 26"><path d="M4 2 L4 21 L9 16 L12.5 24 L16 22.5 L12.5 15 L19.5 15 Z" fill="#111" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>';
    document.documentElement.appendChild(c);
    addEventListener('mousemove', e => { c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px'; }, true);
    addEventListener('mousedown', e => { c.style.transform = 'scale(.82)';
      const r = document.createElement('div');
      r.style.cssText = `position:fixed;left:${e.clientX-22}px;top:${e.clientY-22}px;width:44px;height:44px;border-radius:50%;border:3px solid rgba(79,70,229,.85);z-index:2147483646;pointer-events:none;transition:all .45s ease-out`;
      document.documentElement.appendChild(r);
      requestAnimationFrame(() => { r.style.transform = 'scale(1.8)'; r.style.opacity = '0'; });
      setTimeout(() => r.remove(), 600); }, true);
    addEventListener('mouseup', () => { c.style.transform = ''; }, true);
  };
  if (document.documentElement) add(); else addEventListener('DOMContentLoaded', add);
})();
"""


class Clip:
    def __init__(self, pw, name: str, sap: bool):
        self.name = name
        self.tmp = OUT / f".tmp-{name}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.browser = pw.chromium.launch()
        self.ctx = self.browser.new_context(ignore_https_errors=sap, viewport=SIZE,
                                            record_video_dir=str(self.tmp), record_video_size=SIZE)
        self.ctx.add_init_script(CURSOR)
        self.page = self.ctx.new_page()
        self.t0 = time.time()
        self.marks: dict[str, float] = {}

    def mark(self, label: str) -> None:
        self.marks[label] = round(time.time() - self.t0, 2)
        print(f"  {self.marks[label]:6.1f}s {label}")

    def move(self, x: float, y: float, steps: int = 25) -> None:
        self.page.mouse.move(x, y, steps=steps)

    def click_at(self, x: float, y: float, pause: int = 350) -> None:
        self.move(x, y)
        self.page.wait_for_timeout(pause)
        self.page.mouse.click(x, y)

    def click(self, locator, pause: int = 350) -> None:
        box = locator.bounding_box()
        self.click_at(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, pause)

    def close(self) -> None:
        video = self.page.video
        self.ctx.close()
        self.browser.close()
        OUT.mkdir(parents=True, exist_ok=True)
        Path(video.path()).replace(OUT / f"{self.name}.webm")
        shutil.rmtree(self.tmp, ignore_errors=True)
        markers = json.loads((OUT / "markers.json").read_text()) if (OUT / "markers.json").exists() else {}
        markers[self.name] = self.marks
        (OUT / "markers.json").write_text(json.dumps(markers, indent=1))
        print("saved", OUT / f"{self.name}.webm")


def open_ap_page(c: Clip) -> None:
    login(c.page, "RAF_AP01")
    c.page.wait_for_timeout(6000)
    c.page.goto(AP_PAGE)
    c.page.locator(".sapMGT").filter(has_text="Post Supplier Down Payments").first.wait_for(timeout=60000)
    c.page.wait_for_timeout(5000)
    c.move(900, 700, 5)
    c.mark("launchpad_ready")


def tile(c: Clip):
    return c.page.locator(".sapMGT").filter(has_text="Post Supplier Down Payments").first


def record_before(pw) -> None:
    c = Clip(pw, "before", sap=True)
    open_ap_page(c)
    c.page.wait_for_timeout(2000)
    c.mark("tile_click")
    c.click(tile(c), pause=700)
    c.page.wait_for_timeout(6000)  # the launchpad starts F-48, SAP refuses, nothing opens
    c.mark("nothing_opened")
    c.page.goto(BASE + "/sap/bc/gui/sap/its/webgui?~transaction=FB03&sap-client=100&sap-language=EN")
    ok = c.page.locator("input[title*='ommand'], input[id*='okcd'], #ToolbarOkCode").first
    ok.wait_for(timeout=60000)
    c.page.wait_for_timeout(2500)
    c.mark("gui_ready")
    c.click(ok)
    ok.fill("")
    ok.type("/nF-48", delay=140)
    c.page.wait_for_timeout(500)
    ok.press("Enter")
    c.page.get_by_text("You are not authorized to use transaction F-48").first.wait_for(timeout=30000)
    c.mark("not_authorized")
    msg = c.page.get_by_text("You are not authorized to use transaction F-48").first.bounding_box()
    c.move(msg["x"] + msg["width"] / 2, msg["y"] - 40, 30)
    c.page.wait_for_timeout(4500)
    c.mark("end")
    c.close()


def status(c: Clip) -> str:
    return c.page.evaluate("""async () => (await (await fetch('/api/tickets/' + location.hash.split('/').pop())).json()).status""")


def wait_status(c: Clip, want: str, timeout: float = 180) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if status(c) == want:
            return
        c.page.wait_for_timeout(1000)
    raise TimeoutError(f"ticket never reached {want!r} (now {status(c)!r})")


def smooth_scroll(c: Clip, y: float) -> None:
    c.page.evaluate(f"window.scrollTo({{top: {y}, behavior: 'smooth'}})")
    c.page.wait_for_timeout(1300)


def record_factory(pw) -> None:
    c = Clip(pw, "factory", sap=False)
    p: Page = c.page
    p.goto(FACTORY)
    p.get_by_text("Real SAP", exact=True).wait_for()
    p.wait_for_timeout(1500)
    c.click(p.get_by_text("Real SAP", exact=True))
    p.wait_for_timeout(2500)
    c.mark("real_sap")
    c.click(p.get_by_text("Raise a ticket for the real system"))
    p.locator("#f-title").wait_for()
    p.wait_for_timeout(800)
    c.mark("form")
    c.click(p.locator("#f-title"))
    p.locator("#f-title").type("Post Supplier Down Payments tile won't open", delay=28)
    c.click(p.locator("#f-user"))
    p.locator("#f-user").type("RAF_AP01", delay=60)
    c.click(p.locator("#f-desc"))
    p.locator("#f-desc").type("I click the Post Supplier Down Payments tile and nothing opens. SAP GUI says: "
                              "You are not authorized to use transaction F-48. I post supplier down payments "
                              "for company code 1010.", delay=12)
    p.wait_for_timeout(700)
    c.mark("submit")
    c.click(p.get_by_role("button", name="Submit ticket"))
    p.wait_for_url("**/#/ticket/*")
    c.mark("ticket_page")
    wait_status(c, "Awaiting approval")
    p.wait_for_timeout(2500)
    c.mark("gate1")
    proposal = p.get_by_text("RAF proposal: gate 1").first
    smooth_scroll(c, proposal.evaluate("e => e.getBoundingClientRect().top + scrollY - 120"))
    c.move(700, 520, 30)
    p.wait_for_timeout(6000)
    c.mark("proposal_read")
    smooth_scroll(c, 0)
    p.wait_for_timeout(800)
    c.mark("approve_click")
    c.click(p.get_by_role("button", name="✓ Approve change"), pause=900)
    wait_status(c, "Awaiting release")
    c.mark("applied")
    p.wait_for_timeout(3500)
    evidence = p.get_by_text("RAF evidence: gate 2").first
    smooth_scroll(c, evidence.evaluate("e => e.getBoundingClientRect().top + scrollY - 120"))
    c.move(600, 640, 30)
    p.wait_for_timeout(7000)
    c.mark("evidence_read")
    smooth_scroll(c, 0)
    p.wait_for_timeout(3000)
    c.mark("end")
    c.close()


def record_after(pw) -> None:
    c = Clip(pw, "after", sap=True)
    open_ap_page(c)
    c.page.wait_for_timeout(1500)
    c.mark("tile_click")
    c.click(tile(c), pause=700)
    c.page.wait_for_url("**Supplier-postDownPayment**", timeout=60000)
    for f in c.page.frames:
        if "webgui" in f.url:
            f.get_by_text("Company Code").first.wait_for(timeout=60000)
    c.page.wait_for_timeout(1500)
    c.mark("f48_open")
    c.move(700, 140, 30)
    c.page.wait_for_timeout(4500)
    c.mark("end")
    c.close()


if __name__ == "__main__":
    which = sys.argv[1:] or ["before", "factory", "after"]
    with sync_playwright() as pw:
        for name in which:
            print("recording", name)
            {"before": record_before, "factory": record_factory, "after": record_after}[name](pw)

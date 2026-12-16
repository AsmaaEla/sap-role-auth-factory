"""Build videos/raf-tile-demo/index.html: the "missing Park button" story, from real recordings.

    uv run python scripts/video/build_comp.py

Every scene shows a window of one recording (assets/<clip>.mp4, markers in assets/raw/markers.json)
and carries voice lines. A scene's speed follows its narration: typing is fast-forwarded, a page that
needs more narration than it has footage plays slightly slower (never below MIN_RATE). The recap
scene's facts come from the recorded run (assets/raw/story_ticket.json), not from this file.
"""
import html
import json
import re
from datetime import datetime
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2] / "videos" / "raf-tile-demo"
RAW = PROJECT / "assets" / "raw"
MARK = json.loads((RAW / "markers.json").read_text())
VOICE = json.loads((PROJECT / "assets" / "voice" / "voice.json").read_text())
TICKET = json.loads((RAW / "story_ticket.json").read_text())

TITLE = 3.4
MIN_RATE = 0.75
GAP = 0.35  # between two voice lines in one scene
PAD = 0.6   # after the last voice line of a scene


def m(clip: str, name: str, off: float = 0.0) -> float:
    return MARK[clip][name] + off


# src: source window; voices: [(line, scene-time)] chained one after the other; rate: fixed speed,
# else max_rate caps the fast-forward; zooms: [(scene-time or ("src", source-time), origin, scale, hold)]
SCENES = [
    dict(id="s1", clip="sap_before", src=(m("sap_before", "launchpad_ready", -1.2), m("sap_before", "fb60_open", 1.0)),
         voices=[("v01", 0.3)], max_rate=1.0, chip="SAP Fiori launchpad · Anna (RAF_AP01)", step="1 · The problem",
         zooms=[(("src", m("sap_before", "tile_click", -0.6)), "17% 27%", 1.9, 1.6)]),
    dict(id="s2", clip="sap_before", src=(m("sap_before", "fb60_open", 1.0), m("sap_before", "filled", -0.4)),
         voices=[], rate=4.0, chip="Create Incoming Invoices · a €12,500 invoice (4× speed)", step="1 · The problem"),
    dict(id="s3", clip="sap_before", src=(m("sap_before", "filled", -0.4), m("sap_before", "end")),
         voices=[("v02", 0.4)], max_rate=1.0, chip="Invoice complete · Hold, Simulate… no Park", step="1 · The problem",
         zooms=[(1.6, "27% 4%", 2.4, 6.2)]),
    dict(id="s4", clip="linear", src=(m("linear", "linear_ready", -1.0), m("linear", "issue_open", 1.0)),
         voices=[("v03", 0.8)], rate=1.6, chip="Linear · Anna's team's ticket tool", step="2 · Linear issue"),
    dict(id="s5", clip="factory", src=(m("factory", "ticket_arrived", -2.0), m("factory", "gate1", 0.3)),
         voices=[("v04", 0.4)], max_rate=1.0, chip="Role & Auth Factory · connected to S4H client 100", step="3 · Ticket",
         zooms=[(("src", m("factory", "ticket_arrived", 0.2)), "26% 22%", 1.6, 4.0)]),
    dict(id="s6", clip="factory", src=(m("factory", "gate1", 0.3), m("factory", "approve_click", -0.6)),
         voices=[("v05", 0.3), ("v06", 0)], chip="Diagnosis from SAP's user trace · gate 1 proposal", step="4 · Diagnosis",
         zooms=[(2.4, "33% 30%", 1.5, 12.5)]),
    dict(id="s7", clip="factory", src=(m("factory", "approve_click", -0.6), m("factory", "evidence_read")),
         voices=[("v07", 0.2), ("v08", 0)], max_rate=1.8, chip="Gate 1 · a person approves · role written and tested",
         step="5 · Approve & apply", zooms=[(("src", m("factory", "applied", 4.5)), "30% 24%", 1.5, 5.0)]),
    dict(id="s8", clip="factory", src=(m("factory", "evidence_read"), m("factory", "done", 4.5)),
         voices=[("v09", 0.6)], max_rate=1.6, chip="Gate 2 · release approved · factory releases the transport",
         step="6 · Transport", zooms=[(("src", m("factory", "done", 1.0)), "36% 16%", 1.5, 3.4)]),
    dict(id="s9", clip="linear", src=(m("linear", "comments", -2.0), m("linear", "end")),
         voices=[("v10", 0.5)], max_rate=2.0, chip="Linear · every step posted on Anna's issue", step="7 · Linear updated"),
    dict(id="s10", clip="sap_after", src=(m("sap_after", "launchpad_ready", -1.0), m("sap_after", "filled", -0.3)),
         voices=[], rate=5.0, chip="Anna, a minute later · same invoice (5× speed)", step="8 · Fixed"),
    dict(id="s11", clip="sap_after", src=(m("sap_after", "filled", -0.3), m("sap_after", "end")),
         voices=[("v11", 0.2)], max_rate=1.0, chip="The Park button is there", step="8 · Fixed",
         zooms=[(0.2, "29% 4%", 2.3, 2.1), (("src", m("sap_after", "parked", 0.4)), "4% 100%", 2.3, 3.0)]),
    dict(id="s12", clip=None, voices=[("v12", 0.6), ("v13", 0)], chip="What the factory did · ticket #1000, KAM-6",
         step="Recap"),
]
END = dict(voice="v14", vo_at=0.6, dur=6.8)


def plan():
    t, out = TITLE, []
    for s in SCENES:
        s = dict(s)
        vt, prev_end = [], None
        for lid, at in s["voices"]:
            start = at if prev_end is None else max(at, prev_end + GAP)
            vt.append((lid, start))
            prev_end = start + VOICE[lid]["duration"]
        need = (prev_end + PAD) if prev_end is not None else 0.0
        if s["clip"]:
            src_in, src_out = s["src"]
            srcdur = src_out - src_in
            if "rate" in s:
                rate = s["rate"]
            else:
                rate = srcdur / need if need else 1.0
                rate = max(MIN_RATE, min(s.get("max_rate", 1.0), rate))
            dur = max(srcdur / rate, need)
        else:
            src_in, rate, dur = 0.0, 1.0, need + 0.8
        zooms = []
        for at, origin, scale, hold in s.get("zooms", []):
            zt = (at[1] - src_in) / rate if isinstance(at, tuple) else at
            zooms.append((zt, origin, scale, hold))
        s.update(start=round(t, 3), dur=round(dur, 3), src_in=round(src_in, 3), rate=round(rate, 3), vt=vt, zt=zooms)
        out.append(s)
        t += dur
    end = dict(END, start=round(t, 3))
    return out, end, round(t + END["dur"], 3)


def caption_groups(text: str, start: float, dur: float, max_words: int = 7):
    """Split a line into short groups at punctuation, timed by character count."""
    groups, cur = [], []
    for w in text.split():
        cur.append(w)
        if len(cur) >= max_words or (re.search(r"[.,:;]$", w) and len(cur) >= 3):
            groups.append(cur)
            cur = []
    if cur:
        if groups and len(cur) < 3:
            groups[-1] += cur
        else:
            groups.append(cur)
    total = sum(len(" ".join(g)) for g in groups)
    t, out = start, []
    for g in groups:
        d = dur * len(" ".join(g)) / total
        out.append((round(t, 3), round(t + d, 3), " ".join(g)))
        t += d
    return out


# ------------------------------------------------------------------ recap facts, from the recorded run
def recap_rows() -> tuple[list[tuple[str, str, str]], str]:
    trail = {e["status"]: datetime.fromisoformat(e["at"]) for e in TICKET["trail"]}
    t0 = trail["New"]

    def rel(status: str) -> str:
        s = int((trail[status] - t0).total_seconds())
        return f"0:{s:02d}"

    ch = TICKET["changes"][0]
    tests = ch["tests"]
    ok = sum(1 for x in tests if x["passed"])
    must_fail = [x["fields"].get("BUKRS") for x in tests if x["expect"] == "fail"]
    f = next(x for x in tests if x["expect"] == "pass")
    obj = f"{f['object']} · ACTVT {f['fields']['ACTVT']} (park) · company code {f['fields']['BUKRS']}"
    issue = TICKET["title"].split()[0]
    trkorr = TICKET["transport"]
    task = f"S4HK{int(trkorr[4:]) + 1}"  # SAP numbers the task right after its request (checked in E070)
    rows = [
        (rel("New"), f"Linear issue {issue} arrived by signed webhook", f"became ticket #{TICKET['id']}, SAP user {TICKET['sap_user']}"),
        (rel("Awaiting approval"), "Diagnosis from SAP's user trace (SUAUTHVALTRC)",
         f"{obj} · SoD clean · reviewer agreed"),
        (rel("Approved"), "Gate 1: a person approved", "checked by the server: a person, not the integration account"),
        (rel("Awaiting release"), f"Role {ch['target']} changed in DEV client 100",
         f"+ {f['object']} ACTVT 77 for {f['fields']['BUKRS']} · profile regenerated, read back"),
        (rel("Awaiting release"), f"Tests on the real system: {ok}/{len(tests)} passed",
         f"parking works in {f['fields']['BUKRS']}, stays blocked in {', '.join(must_fail)}"),
        (rel("Awaiting release"), f"Transport {trkorr} created (task {task})", f"holds R3TR ACGR {ch['target']}"),
        (rel("Released"), "Gate 2: a person approved the release", "not the requester, not the integration account"),
        (rel("Done"), "Released by the factory · status R in SAP", f"Linear issue {issue} commented at every step and closed"),
    ]
    total = int((trail["Done"] - t0).total_seconds())
    return rows, f"{total} seconds from issue to released transport, both approvals included"


def main() -> None:
    scenes, end, total = plan()
    videos, audios, chips, caps, js = [], [], [], [], []

    def voice(lid, t):
        audios.append(f'<audio id="vo-{lid}" src="assets/voice/{lid}.wav" data-start="{t:.3f}" '
                      f'data-duration="{VOICE[lid]["duration"]:.3f}" data-track-index="3" data-volume="1"></audio>')
        for a, b, txt in caption_groups(VOICE[lid]["text"], t, VOICE[lid]["duration"]):
            i = len(caps)
            caps.append(f'<div class="cap" id="cap{i}"><span>{html.escape(txt)}</span></div>')
            js.append(f'cap("#cap{i}", {a:.3f}, {b:.3f});')

    for s in scenes:
        if s["clip"]:
            rate = f' data-playback-rate="{s["rate"]}"' if s["rate"] != 1 else ""
            videos.append(f'<video id="v-{s["id"]}" class="clip shot" src="assets/{s["clip"]}.mp4" muted playsinline '
                          f'data-start="{s["start"]:.3f}" data-duration="{s["dur"]:.3f}" data-media-start="{s["src_in"]:.3f}"'
                          f'{rate} data-track-index="1"></video>')
        for lid, at in s["vt"]:
            voice(lid, s["start"] + at)
        cid = f"chip-{s['id']}"
        chips.append(f'<div class="chiprow clip" id="{cid}" data-start="{s["start"]:.3f}" data-duration="{s["dur"]:.3f}" '
                     f'data-track-index="5"><span class="dot"></span><span class="chiptxt">{html.escape(s["chip"])}</span>'
                     f'<span class="step">{html.escape(s["step"])}</span></div>')
        js.append(f'tl.fromTo("#{cid}", {{opacity: 0, y: -6}}, {{opacity: 1, y: 0, duration: 0.35, ease: "power2.out"}}, {s["start"] + 0.05:.3f});')
        for zt, origin, scale, hold in s["zt"]:
            t0 = s["start"] + zt
            back = min(t0 + 1.0 + hold, s["start"] + s["dur"] - 0.85)
            js.append(f'tl.set("#zoom", {{transformOrigin: "{origin}"}}, {t0 - 0.01:.3f});')
            js.append(f'tl.to("#zoom", {{scale: {scale}, duration: 1.0, ease: "power3.inOut"}}, {t0:.3f});')
            js.append(f'tl.to("#zoom", {{scale: 1, duration: 0.8, ease: "power3.inOut"}}, {back:.3f});')

    # recap: rows land one after another while v12/v13 speak
    rc = next(s for s in scenes if s["id"] == "s12")
    rows, total_line = recap_rows()
    row_html = []
    span = rc["dur"] - 3.2
    for i, (when, what, detail) in enumerate(rows):
        row_html.append(f'<div class="rrow" id="rr{i}"><div class="rt">{html.escape(when)}</div>'
                        f'<div class="rb"><div class="rw">{html.escape(what)}</div><div class="rd">{html.escape(detail)}</div></div></div>')
        js.append(f'tl.fromTo("#rr{i}", {{opacity: 0, x: -24}}, {{opacity: 1, x: 0, duration: 0.45, ease: "power3.out"}}, '
                  f'{rc["start"] + 0.5 + i * span / len(rows):.3f});')
    v13 = next(at for lid, at in rc["vt"] if lid == "v13")
    js.append(f'tl.fromTo("#rtotal", {{opacity: 0, y: 14}}, {{opacity: 1, y: 0, duration: 0.5, ease: "power3.out"}}, '
              f'{rc["start"] + v13 + VOICE["v13"]["duration"] * 0.45:.3f});')
    js.append(f'tl.fromTo("#rnote", {{opacity: 0}}, {{opacity: 1, duration: 0.5}}, {rc["start"] + v13:.3f});')

    voice(end["voice"], end["start"] + end["vo_at"])
    js.insert(0, f'tl.fromTo("#title-in", {{scale: 1}}, {{scale: 1.04, duration: {TITLE:.2f}, ease: "none"}}, 0);'
                 f'tl.to("#title-in", {{opacity: 0, duration: 0.4}}, {TITLE - 0.45:.3f});'
                 f'tl.fromTo("#panel-in", {{opacity: 0, scale: 0.96}}, {{opacity: 1, scale: 1, duration: 0.6, ease: "power3.out"}}, {TITLE - 0.2:.3f});'
                 f'tl.to("#panel-in", {{opacity: 0, scale: 0.97, duration: 0.5, ease: "power2.in"}}, {end["start"] - 0.4:.3f});')
    e0 = end["start"]
    js.append(f'tl.fromTo("#e-mark", {{opacity: 0, scale: 0.8}}, {{opacity: 1, scale: 1, duration: 0.6, ease: "back.out(1.6)"}}, {e0 + 0.2:.3f});')
    js.append(f'tl.fromTo("#e-line", {{opacity: 0, y: 24}}, {{opacity: 1, y: 0, duration: 0.6, ease: "power3.out"}}, {e0 + 0.5:.3f});')
    for i in range(3):
        js.append(f'tl.fromTo("#e-f{i}", {{opacity: 0, y: 16}}, {{opacity: 1, y: 0, duration: 0.5, ease: "power3.out"}}, {e0 + 1.6 + i * 0.45:.3f});')

    page = TEMPLATE.format(
        total=total, title_dur=TITLE + 0.2, end_start=e0, end_dur=end["dur"], rc_start=rc["start"], rc_dur=rc["dur"],
        videos="\n          ".join(videos), chips="\n        ".join(chips), audios="\n    ".join(audios),
        caps="\n      ".join(caps), js="\n      ".join(js), rows="\n                ".join(row_html),
        total_line=html.escape(total_line),
    )
    (PROJECT / "index.html").write_text(page)
    print(f"index.html: {total:.1f}s, {len(scenes)} scenes, {len(caps)} caption groups")
    for s in scenes:
        print(f"  {s['id']:4} {s['start']:6.2f} +{s['dur']:5.2f}  {s['clip'] or '-':10} x{s['rate']:<5} "
              + " ".join(f"{lid}@{at:.1f}" for lid, at in s["vt"]))
    for r in rows:
        print("   ", " | ".join(r))
    print("   ", total_line)


TEMPLATE = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=1920, height=1080" />
    <script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>
    <style>
      :root {{ --ground: #0b1020; --ink: #f4f6fb; --muted: #9aa4bf; --accent: #6d5efc; --ok: #22c55e; --font: system-ui, sans-serif; }}
      * {{ margin: 0; padding: 0; box-sizing: border-box; }}
      html, body {{ width: 1920px; height: 1080px; overflow: hidden; background: var(--ground); }}
      #root {{ width: 100%; height: 100%; position: relative; font-family: var(--font); color: var(--ink);
        background: radial-gradient(1200px 700px at 20% 0%, #1b2350 0%, rgba(11,16,32,0) 60%), radial-gradient(900px 600px at 100% 100%, #241a4f 0%, rgba(11,16,32,0) 55%), var(--ground); }}
      .full {{ position: absolute; inset: 0; }}
      .center {{ display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center; }}
      .mark {{ width: 112px; height: 112px; border-radius: 28px; background: var(--accent); display: flex; align-items: center; justify-content: center; box-shadow: 0 20px 60px rgba(109,94,252,.45); }}
      .mark svg {{ width: 64px; height: 64px; }}
      .name {{ font-size: 92px; font-weight: 800; letter-spacing: -0.035em; margin-top: 34px; }}
      .sub {{ font-size: 36px; color: var(--muted); margin-top: 14px; font-weight: 500; }}
      #panel {{ position: absolute; left: 160px; top: 14px; width: 1600px; height: 956px; }}
      #panel-in {{ position: absolute; inset: 0; opacity: 0; border-radius: 18px; overflow: hidden; background: #fff; box-shadow: 0 30px 90px rgba(0,0,0,.55), 0 0 0 1px rgba(255,255,255,.08); }}
      .bar {{ position: absolute; left: 0; right: 0; top: 0; height: 56px; background: #151b33; }}
      .lights {{ position: absolute; left: 22px; top: 22px; display: flex; gap: 8px; }}
      .lights i {{ display: block; width: 11px; height: 11px; border-radius: 50%; background: #3a4266; }}
      .chiprow {{ position: absolute; left: 110px; right: 18px; top: 0; height: 56px; display: flex; align-items: center; gap: 14px; font-size: 28px; font-weight: 600; color: #d8dcf0; }}
      .chiprow .dot {{ width: 12px; height: 12px; border-radius: 50%; background: var(--ok); box-shadow: 0 0 10px var(--ok); flex: none; }}
      .chiprow .chiptxt {{ white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
      .chiprow .step {{ margin-left: auto; padding: 2px 16px; border-radius: 999px; background: rgba(109,94,252,.3); color: #d6d1ff; font-size: 28px; white-space: nowrap; flex: none; }}
      #screen {{ position: absolute; left: 0; top: 56px; width: 1600px; height: 900px; overflow: hidden; background: #f5f6f7; }}
      #zoom {{ position: absolute; inset: 0; }}
      .shot {{ position: absolute; inset: 0; width: 1600px; height: 900px; object-fit: cover; }}
      #recap {{ background: #10162d; color: var(--ink); padding: 40px 80px 0; }}
      #recap h2 {{ font-size: 44px; font-weight: 800; letter-spacing: -0.02em; margin-bottom: 14px; }}
      .rrow {{ display: flex; gap: 28px; align-items: baseline; padding: 7px 0; border-bottom: 1px solid #222a4d; }}
      .rt {{ width: 84px; flex: none; font: 600 28px ui-monospace, Menlo, monospace; color: #a99fff; }}
      .rw {{ font-size: 30px; font-weight: 700; color: #eef0fa; }}
      .rd {{ font-size: 28px; color: var(--muted); margin-top: 1px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
      #rtotal {{ margin-top: 16px; font-size: 32px; font-weight: 800; color: #86efac; }}
      #rnote {{ position: absolute; left: 80px; right: 80px; bottom: 22px; font-size: 28px; color: #8c95b5; white-space: nowrap; }}
      .cap {{ position: absolute; left: 0; right: 0; bottom: 30px; text-align: center; opacity: 0; visibility: hidden; }}
      .cap span {{ font-size: 40px; font-weight: 650; color: #fff; letter-spacing: -0.01em; }}
      .facts {{ display: flex; gap: 22px; margin-top: 54px; }}
      .fact {{ padding: 14px 26px; border-radius: 999px; background: rgba(255,255,255,.07); border: 1px solid rgba(255,255,255,.12); font-size: 30px; font-weight: 600; color: #dfe3f3; }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{total}" data-width="1920" data-height="1080">
      <div id="title" class="clip full center" data-start="0" data-duration="{title_dur}" data-track-index="0">
        <div id="title-in" class="full center">
          <div class="mark" id="t-mark"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg></div>
          <div class="name" id="t-name">Role &amp; Auth Factory</div>
          <div class="sub" id="t-sub">A missing SAP button, from Linear issue to released transport</div>
        </div>
      </div>

      <div id="panel">
        <div id="panel-in">
          <div id="screen">
            <div id="zoom" data-layout-allow-overflow>
          {videos}
              <div id="recap" class="clip full" data-start="{rc_start}" data-duration="{rc_dur}" data-track-index="2">
                <h2>What the factory did</h2>
                {rows}
                <div id="rtotal">{total_line}</div>
                <div id="rnote">Trial system: release recorded in SAP (status R); no export route to a test system here.</div>
              </div>
            </div>
          </div>
          <div class="bar"><div class="lights"><i></i><i></i><i></i></div></div>
        {chips}
        </div>
      </div>

      <div id="endcard" class="clip full center" data-start="{end_start}" data-duration="{end_dur}" data-track-index="0">
        <div class="mark" id="e-mark"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg></div>
        <div class="name" id="e-line">Role &amp; Auth Factory</div>
        <div class="facts">
          <div class="fact" id="e-f0">Real S/4HANA system</div>
          <div class="fact" id="e-f1">Two human gates</div>
          <div class="fact" id="e-f2">Tested and transported</div>
        </div>
      </div>

      <div id="captions" class="clip full" data-start="0" data-duration="{total}" data-track-index="6" data-track-kind="captions">
      {caps}
      </div>
    </div>
    {audios}
    <script>
      const tl = gsap.timeline({{ paused: true }});
      function cap(sel, a, b) {{
        tl.set(sel, {{ visibility: "visible" }}, a);
        tl.fromTo(sel, {{ opacity: 0, y: 8 }}, {{ opacity: 1, y: 0, duration: 0.18, ease: "power2.out" }}, a);
        tl.to(sel, {{ opacity: 0, duration: 0.12, ease: "power2.in" }}, b - 0.12);
        tl.set(sel, {{ opacity: 0, visibility: "hidden" }}, b);
      }}
      {js}
      window.__timelines = window.__timelines || {{}};
      window.__timelines["main"] = tl;
      tl.seek(0);
    </script>
  </body>
</html>
"""

if __name__ == "__main__":
    main()

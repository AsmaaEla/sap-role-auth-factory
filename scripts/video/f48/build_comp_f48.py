"""Build videos/raf-tile-demo/index.html from the recorded clips, their markers and the voice lines.

    uv run python scripts/video/build_comp.py

Each scene shows a window of one real recording and anchors one voice line to a moment in it
(a marker). When a voice line is longer than its window, the window grows: timing follows the
voice, so new voice takes (ElevenLabs) only need a rebuild.
"""
import html
import json
import re
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2] / "videos" / "raf-tile-demo"
MARK = json.loads((PROJECT / "assets" / "raw" / "markers.json").read_text())
VOICE = json.loads((PROJECT / "assets" / "voice" / "voice.json").read_text())

TITLE = 3.4
# scene: clip, source window [src_in, src_out], voice line, voice offset into scene (s), labels, zoom
SCENES = [
    dict(id="s1", clip="before", src=(MARK["before"]["launchpad_ready"] - 1.4, MARK["before"]["tile_click"] + 2.6),
         voice="v01", vo_at=0.3, chip="SAP Fiori launchpad · Anna (RAF_AP01)", step="1 · Blocked",
         zoom=dict(at_mark=("before", "tile_click", -1.2), scale=1.9, origin="4% 14%", hold=3.0)),
    dict(id="s2", clip="before", src=(MARK["before"]["gui_ready"] - 0.6, MARK["before"]["end"]),
         voice="v02", vo_at_mark=("before", "not_authorized", 0.2), chip="SAP GUI for HTML · same user", step="1 · Blocked",
         zoom=dict(at_mark=("before", "not_authorized", 0.3), scale=2.4, origin="0% 100%", hold=4.0)),
    dict(id="s3", clip=None, dur=5.8, voice="v03", vo_at=0.35, chip="The usual way", step="Before"),
    dict(id="s4", clip="factory", src=(MARK["factory"]["real_sap"] + 0.9, MARK["factory"]["submit"] + 1.0),
         voice="v04", vo_at=0.5, chip="Role & Auth Factory · connected to S4H client 100", step="2 · Ticket"),
    dict(id="s5", clip="factory", src=(MARK["factory"]["ticket_page"], MARK["factory"]["gate1"] + 0.4),
         voice="v05", vo_at=0.4, chip="Five agent stations · real SAP reads", step="3 · Diagnosis",
         zoom=dict(at=0.6, scale=1.32, origin="50% 42%", hold=7.0)),
    dict(id="s6", clip="factory", src=(MARK["factory"]["gate1"] + 0.4, MARK["factory"]["proposal_read"] + 1.6),
         voice="v06", vo_at=1.2, chip="Gate 1 · the proposal a person reads", step="4 · Proposal",
         zoom=dict(at=2.2, scale=1.55, origin="30% 22%", hold=6.0)),
    dict(id="s7", clip="factory", src=(MARK["factory"]["proposal_read"] + 1.6, MARK["factory"]["applied"] + 3.0),
         voice="v07", vo_at=0.2, voice2="v08", vo2_at_mark=("factory", "applied", -1.4),
         chip="Gate 1 · a person approves", chip2="Writing the role in the DEV client", step="5 · Approve & apply"),
    dict(id="s8", clip="factory", src=(MARK["factory"]["applied"] + 3.0, MARK["factory"]["evidence_read"] + 0.6),
         voice="v09", vo_at=2.6, chip="Gate 2 · evidence: tests on the real system", step="6 · Tested",
         zoom=dict(at=2.4, scale=1.6, origin="28% 30%", hold=6.5)),
    dict(id="s9", clip="after", src=(MARK["after"]["launchpad_ready"] - 1.2, MARK["after"]["end"]),
         voice="v10", vo_at_mark=("after", "f48_open", -2.0), chip="SAP Fiori launchpad · Anna, minutes later", step="7 · Fixed",
         zoom=dict(at_mark=("after", "tile_click", -1.3), scale=1.9, origin="4% 14%", hold=0.9)),
]
END = dict(voice="v11", vo_at=0.6, dur=6.6)


def build_timeline():
    t = TITLE
    out = []
    for s in SCENES:
        s = dict(s)
        if s["clip"]:
            src_in, src_out = s["src"]
            dur = src_out - src_in
        else:
            src_in, dur = 0.0, s["dur"]

        def at_of(key_at, key_mark):
            if key_mark in s:
                clip, mark, off = s[key_mark]
                return MARK[clip][mark] - src_in + off
            return s.get(key_at, 0.0)

        s["vo_t"] = at_of("vo_at", "vo_at_mark")
        need = s["vo_t"] + VOICE[s["voice"]]["duration"] + 0.5
        if "voice2" in s:
            s["vo2_t"] = max(at_of("vo2_at", "vo2_at_mark"), s["vo_t"] + VOICE[s["voice"]]["duration"] + 0.3)
            need = max(need, s["vo2_t"] + VOICE[s["voice2"]]["duration"] + 0.5)
        dur = max(dur, need)
        if "zoom" in s:
            z = s["zoom"]
            z["t"] = at_of("at", "at_mark") if "at_mark" not in z else MARK[z["at_mark"][0]][z["at_mark"][1]] - src_in + z["at_mark"][2]
        s.update(start=round(t, 3), dur=round(dur, 3), src_in=round(src_in, 3))
        out.append(s)
        t += dur
    end = dict(END, start=round(t, 3))
    return out, end, round(t + END["dur"], 3)


def caption_groups(text: str, start: float, dur: float, max_words: int = 7):
    """Split a line into short groups at punctuation, timed by character count."""
    words = text.split()
    groups, cur = [], []
    for w in words:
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


def main() -> None:
    scenes, end, total = build_timeline()
    videos, audios, chips, caps, js = [], [], [], [], []

    def voice(lid, t, track):
        audios.append(f'<audio id="vo-{lid}" src="assets/voice/{lid}.wav" data-start="{t:.3f}" '
                      f'data-duration="{VOICE[lid]["duration"]:.3f}" data-track-index="{track}" data-volume="1"></audio>')
        for a, b, txt in caption_groups(VOICE[lid]["text"], t, VOICE[lid]["duration"]):
            i = len(caps)
            caps.append(f'<div class="cap" id="cap{i}"><span>{html.escape(txt)}</span></div>')
            js.append(f'cap("#cap{i}", {a:.3f}, {b:.3f});')

    for s in scenes:
        if s["clip"]:
            videos.append(f'<video id="v-{s["id"]}" class="clip shot" src="assets/{s["clip"]}.mp4" muted playsinline '
                          f'data-start="{s["start"]:.3f}" data-duration="{s["dur"]:.3f}" data-media-start="{s["src_in"]:.3f}" '
                          f'data-track-index="1"></video>')
        voice(s["voice"], s["start"] + s["vo_t"], 3)
        if "voice2" in s:
            voice(s["voice2"], s["start"] + s["vo2_t"], 3)
        cid = f"chip-{s['id']}"
        chips.append(f'<div class="chiprow clip" id="{cid}" data-start="{s["start"]:.3f}" data-duration="{s["dur"]:.3f}" '
                     f'data-track-index="5"><span class="dot"></span><span class="chiptxt" id="{cid}-t">{html.escape(s["chip"])}</span>'
                     + (f'<span class="chiptxt" id="{cid}-t2" style="display:none">{html.escape(s["chip2"])}</span>' if "chip2" in s else "")
                     + f'<span class="step">{html.escape(s["step"])}</span></div>')
        js.append(f'tl.fromTo("#{cid}", {{opacity: 0, y: -6}}, {{opacity: 1, y: 0, duration: 0.35, ease: "power2.out"}}, {s["start"] + 0.05:.3f});')
        if "chip2" in s:
            t2 = s["start"] + s["vo2_t"] - 0.6
            js.append(f'tl.set("#{cid}-t", {{display: "none"}}, {t2:.3f}); tl.set("#{cid}-t2", {{display: "inline"}}, {t2:.3f});')
        if "zoom" in s:
            z = s["zoom"]
            t0 = s["start"] + z["t"]
            js.append(f'tl.set("#zoom", {{transformOrigin: "{z["origin"]}"}}, {t0 - 0.01:.3f});')
            js.append(f'tl.to("#zoom", {{scale: {z["scale"]}, duration: 1.1, ease: "power3.inOut"}}, {t0:.3f});')
            back = min(t0 + 1.1 + z["hold"], s["start"] + s["dur"] - 0.9)
            js.append(f'tl.to("#zoom", {{scale: 1, duration: 0.9, ease: "power3.inOut"}}, {back:.3f});')

    s3 = next(s for s in scenes if s["id"] == "s3")
    voice(end["voice"], end["start"] + end["vo_at"], 3)

    # the usual way: three cards land on their words, then fade
    w = caption_groups(VOICE["v03"]["text"], s3["start"] + s3["vo_t"], VOICE["v03"]["duration"], max_words=99)[0]
    span = w[1] - w[0]
    for i, at in enumerate((0.28, 0.48, 0.70)):
        js.append(f'tl.fromTo("#old{i}", {{opacity: 0, y: 30}}, {{opacity: 1, y: 0, duration: 0.5, ease: "power3.out"}}, {w[0] + span * at:.3f});')
    js.append(f'tl.fromTo("#oldarrow1, #oldarrow2", {{opacity: 0}}, {{opacity: 1, duration: 0.4}}, {w[0] + span * 0.5:.3f});')

    # title and end card motion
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
        total=total, title_dur=TITLE + 0.2, end_start=e0, end_dur=end["dur"], s3_start=s3["start"], s3_dur=s3["dur"],
        panel_dur=round(e0 - TITLE + 0.2, 3), panel_start=round(TITLE - 0.2, 3),
        videos="\n          ".join(videos), chips="\n        ".join(chips), audios="\n    ".join(audios),
        caps="\n      ".join(caps), js="\n      ".join(js),
    )
    (PROJECT / "index.html").write_text(page)
    print(f"index.html: {total:.1f}s, {len(scenes)} scenes, {len(caps)} caption groups")
    for s in scenes:
        print(f"  {s['id']} {s['start']:6.2f} +{s['dur']:5.2f}  {s['clip'] or '-':8} vo {s['voice']}@{s['vo_t']:.2f}")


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
      .chiprow .dot {{ width: 12px; height: 12px; border-radius: 50%; background: var(--ok); box-shadow: 0 0 10px var(--ok); }}
      .chiprow .step {{ margin-left: auto; padding: 2px 16px; border-radius: 999px; background: rgba(109,94,252,.3); color: #d6d1ff; font-size: 28px; }}
      #screen {{ position: absolute; left: 0; top: 56px; width: 1600px; height: 900px; overflow: hidden; background: #f5f6f7; }}
      #zoom {{ position: absolute; inset: 0; }}
      .shot {{ position: absolute; inset: 0; width: 1600px; height: 900px; object-fit: cover; }}
      #old {{ background: #10162d; }}
      .oldrow {{ display: flex; align-items: center; gap: 36px; }}
      .oldcard {{ width: 400px; height: 270px; border-radius: 22px; background: #1a2142; border: 1px solid #2c3563; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 18px; }}
      .oldcard .big {{ font-size: 72px; }}
      .oldcard .lbl {{ font-size: 32px; font-weight: 700; color: #e6e8f5; }}
      .oldcard .hint {{ font-size: 28px; color: var(--muted); }}
      .arrow {{ font-size: 54px; color: #4b5585; }}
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
          <div class="sub" id="t-sub">A blocked SAP tile, fixed safely</div>
        </div>
      </div>

      <div id="panel">
        <div id="panel-in">
          <div id="screen">
            <div id="zoom" data-layout-allow-overflow>
          {videos}
              <div id="old" class="clip full center" data-start="{s3_start}" data-duration="{s3_dur}" data-track-index="2">
                <div class="oldrow">
                  <div class="oldcard" id="old0"><div class="big">🎫</div><div class="lbl">A ticket</div><div class="hint">in a queue</div></div>
                  <div class="arrow" id="oldarrow1">→</div>
                  <div class="oldcard" id="old1"><div class="big">⏳</div><div class="lbl">Days of waiting</div><div class="hint">for the right expert</div></div>
                  <div class="arrow" id="oldarrow2">→</div>
                  <div class="oldcard" id="old2"><div class="big">🛠️</div><div class="lbl">Roles edited by hand</div><div class="hint">in PFCG, case by case</div></div>
                </div>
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
          <div class="fact" id="e-f2">Tested on every change</div>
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
      window.__timelines["main"] = tl;
      tl.seek(0);
    </script>
  </body>
</html>
"""

if __name__ == "__main__":
    main()

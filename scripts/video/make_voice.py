"""Voice lines for the demo video: ElevenLabs when its key is in the Keychain, else local Kokoro.

    uv run python scripts/video/make_voice.py            # all lines
    uv run python scripts/video/make_voice.py v06 v09    # some lines

Key: macOS Keychain service "ElevenLabs API key" (never in files or the shell history). Writes
videos/raf-tile-demo/assets/voice/<id>.wav and voice.json (provider + duration per line).
"""
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2] / "videos" / "raf-tile-demo"
VOICE = PROJECT / "assets" / "voice"
EL_VOICE, EL_MODEL = "SAz9YHcvj6GT2YYXdXww", "eleven_multilingual_v2"
KOKORO_PY = Path.home() / ".hyperframes" / "kokoro-venv" / "bin" / "python"

# (id, text). The text is also the caption; SPOKEN rewrites what the voice should say differently.
LINES = [
    ("v01", "This is Anna. She enters supplier invoices in SAP, with the Create Incoming Invoices tile."),
    ("v02", "Invoices this large must be parked for approval. But Anna only sees Hold and Simulate. "
            "There is no Park button, and no error message either."),
    ("v03", "So she does what her team always does: she opens Linear and writes an issue, in her own words."),
    ("v04", "A webhook hands it straight to the Role and Auth Factory. Seconds later, it is a ticket, "
            "connected to the real SAP system."),
    ("v05", "The agents read SAP's own user trace. It names the check that failed: parking, activity 77, "
            "in company code 1010."),
    ("v06", "Their proposal: let Anna's accounts payable role park in 1010. No segregation-of-duties conflict, "
            "and tests to prove that other company codes stay blocked."),
    ("v07", "Nothing changes until a person approves."),
    ("v08", "Then the factory writes the role in the development system, regenerates its profile, "
            "and tests it on the real system. Four out of four pass."),
    ("v09", "It puts the role on a transport request. A second person approves the release, "
            "and the factory releases it in SAP."),
    ("v10", "Anna never left Linear. Every step was posted on her issue, and the factory closed it when the work was done."),
    ("v11", "She enters the invoice again. The Park button is there. Document parked."),
    ("v12", "Here is what the factory did. It took the issue from Linear, found the failed check in SAP's trace, "
            "and changed one role after a person said yes."),
    ("v13", "It tested the change, created the transport, and released it after a second yes. "
            "Fifty-two seconds from issue to released transport, approvals included."),
    ("v14", "A missing button, fixed safely, in under a minute. The Role and Auth Factory."),
]
SPOKEN = {"1010": "ten-ten", "activity 77": "activity seventy-seven"}


def spoken(t: str) -> str:
    for a, b in SPOKEN.items():
        t = t.replace(a, b)
    return t


def kokoro_text(t: str) -> str:
    return spoken(t).replace("SAP", "S-A-P")


def el_key() -> str | None:
    r = subprocess.run(["security", "find-generic-password", "-s", "ElevenLabs API key", "-w"],
                       capture_output=True, text=True)
    return r.stdout.strip() or os.environ.get("ELEVENLABS_API_KEY") or None


def duration(p: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                         capture_output=True, text=True, check=True).stdout
    return round(float(out), 3)


def eleven(key: str, text: str, out: Path) -> None:
    body = json.dumps({"text": text, "model_id": EL_MODEL,
                       "voice_settings": {"stability": 0.5, "similarity_boost": 0.75, "style": 0.15}}).encode()
    req = urllib.request.Request(f"https://api.elevenlabs.io/v1/text-to-speech/{EL_VOICE}?output_format=mp3_44100_128",
                                 data=body, headers={"xi-api-key": key, "Content-Type": "application/json", "User-Agent": "raf-video/1.0"})
    mp3 = out.with_suffix(".mp3")
    with urllib.request.urlopen(req, timeout=120) as r:
        mp3.write_bytes(r.read())
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(mp3), "-ar", "44100", str(out)], check=True)
    mp3.unlink()


def kokoro(text: str, out: Path) -> None:
    env = {**os.environ, "HYPERFRAMES_PYTHON": str(KOKORO_PY)}
    subprocess.run(["npx", "hyperframes", "tts", kokoro_text(text), "--voice", "af_heart", "--output", str(out)],
                   cwd=PROJECT, env=env, check=True, capture_output=True)


def main() -> None:
    VOICE.mkdir(parents=True, exist_ok=True)
    want = set(sys.argv[1:])
    key = el_key()
    provider = "elevenlabs" if key else "kokoro"
    meta_path = VOICE / "voice.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() and want else {}
    for lid, text in LINES:
        if want and lid not in want:
            continue
        out = VOICE / f"{lid}.wav"
        eleven(key, spoken(text), out) if key else kokoro(text, out)
        meta[lid] = {"provider": provider, "text": text, "duration": duration(out)}
        print(f"{lid} {provider} {meta[lid]['duration']:.2f}s  {text}")
    meta_path.write_text(json.dumps(meta, indent=1))


if __name__ == "__main__":
    main()

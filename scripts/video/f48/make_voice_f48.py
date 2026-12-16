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

# (id, text for ElevenLabs, text for Kokoro, which mispronounces "SAP" and "F-48")
LINES = [
    ("v01", "This is Anna. She pays suppliers, and today one tile in SAP won't open."),
    ("v02", "SAP says it plainly: you are not authorized to use transaction F-48."),
    ("v03", "Normally, that means a ticket, a long wait, and an expert editing roles by hand."),
    ("v04", "Instead, Anna writes one ticket to the Role and Auth Factory, in her own words."),
    ("v05", "Five agents read it, check her real roles in SAP, and look for the smallest safe fix."),
    ("v06", "Their proposal: add F-48 to her accounts payable role. No conflict of duties, and tests to prove nothing else opens."),
    ("v07", "Nothing changes until a person approves."),
    ("v08", "Then the factory updates the role in SAP by itself, and checks the result."),
    ("v09", "Four tests, four passes. The change moves to release, with a person in charge."),
    ("v10", "Anna clicks the tile again. It opens."),
    ("v11", "A blocked tile, fixed safely, in minutes. The Role and Auth Factory."),
]


def kokoro_text(t: str) -> str:
    return t.replace("SAP", "S-A-P").replace("F-48", "F forty-eight")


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
    req = urllib.request.Request(f"https://api.elevenlabs.io/v1/text-to-speech/{EL_VOICE}?output_format=mp3_44100_192",
                                 data=body, headers={"xi-api-key": key, "Content-Type": "application/json"})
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
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    for lid, text in LINES:
        if want and lid not in want:
            continue
        out = VOICE / f"{lid}.wav"
        eleven(key, text, out) if key else kokoro(text, out)
        meta[lid] = {"provider": provider, "text": text, "duration": duration(out)}
        print(f"{lid} {provider} {meta[lid]['duration']:.2f}s  {text}")
    meta_path.write_text(json.dumps(meta, indent=1))


if __name__ == "__main__":
    main()

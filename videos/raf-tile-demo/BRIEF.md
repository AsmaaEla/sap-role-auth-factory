---
workflow: general-video
flow: automation
storyboard: no
language: en
format: 16:9 1920x1080
length: ~90s
narration: AI voiceover + burned-in captions
---

# Role & Auth Factory: the blocked tile

**Message:** a blocked Fiori tile gets fixed safely in minutes. The factory diagnoses it, a person approves, and the factory changes the real SAP role, tests it and hands it to release.

**Story (all screens are real recordings):**
1. Anna (SAP user RAF_AP01, AP clerk) opens her S/4HANA launchpad and clicks "Post Supplier Down Payments". Nothing opens. In SAP GUI: "You are not authorized to use transaction F-48".
2. She raises a ticket in the Role & Auth Factory (Real SAP mode).
3. The agent stations (intake, diagnosis, tester, reviewer, explainer) propose: add F-48 to Z_RAF_AP_CLERK. SoD clean, reviewer agrees, and tests confirm SU01, PFCG and SE16N stay blocked.
4. Gate 1: the consultant approves. The factory writes the role in the DEV client by itself, regenerates the profile and runs the tests: 4/4 pass.
5. Gate 2: a person releases the transport.
6. Anna clicks the tile again and F-48 opens.

**Source footage:** `assets/raw/*.webm`, recorded with Playwright against the trial S/4HANA 2025 system (client 100). Markers are in `assets/raw/markers.json`.

**Audience:** non-technical business people and award jurors. Keep the language plain.

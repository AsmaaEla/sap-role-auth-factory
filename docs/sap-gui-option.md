# Should the factory drive SAP GUI instead of going through MCP?

Short answer: no, not as the main path. It can be a fallback adapter if the ABAP side
cannot be built in time.

## MCP is not something users need

End users never touch MCP. Requesters and consultants use the web page (or the monday.com
board); MCP is only the internal link between the agent and raf-mcp, inside the factory.
"People without MCP" can already use it: they open a URL.

## What SAP GUI scripting would mean

SAP GUI Scripting is an API of **SAP GUI for Windows** (COM, driven from VBScript or Python
with pywin32). To my knowledge **SAP GUI for Java (macOS) has no equivalent scripting API**;
check that before planning on it.

Using it for the writes would replace `HttpSapBackend` with a local program that clicks
through PFCG and SU01. The trade-offs:

| | ZRAF over HTTPS (current design) | SAP GUI scripting |
|---|---|---|
| Who runs it | A server; works deployed | A Windows desktop with SAP GUI open and logged in |
| SAP user | Technical user limited to ZRAF and three BAPIs | The consultant's own dialog user, with all their rights |
| Guards inside SAP | `ZRAF_EXEC`, `ZRAF_CONFIG` (development client only), `ZRAF_LOG` | None: whatever the user can do, the script can do |
| Prerequisites | ABAP wrappers + one ICF service | Scripting enabled on the server (`sapgui/user_scripting`, often off for security) and on each PC |
| Robustness | Stable function-module interface | Breaks on screen changes, release, language, personal settings; the PFCG authorization tree is hard to script |
| macOS | Yes (it's HTTPS) | Not with SAP GUI for Java, as far as I know |

The design's safety story ("the agent cannot write except through one narrow, checked
interface") would weaken: the raf-mcp checks would still run, but SAP itself would no
longer refuse a write to the wrong client or outside the namespace.

## Where it could help

- **As the Tuesday-15 fallback** for `Z_RAF_ROLE_CHANGE`: a small script on Asmaa's Windows
  machine that imports the role upload file in PFCG. That step is manual in the design
  anyway.
- **If no ABAP access is possible at all**: write a `GuiScriptingBackend` that implements
  the same `SapBackend` interface (`src/raf/sap/base.py`). Everything else (gates,
  approvals, deny list, SoD, tests, web interface) stays as it is. It would then run on
  Windows only, next to an open SAP GUI session.

Recommendation: keep the HTTP/ZRAF path for the entry, and keep GUI scripting in reserve
as the fallback for the one step that has no BAPI.

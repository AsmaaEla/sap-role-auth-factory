# Setup guide

From a fresh machine to a ticket going through both gates. Steps 1 to 3 need no SAP
system and no monday.com account.

## 1. Install and check

```bash
uv sync
uv run pytest                 # 60 tests: guards, state machine, backends, agent loop, full eval
uv run raf demo               # the two demo tickets, on the invented system
uv run raf eval               # all 17 test tickets with metrics
```

`raf eval --agent ai` runs the same tickets with the AI agent (needs
`OPENROUTER_API_KEY`; pick the model with `RAF_MODEL`; it calls the model for every ticket). `--json results.json` keeps the
details for the closing slide.

## 2. Components and where they run

| Process | Command | Needs |
|---|---|---|
| raf-mcp | `raf server` (stdio) or `raf server --transport http --port 8765` | SAP credentials, **its own** monday token |
| Orchestrator + agent | `raf orchestrator --agent ai` | the integration account's monday token, `OPENROUTER_API_KEY`, `RAF_MCP_URL` |

Run raf-mcp as its own process with its own environment, so the orchestrator and the
agent never hold the SAP password or the token that reads approvals:

```bash
# terminal 1: raf-mcp, bound to localhost
env $(cat raf-mcp.env | xargs) uv run raf server --transport http --port 8765
# terminal 2: orchestrator
env $(cat orchestrator.env | xargs) RAF_MCP_URL=http://127.0.0.1:8765/mcp uv run raf orchestrator --agent ai
```

Without `RAF_MCP_URL`, the orchestrator starts raf-mcp as a subprocess over stdio with
its own environment. That is fine for the demo, but both then share one set of secrets.

The HTTP transport has no authentication of its own: keep it on 127.0.0.1 (the default)
or behind a firewall. Writes still need a person's approval on the board.

## 3. Without SAP (last-resort option)

`RAF_SAP_BACKEND=mock` keeps an invented system in `var/mock_sap.json`, built from
`seed/sap_seed.yaml`. Delete the file to reset it. Everything else (board, agent, gates)
is real.

## 4. monday.com board

Create a board with these columns. Copy each column ID (column menu, "Column
information") into the matching `RAF_COL_*` variable.

| Column | Type | Set by |
|---|---|---|
| Item name | name | requester |
| Description | Long text | requester |
| SAP user | Text | requester |
| Attachment | Files | requester (SU53 screenshot or text export) |
| Status | Status | orchestrator, and the consultant at the gates |
| Proposal hash | Text | orchestrator |
| Approver | People | board automation (below) |
| Transport request | Text | orchestrator |

Status labels, spelled exactly: `New`, `Diagnosing`, `Awaiting approval`, `Approved`,
`Rejected`, `Applying`, `Testing`, `Awaiting release`, `Released`, `Done`, `Handed over`.

Automation: "When Status changes to Approved, assign the person who changed it to
Approver" (or the consultant sets Approver by hand). raf-mcp checks that the person who
moved the status to Approved is in the Approver column.

Accounts and tokens:
- **Integration account** (a dedicated monday user): its API token goes to the
  orchestrator. Put its user ID in `RAF_INTEGRATION_USER_IDS` for both processes.
  raf-mcp needs it: it accepts a proposal hash only if the factory wrote it, so with the
  ID missing every write is refused.
- **raf-mcp token**: a second account, read access to the board is enough. raf-mcp adds
  its own user ID to the never-an-approver list automatically.
- Optional: `RAF_APPROVER_IDS` limits who may approve.

The orchestrator polls every 30 seconds (`--interval`).

### What the consultant does

- **Gate 1**, status `Awaiting approval`: read the proposal update (diagnosis, change,
  users affected, SoD result, tests, alternatives, hash). Set `Approved`, or set
  `Rejected` and write a comment; the agent reads the comment and proposes again.
- **Gate 2**, status `Awaiting release`: read the evidence update (before/after, test
  results, transport number). Release the transport in SE01/STMS, import it into the
  QAS client, then set `Released`. For a role assignment there is no transport: repeat
  the assignment in QAS (or let CUA do it), then set `Released`.
- `Handed over` means the factory stopped and a person takes it from there.

## 5. SAP sandbox

See `abap/README.md` (order of work, open questions) and `abap/ddic.md` (tables,
authorization object, technical user, ICF node). The interface raf-mcp expects is
`docs/sap-http-contract.md`. Then:

```bash
RAF_SAP_BACKEND=http RAF_SAP_BASE_URL=https://<host>:<port>/sap/bc/zraf \
RAF_SAP_CLIENT=100 RAF_SAP_SID=<SID> RAF_SAP_USER=RAF_TECH RAF_SAP_PASSWORD=... \
uv run raf server --transport http
```

raf-mcp refuses every write unless `Z_RAF_SYSTEM_INFO` reports exactly the configured
SID and client and that client is flagged `DEV` in `ZRAF_CONFIG`.

## 6. Measuring

1. Write the expected outcome of each ticket before the run (`seed/tickets.yaml`).
2. Asmaa resolves a sample of tickets by hand and times herself (the baseline).
3. `raf eval --agent ai --json results.json` for correct first proposals, correct
   refusals, test pass rate after apply, and diagnosis time.
4. Consultant time per ticket with the factory = time at the two gates, from the recording.

## 7. Audit trail

- `var/audit.jsonl`: every raf-mcp call with ticket, tool, input, result, SAP user, time.
- `var/changes.sqlite`: every write with its before and after image, test results, transport.
- `ZRAF_LOG` in SAP, and the item's updates on the board.

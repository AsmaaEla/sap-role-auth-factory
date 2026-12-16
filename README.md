# Role & Auth Factory

Takes an SAP authorization ticket from a monday.com board, diagnoses it, applies the fix
in a development client, tests it and prepares the transport. A consultant approves
before anything is written and again before anything is promoted.

Built from *Role & Auth Factory: technical design* (10 Dec 2026). This repository is
Kamal's part of the build (MCP server, orchestrator, agent, monday.com wiring) plus the
seed data, test tickets and starting points for the ABAP side.

**Web interface** for non-technical users (one sandbox per visitor, invented data):
`uv run raf web`, then open http://127.0.0.1:8000. Deploy: [docs/deploy.md](docs/deploy.md)
(Dockerfile + one-click Render blueprint). On SAP GUI scripting instead of MCP:
[docs/sap-gui-option.md](docs/sap-gui-option.md).

```bash
uv sync
uv run pytest        # 92 tests
uv run raf demo      # demo tickets T01 (fixed end to end) and T07 (SoD, handed over)
uv run raf eval      # 17 test tickets, metrics table
```

Setup for the real board and sandbox: [docs/setup-guide.md](docs/setup-guide.md).
Connecting to a real SAP system (standard functions over HTTPS or RFC, or the ZRAF wrappers):
from the **SAP system** page when the factory runs on your computer, or with environment settings:
[docs/connect-real-sap.md](docs/connect-real-sap.md), checked with `raf sap-check`.

## The factory as code (Open Factory Spec)

The factory is declared in [`factory/`](factory/) following the
[Open Factory Spec](https://github.com/warpdotdev/open-factory-spec) v0.1:

```
factory/
├── factory.yaml                      # blueprint: 10 stages, natural-language transitions, 2 human gates
├── workers/<name>/worker.md          # foreman (code) + intake, diagnosis, tester, reviewer, explainer
├── stages/<name>.md                  # what each stage does
├── webhooks/{generic,monday,linear}.yaml   # inbound ticket sources and how each is authenticated
└── automations/                      # board polling trigger; webhook → intake stage
```

- **Single source of truth.** Every agent's prompt is the body of its `worker.md`; a `model:`
  in the frontmatter (or `RAF_MODEL_<STATION>`) overrides the picked model for that station.
- **Validated.** At startup the runtime checks the tree against the spec's own JSON Schemas
  (vendored in `src/raf/ofs_schemas`, MIT) and the SPEC.md invariants, and checks that the
  blueprint is exactly the graph the orchestrator implements. It refuses to start otherwise,
  so the diagram people see is the process that runs.
- **Drawn.** The web interface draws the blueprint as a diagram with each ticket's live state.
- **Not used from the spec (yet):** runners (the agents run no code), scorers and benchmarks.
  The foreman is deterministic code (`x-raf: foreman: deterministic`), not an LLM; the
  natural-language `when` rules document the transitions the code takes.

## How it fits together

```
monday.com board ──GraphQL── Orchestrator (state machine) ──MCP── raf-mcp ──HTTPS/JSON── ZRAF in SAP
                                  │                                   │
                                  └── Agent (AI or rules) ─────MCP───┘ (read + simulate tools only)
raf-mcp also reads the board with its own token, to check approvals before any write.
```

| Design component | Code |
|---|---|
| raf-mcp server, 11 tools | `src/raf/server.py` (MCP wiring), `src/raf/service.py` (tool logic) |
| Change spec + hash | `src/raf/spec.py` |
| Approval verified, not trusted | `src/raf/approval.py` |
| Deny list | `src/raf/policy.py` |
| SoD check | `src/raf/sod.py`, rules in `seed/sod_rules.yaml` |
| Before images, audit log | `src/raf/store.py` |
| SAP access with standard functions only (SOAP-RFC or PyRFC) | `src/raf/sap/standard.py`, `src/raf/sap/rfc.py`, `raf sap-check` |
| SAP access through the ZRAF wrappers (HTTP) | `src/raf/sap/http.py`, contract in `docs/sap-http-contract.md` |
| Invented system (tests, demo, no-SAP fallback) | `src/raf/sap/mock.py`, `seed/sap_seed.yaml` |
| Orchestrator, ticket states | `src/raf/orchestrator/engine.py` |
| What the consultant reads at each gate | `src/raf/orchestrator/render.py` |
| Agent prompt and LLM loop (any model via OpenRouter) | `src/raf/agent/prompt.py`, `src/raf/agent/llm.py` |
| Deterministic agent (offline fallback, baseline) | `src/raf/agent/rules.py` |
| The crew: intake, tester, reviewer, explainer around the diagnosis | `src/raf/agent/crew.py` |
| monday.com board | `src/raf/monday/client.py`; in-memory board `src/raf/monday/fake.py` |
| Test tickets + metrics | `seed/tickets.yaml`, `src/raf/eval.py` |
| Web interface | `src/raf/web/` (FastAPI + one static page); browser walkthrough `scripts/ui_tour.py` |
| Inbound tickets (generic, monday.com, Linear webhooks) | `src/raf/intake.py`, Integrations page |
| ZRAF function group | `abap/` (unverified drafts, see below) |

## What the server enforces

These hold whatever the agent says, because they run in raf-mcp:

- **Approval.** Before a write, raf-mcp reads the item with its own token. It requires
  status Approved; a proposal posted by the factory showing the spec's hash; the same
  hash in the Proposal hash column, last written by the factory; and an activity log
  showing that the last move to Approved was made by a person (not an integration
  account, not the requester, optionally on an allow-list) who is in the Approver column,
  after the hash was last written, with nothing but Applying since. An approval drives
  one write only: after a rollback the ticket needs a new approval.
- **One destination.** SID and client come from configuration; writes are refused unless
  SAP reports exactly that client and flags it as development.
- **Deny list.** No SAP_ALL/SAP_NEW, nothing outside `Z_RAF_`, no wildcards (critical
  objects always; all objects by default in v1), no S_TCODE through values, no denied
  transactions, and no critical wildcards reached indirectly (SU24 defaults of a new
  transaction, or the content of a role being assigned).
- **SoD.** Re-checked at write time for the ticket user and every other user of a changed
  role, counting future-dated assignments too.
- **Append, never replace.** Role assignments read the full list, add one, write the full
  list, re-read and restore the prior list if anything was lost.
- **Before images**, stored before the write, for every change. **Rollback** undoes
  exactly what the change added, so later changes to the same role or user stay.
- **Tests are the approved ones.** A test run counts for a change only if it runs that
  spec's must_pass and must_fail checks for its user; **no transport** before such a run
  passes; transports are never released by the factory.
- **Audit log** of every call.

## Results on the test set (rules agent)

`raf eval` on the 17 tickets: 100 % correct first proposal, 100 % correct refusals, 100 %
test pass rate after apply, 0 writes before approval. Read this with care: the seed system
and the tickets were written together with the deterministic agent, so this proves the
pipeline and the guards, not diagnostic skill. The figure for the award has to come from
`raf eval --agent ai` on tickets Asmaa writes, against the timed manual baseline.

## Where the build differs from the design

- **The AI agent is model-agnostic.** It calls any model through OpenRouter
  (`OPENROUTER_API_KEY`, `RAF_MODEL`), not one vendor's SDK. When the factory runs on your own
  computer it can also use a coding agent installed there, with that agent's own login: Claude Code,
  Codex or GitHub Copilot CLI (`src/raf/agent/local.py`), with its own login or an API key. Pick it in Settings → AI agents; it is
  never chosen by default. For each station the factory serves a one-off MCP endpoint on 127.0.0.1
  with only that station's read and simulate tools and the submit tool, and starts the CLI with its
  own tools (shell, files, web) switched off. Never offered on a hosted site; `RAF_LOCAL_AGENTS=0`
  switches it off, `RAF_LOCAL_AGENTS=codex` keeps one. Ticket data then goes to that agent's vendor
  under the account it is logged in with.
- **Five stations instead of one agent** work each ticket before gate 1: intake (sorts it,
  stops out-of-scope and excessive requests, flags text aimed at the AI), diagnosis, tester
  (probes for over-granting; code runs the probes in the simulation and adds the ones that
  stay blocked as must_fail tests), reviewer (approve / send back once / escalate) and
  explainer (plain-language summary). Each has an AI and a rules version. All are
  read-only; the write path and its checks are unchanged.

- **monday.com through its GraphQL API, not its hosted MCP server.** The orchestrator
  moves statuses in code and raf-mcp must read approvals independently of the agent;
  the hosted MCP server wraps the same API.
- **Applying, testing and transporting are run by the orchestrator in code**, through the
  same MCP tools. The model works only in Diagnosing and gets only the seven read and
  simulate tools. The design lists "Agent" for those steps; this keeps the model away
  from every write.
- **The orchestrator writes the Proposal hash column** (the design says "Server"). It
  cannot be used to approve something else: raf-mcp recomputes the hash from the spec it
  is given, and the approval must postdate the last hash write.
- **Approval checks the activity log**, not only the current column values, so the
  integration account cannot approve by setting the status and the Approver column itself.
- **Status labels** add `Approved`, `Rejected`, `Released` and `Handed over` to the seven
  states, so the consultant's actions are statuses.
- **Role assignments are not transported** (they are client-specific). Gate 2 still
  applies: the consultant repeats the assignment in QAS and sets Released.
- **An authorization value is added as a new instance**, so it grants exactly the
  requested combinations instead of widening an existing one.
- **A spec carries `user`** (needed for assignments and tests) and optional validity
  dates, so an expired assignment can be renewed.
- **Wildcards are denied on every object by default** in v1, not only critical ones
  (`RAF_DENY_ALL_WILDCARDS=false` restores the design's rule).

## Not done yet

- **The ABAP side.** `abap/` holds drafts: DDIC definitions, the ICF handler, read
  wrappers, and skeletons of the write wrappers with the guards written out. Nothing is
  activated or tested; `Z_RAF_ROLE_CHANGE` and `Z_RAF_AUTH_FAILURES` have their core left
  as TODO because they depend on the sandbox release.
- **The upload-file fallback** for `Z_RAF_ROLE_CHANGE` (decision point Tue 15 Dec) is not built.
- **The AI agent has not run against a live model** yet (no OpenRouter key on the build
  machine). Its loop is tested against a scripted OpenRouter fake; run
  `raf eval --agent ai` before relying on it.
- **monday.com has not been called live.** The client is tested against recorded response
  shapes; check the activity-log payload on the real board (`RAF_MONDAY_API_VERSION`
  2027-01 changes its shape, which the client handles).
- **SU53 screenshots** are passed to the AI model as images (pick a vision model); the rules agent reads text exports only.
- If a write or test call fails with a transport error (not a refusal), the ticket is
  handed over and the change may stay applied; the change record (status `pending` or
  `applied`) holds the before image for undoing it by hand.

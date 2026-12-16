# Web interface and deployment

The web interface is for people who will never open a terminal: presenters, jury members,
consultants trying it out. Each visitor gets their own sandbox (invented SAP users and
roles, an in-memory ticket board) with the real factory behind it: the orchestrator, the
agent, raf-mcp over MCP and every server-side guard. Visitors play both roles: they
raise tickets as a requester and approve or send back as the consultant.

| Page | What people do there |
|---|---|
| Tickets | See every ticket and its status in plain language; tickets waiting for them are flagged |
| New ticket | One click on an example (all 17 test tickets), or describe a problem, paste an SU53 export, attach a screenshot |
| Ticket | A progress bar through the six steps, the factory's proposal and evidence, **Approve** / **Send back** / **Close** buttons, and a "behind the scenes" list of every tool call |
| SAP system | Roles, users, transports and the SAP-side log, with lines the factory added in green (what PFCG would show) |
| Results | Runs the whole test set and shows the award metrics |
| How it works | The two gates and the guards, in plain words |

## Run it locally

```bash
uv sync
uv run raf web            # http://127.0.0.1:8000
```

or with Docker, the same image that gets deployed:

```bash
docker build -t raf-web .
docker run -p 8000:8000 -e RAF_WEB_PASSWORD=choose-one raf-web
```

## Deploy on Fly.io (current deployment)

Live at **https://role-auth-factory.fly.dev** (app `role-auth-factory`, personal Fly.io
account, region `fra`, one shared-cpu-1x / 512 MB machine that stops when idle, and a 1 GB
volume `raf_data` for the sandboxes). The password is the `RAF_WEB_PASSWORD` secret.

```bash
fly deploy --app role-auth-factory --ha=false          # ship a new version
fly secrets set RAF_WEB_PASSWORD=... --app role-auth-factory
fly secrets set OPENROUTER_API_KEY="$(pbpaste)" --app role-auth-factory   # optional: AI agent
fly logs --app role-auth-factory
```

Keep one machine (`--ha=false`): sandboxes live in memory, so a second machine would
split visitors across two memories.

## Deploy on Render (alternative, about 5 minutes)

`render.yaml` is a Render Blueprint.

1. Push this repository to GitHub (private is fine).
2. On render.com: **New → Blueprint**, pick the repository, confirm.
3. Set the environment variables Render asks for:
   - `RAF_WEB_PASSWORD`: one shared password for the audience (recommended; the browser asks for it).
   - `OPENROUTER_API_KEY` (optional): turns on the AI agent. Without it the rules engine runs; it needs no key and costs nothing.
4. Share the `https://role-auth-factory-….onrender.com` URL.

The free plan sleeps after 15 minutes without traffic and takes about 30 seconds to
wake up. For a live presentation use the Starter plan, or open the URL a minute before.

The image is a plain container listening on `$PORT`, so Google Cloud Run, Azure Container
Apps, Fly.io or an internal BearingPoint host work the same way: build the `Dockerfile`,
set the same variables.

## The AI agent (OpenRouter)

The AI agent talks to [OpenRouter](https://openrouter.ai), one API in front of every major
model vendor, so the factory is not tied to any of them.

1. Create a key at openrouter.ai → **Keys** (personal account), with a credit limit.
2. `fly secrets set OPENROUTER_API_KEY="$(pbpaste)" --app role-auth-factory` (key copied to the clipboard).
3. Reload the site: **AI agent** turns on, with a model picker under it.

| Variable | Default | Meaning |
|---|---|---|
| `RAF_MODEL` | `~anthropic/claude-sonnet-latest` | Default model for new sandboxes |
| `RAF_MODELS` | Claude Sonnet, GPT Sol, Gemini Flash, DeepSeek Flash (`~…-latest`) | Models offered in the picker |
| `RAF_EFFORT` | `medium` | Reasoning effort (`none`, `low`, `medium`, `high`) |
| `RAF_MODEL_INTAKE`, `RAF_MODEL_TESTER`, `RAF_MODEL_REVIEWER`, `RAF_MODEL_EXPLAINER` | the picked model | A different model per station, e.g. a cheap one for intake and explainer, or another vendor for the reviewer so the second opinion is independent |

With the AI on, each ticket costs five model calls or more (one per station, plus tool
calls inside diagnosis, tester and reviewer, and a second round when the reviewer sends a
proposal back).

`~vendor/…-latest` names follow each vendor's newest model. Any model ID from
openrouter.ai/models that supports tool calling works. Screenshots are sent as images
without checking the model accepts them, so offer vision models if people attach
SU53 screenshots (all four defaults do).

## Tickets from other tools (webhooks)

The **Integrations** page gives each sandbox its own webhook addresses:

| Source | Address | Authentication | What becomes a ticket |
|---|---|---|---|
| Any system | `/api/hooks/<sandbox>/generic` | `Authorization: Bearer <token>`, `?token=`, or `X-RAF-Signature: sha256=<HMAC of the body>` | Every valid JSON ticket (`title`, `description`, `sap_user`, `external_id`, …) |
| monday.com | `/api/hooks/<sandbox>/monday?token=` | token in the URL (monday.com cannot send headers); answers the challenge | Items created on the board |
| Linear | `/api/hooks/<sandbox>/linear?token=` | token in the URL, plus `Linear-Signature` once the signing secret is saved | New issues mentioning `SAP user: <ID>` or labelled “sap” |

Webhooks skip the site password; they use the sandbox token instead (rotate it on the
Integrations page). The same `external_id` sent twice makes one ticket. A webhook only creates
the ticket: approval still happens at gate 1, and raf-mcp re-reads it from the board before
any write. The sources are declared in `factory/webhooks/*.yaml` and
`factory/automations/webhook-ticket/` (Open Factory Spec) and validated at startup.

## Where sandboxes are kept

Each visitor's sandbox (tickets, the simulated SAP system, the factory's records) is saved
under `RAF_WEB_DATA`, on the `raf_data` Fly volume (`/data/sandboxes`), so it survives the
machine stopping when idle and every redeploy. A sandbox is found again through its cookie,
or through **Copy link to my sandbox** in the sidebar (`/?s=<id>`), which also opens it in
another browser or on another laptop. Sandboxes unused for 30 days (`RAF_WEB_SESSION_HOURS`)
are deleted. **Reset my sandbox** deletes it at once.

Without `RAF_WEB_DATA` (local runs), sandboxes live in memory only.

## Limits to know

- One machine only (`--ha=false`): the volume belongs to one machine.
- Anyone with a sandbox link and the site password can open that sandbox.
- With `OPENROUTER_API_KEY` set, every diagnosis and every Results run calls the chosen model
  through OpenRouter on that key. Set a credit limit on the key, and keep the password on if
  the URL is shared widely.
- The web interface runs on invented data only. Connecting to the real sandbox is the
  orchestrator + raf-mcp setup in `docs/setup-guide.md`, where the monday.com board is the
  interface.

# Connecting to a real SAP system

The factory reaches SAP only through raf-mcp, and raf-mcp only through one of these connections.
Pick with `RAF_SAP_BACKEND` (and `RAF_SAP_TRANSPORT`).

| Connection | Needs on the SAP side | Needs on our side | Automatic | Manual, then verified by the factory |
|---|---|---|---|---|
| **Standard functions over HTTPS** (`standard` + `soap`), recommended to start | SICF service `/sap/bc/soap/rfc` active, a technical user | nothing (works from a Mac or a cloud host) | all reads, authorization tests, role assignment, adding a transaction or authorization values to a role, rollback | transport; role changes SAP cannot make safely over RFC (below) |
| **Standard functions over RFC** (`standard` + `rfc`) | a technical user, RFC port reachable | SAP NW RFC SDK (S-user download) + `pip install pyrfc` | same as above, with a stateful commit | same as above |
| **ZRAF wrappers** (`http`) | the function group and ICF handler in `abap/` (custom ABAP) | nothing | everything, including role changes and transports | nothing |
| Mock (`mock`) | none | none | everything, on invented data | nothing |

How the standard connection changes a role. SAP ships remote-enabled role maintenance
functions (`PRGN_RFC_ADD_TRANSACTION`, `PRGN_RFC_DELETE_TRANSACTION`,
`PRGN_AUTO_GENERATE_PROFILE_NEW`). raf-mcp writes the role whole: it takes the menu
transactions off, regenerates the authorization data from the complete approved content, and
puts the menu back (generating with the menu in place would merge every SU24 default of every
transaction, 150+ objects for MIR4). Then it **reads the role and its generated profile back**
and compares them with the approved content; on any difference it puts the prior content back
and fails the change. The profile keeps its name, so assigned users get the change without a
user comparison. Rollback uses the same write. Tested on S/4HANA 2025 (13 Dec 2026).

Some changes go to a person instead (PFCG steps, then the same verification), with the reason
on the ticket:

- **Org levels** (company code, plant, purchasing org...). An org level holds one set of values
  for the whole role, and SAP has no remote function to change it. Adding company code 1710 to a
  role built for 1010 would widen every authorization that uses company code, so the factory
  does not do it (in practice the answer is often a second role for 1710).
- **Open fields.** SAP generates no profile while a field is empty. SU24 defaults with open
  (yellow) fields are left out of an added transaction; they grant nothing until filled.
- Derived roles and roles with derived roles, menus with entries other than transactions (Fiori
  catalogs, URLs), and values the factory cannot copy exactly.

Set `RAF_SAP_ROLE_CHANGES=manual` to send every role change to a person. Transports stay manual:
the person creates the request, enters its number, and the factory checks in E070/E071 that it
holds the role and is not released.

## Connect from the SAP system page (on your own computer)

The quickest way, with the standard connection. Run the factory on the computer that reaches SAP
(company network or VPN), open it at http://localhost:8000 and go to **Settings → SAP connection**
(the page it opens on until a system is connected):

1. Choose HTTPS (the SAP URL, `https://host:port`) or RFC (application server, instance number,
   SAProuter; needs the RFC SDK on that computer).
2. Enter the system ID, client, language, the technical user and its password. If the server's
   certificate comes from an internal CA, add the CA file (PEM).
3. Under *Factory behaviour*: the client categories the factory may change (C by default; a
   production client is never accepted), who makes role changes and releases transports (a person by
   default), the role prefix, the approver's name, and your segregation-of-duties rule set (YAML).
4. **Test connection** runs the same read-only checks as `raf sap-check` and shows what to fix.
   **Connect** runs them again, saves the connection and switches the app to the real system.
   A client that is not a development client still connects, read-only (diagnosis and proposals,
   no writes).

Where it is kept: the settings in `~/.raf/sap_connection.json` (readable only by you; change the
folder with `RAF_CONFIG_DIR`), the password in the operating system's credential store (macOS
Keychain, Windows Credential Manager, Secret Service on Linux), never in a file. **Disconnect** removes
both. Connecting to a different system moves the tickets of the previous one aside
(`live-sap-connection.archived-<time>`, when `RAF_WEB_DATA` is set).

Setup is refused unless the request comes from the same computer at `localhost`, without a proxy or
tunnel in between; it is always off on a hosted site (`FLY_APP_NAME` or `RAF_HOSTED` set), and
`RAF_SAP_SETUP=0` switches it off. Settings in the environment (`RAF_LIVE_SAP=1` and `RAF_SAP_*`,
below) still work and are used when nothing is saved from the page.

## What the standard connection uses

Only these function modules and tables can be reached (an allow-list, not a generic gateway;
values in table queries are validated, so a ticket cannot inject a query):

- `RFC_SYSTEM_INFO`, `RFC_READ_TABLE`, `BAPI_USER_GET_DETAIL`, `BAPI_USER_ACTGROUPS_ASSIGN`, `BAPI_TRANSACTION_COMMIT`
- `PRGN_RFC_ADD_TRANSACTION`, `PRGN_RFC_DELETE_TRANSACTION`, `PRGN_AUTO_GENERATE_PROFILE_NEW` (role changes,
  only for an approved change in a development client)
- `T000` (client role: writes only when `CCCATEGORY` is in `RAF_SAP_DEV_CATEGORIES`, default `C`)
- `AGR_DEFINE`, `AGR_TEXTS`, `AGR_TCODES`, `AGR_1251`, `AGR_1252`, `AGR_USERS`, `AGR_1016` (roles, their profile)
- `TOBJ`, `USORG` (fields of authorization objects, org-level fields)
- `USOBX_C`, `USOBT_C` (SU24 defaults)
- `UST04`, `UST10C`, `UST10S`, `UST12` (the user's generated profiles: what AUTHORITY-CHECK reads, used for the tests)
- `E070`, `E071` (transport verification)

## Steps

1. **Activate the service** (HTTPS connection): SICF → `default_host/sap/bc/soap/rfc` → Activate.
   Many systems have it inactive by default; your Basis team decides.
2. **Create the technical user** (type B, system), for example `RAF_TECH`, with one role holding:
   - `S_RFC` (ACTVT 16, RFC_TYPE FUGR) for the function groups of the functions above
     (`SDTX` for RFC_READ_TABLE, `SU_USER` for the user BAPIs, `BAPT` for BAPI_TRANSACTION_COMMIT,
     `SRFC` for RFC_SYSTEM_INFO, `PRGN_CATT` for the three PRGN role functions);
   - `S_TABU_NAM` (ACTVT 03) for the tables above;
   - `S_USER_GRP` ACTVT 03 (read) and 02 for the user groups of the users the factory may change;
   - `S_USER_AGR` and `S_USER_PRO` ACTVT 22 (assign) restricted to your role namespace (e.g. `Z_RAF_*`);
   - for role changes: `S_USER_AGR` ACTVT 02 and `S_USER_PRO` ACTVT 01/02 on that namespace, `S_USER_TCD`
     for the transactions roles may receive, and `S_USER_VAL` for the objects and values.
   Check names against your release: run `raf sap-check`, and for any refusal look at SU53 /
   STAUTHTRACE of the technical user.
3. **Configure** (as secrets, never in files):

   ```bash
   RAF_SAP_BACKEND=standard
   RAF_SAP_TRANSPORT=soap                 # or rfc
   RAF_SAP_BASE_URL=https://s4h.example.com:44300
   RAF_SAP_SID=S4H
   RAF_SAP_CLIENT=100
   RAF_SAP_USER=RAF_TECH
   RAF_SAP_PASSWORD=...
   RAF_SAP_DEV_CATEGORIES=C               # T000 categories that count as development
   # RAF_SAP_SANDBOX_CLIENT=S02/140       # a sandbox whose SCC4 role you cannot change: writable anyway (never P)
   RAF_SAP_ROLE_CHANGES=auto              # or manual: role changes by a person in PFCG
   # rfc only: RAF_SAP_ASHOST, RAF_SAP_SYSNR, RAF_SAP_SAPROUTER
   ```

4. **Check the connection** (read-only, never writes):

   ```bash
   uv run raf sap-check --user SOME_TEST_USER --role Z_RAF_AP_CLERK
   ```

   Every line is ✓ / ✗ with the fix for a ✗ (service inactive, wrong password, missing S_RFC or
   S_TABU_NAM, not a development client...).
5. **Use it**:
   - Web interface: also set `RAF_LIVE_SAP=1`. The sidebar gets a **Demo sandbox | Real SAP**
     switch. The Real SAP workspace is shared by everyone on the site and works against the
     connected system (examples and the test set stay on the simulated SAP).
   - MCP clients and the orchestrator: `raf server` / `raf orchestrator` read the same variables.

## Network: how the factory reaches the system

| Situation | Option |
|---|---|
| SAP trial (CAL) or a system with a public HTTPS endpoint | Point `RAF_SAP_BASE_URL` at it; restrict the port to the factory's address |
| Client or BearingPoint system on a private network | Run the factory **inside** that network: `uv run raf web` (or the Docker image) on a laptop on the VPN or a VM next to SAP. Nothing leaves the network except calls to the AI model, if it is on. |
| Keep the hosted site but reach a private system | A tunnel from inside the network (SAP BTP Cloud Connector, Tailscale, or Cloudflare Tunnel) to the host running raf-mcp |

For a client system, the factory's design rules still apply: development client only, a
least-privilege technical user, and the client's agreement before an AI tool reads its data.

## Known limits of the standard connection

- **Commit over HTTPS.** Each SOAP call is its own session, so a separate `BAPI_TRANSACTION_COMMIT`
  cannot commit the assignment call. raf-mcp re-reads the user after every assignment and refuses
  if the role is not there; if that happens on your release, use the RFC connection.
- **User comparison.** The tests read the generated profiles. Automatic role changes keep the
  profile name, so no comparison is needed; after a role assignment or a manual PFCG change, if the
  tests fail, run the user comparison (PFCG User tab, or PFUD) and retry.
- **Menu folders.** A written role's menu comes back as a flat list of its transactions.
- **Org-level values are never removed.** Rolling back a change that introduced a new org level
  (e.g. the first company-code object in a role) leaves the value in the role's org levels, unused.
- **SU53 of another user** is not remotely readable. Attach the SU53 screenshot or export to the
  ticket; the agent reads it.
- **Tested** against a stand-in SAP that answers real SOAP-RFC requests from SAP's own tables
  (`tests/fake_sap.py`, also runnable with `scripts/fake_sap_server.py`) and on the S/4HANA 2025
  trial (reads, authorization tests, role writes and rollback). Run `raf sap-check` on any new system.

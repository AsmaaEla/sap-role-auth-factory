# raf-mcp ↔ SAP: HTTP contract

raf-mcp reaches SAP through one ICF service that accepts JSON over HTTPS and calls the
ZRAF wrappers (the design's recommended option). This page is the interface between
the Python side (`src/raf/sap/http.py`) and the ABAP side (`abap/`). If either side
changes, change this page first.

## Transport

- `POST https://<host>:<port>/sap/bc/zraf/<function module in lower case>?sap-client=<client>`
- Basic authentication with the factory's technical user (a system user, type B).
- Request body: `{"ticket_id": "<monday item ID or empty>", "params": { ... }}`
- Response body, success: `{"ok": true, "result": <value>}`
- Response body, failure: `{"ok": false, "error": {"type": "not_found" | "refused" | "error", "message": "..."}}`
- HTTP status is 200 for both; 401/403 mean the technical user was refused.

The handler accepts only the function modules below and returns `refused` for any
other path. It never exposes a generic function-module call.

Every write wrapper:
1. runs `AUTHORITY-CHECK OBJECT 'ZRAF_EXEC' ID 'ACTVT' FIELD '02'` (custom object, only the technical user holds it);
2. reads `ZRAF_CONFIG` and refuses (`refused`) unless the current client is listed there as `DEV`;
3. writes a row to `ZRAF_LOG` with the ticket ID, function, object and result.

Read wrappers run the same authority check with `ACTVT 03`.

## Function modules

Dates are `YYYY-MM-DD`; times are ISO 8601 UTC. Field and value names are upper case.

### `Z_RAF_SYSTEM_INFO`
- params: `{}`
- result: `{"sid": "S4H", "client": "100", "client_role": "development" | "quality" | "production" | "other"}`
  (`client_role` from `ZRAF_CONFIG`; `development` only for a client flagged `DEV`).

### `BAPI_USER_GET_DETAIL` (called by the handler, no wrapper)
- params: `{"username": "RAF_AP01"}`
- result: `{"locked": false, "user_type": "A", "roles": [{"role": "Z_RAF_AP_CLERK", "valid_from": "2026-01-01", "valid_to": "9999-12-31"}]}`
  from `ACTIVITYGROUPS` and `ISLOCKED`/`LOGONDATA-USTYP`. Return `not_found` if `RETURN` has type E for an unknown user.

### `BAPI_USER_ACTGROUPS_ASSIGN` + `BAPI_TRANSACTION_COMMIT` (no wrapper)
- params: `{"username": "...", "activitygroups": [{"role": "...", "valid_from": "...", "valid_to": "..."}]}`
- result: `{}`
- The BAPI replaces the user's whole role list. raf-mcp always sends the complete list
  (current roles plus the new one) and re-reads the user afterwards to verify nothing
  was lost. **Asmaa to confirm this replace behaviour on the sandbox release.**

### `Z_RAF_AUTH_FAILURES`
- params: `{"user": "...", "since": "<ISO time> | null"}`
- result: `[{"object": "F_BKPF_BUK", "fields": {"BUKRS": "1710", "ACTVT": "01"}, "tcode": "FB60", "time": "...", "source": "SU53"}]`, newest first.
- Source to confirm on the release: the SU53 data for the user, or the authorization
  trace (STAUTHTRACE) if it is switched on for the test users.

### `Z_RAF_ROLE_SEARCH`
- params: `{"tcode": "ME23N" | null, "object": "M_BEST_EKO" | null, "fields": {"EKORG": "1710"}}`
- result: `[{"role": "...", "description": "...", "user_count": 2, "tcode_count": 3}]`
- A role matches a transaction if `AGR_TCODES` lists it or its `S_TCODE` values in
  `AGR_1251` cover it; it matches an object if an active `AGR_1251` instance of that
  object allows every given field value (`*` and trailing `*` patterns allowed).

### `Z_RAF_ROLE_READ`
- params: `{"role": "Z_RAF_AP_CLERK"}`
- result:
  ```json
  {"role": "Z_RAF_AP_CLERK", "description": "...", "tcodes": ["FB60"],
   "authorizations": [{"object": "F_BKPF_BUK", "fields": {"BUKRS": ["1010"], "ACTVT": ["01","02","03"]}, "source": "manual"}],
   "org_levels": {"BUKRS": ["1010"]}, "users": ["RAF_AP01", "RAF_AP02"]}
  ```
- From `AGR_DEFINE`/`AGR_TEXTS`, `AGR_TCODES`, `AGR_1251` (one entry per authorization
  instance `AUTH`, deleted entries skipped, `$` org-level placeholders resolved through
  `AGR_1252`), `AGR_1252`, `AGR_USERS`.

### `Z_RAF_SU24_READ`
- params: `{"tcode": "FB60"}`
- result: `[{"object": "F_BKPF_BUK", "fields": {"BUKRS": ["$BUKRS"], "ACTVT": ["01","02","03"]}}]`
- From `USOBT_C` (values) and `USOBX_C` (only objects with check indicator "check" and
  proposal "yes"). Org-level fields return `$<FIELD>`.

### `Z_RAF_ROLE_CHANGE`
- params, one of:
  - `{"role": "...", "op": "add_tcode", "tcode": "MIR4"}`: add to the menu and merge SU24 defaults, as PFCG's "Expert mode: read old status and merge with new data" does;
  - `{"role": "...", "op": "add_auth", "authorization": {"object": "...", "fields": {...}}}`: add **one new authorization instance** with exactly these values (do not merge into an existing instance, so no new value combinations appear);
  - `{"role": "...", "op": "restore", "image": <result of Z_RAF_ROLE_READ without users>}`: put the role back to the before image.
- result: the role after the change, in the `Z_RAF_ROLE_READ` shape.
- Must end in the same state PFCG would leave: authorization data saved, profile
  generated, user comparison run. Built on SAP's role maintenance function modules
  (`PRGN_*` / `SUPRN_*`), never on direct updates to `AGR_` tables.
- Refuses roles outside `Z_RAF_` (defence in depth; raf-mcp also checks).

### `Z_RAF_AUTH_TEST`
- params: `{"user": "...", "checks": [{"object": "F_BKPF_BUK", "fields": {"BUKRS": "1710", "ACTVT": "01"}}]}`
- result: `{"granted": [true, false]}` in the order of `checks`.
- `AUTHORITY-CHECK OBJECT <obj> FOR USER <user> ID <f1> FIELD <v1> ... ID <fn> DUMMY` for
  the object's fields that are not given. Make sure the user buffer is current after a
  role change (user comparison done, or `SUSR_USER_BUFFER_AFTER_CHANGE` called).

### `Z_RAF_TR_CREATE`
- params: `{"roles": ["Z_RAF_AP_CLERK"], "description": "RAF 1234567890: ..."}`
- result: `{"trkorr": "S4HK900123"}`
- Creates a workbench/customizing request as PFCG's "Transport role" does and records
  the role in it. The request stays unreleased.

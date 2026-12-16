# DDIC and security objects (create by hand)

## Table `ZRAF_CONFIG` (client-specific, delivery class C)

| Field | Key | Type | Meaning |
|---|---|---|---|
| MANDT | x | MANDT | client |
| CLIENT_ROLE | | CHAR 4 | `DEV`, `QAS`, `PRD`, `OTH`. Write wrappers run only when this is `DEV` |
| ROLE_NAMESPACE | | CHAR 30 | `Z_RAF_` |
| CHANGED_BY | | SYUNAME | |
| CHANGED_AT | | TIMESTAMPL | |

Maintain one row per client in SM30. The QAS client gets `QAS`, so even a misconfigured
raf-mcp cannot write there.

## Table `ZRAF_LOG` (client-specific, delivery class A)

| Field | Key | Type | Meaning |
|---|---|---|---|
| MANDT | x | MANDT | |
| LOG_ID | x | SYSUUID_C32 | |
| TICKET_ID | | CHAR 32 | monday.com item ID |
| FUNCNAME | | RS38L_FNAM | wrapper or BAPI called |
| OBJECT_NAME | | CHAR 40 | role, user or transport |
| DETAIL | | STRING | JSON of the parameters |
| RESULT | | CHAR 10 | `OK`, `REFUSED`, `ERROR` |
| MESSAGE | | CHAR 220 | |
| CREATED_BY | | SYUNAME | |
| CREATED_AT | | TIMESTAMPL | |

## Authorization object `ZRAF_EXEC` (SU21, class e.g. `ZRAF`)

| Field | Values |
|---|---|
| ACTVT | `03` read wrappers, `02` write wrappers |

## Technical user `RAF_TECH`

- User type **B (system)**, no dialog logon.
- One role `Z_RAF_TECH`:
  - `ZRAF_EXEC` ACTVT 02, 03;
  - `S_RFC` RFC_TYPE FUGR, RFC_NAME `ZRAF`, `SU_USER` (the BAPI function group), `SYST`, ACTVT 16;
  - `S_SERVICE` for the ICF service hash (SU24 of the SICF node);
  - `S_USER_GRP` CLASS = the test users' group only, ACTVT 02, 03 (needed by `BAPI_USER_ACTGROUPS_ASSIGN`);
  - `S_USER_AGR` ACT_GROUP `Z_RAF_*`, ACTVT 01, 02, 03, 64 (role change, generate);
  - `S_USER_PRO` profiles of `Z_RAF_*` roles, ACTVT 01, 02, 03, 07, 22;
  - `S_TRANSPRT` / `S_CTS_ADMI` as needed to create (not release) requests: TTYPE CUST/DTRA, ACTVT 01, 02.
  - Nothing else. In particular no `S_DEVELOP`, no `S_TABU_DIS` beyond what the reads need, no `S_USER_*` on non-test groups.

## ICF node

`/sap/bc/zraf` in SICF, handler class `ZCL_RAF_ICF_HANDLER`, logon via basic
authentication, HTTPS only. Restrict the port to the host running raf-mcp.

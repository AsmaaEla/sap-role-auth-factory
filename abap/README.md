# ZRAF: SAP side (starting points for Asmaa)

**Status: unverified drafts.** None of this ABAP has been activated or run on a system.
The design leaves the SAP side to Asmaa; these files exist so she does not start from a
blank page and so the interface (`docs/sap-http-contract.md`) is concrete. Expect to
correct names, signatures and table fields on the sandbox release.

| File | What it is | Confidence |
|---|---|---|
| `ddic.md` | `ZRAF_CONFIG`, `ZRAF_LOG`, authorization object `ZRAF_EXEC`, technical user role, ICF node | Definitions to create by hand in SE11 / SU21 / SICF / PFCG |
| `zcl_raf_icf_handler.clas.abap` | ICF handler: JSON in, dispatch to the allowed modules, JSON out | Structure is standard (`IF_HTTP_EXTENSION`, `/UI2/CL_JSON`); check on the release |
| `zraf_read.fugr.abap` | `Z_RAF_SYSTEM_INFO`, `Z_RAF_ROLE_READ`, `Z_RAF_ROLE_SEARCH`, `Z_RAF_SU24_READ` | Table reads; field names to confirm |
| `zraf_write.fugr.abap` | `Z_RAF_AUTH_TEST`, `Z_RAF_TR_CREATE`, `Z_RAF_ROLE_CHANGE`, `Z_RAF_AUTH_FAILURES` | Skeletons with the guards written out; the core of `Z_RAF_ROLE_CHANGE` and `Z_RAF_AUTH_FAILURES` is left as TODO on purpose |

## Order of work (matches the build plan)

1. Sat 12 Dec: create the DDIC objects, `ZRAF_EXEC`, the technical user, the seed users
   and roles (`seed/sap_seed.yaml` is the build sheet).
2. Sun 13 Dec: ICF handler + the four read modules. Done when
   `curl -u RAF_TECH ... /sap/bc/zraf/z_raf_role_read` returns a role.
3. Tue 15 Dec: `Z_RAF_ROLE_CHANGE`. Find the role-maintenance function modules PFCG
   itself uses: record PFCG while adding a value by hand (ST05 or SAT), then call the
   same modules. If it is not reliable by the end of the day, use the fallback: raf-mcp
   generates a role upload file that is imported through PFCG in one step (not built yet).
4. Wed 16 Dec: `Z_RAF_AUTH_TEST`, `Z_RAF_TR_CREATE`.

## Open questions this code depends on

- Does `BAPI_USER_ACTGROUPS_ASSIGN` replace the whole list on this release? raf-mcp
  assumes yes and always sends the full list, then verifies.
- Where does this release keep the data SU53 shows, and can it be read for another user?
  If not, switch on the authorization trace (STAUTHTRACE) for the test users and read it.
- Which `PRGN_*` / `SUPRN_*` modules does PFCG call for "change authorization data",
  "generate profile" and "user comparison"?

*"----------------------------------------------------------------------
*" DRAFT, NOT ACTIVATED. Function group ZRAF, write and test modules.
*" Every write: ZRAF_EXEC ACTVT 02, ZRAF_CONFIG says DEV, ZRAF_LOG row.
*"----------------------------------------------------------------------

FORM check_write.
  PERFORM check_exec USING '02'.
  SELECT SINGLE client_role FROM zraf_config INTO @DATA(lv_role).
  IF sy-subrc <> 0 OR lv_role <> 'DEV'.
    RAISE EXCEPTION TYPE zcx_raf_refused.   " not a development client
  ENDIF.
ENDFORM.

FORM log USING iv_ticket TYPE string iv_func TYPE rs38l_fnam iv_obj TYPE string
               iv_detail TYPE string iv_result TYPE char10 iv_msg TYPE string.
  DATA ls_log TYPE zraf_log.
  ls_log-log_id      = cl_system_uuid=>create_uuid_c32_static( ).
  ls_log-ticket_id   = iv_ticket.
  ls_log-funcname    = iv_func.
  ls_log-object_name = iv_obj.
  ls_log-detail      = iv_detail.
  ls_log-result      = iv_result.
  ls_log-message     = iv_msg.
  ls_log-created_by  = sy-uname.
  GET TIME STAMP FIELD ls_log-created_at.
  INSERT zraf_log FROM ls_log.
  COMMIT WORK.
ENDFORM.


FUNCTION z_raf_auth_test.
*"  IMPORTING VALUE(IV_TICKET_ID) TYPE STRING  VALUE(IV_PARAMS) TYPE STRING
*"  EXPORTING VALUE(EV_JSON) TYPE STRING
  " params: {"user": "...", "checks": [{"object": "...", "fields": {"F": "v"}}]}
  " AUTHORITY-CHECK ... FOR USER needs the field list at compile time, so a generic
  " check has to go through a module that takes field/value pairs.
  " TODO confirm on the release: function module AUTHORITY_CHECK (USER, OBJECT,
  "      FIELD1..FIELD10 / VALUE1..VALUE10; unchecked fields passed as DUMMY), or
  "      generate one FORM per object with AUTHORITY-CHECK OBJECT ... FOR USER.
  " Before testing, make sure the user's buffer reflects the role change
  " (user comparison done in Z_RAF_ROLE_CHANGE).
  PERFORM check_exec USING '03'.
  PERFORM log USING iv_ticket_id 'Z_RAF_AUTH_TEST' '' iv_params 'OK' ''.
  " ev_json = {"granted": [true, false, ...]}
ENDFUNCTION.


FUNCTION z_raf_tr_create.
*"  IMPORTING VALUE(IV_TICKET_ID) TYPE STRING  VALUE(IV_PARAMS) TYPE STRING
*"  EXPORTING VALUE(EV_JSON) TYPE STRING
  DATA: BEGIN OF ls_p,
          roles       TYPE STANDARD TABLE OF agr_name WITH EMPTY KEY,
          description TYPE as4text,
        END OF ls_p.
  PERFORM check_write.
  /ui2/cl_json=>deserialize( EXPORTING json = iv_params CHANGING data = ls_p ).

  " Mirror PFCG "Transport role": a request with object R3TR ACGR <role>.
  " TODO confirm: TR_INSERT_REQUEST_WITH_TASKS (create, type K or W depending on
  "      whether roles are client-specific customizing on this system), then
  "      TR_APPEND_TO_COMM_OBJS_KEYS with PGMID R3TR, OBJECT ACGR, OBJ_NAME role.
  "      Do NOT release. Return {"trkorr": "<request>"}.
  PERFORM log USING iv_ticket_id 'Z_RAF_TR_CREATE' '' iv_params 'OK' ''.
ENDFUNCTION.


FUNCTION z_raf_role_change.
*"  IMPORTING VALUE(IV_TICKET_ID) TYPE STRING  VALUE(IV_PARAMS) TYPE STRING
*"  EXPORTING VALUE(EV_JSON) TYPE STRING
  " params: {"role", "op": "add_tcode"|"add_auth"|"restore", "tcode"|"authorization"|"image"}
  DATA: BEGIN OF ls_p,
          role TYPE agr_name,
          op   TYPE string,
          tcode TYPE tcode,
        END OF ls_p.
  PERFORM check_write.
  /ui2/cl_json=>deserialize( EXPORTING json = iv_params CHANGING data = ls_p ).
  IF ls_p-role NP 'Z_RAF_*'.
    PERFORM log USING iv_ticket_id 'Z_RAF_ROLE_CHANGE' ls_p-role iv_params 'REFUSED' 'outside namespace'.
    RAISE EXCEPTION TYPE zcx_raf_refused.
  ENDIF.

  " THE HARDEST PIECE (design, "The hardest piece"). Must end in the state PFCG leaves:
  "   1. authorization data changed (new instance for add_auth; menu + SU24 merge for
  "      add_tcode; full replacement for restore),
  "   2. profile generated,
  "   3. user comparison run.
  " Use SAP's own role maintenance modules (PRGN_* / SUPRN_*), never direct updates of
  " AGR_* tables. To find the right ones on this release, record PFCG (ST05 / SAT)
  " while doing each operation by hand on Z_RAF_SANDBOX, and call the same modules.
  " Decision point Tue 15 Dec end of day: if unreliable, switch to the upload-file
  " fallback (raf-mcp writes a PFCG upload file; one manual import in PFCG).
  CASE ls_p-op.
    WHEN 'add_tcode'.
      " TODO
    WHEN 'add_auth'.
      " TODO
    WHEN 'restore'.
      " TODO
    WHEN OTHERS.
      RAISE EXCEPTION TYPE zcx_raf_refused.
  ENDCASE.

  PERFORM log USING iv_ticket_id 'Z_RAF_ROLE_CHANGE' ls_p-role iv_params 'OK' ''.
  CALL FUNCTION 'Z_RAF_ROLE_READ' EXPORTING iv_role = ls_p-role IMPORTING ev_json = ev_json.
ENDFUNCTION.


FUNCTION z_raf_auth_failures.
*"  IMPORTING VALUE(IV_TICKET_ID) TYPE STRING  VALUE(IV_PARAMS) TYPE STRING
*"  EXPORTING VALUE(EV_JSON) TYPE STRING
  PERFORM check_exec USING '03'.
  " TODO confirm on the release where failed checks are stored and readable for
  "      another user: the SU53 data, or the authorization trace (STAUTHTRACE) if it is
  "      switched on for the test users. Return newest first:
  "      [{"object", "fields": {"F": "v"}, "tcode", "time", "source"}].
  " If neither works remotely, return [] and the agent reads the SU53 attachment.
  ev_json = '[]'.
ENDFUNCTION.

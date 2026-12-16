*"----------------------------------------------------------------------
*" DRAFT, NOT ACTIVATED. Function group ZRAF, read modules.
*" Shapes: docs/sap-http-contract.md. Confirm table fields on the release.
*"----------------------------------------------------------------------

FORM check_exec USING iv_actvt TYPE activ_auth.
  AUTHORITY-CHECK OBJECT 'ZRAF_EXEC' ID 'ACTVT' FIELD iv_actvt.
  IF sy-subrc <> 0.
    RAISE EXCEPTION TYPE zcx_raf_refused.
  ENDIF.
ENDFORM.


FUNCTION z_raf_system_info.
*"  EXPORTING VALUE(ES_INFO) TYPE ZRAF_S_SYSTEM_INFO  " sid, client, client_role
  PERFORM check_exec USING '03'.
  SELECT SINGLE client_role FROM zraf_config INTO @DATA(lv_role).
  es_info-sid    = sy-sysid.
  es_info-client = sy-mandt.
  es_info-client_role = SWITCH #( lv_role WHEN 'DEV' THEN 'development'
                                          WHEN 'QAS' THEN 'quality'
                                          WHEN 'PRD' THEN 'production'
                                          ELSE 'other' ).
ENDFUNCTION.


FUNCTION z_raf_role_read.
*"  IMPORTING VALUE(IV_ROLE) TYPE AGR_NAME
*"  EXPORTING VALUE(EV_JSON) TYPE STRING
  TYPES: BEGIN OF ty_auth,
           object TYPE agobject,
           fields TYPE /ui2/cl_json=>json,   " {"FIELD": ["v1","v2"]}, built below
           source TYPE string,
         END OF ty_auth.
  DATA: lt_auth TYPE STANDARD TABLE OF ty_auth,
        lv_json TYPE string.

  PERFORM check_exec USING '03'.
  SELECT SINGLE agr_name FROM agr_define WHERE agr_name = @iv_role INTO @DATA(lv_exists).
  IF sy-subrc <> 0.
    RAISE EXCEPTION TYPE zcx_raf_not_found.
  ENDIF.

  SELECT SINGLE text FROM agr_texts
    WHERE agr_name = @iv_role AND spras = @sy-langu AND line = 0 INTO @DATA(lv_text).
  SELECT tcode FROM agr_tcodes
    WHERE agr_name = @iv_role AND type = 'TR' INTO TABLE @DATA(lt_tcodes).
  SELECT varbl, low FROM agr_1252 WHERE agr_name = @iv_role INTO TABLE @DATA(lt_org).
  SELECT uname FROM agr_users WHERE agr_name = @iv_role INTO TABLE @DATA(lt_users).

  " One authorization instance = one AUTH value in AGR_1251. Skip deleted lines.
  SELECT object, auth, field, low, high, deleted FROM agr_1251
    WHERE agr_name = @iv_role AND deleted = @space
    ORDER BY object, auth, field
    INTO TABLE @DATA(lt_1251).

  " TODO: group lt_1251 by OBJECT/AUTH into lt_auth, values per FIELD as a JSON list;
  "       resolve '$BUKRS'-style placeholders through lt_org; skip the S_TCODE instance
  "       generated from the menu (the Python side derives it from tcodes).
  "       Then serialize {role, description, tcodes, authorizations, org_levels, users}.
  ev_json = lv_json.
ENDFUNCTION.


FUNCTION z_raf_role_search.
*"  IMPORTING VALUE(IV_TICKET_ID) TYPE STRING  VALUE(IV_PARAMS) TYPE STRING
*"  EXPORTING VALUE(EV_JSON) TYPE STRING
  DATA: BEGIN OF ls_p,
          tcode  TYPE tcode,
          object TYPE agobject,
        END OF ls_p.
  PERFORM check_exec USING '03'.
  /ui2/cl_json=>deserialize( EXPORTING json = iv_params CHANGING data = ls_p ).

  IF ls_p-tcode IS NOT INITIAL.
    SELECT DISTINCT agr_name FROM agr_tcodes WHERE tcode = @ls_p-tcode INTO TABLE @DATA(lt_roles).
    " TODO: also roles whose S_TCODE values in AGR_1251 cover the tcode (patterns, '*').
  ELSE.
    SELECT DISTINCT agr_name FROM agr_1251
      WHERE object = @ls_p-object AND deleted = @space INTO TABLE @lt_roles.
    " TODO: keep only roles where one instance (AUTH) allows every given field value.
  ENDIF.
  " TODO: per role, user count from AGR_USERS and tcode count from AGR_TCODES;
  "       serialize [{role, description, user_count, tcode_count}].
ENDFUNCTION.


FUNCTION z_raf_su24_read.
*"  IMPORTING VALUE(IV_TICKET_ID) TYPE STRING  VALUE(IV_PARAMS) TYPE STRING
*"  EXPORTING VALUE(EV_JSON) TYPE STRING
  DATA: BEGIN OF ls_p, tcode TYPE tcode, END OF ls_p.
  PERFORM check_exec USING '03'.
  /ui2/cl_json=>deserialize( EXPORTING json = iv_params CHANGING data = ls_p ).

  " Objects with check indicator 'check' and proposal 'yes' (field names to confirm).
  SELECT object FROM usobx_c
    WHERE name = @ls_p-tcode AND type = 'TR' AND okflag = 'Y'
    INTO TABLE @DATA(lt_objects).
  SELECT object, field, low, high FROM usobt_c
    WHERE name = @ls_p-tcode AND type = 'TR'
    INTO TABLE @DATA(lt_values).
  " TODO: serialize [{object, fields: {FIELD: [values]}}], org-level fields as '$FIELD'.
ENDFUNCTION.

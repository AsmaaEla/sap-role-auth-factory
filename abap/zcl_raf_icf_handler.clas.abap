"! DRAFT, NOT ACTIVATED. ICF handler for /sap/bc/zraf/<module>.
"! Contract: docs/sap-http-contract.md. Accepts only the listed modules.
CLASS zcl_raf_icf_handler DEFINITION PUBLIC FINAL CREATE PUBLIC.
  PUBLIC SECTION.
    INTERFACES if_http_extension.
  PRIVATE SECTION.
    TYPES: BEGIN OF ty_error,
             type    TYPE string,
             message TYPE string,
           END OF ty_error.
    METHODS reply
      IMPORTING server TYPE REF TO if_http_server
                ok     TYPE abap_bool
                result TYPE any OPTIONAL
                error  TYPE ty_error OPTIONAL.
    METHODS dispatch
      IMPORTING module    TYPE string
                ticket_id TYPE string
                params    TYPE string
      EXPORTING result    TYPE string
      RAISING   cx_static_check.
ENDCLASS.


CLASS zcl_raf_icf_handler IMPLEMENTATION.

  METHOD if_http_extension~handle_request.
    TYPES: BEGIN OF ty_request,
             ticket_id TYPE string,
             params    TYPE /ui2/cl_json=>json,   " raw JSON, parsed per module
           END OF ty_request.
    DATA request TYPE ty_request.

    IF server->request->get_method( ) <> 'POST'.
      reply( server = server ok = abap_false error = VALUE #( type = 'refused' message = 'POST only' ) ).
      RETURN.
    ENDIF.

    " Path info is /<module in lower case>
    DATA(module) = to_upper( condense( replace( val = server->request->get_header_field( '~path_info' )
                                                sub = '/' with = '' occ = 1 ) ) ).
    /ui2/cl_json=>deserialize( EXPORTING json = server->request->get_cdata( )
                               CHANGING  data = request ).
    TRY.
        dispatch( EXPORTING module = module ticket_id = request-ticket_id params = request-params
                  IMPORTING result = DATA(result_json) ).
        server->response->set_content_type( 'application/json' ).
        server->response->set_cdata( |\{"ok":true,"result":{ result_json }\}| ).
      CATCH zcx_raf_refused INTO DATA(refused).
        reply( server = server ok = abap_false error = VALUE #( type = 'refused' message = refused->get_text( ) ) ).
      CATCH zcx_raf_not_found INTO DATA(nf).
        reply( server = server ok = abap_false error = VALUE #( type = 'not_found' message = nf->get_text( ) ) ).
      CATCH cx_root INTO DATA(err).
        reply( server = server ok = abap_false error = VALUE #( type = 'error' message = err->get_text( ) ) ).
    ENDTRY.
  ENDMETHOD.


  METHOD dispatch.
    " Each branch: parse params into the module's input type, call it, serialize the result.
    " The wrappers do their own AUTHORITY-CHECK on ZRAF_EXEC, client check and ZRAF_LOG entry.
    CASE module.
      WHEN 'Z_RAF_SYSTEM_INFO'.
        DATA info TYPE zraf_s_system_info.
        CALL FUNCTION 'Z_RAF_SYSTEM_INFO' IMPORTING es_info = info.
        result = /ui2/cl_json=>serialize( data = info pretty_name = /ui2/cl_json=>pretty_mode-low_case ).

      WHEN 'Z_RAF_ROLE_READ'.
        DATA: BEGIN OF p_role, role TYPE agr_name, END OF p_role.
        /ui2/cl_json=>deserialize( EXPORTING json = params CHANGING data = p_role ).
        CALL FUNCTION 'Z_RAF_ROLE_READ' EXPORTING iv_role = p_role-role IMPORTING ev_json = result.

      WHEN 'Z_RAF_ROLE_SEARCH' OR 'Z_RAF_SU24_READ' OR 'Z_RAF_AUTH_FAILURES'
        OR 'Z_RAF_ROLE_CHANGE' OR 'Z_RAF_AUTH_TEST' OR 'Z_RAF_TR_CREATE'.
        " These modules take and return JSON strings directly, which keeps the
        " nested shapes (fields maps, lists of checks) out of DDIC.
        CALL FUNCTION module
          EXPORTING iv_ticket_id = ticket_id
                    iv_params    = params
          IMPORTING ev_json      = result.

      WHEN 'BAPI_USER_GET_DETAIL'.
        " TODO: parse {"username"}, call the BAPI, map ACTIVITYGROUPS / ISLOCKED / LOGONDATA-USTYP
        "       to {"locked","user_type","roles":[{"role","valid_from","valid_to"}]}.
        "       RETURN type E for an unknown user -> RAISE EXCEPTION TYPE zcx_raf_not_found.
        RAISE EXCEPTION TYPE zcx_raf_refused.

      WHEN 'BAPI_USER_ACTGROUPS_ASSIGN'.
        " TODO: AUTHORITY-CHECK ZRAF_EXEC ACTVT 02, ZRAF_CONFIG client check,
        "       call the BAPI with the complete list, BAPI_TRANSACTION_COMMIT WAIT = 'X',
        "       ZRAF_LOG entry with ticket_id. raf-mcp re-reads the user to verify.
        RAISE EXCEPTION TYPE zcx_raf_refused.

      WHEN OTHERS.
        RAISE EXCEPTION TYPE zcx_raf_refused.   " not part of the ZRAF interface
    ENDCASE.
  ENDMETHOD.


  METHOD reply.
    DATA(body) = COND string(
      WHEN ok = abap_true THEN |\{"ok":true,"result":{ /ui2/cl_json=>serialize( data = result ) }\}|
      ELSE |\{"ok":false,"error":{ /ui2/cl_json=>serialize( data = error pretty_name = /ui2/cl_json=>pretty_mode-low_case ) }\}| ).
    server->response->set_content_type( 'application/json' ).
    server->response->set_cdata( body ).
  ENDMETHOD.

ENDCLASS.

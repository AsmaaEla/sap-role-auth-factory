# Source to point the factory at the trial S/4HANA system (secrets read from the Keychain, never printed).
export RAF_SAP_BACKEND=standard RAF_SAP_TRANSPORT=soap RAF_SAP_BASE_URL=https://34.38.139.250:44300
export RAF_SAP_SID=S4H RAF_SAP_CLIENT=100 RAF_SAP_USER=RAF_TECH RAF_SAP_VERIFY_TLS=0
export RAF_SAP_DEV_CATEGORIES=C,D RAF_SAP_ROLE_CHANGES=auto RAF_SAP_TRANSPORTS=auto RAF_LIVE_SAP=1
export RAF_APPROVER_NAME="the SAP security lead"
export RAF_SAP_PASSWORD="$(security find-generic-password -a RAF_TECH -s 'SAP Factory RAF_TECH' -w)"
# Linear back-channel (optional): comments on the issue that started a ticket
RAF_LINEAR_API_KEY="$(security find-generic-password -s 'Linear API key' -w 2>/dev/null)" && export RAF_LINEAR_API_KEY || unset RAF_LINEAR_API_KEY

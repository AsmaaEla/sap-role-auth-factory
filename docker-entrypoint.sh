#!/bin/sh
# Make the mounted volume writable for the unprivileged app user, then drop root.
set -e
if [ -n "$RAF_WEB_DATA" ]; then
  mkdir -p "$RAF_WEB_DATA"
  chown -R raf:raf "$RAF_WEB_DATA"
fi
exec setpriv --reuid=raf --regid=raf --init-groups "$@"

#!/bin/bash
# Runs as root after every update from GitHub (idempotent). Put server-level changes here.
ST=/var/lib/arabesk-relay
# Oracle CLI for the watcher (instance principal, no keys)
if [ ! -x /opt/oci/bin/oci ]; then
  apt-get install -y python3-venv >/dev/null 2>&1
  python3 -m venv /opt/oci && /opt/oci/bin/pip install -q oci-cli >/dev/null 2>&1
fi
echo "*/5 * * * * root bash /opt/relay/src/relay/watch.sh >/dev/null 2>&1" > /etc/cron.d/relay-watch
chown -R relay:relay $ST

#!/bin/bash
# Runs once on the Oracle server at first boot (cloud-init). Installs the Arabesk TV video relay behind
# Caddy (automatic https on <ip>.sslip.io) and keeps it updated from GitHub every 5 minutes.
set -x
export DEBIAN_FRONTEND=noninteractive
apt-get update -y && apt-get install -y git python3 curl iptables-persistent || true
# Oracle's Ubuntu image blocks everything but ssh in iptables: open http/https
iptables -I INPUT 5 -p tcp --dport 80 -m state --state NEW -j ACCEPT
iptables -I INPUT 5 -p tcp --dport 443 -m state --state NEW -j ACCEPT
netfilter-persistent save || iptables-save > /etc/iptables/rules.v4
id relay >/dev/null 2>&1 || useradd -r -m -d /opt/relay -s /usr/sbin/nologin relay
[ -d /opt/relay/src/.git ] || git clone --depth 1 https://github.com/remoo20r/arabsat.git /opt/relay/src
mkdir -p /var/lib/arabesk-relay && chown -R relay:relay /opt/relay /var/lib/arabesk-relay
cat > /etc/systemd/system/arabesk-relay.service <<'U'
[Unit]
Description=Arabesk TV video relay
After=network-online.target
[Service]
User=relay
ExecStart=/usr/bin/python3 /opt/relay/src/relay/relay.py
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
U
# Caddy: one static binary, automatic Let's Encrypt certificate for <public-ip>.sslip.io
ARCH=$(dpkg --print-architecture)
curl -fsSL "https://caddyserver.com/api/download?os=linux&arch=${ARCH}" -o /usr/local/bin/caddy && chmod +x /usr/local/bin/caddy
IP=$(curl -fsS https://api.ipify.org || curl -fsS https://ifconfig.me)
mkdir -p /etc/caddy
cat > /etc/caddy/Caddyfile <<C
${IP//./-}.sslip.io {
	reverse_proxy 127.0.0.1:8080 {
		flush_interval -1
	}
}
C
cat > /etc/systemd/system/caddy.service <<'U'
[Unit]
Description=Caddy
After=network-online.target
[Service]
ExecStart=/usr/local/bin/caddy run --config /etc/caddy/Caddyfile
Restart=always
Environment=HOME=/root
[Install]
WantedBy=multi-user.target
U
# auto-update from GitHub (same as the Google server)
cat > /usr/local/bin/relay-update <<'S'
#!/bin/bash
cd /opt/relay/src || exit 0
old=$(git rev-parse HEAD)
sudo -u relay git pull -q --ff-only || exit 0
new=$(git rev-parse HEAD)
if [ "$old" != "$new" ] && ! git diff --quiet "$old" "$new" -- relay/relay.py; then systemctl restart arabesk-relay; fi
[ -f relay/hook.sh ] && bash relay/hook.sh
S
chmod +x /usr/local/bin/relay-update
echo "*/5 * * * * root /usr/local/bin/relay-update >/dev/null 2>&1" > /etc/cron.d/relay-update
git config --system --add safe.directory /opt/relay/src
systemctl daemon-reload
systemctl enable --now arabesk-relay caddy
bash /opt/relay/src/relay/hook.sh
echo "RELAY READY https://${IP//./-}.sslip.io" > /var/lib/arabesk-relay/ready

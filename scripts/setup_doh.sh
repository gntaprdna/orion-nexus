#!/usr/bin/env bash
# Bypass ISP DNS hijacking (Indonesian ISPs redirect Bybit hostnames to
# aduankonten.id) by configuring systemd-resolved with DNS-over-TLS to
# Cloudflare. Replaces the previous cloudflared-based approach, which
# stopped working after Cloudflare removed `cloudflared proxy-dns` in v2026.2.
#
# Run with: sudo bash scripts/setup_doh.sh
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo: sudo bash scripts/setup_doh.sh" >&2
  exit 1
fi

# Pre-flight: systemd must be PID 1 (WSL needs `[boot] systemd=true` in
# /etc/wsl.conf and a `wsl --shutdown` from Windows for it to take effect).
if ! pidof systemd >/dev/null 2>&1; then
  cat >&2 <<EOF
ERROR: systemd is not running as PID 1.
On WSL, enable it:
  1. Add to /etc/wsl.conf:
       [boot]
       systemd=true
  2. From Windows PowerShell: wsl --shutdown
  3. Reopen WSL and re-run this script.
EOF
  exit 1
fi

echo "==> Removing legacy cloudflared-doh.service if present"
systemctl disable --now cloudflared-doh.service 2>/dev/null || true
rm -f /etc/systemd/system/cloudflared-doh.service
systemctl daemon-reload

# WSL with generateHosts=false drops the auto-mapped hostname → silence sudo
# warning by adding an explicit /etc/hosts entry for the current hostname.
HN="$(hostname)"
if ! grep -qE "^127\.0\.1\.1[[:space:]]+${HN}\b" /etc/hosts; then
  echo "==> Adding 127.0.1.1 ${HN} to /etc/hosts"
  echo "127.0.1.1 ${HN}" >> /etc/hosts
fi

echo "==> Writing /etc/systemd/resolved.conf.d/cloudflare-dot.conf"
mkdir -p /etc/systemd/resolved.conf.d
cat > /etc/systemd/resolved.conf.d/cloudflare-dot.conf <<'EOF'
[Resolve]
DNS=1.1.1.1#cloudflare-dns.com 1.0.0.1#cloudflare-dns.com
FallbackDNS=
DNSOverTLS=yes
DNSSEC=allow-downgrade
Cache=yes
EOF

echo "==> Restarting systemd-resolved"
systemctl restart systemd-resolved

echo "==> Pointing /etc/resolv.conf at the systemd-resolved stub (127.0.0.53)"
chattr -i /etc/resolv.conf 2>/dev/null || true
rm -f /etc/resolv.conf
ln -sf /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf

echo
echo "==> Verifying"
sleep 1
echo "-- resolvectl status --"
resolvectl status | grep -E 'DNS Servers|DNSOverTLS|Current DNS' | head -10 || true
echo
echo "-- getent hosts api-demo.bybit.com --"
getent hosts api-demo.bybit.com || true
echo
echo "-- curl https://api-demo.bybit.com/v5/market/time --"
curl -sS --max-time 10 https://api-demo.bybit.com/v5/market/time | head -c 300 || true
echo
echo
echo "✅ Done. If the curl above returned a Bybit JSON response (retCode/result), DoT is working."
echo "   If api-demo.bybit.com still resolves to aduankonten.id, the ISP is blocking by IP — fall back to a VPN."

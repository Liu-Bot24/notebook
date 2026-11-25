#!/bin/bash
# Install or update the notebook app on the target host. Run as root from the uploaded release directory:
#   bash deploy/install.sh
# Requires /etc/notebook/auth.json and /etc/notebook/qiniu.json to exist already (written over SSH stdin).
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
NGINX=/usr/sbin/nginx
VHOST=/etc/nginx/conf.d/notebook.example.org.conf

id notebook >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin notebook

install -d -m 755 /opt/notebook
install -m 644 "$SRC/server.py" /opt/notebook/server.py.new
rm -rf /opt/notebook/static.new
cp -r "$SRC/static" /opt/notebook/static.new
find /opt/notebook/static.new -type d -exec chmod 755 {} + && find /opt/notebook/static.new -type f -exec chmod 644 {} +
/usr/local/bin/python3 -I -B -c "import ast,sys; ast.parse(open('/opt/notebook/server.py.new').read())"
mv -f /opt/notebook/server.py.new /opt/notebook/server.py
rm -rf /opt/notebook/static.old
[ -d /opt/notebook/static ] && mv /opt/notebook/static /opt/notebook/static.old
mv /opt/notebook/static.new /opt/notebook/static
rm -rf /opt/notebook/static.old

install -d -o notebook -g notebook -m 700 /var/lib/notebook
install -d -o notebook -g notebook -m 700 /etc/notebook
for f in auth.json qiniu.json; do
  [ -s "/etc/notebook/$f" ] || { echo "missing /etc/notebook/$f" >&2; exit 1; }
  chown notebook:notebook "/etc/notebook/$f"; chmod 600 "/etc/notebook/$f"
done

install -m 644 "$SRC/deploy/notebook.service" /etc/systemd/system/notebook.service
systemctl daemon-reload
systemctl enable notebook >/dev/null 2>&1
systemctl restart notebook
for i in $(seq 1 30); do
  curl -fsS -m 2 http://127.0.0.1:4327/healthz >/dev/null 2>&1 && break
  sleep 0.5
done
curl -fsS -m 2 http://127.0.0.1:4327/healthz >/dev/null || { journalctl -u notebook -n 30 --no-pager; exit 1; }

if [ -f "$VHOST" ] && ! cmp -s "$SRC/deploy/notebook.example.org.conf" "$VHOST"; then
  cp -p "$VHOST" "$VHOST.bak-$(date +%Y%m%d%H%M%S)"
fi
install -m 644 "$SRC/deploy/notebook.example.org.conf" "$VHOST.new"
mv -f "$VHOST.new" "$VHOST"
if ! "$NGINX" -t 2>/tmp/notebook-nginx-test.log; then
  cat /tmp/notebook-nginx-test.log >&2
  rm -f "$VHOST"
  echo "nginx config test failed; vhost removed" >&2
  exit 1
fi
"$NGINX" -s reload
echo "installed: $(systemctl is-active notebook)"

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
for d in app static; do
  rm -rf "/opt/notebook/$d.new"
  cp -r "$SRC/$d" "/opt/notebook/$d.new"
  find "/opt/notebook/$d.new" -name __pycache__ -prune -exec rm -rf {} +
  find "/opt/notebook/$d.new" -type d -exec chmod 755 {} + && find "/opt/notebook/$d.new" -type f -exec chmod 644 {} +
done
/usr/local/bin/python3 -I -B -c "import ast,glob; [ast.parse(open(f).read(), f) for f in ['/opt/notebook/server.py.new'] + glob.glob('/opt/notebook/app.new/*.py')]"
mv -f /opt/notebook/server.py.new /opt/notebook/server.py
for d in app static; do
  rm -rf "/opt/notebook/$d.old"
  [ -d "/opt/notebook/$d" ] && mv "/opt/notebook/$d" "/opt/notebook/$d.old"
  mv "/opt/notebook/$d.new" "/opt/notebook/$d"
  rm -rf "/opt/notebook/$d.old"
done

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

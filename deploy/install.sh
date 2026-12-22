#!/usr/bin/env bash
# Linux + systemd. Never edit the reverse proxy or overwrite a local profile.
set -euo pipefail
umask 077
src="$(cd "$(dirname "$0")/.." && pwd)"
app=/opt/notebook
conf=/etc/notebook/notebook.env
unit=/etc/systemd/system/notebook.service
python="$(command -v "${PYTHON:-python3}")"
[[ $EUID == 0 && "$python" =~ ^/[a-zA-Z0-9_./+-]+$ ]] || { echo 'Run as root with an absolute Python path.' >&2; exit 1; }
for tool in systemctl runuser curl; do command -v "$tool" >/dev/null; done
if [[ ! -e "$conf" && -f "$src/deploy/private/notebook.env" ]]; then
    install -d -m 700 /etc/notebook
    install -m 600 "$src/deploy/private/notebook.env" "$conf"
fi
[[ -f "$conf" ]] || { echo "Create $conf first. See deploy/notebook.env.example." >&2; exit 1; }
id notebook >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin notebook
install -d -m 755 "$app"
install -d -o notebook -g notebook -m 700 /var/lib/notebook /etc/notebook
for f in "$conf" /etc/notebook/{auth,qiniu,storage}.json; do
    if [[ -f "$f" ]]; then chown notebook:notebook "$f"; chmod 600 "$f"; fi
done
stage="$(mktemp -d "$app/release.XXXXXXXX")"
install -m 644 "$src/server.py" "$stage/"
cp -r "$src/app" "$src/static" "$stage/"
find "$stage" -type f -exec chmod 644 {} +
find "$stage" -type d -exec chmod 755 {} +
run_app() {
    runuser -u notebook -- env -i PATH=/usr/local/bin:/usr/bin:/bin NOTEBOOK_CONFIG_FILE="$conf" "$python" -I -B "$stage/server.py" "$@"
}
if [[ ! -f /etc/notebook/auth.json ]] && grep -qx 'NOTEBOOK_AUTH_FILE=/etc/notebook/auth.json' "$conf"; then
    run_app init
fi
health="$(run_app check-config)"
previous="$(mktemp -d "$app/previous.XXXXXXXX")"
if [[ -f "$unit" ]]; then cp -p "$unit" "$previous/notebook.service"; fi
was_active=0
if systemctl is-active --quiet notebook; then was_active=1; systemctl stop notebook; fi
swapped=()
rollback() {
    trap - ERR
    set +e
    systemctl stop notebook
    for name in "${swapped[@]}"; do
        if [[ -e "$app/$name" ]]; then mv "$app/$name" "$stage/$name"; fi
        if [[ -e "$previous/$name" ]]; then mv "$previous/$name" "$app/$name"; fi
    done
    if [[ -f "$previous/notebook.service" ]]; then
        cp -p "$previous/notebook.service" "$unit"
    elif [[ -f "$unit" ]]; then
        mv "$unit" "$stage/notebook.service"
    fi
    systemctl daemon-reload
    if ((was_active)); then systemctl start notebook; fi
    echo "Install failed. Check systemctl status notebook and $previous." >&2
    exit 1
}
trap rollback ERR
for name in app static server.py; do
    if [[ -e "$app/$name" ]]; then mv "$app/$name" "$previous/$name"; fi
    swapped+=("$name")
    mv "$stage/$name" "$app/$name"
done
sed "s|/usr/bin/env python3 |$python |" "$src/deploy/notebook.service" > "$stage/unit"
install -m 644 "$stage/unit" "$unit"
systemctl daemon-reload
systemctl restart notebook
for i in {1..30}; do
    if curl --noproxy '*' -fsS -m 2 "$health" >/dev/null 2>&1; then break; fi
    sleep 0.5
done
curl --noproxy '*' -fsS -m 2 "$health" >/dev/null
systemctl is-active --quiet notebook
systemctl enable notebook
trap - ERR
echo "Installed. Previous files: $previous"

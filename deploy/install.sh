#!/usr/bin/env bash
# Linux + systemd. The installer never edits the reverse proxy or sources a profile as shell code.
set -euo pipefail
umask 077
src="$(cd "$(dirname "$0")/.." && pwd)"
app="${NOTEBOOK_INSTALL_ROOT:-/opt/notebook}"
conf="${NOTEBOOK_CONFIG_FILE:-/etc/notebook/notebook.env}"
service="${NOTEBOOK_SERVICE_NAME:-notebook}"
user="${NOTEBOOK_SERVICE_USER:-notebook}"
memory="${NOTEBOOK_SERVICE_MEMORY:-}"
timeout="${NOTEBOOK_INSTALL_TIMEOUT_SECONDS:-15}"
python="$(command -v "${PYTHON:-python3}")"
unit="/etc/systemd/system/$service.service"
fail() { echo "$1" >&2; exit 1; }
safe_path() {
    [[ "$1" =~ ^/[a-zA-Z0-9_./+-]+$ && "$1" != *"/../"* && "$1" != */.. && "$1" != *"/./"* && "$1" != */. && "$1" != *//* ]]
}
[[ $EUID == 0 ]] && safe_path "$python" || fail 'Run as root with an absolute Python path.'
safe_path "$app" && safe_path "$conf" && [[ "$app" == /*/?* && "$conf" == /*/*/* ]] || fail 'Use dedicated absolute deployment paths.'
[[ "$service" =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]*$ && "$user" =~ ^[a-z_][a-z0-9_-]*$ && "$user" != root ]] || fail 'Invalid service name or account.'
[[ "$timeout" =~ ^[1-9][0-9]*$ ]] || fail 'Invalid startup timeout.'
for tool in systemctl runuser curl; do command -v "$tool" >/dev/null; done
if [[ -f "$unit" ]]; then
    grep -Fxq "WorkingDirectory=$app" "$unit" || fail 'Service name already in use by another installation.'
    if [[ -z "$memory" ]]; then memory="$(sed -n 's/^MemoryMax=//p' "$unit")"; fi
fi
[[ -z "$memory" || "$memory" =~ ^([1-9][0-9]*[KMGT]?|infinity)$ ]] || fail 'Invalid service memory limit.'
if [[ -d "$app" && ! -f "$app/server.py" && -n "$(ls -A "$app" | grep -v '^\.packages$' || true)" ]]; then
    fail 'Installation directory is not empty. Choose a dedicated directory.'
fi
confdir="$(dirname "$conf")"
created_confdir=0
if [[ ! -e "$conf" && -f "$src/deploy/private/notebook.env" ]]; then
    if [[ ! -d "$confdir" ]]; then install -d -m 700 "$confdir"; created_confdir=1; fi
    install -m 600 "$src/deploy/private/notebook.env" "$conf"
fi
[[ -f "$conf" && ! -L "$conf" ]] || fail "Create $conf first. See deploy/notebook.env.example."
id "$user" >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell "$(command -v nologin)" "$user"
[[ "$(id -u "$user")" != 0 ]] || fail 'Refusing to run the service as root.'
group="$(id -gn "$user")"
if [[ ! -d "$app" ]]; then install -d -m 755 "$app"; fi
if runuser -u "$user" -- test -w "$app"; then fail 'The service user must not own the code directory.'; fi
[[ ! -L "$app" && ! -L "$confdir" ]] || fail 'Installation paths must not be symbolic links.'
if [[ "$confdir" == /etc/notebook || "$created_confdir" == 1 ]]; then
    chown "$user:$group" "$confdir"; chmod 700 "$confdir"
fi
runuser -u "$user" -- test -x "$confdir" || fail "Service account needs access to $confdir"
for f in "$conf" "$confdir"/{auth,qiniu,storage}.json; do
    if [[ -f "$f" && ! -L "$f" ]]; then chown "$user:$group" "$f"; chmod 600 "$f"; fi
done
stage="$(mktemp -d "$app/release.XXXXXXXX")"
install -m 644 "$src/server.py" "$stage/"
cp -r "$src/app" "$src/static" "$stage/"
find "$stage" -type f -exec chmod 644 {} +
find "$stage" -type d -exec chmod 755 {} +
if [[ -d "$app/.packages" ]]; then ln -s "$app/.packages" "$stage/.packages"; fi
run_app() {
    (cd "$app" && runuser -u "$user" -- env -i PATH=/usr/local/bin:/usr/bin:/bin NOTEBOOK_CONFIG_FILE="$conf" "$python" -I -B "$stage/server.py" "$@")
}
layout="$(run_app install-paths)"
mapfile -t paths <<< "$layout"
[[ ${#paths[@]} == 3 ]] || fail 'Unexpected installation paths.'
for p in "${paths[@]}"; do safe_path "$p" && [[ "$p" == /*/?* ]] || fail 'Use absolute data, image and auth paths without spaces.'; done
data="${paths[0]}"
images="${paths[1]}"
auth="${paths[2]}"
writable="$data"
if [[ "$images" != "$data/"* ]]; then writable="$writable $images"; fi
for path in "$data" "$images"; do
    if [[ ! -d "$path" ]]; then
        install -d -o "$user" -g "$group" -m 700 "$path"
    elif [[ "$path" == /var/lib/notebook && ! -L "$path" ]]; then
        chown "$user:$group" "$path"; chmod 700 "$path"
    fi
    runuser -u "$user" -- test -w "$path" || fail "Service account cannot write $path"
done
if [[ ! -f "$auth" ]]; then run_app init; fi
health="$(run_app check-config)"
sed -e "s|^User=.*|User=$user|" -e "s|^Group=.*|Group=$group|" \
    -e "s|^WorkingDirectory=.*|WorkingDirectory=$app|" \
    -e "s|^Environment=NOTEBOOK_CONFIG_FILE=.*|Environment=NOTEBOOK_CONFIG_FILE=$conf|" \
    -e "s|^ExecStart=.*|ExecStart=$python -I -B $app/server.py|" \
    -e "s|^ReadWritePaths=.*|ReadWritePaths=$writable|" "$src/deploy/notebook.service" > "$stage/unit"
if [[ -n "$memory" ]]; then sed -i "s|^MemoryMax=.*|MemoryMax=$memory|" "$stage/unit"; fi
previous="$(mktemp -d "$app/previous.XXXXXXXX")"
if [[ -f "$unit" ]]; then cp -p "$unit" "$previous/notebook.service"; fi
was_active=0
if systemctl is-active --quiet "$service"; then was_active=1; systemctl stop "$service"; fi
swapped=()
rollback() {
    trap - ERR
    set +e
    systemctl stop "$service"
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
    if ((was_active)); then systemctl start "$service"; fi
    echo "Install failed. Check systemctl status $service and $previous." >&2
    exit 1
}
trap rollback ERR
for name in app static server.py; do
    if [[ -e "$app/$name" ]]; then mv "$app/$name" "$previous/$name"; fi
    swapped+=("$name")
    mv "$stage/$name" "$app/$name"
done
install -m 644 "$stage/unit" "$unit"
systemctl daemon-reload
systemctl restart "$service"
for i in $(seq 1 "$((timeout * 2))"); do
    if curl --noproxy '*' -fsS -m 2 "$health" >/dev/null 2>&1; then break; fi
    sleep 0.5
done
curl --noproxy '*' -fsS -m 2 "$health" >/dev/null
systemctl is-active --quiet "$service"
systemctl enable "$service"
trap - ERR
echo "Installed. Previous files: $previous"

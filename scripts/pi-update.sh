#!/bin/bash
# =============================================================
# Update a Pi whose root filesystem is read-only (overlayroot).
# scripts/deploy.sh installs into the RAM layer there, so its update
# disappears at the next reboot. This script makes that a feature:
#
#   trial   install into the RAM layer and restart. A reboot undoes it.
#   keep    copy the version that passed its trial to the SD card.
#   undo    put the SD card's version back without a reboot.
#   status  show both versions and whether the M6 answers.
#
# Usage, from a dev machine:
#   ./scripts/pi-update.sh <user@host> trial <site>   # site-settings/<site>.py
#   ./scripts/pi-update.sh <user@host> keep|undo|status
#
# trial needs no internet on the Pi: it sends a wheel built from HEAD.
# Secrets stay on the Pi. Only non-secret site settings are sent.
# =============================================================
set -euo pipefail

# ---------------- on the Pi (run as root) ----------------
if [[ "${1:-}" == "--on-pi" ]]; then
    ACTION="$2"
    STAGE="${3:-}"
    INSTALL_DIR="${TW_INSTALL_DIR:-/opt/towerwatch}" # overridden only by the tests
    LOWER="${TW_LOWER:-/media/root-ro}"
    PY="$INSTALL_DIR/.venv/bin/python"
    SITE="$(ls -d "$INSTALL_DIR"/.venv/lib/python*/site-packages | head -1)"
    PKG="$SITE/towerwatch"
    # In RAM, so a reboot clears it along with the trial it describes.
    STATE="${TW_STATE:-/run/towerwatch-update}"
    TESTED="$STATE/tested" # fingerprint of the version that passed its trial

    die() { echo "ERROR: $*" >&2; exit 1; }
    version() { cat "$1/_version.txt" 2>/dev/null || echo "unknown"; }

    fingerprint() {
        (cd "$1" && find . -type f -not -path '*/__pycache__/*' -exec cksum {} + | sort -k 3)
    }

    [[ -d "$PKG" ]] || die "no towerwatch install in $SITE"
    [[ "$(findmnt -no FSTYPE /)" == overlay && -d "$LOWER$SITE" ]] ||
        die "root is not an overlay with its SD card at $LOWER; use scripts/deploy.sh"

    mkdir -p -m 700 "$STATE"
    if [[ "$ACTION" != status ]]; then
        # One change at a time. The lock lasts as long as this shell holds fd 9.
        exec 9>"$STATE/lock"
        "$PY" -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)' 2>/dev/null ||
            die "another update is running; see 'status'"
    fi

    # Healthy means the process started here finished a full measuring cycle.
    # The old process can log one more cycle while it stops, so match on the PID.
    # A crash gets a new PID from systemd and so never passes.
    restart_and_check() {
        local since deadline pid
        since="$(date '+%Y-%m-%d %H:%M:%S')"
        systemctl restart towerwatch || return 1
        pid="$(systemctl show -p MainPID --value towerwatch)"
        [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
        deadline=$((SECONDS + ${TW_CHECK_S:-180}))
        while ((SECONDS < deadline)); do
            if journalctl "_PID=$pid" --since "$since" --no-pager -o cat | grep '[C]ycle t=' >/dev/null; then
                [[ "$(systemctl show -p MainPID --value towerwatch)" == "$pid" ]]
                return
            fi
            sleep "${TW_POLL_S:-3}"
        done
        echo "no measuring cycle finished in time" >&2
        return 1
    }

    # Replace the package in site-packages $2 with the one in $1. The new copy
    # is complete and flushed before the swap. The old one is kept in $3.
    # $4 is "atomic" for the SD card: a power cut then leaves the old package or
    # the new one, never neither. The RAM layer cannot do that swap across layers.
    # Callers test the result, which turns off set -e in here: check each step.
    copy_package() {
        local from="$1" to="$2" backup="$3" swap="${4:-}" info
        mkdir -p "$backup" || return 1
        cp -a "$from/towerwatch" "$backup/incoming" || return 1
        sync
        if [[ ! -d "$to/towerwatch" ]]; then
            mv "$backup/incoming" "$to/towerwatch" || return 1
        elif [[ "$swap" == atomic ]]; then
            mv -T --exchange "$backup/incoming" "$to/towerwatch" || return 1
            sync
            mv "$backup/incoming" "$backup/towerwatch" || return 1
        else
            mv "$to/towerwatch" "$backup/towerwatch" || return 1
            if ! mv "$backup/incoming" "$to/towerwatch"; then
                mv "$backup/towerwatch" "$to/towerwatch"
                return 1
            fi
        fi
        # pip refuses to update over a half-copied dist-info, so move it in whole.
        mkdir -p "$backup/info" || return 1
        for info in "$from"/towerwatch-*.dist-info; do
            [[ ! -d "$info" ]] || cp -a "$info" "$backup/info/" || return 1
        done
        sync
        for info in "$to"/towerwatch-*.dist-info; do
            [[ ! -d "$info" ]] || mv "$info" "$backup/" || return 1
        done
        for info in "$backup/info"/towerwatch-*.dist-info; do
            [[ ! -d "$info" ]] || mv "$info" "$to/" || return 1
        done
        sync
    }
    BACKUP="$INSTALL_DIR/backups/$(date +%Y%m%d-%H%M%S)-$ACTION"

    undo() {
        rm -f "$TESTED"
        [[ -d "$LOWER$PKG" ]] || die "the SD card has no version to go back to"
        copy_package "$LOWER$SITE" "$SITE" "$BACKUP" || die "could not restore; reboot the Pi to undo"
        restart_and_check || die "the SD card's version did not start either; reboot the Pi"
    }

    case "$ACTION" in
    status)
        echo "running:  $(version "$PKG")"
        echo "SD card:  $(version "$LOWER$PKG")"
        echo "service:  $(systemctl is-active towerwatch || true)"
        # Anonymous read of the M6 status page. Prints no secrets.
        runuser -u towerwatch -- "$PY" - <<'PYEOF' || echo "M6 check:  failed"
from towerwatch import config
from towerwatch.probes.m6 import poll_m6_signal
f = poll_m6_signal()
print(f"M6 check:  {len(f)} fields from {config.GATEWAY_IP},", {k: f[k] for k in ("m6_rsrp", "m6_sinr") if k in f})
PYEOF
        for log in "$STATE"/*.log; do
            [[ ! -f "$log" ]] || { echo "--- ${log##*/}"; tail -n 5 "$log"; }
        done
        ;;
    trial)
        rm -f "$TESTED"
        [[ -d "$STAGE" ]] || die "no staged files"
        WAS="$(version "$PKG")"
        CREDS="$(mktemp)"
        trap 'rm -f "$CREDS"' EXIT
        [[ -f "$PKG/credentials.py" ]] || die "no credentials.py on the Pi"
        # Drop the block a previous trial added, then append the new one.
        sed '/^# >>> site settings/,/^# <<< site settings/d' "$PKG/credentials.py" >"$CREDS"
        {
            echo "# >>> site settings (scripts/pi-update.sh)"
            cat "$STAGE/site.py"
            echo "# <<< site settings"
        } >>"$CREDS"
        "$PY" -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' "$CREDS" ||
            die "the merged credentials.py does not parse; nothing was changed"

        if ! "$PY" -m pip install --quiet --no-index --no-deps --force-reinstall "$STAGE"/*.whl; then
            undo
            die "install failed; $WAS is running again"
        fi
        install -o towerwatch -g towerwatch -m 640 "$CREDS" "$PKG/credentials.py"
        install -m 644 "$STAGE/_version.txt" "$PKG/_version.txt"
        chown -R towerwatch:towerwatch "$SITE"/towerwatch "$SITE"/towerwatch-*.dist-info
        echo "Installed $(version "$PKG"). Waiting for its first full cycle; not finished yet."
        if ! restart_and_check; then
            journalctl -u towerwatch --no-pager -n 30 || true
            undo
            die "the new version did not start; $WAS is running again"
        fi
        fingerprint "$PKG" >"$TESTED"
        echo "TRIAL OK: $WAS -> $(version "$PKG"). A reboot undoes this. 'keep' makes it permanent."
        ;;
    keep)
        systemctl is-active --quiet towerwatch || die "towerwatch is not running; nothing was saved"
        [[ -s "$TESTED" ]] || die "no trial has passed since the last reboot; nothing was saved"
        [[ "$(fingerprint "$PKG")" == "$(<"$TESTED")" ]] ||
            die "the installed files changed since the trial; nothing was saved"
        mount -o remount,rw "$LOWER"
        copied=0
        copy_package "$SITE" "$LOWER$SITE" "$LOWER$BACKUP" atomic && copied=1
        mount -o remount,ro "$LOWER" ||
            echo "WARNING: the SD card is still writable until the next reboot"
        [[ "$copied" == 1 ]] || die "copy failed; check 'status' before any reboot"
        diff -r -x __pycache__ "$PKG" "$LOWER$PKG" >/dev/null || die "SD card copy differs"
        echo "KEPT: $(version "$LOWER$PKG") is on the SD card and survives a reboot. The old one is in $BACKUP."
        ;;
    undo)
        undo
        echo "UNDONE: $(version "$PKG") is running."
        ;;
    *) die "unknown action $ACTION" ;;
    esac
    exit 0
fi

# ---------------- on the dev machine ----------------
PI_HOST="${1:?Usage: pi-update.sh <user@host> trial <site> | keep | undo | status}"
ACTION="${2:?Usage: pi-update.sh <user@host> trial <site> | keep | undo | status}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."

case "$ACTION" in trial | keep | undo | status) ;; *) echo "unknown action: $ACTION" >&2; exit 1 ;; esac

LOCAL="$(mktemp -d)"
trap 'rm -f "$LOCAL"/* && rmdir "$LOCAL"' EXIT
cp scripts/pi-update.sh "$LOCAL/"

if [[ "$ACTION" == trial ]]; then
    SITE_FILE="scripts/site-settings/${3:?trial needs a site name}.py"
    [[ -f "$SITE_FILE" ]] || { echo "no $SITE_FILE" >&2; exit 1; }
    if [[ -n "$(git status --porcelain -- src pyproject.toml scripts)" ]]; then
        echo "ERROR: uncommitted changes; commit them so the version stamp is true." >&2
        exit 1
    fi
    uv build --quiet --wheel --out-dir "$LOCAL" .
    rm -f "$LOCAL/.gitignore"
    # The wheel must carry no local secrets.
    if unzip -l "$LOCAL"/*.whl | grep -qE 'credentials[^/]*\.py$'; then
        echo "ERROR: the wheel contains a credentials file; not sending it." >&2
        exit 1
    fi
    echo "$(git rev-parse --short HEAD) $(git log -1 --format=%cI)" >"$LOCAL/_version.txt"
    cp "$SITE_FILE" "$LOCAL/site.py"
fi

REMOTE_DIR="/tmp/towerwatch-update-$$"
ssh "$PI_HOST" "mkdir -m 700 $REMOTE_DIR"
scp -q "$LOCAL"/* "$PI_HOST:$REMOTE_DIR/"
# Runs as its own unit writing to a file, so a dropped connection cannot stop
# it half-way. The log of a change stays on the Pi until a reboot, and 'status'
# shows how each one ended.
LOG="$REMOTE_DIR/log"
[[ "$ACTION" == status ]] || LOG="/run/towerwatch-update/$(date +%Y%m%d-%H%M%S)-$ACTION.log"
ssh "$PI_HOST" "sudo -n mkdir -p -m 700 /run/towerwatch-update; \
    sudo -n systemd-run --quiet --collect --wait \
    -p StandardOutput=append:$LOG -p StandardError=append:$LOG \
    /bin/bash $REMOTE_DIR/pi-update.sh --on-pi $ACTION $REMOTE_DIR; rc=\$?; \
    sudo -n cat $LOG; sudo -n rm -f $REMOTE_DIR/*; rmdir $REMOTE_DIR; exit \$rc"

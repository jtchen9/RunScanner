#!/usr/bin/env bash
set -euo pipefail

# Monitor mode is explicitly installed; legacy images keep the iw scan path.
if [[ -f /etc/scanner/scan-mode ]] && [[ "$(cat /etc/scanner/scan-mode)" == monitor ]]; then
  mode="${1:-once}"
  if [[ $EUID -eq 0 ]]; then
    exec /usr/bin/python3 /opt/_RunScanner/tools/scan_ax210_minute.py "$mode"
  fi
  exec sudo -n /usr/bin/python3 /opt/_RunScanner/tools/scan_ax210_minute.py "$mode"
fi

# --- single-instance guard ---
mkdir -p /opt/_RunScanner/.cache
exec 9>"/opt/_RunScanner/.cache/scanner-poller.lock" || exit 1
flock -n 9 || { echo "Another scanner-poller instance is running; exiting."; exit 0; }
# -----------------------------

get_ax210_iface() {
  local device iface driver_link target found=""
  for device in /sys/class/net/*; do
    [[ -d "$device/wireless" && -r "$device/type" ]] || continue
    [[ "$(cat "$device/type")" == "1" ]] || continue
    iface="$(basename "$device")"
    driver_link="$device/device/driver"
    if [[ -L "$driver_link" ]]; then
      target="$(readlink -f "$driver_link" || true)"
      if [[ "$target" == *"/iwlwifi" ]]; then
        [[ -z "$found" ]] || return 1
        found="$iface"
      fi
    fi
  done
  [[ -n "$found" ]] || return 1
  echo "$found"
}

DETECTED_AX210="$(get_ax210_iface || true)"
IFACE="${IFACE:-$DETECTED_AX210}"
if [[ -z "$DETECTED_AX210" || "$IFACE" != "$DETECTED_AX210" ]]; then
  echo "AX210 interface missing, ambiguous, or IFACE override is not AX210" >&2
  exit 1
fi

OUT_CSV="/tmp/latest_scan.csv"
OUT_JSON="/tmp/latest_scan.json"
MODE="${1:-once}"

PARSER="/opt/_RunScanner/parse_iw.py"
IW_BIN="$(command -v iw)"

# Bound the entire pipeline, including a parser blocked waiting for EOF.
SCAN_TIMEOUT_SEC="${SCAN_TIMEOUT_SEC:-30}"
if ! [[ "$SCAN_TIMEOUT_SEC" =~ ^[1-9][0-9]*$ ]]; then
  echo "SCAN_TIMEOUT_SEC must be a positive integer" >&2
  exit 2
fi
TIMEOUT_BIN="$(command -v timeout)" || { echo "GNU timeout is required" >&2; exit 1; }

scan_once() (
  local work rc
  # Keep the original not-ready signal for the uploader. Never expose a
  # partially written JSON or let an older report masquerade as this scan.
  : > "$OUT_JSON" || return 1
  : > "$OUT_CSV" || return 1
  work="$(mktemp -d /tmp/scanner-poller.XXXXXXXX)" || return 1
  trap 'rm -rf -- "$work"' EXIT

  # timeout controls the worker process group. Keep the worker shell around
  # through TERM if a pipeline member needs the subsequent KILL.
  if /usr/bin/python3 /opt/_RunScanner/ax210_radio.py scan -- \
      "$TIMEOUT_BIN" --kill-after=3s "${SCAN_TIMEOUT_SEC}s" \
      /bin/bash -o pipefail -c '
        trap ":" TERM
        "$1" dev "$2" scan 2>/tmp/iw_err.txt | /usr/bin/python3 "$3" "$4" "$5"
      ' scan-worker "$IW_BIN" "$IFACE" "$PARSER" "$work/scan.csv" "$work/scan.json" 9>&-; then
    if [[ ! -s "$work/scan.json" || ! -f "$work/scan.csv" ]]; then
      echo "SCAN_INCOMPLETE iface=$IFACE: parser did not produce scan outputs" >&2
      return 1
    fi
    # Same filesystem: publish ready JSON last, in one rename.
    mv -f -- "$work/scan.csv" "$OUT_CSV" || return 1
    mv -f -- "$work/scan.json" "$OUT_JSON" || return 1
  else
    rc=$?
    case "$rc" in
      75) echo "SCAN_DEFERRED iface=$IFACE: AX210 busy; no new scan result" >&2 ;;
      124) echo "SCAN_TIMEOUT iface=$IFACE limit=${SCAN_TIMEOUT_SEC}s; result discarded" >&2 ;;
      137) echo "SCAN_KILLED iface=$IFACE rc=137 (forced kill); result discarded" >&2 ;;
      *)   echo "SCAN_FAILED iface=$IFACE rc=$rc; see /tmp/iw_err.txt" >&2 ;;
    esac
    return "$rc"
  fi
)

if [[ "$MODE" == "loop" ]]; then
  previous=""
  while true; do
    previous="$(/usr/bin/python3 /opt/_RunScanner/shared/timing.py "$previous")"
    echo "scheduled_epoch=$previous started_epoch=$(date +%s.%N)"
    scan_once || true
  done
else
  scan_once
fi

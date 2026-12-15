#!/usr/bin/env bash
# Private Drive handoff. Never print remote paths or credential diagnostics.
set +x
set -euo pipefail
umask 077
: "${RUNNER_TEMP:?}" "${LAB_DRIVE_FOLDER_ID:?}" "${GITHUB_RUN_ID:?}" "${GITHUB_RUN_ATTEMPT:?}"
[[ "$GITHUB_RUN_ID" =~ ^[0-9]+$ && "$GITHUB_RUN_ATTEMPT" =~ ^[0-9]+$ ]] || exit 1
cfg="$RUNNER_TEMP/lab-drive.conf"
scratch="$RUNNER_TEMP/lab-semantic-transfer"
mkdir -p "$scratch" batch
remote() {
    rclone --config "$cfg" --drive-root-folder-id "$LAB_DRIVE_FOLDER_ID" --log-level ERROR --retries 3 "$@" >"$scratch/stdout" 2>"$scratch/stderr"
}
base="labdrive:semantic-batches/$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
op="${1:-}";slot="${2:-}"
[[ "$slot" =~ ^([0-9]|1[0-4])$ ]] || { echo 'Invalid semantic worker slot' >&2; exit 1; }
case "$op" in
send-input|send-output)
  kind="${op#send-}"
  file="$kind-$slot.json"
  remote copyto "batch/$file" "$base/$file" --immutable || { echo 'Semantic batch upload failed' >&2; exit 1; }
  remote copyto "$base/$file" "$scratch/verified-$file" || { echo 'Semantic batch readback failed' >&2; exit 1; }
  cmp -s "batch/$file" "$scratch/verified-$file" || { echo 'Semantic batch mismatch' >&2; exit 1; }
  ;;
get-input|get-output)
  kind="${op#get-}"
  file="$kind-$slot.json"
  if ! remote copyto "$base/$file" "batch/$file"; then
      rm -f "batch/$file"
      echo 'Semantic batch download unavailable' >&2
      exit 1
  fi
  ;;
*) exit 1;;
esac

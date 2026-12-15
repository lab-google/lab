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
if [[ "$op" == send-* || "$op" == get-* ]]; then
  [[ "$slot" =~ ^([0-9]|1[0-4])$ ]] || { echo 'Invalid semantic worker slot' >&2; exit 1; }
fi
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
complete)
  result="$slot"
  [[ "$result" =~ ^(success|failure|cancelled|skipped)$ ]] || exit 1
  printf '{"run":"%s-%s","workers":12,"worker_result":"%s"}\n' "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT" "$result" > "$scratch/complete.json"
  remote copyto "$scratch/complete.json" "$base/complete.json" --immutable || { echo 'Completion marker upload failed' >&2; exit 1; }
  remote copyto "$base/complete.json" "$scratch/verified-complete.json" || exit 1
  cmp -s "$scratch/complete.json" "$scratch/verified-complete.json" || exit 1
  echo 'Semantic batch completion marker verified.'
  ;;
collect-ready)
  # Only the database writer invokes this operation, after restoring its latest snapshot.
  # Results remain immutable on Drive until their ledger entry is in a verified DB snapshot.
  mkdir -p batch/inbox
  remote mkdir labdrive:semantic-batches || exit 1
  remote lsf labdrive:semantic-batches --dirs-only || { echo 'Semantic batch listing failed' >&2; exit 1; }
  cp "$scratch/stdout" "$scratch/batch-dirs"
  python - <<'PY' > "$scratch/imported"
import sqlite3
from pathlib import Path
p=Path("state/lab.sqlite")
if p.exists():
    c=sqlite3.connect(p.as_uri()+"?mode=ro" if p.is_absolute() else "file:"+str(p)+"?mode=ro",uri=True)
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='semantic_batch_imports'").fetchone():
        for row in c.execute("SELECT batch_id FROM semantic_batch_imports"):print(row[0])
    c.close()
PY
  count=0
  while IFS= read -r dir; do
      key="${dir%/}"
      [[ "$key" =~ ^[0-9]+-[0-9]+$ ]] || continue
      if grep -Fxq "$key" "$scratch/imported"; then continue; fi
      remote lsf "labdrive:semantic-batches/$key" --files-only || continue
      cp "$scratch/stdout" "$scratch/batch-files"
      valid=1;all_outputs=1
      for i in $(seq 0 11); do
          grep -Fxq "input-$i.json" "$scratch/batch-files" || valid=0
          grep -Fxq "output-$i.json" "$scratch/batch-files" || all_outputs=0
      done
      [[ "$valid" == 1 ]] || continue
      if [[ "$all_outputs" != 1 ]] && ! grep -Fxq complete.json "$scratch/batch-files"; then continue; fi
      target="batch/inbox/$key"
      mkdir -p "$target"
      if ! remote copy "labdrive:semantic-batches/$key" "$target" --include '/input-*.json' --include '/output-*.json' --include '/complete.json'; then
          rm -rf -- "$target";continue
      fi
      count=$((count+1))
      if [[ "$count" -ge 4 ]]; then break; fi
  done < <(sort -V "$scratch/batch-dirs")
  echo "Ready semantic batches downloaded: $count"
  ;;
*) exit 1;;
esac

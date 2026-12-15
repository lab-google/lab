#!/usr/bin/env bash
# Database snapshot, single writer. Never print remote paths or credentials.
set +x
set -euo pipefail
umask 077
: "${RUNNER_TEMP:?}" "${LAB_DRIVE_FOLDER_ID:?}" "${GITHUB_RUN_ID:?}" "${GITHUB_RUN_ATTEMPT:?}"
cfg="$RUNNER_TEMP/lab-drive.conf"
tmp="$RUNNER_TEMP/lab-db"
mkdir -p "$tmp" state
remote() {
  rclone --config "$cfg" --drive-root-folder-id "$LAB_DRIVE_FOLDER_ID" --log-level ERROR --retries 3 "$@" >"$tmp/stdout" 2>"$tmp/stderr"
}
die() { echo "$1" >&2; exit 1; }
case "${1:-}" in
restore)
  remote mkdir labdrive:database || die 'Database directory unavailable'
  remote lsf labdrive:database --files-only || die 'Database manifest listing failed'
  if grep -Fxq manifest.json "$tmp/stdout"; then
    remote copyto labdrive:database/manifest.json "$tmp/manifest.json" || die 'Manifest download failed'
    read -r version hash < <(python - "$tmp/manifest.json" <<'PY'
import json,re,sys
o=json.load(open(sys.argv[1]));v=o["version"];h=o["sha256"]
assert re.fullmatch(r"[0-9]+-[0-9]+",v) and re.fullmatch(r"[a-f0-9]{64}",h)
print(v,h)
PY
)
    remote copyto "labdrive:database/versions/$version.sqlite.gz" "$tmp/db.gz" || die 'Snapshot restore failed'
    echo "$hash  $tmp/db.gz" | sha256sum -c --status || die 'Snapshot checksum mismatch'
    gzip -dc "$tmp/db.gz" > state/lab.sqlite
    echo 'Previous database restored and verified'
  else
    echo 'No prior database manifest; initializing'
  fi
  ;;
publish)
  version="$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
  python - <<'PY'
import sqlite3
c=sqlite3.connect("state/lab.sqlite")
assert c.execute("pragma integrity_check").fetchone()[0]=="ok"
assert not c.execute("pragma foreign_key_check").fetchone()
c.execute("pragma wal_checkpoint(TRUNCATE)")
c.close()
PY
  gzip -n -c state/lab.sqlite > "$tmp/db.gz"
  hash="$(sha256sum "$tmp/db.gz" | cut -d' ' -f1)"
  remote copyto "$tmp/db.gz" "labdrive:database/versions/$version.sqlite.gz" --immutable || die 'Snapshot upload failed'
  remote copyto "labdrive:database/versions/$version.sqlite.gz" "$tmp/verify.gz" || die 'Snapshot readback failed'
  cmp -s "$tmp/db.gz" "$tmp/verify.gz" || die 'Snapshot readback mismatch'
  printf '{"version":"%s","sha256":"%s"}\n' "$version" "$hash" > "$tmp/manifest.json"
  remote copyto "$tmp/manifest.json" labdrive:database/manifest.json || die 'Manifest publication failed'
  remote copyto labdrive:database/manifest.json "$tmp/verify.json" || die 'Manifest readback failed'
  cmp -s "$tmp/manifest.json" "$tmp/verify.json" || die 'Manifest mismatch'
  echo 'Database snapshot published and byte-for-byte verified'
  ;;
*) die 'Unknown database storage operation';;
esac

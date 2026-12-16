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
    # Unpack beside the destination; a matching compressed digest does not
    # establish that the payload is a complete, valid LAB database.
    staging="$(mktemp state/.lab-restore.XXXXXX)" || die 'Snapshot staging failed'
    trap 'rm -f -- "$staging"' EXIT
    gzip -dc "$tmp/db.gz" > "$staging" 2>/dev/null || die 'Snapshot decompression failed'
    python - "$staging" <<'PYDB' || die 'Restored snapshot is not a valid LAB database'
from pathlib import Path
import sqlite3
import sys
try:
    uri = Path(sys.argv[1]).resolve().as_uri() + "?mode=ro&immutable=1"
    with sqlite3.connect(uri, uri=True) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        # Merely having the three tables is not enough: CREATE IF NOT EXISTS
        # will not repair incomplete columns in an already present core table.
        required = {
            "sources": {"id", "url", "domain", "license", "updated_at", "status"},
            "documents": {"id", "source_id", "external_id", "sha256", "raw_sha256",
                          "fetched_at", "system_to", "valid_from", "valid_to", "metadata"},
            "document_sections": {"id", "document_id", "locator", "text"},
            "solver_results": {"id", "run_id", "status", "model", "details"},
        }
        ok = all(table in tables and columns <= {r[1] for r in c.execute(
            "SELECT * FROM pragma_table_info(?)", (table,))}
            for table, columns in required.items())
        ok = ok and c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        ok = ok and c.execute("PRAGMA foreign_key_check").fetchone() is None
except sqlite3.Error:
    ok = False
raise SystemExit(0 if ok else 1)
PYDB
    # This script is a single writer; do not replace an existing WAL/journal.
    if [[ -e state/lab.sqlite-wal || -e state/lab.sqlite-journal || -e state/lab.sqlite-shm ]]; then
      die 'Existing database has an active journal; prior file retained'
    fi
    mv -f -- "$staging" state/lab.sqlite || die 'Snapshot activation failed'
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

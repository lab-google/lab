#!/usr/bin/env bash
# Never echo secrets, remote diagnostics or the destination identifier.
set +x
set -euo pipefail
umask 077

: "${RUNNER_TEMP:?}"
: "${GITHUB_RUN_ID:?}"
: "${GITHUB_RUN_ATTEMPT:?}"

cfg="$RUNNER_TEMP/lab-drive.conf"
scratch="$RUNNER_TEMP/lab-drive-work"

fail() {
  printf '%s\n' "$1" >&2
  exit 1
}

if [[ "${1:-}" == cleanup ]]; then
  rm -f -- "$cfg" "$RUNNER_TEMP/lab-sa.json"
  rm -rf -- "$scratch" "$RUNNER_TEMP/lab-db" "$RUNNER_TEMP/lab-semantic-transfer"
  exit 0
fi

[[ -n "${LAB_DRIVE_FOLDER_ID:-}" && "$LAB_DRIVE_FOLDER_ID" =~ ^[A-Za-z0-9_-]+$ ]] ||
  fail 'Storage destination secret is absent or invalid.'
mkdir -p "$scratch"

remote() {
  # Errors may contain remote identifiers; keep them local and never upload them.
  rclone --config "$cfg" --drive-root-folder-id "$LAB_DRIVE_FOLDER_ID" \
    --log-level ERROR --retries 3 --low-level-retries 5 \
    "$@" >"$scratch/rclone.stdout" 2>"$scratch/rclone.stderr"
}

case "${1:-}" in
  prepare)
    [[ -n "${LAB_DRIVE_RCLONE_CONFIG:-}" ]] ||
      fail 'Storage authorization secret is absent.'
    printf '%s\n' "$LAB_DRIVE_RCLONE_CONFIG" >"$cfg"
    unset LAB_DRIVE_RCLONE_CONFIG
    # Accept only a dedicated, unencrypted Drive configuration.
    python - "$cfg" "$RUNNER_TEMP/lab-sa.json" >/dev/null 2>&1 <<'PY' || fail 'Storage configuration is invalid.'
import configparser, sys
p = configparser.ConfigParser(interpolation=None)
with open(sys.argv[1], encoding="utf-8") as f:
    p.read_file(f)
assert p.sections() == ["labdrive"]
assert p["labdrive"].get("type") == "drive"
assert p["labdrive"].get("token") or p["labdrive"].get("service_account_credentials")
assert not p["labdrive"].get("team_drive")
assert not p["labdrive"].get("service_account_file")
sa = p["labdrive"].get("service_account_credentials")
if sa:
    with open(sys.argv[2], "w", encoding="utf-8") as sf:
        sf.write(sa)
    del p["labdrive"]["service_account_credentials"]
    p["labdrive"]["service_account_file"] = sys.argv[2]
    with open(sys.argv[1], "w", encoding="utf-8") as f:
        p.write(f)
PY
    remote mkdir labdrive:state/latest ||
      fail 'Storage access or folder creation failed.'
    printf 'LAB storage verification %s-%s\n' "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT" >"$scratch/probe.txt"
    slot="${LAB_WORKER_SLOT:-single}"
    [[ "$slot" =~ ^[A-Za-z0-9_-]{1,32}$ ]] || fail 'Invalid worker slot.'
    probe="labdrive:state/probes/$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT-$slot.txt"
    remote copyto "$scratch/probe.txt" "$probe" --immutable ||
      fail 'Storage write verification failed.'
    remote copyto "$probe" "$scratch/probe-return.txt" ||
      fail 'Storage read verification failed.'
    cmp -s "$scratch/probe.txt" "$scratch/probe-return.txt" ||
      fail 'Storage verification content mismatch.'
    mkdir -p state
    remote copy labdrive:state/latest state --include '/catalog.json' ||
      fail 'Previous state restore failed.'
    printf '%s\n' 'Storage read/write verified; previous state restored if present.'
    ;;
  publish)
    [[ -f "$cfg" ]] || fail 'Storage was not prepared.'
    [[ -d out ]] || fail 'No output directory to archive.'
    day="$(date -u +%F)"
    dest="labdrive:runs/$day/$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
    # Include the source manifest, original compressed bodies, results and collector log.
    tar -czf "$scratch/run.tar.gz" -C out .
    (cd "$scratch" && sha256sum run.tar.gz > run.sha256)
    remote copyto "$scratch/run.tar.gz" "$dest/run.tar.gz" --immutable --checksum ||
      fail 'Archive upload failed.'
    remote copyto "$scratch/run.sha256" "$dest/run.sha256" --immutable --checksum ||
      fail 'Archive checksum upload failed.'
    remote copyto "$dest/run.tar.gz" "$scratch/verified.tar.gz" ||
      fail 'Archive read-back failed.'
    cmp -s "$scratch/run.tar.gz" "$scratch/verified.tar.gz" ||
      fail 'Archive read-back content mismatch.'
    if [[ "${COLLECT_OUTCOME:-}" == success && -f state/catalog.json ]]; then
      remote copyto state/catalog.json labdrive:state/latest/catalog.json --checksum ||
        fail 'Latest catalog publication failed.'
      remote copyto labdrive:state/latest/catalog.json "$scratch/verified-catalog.json" ||
        fail 'Latest catalog read-back failed.'
      cmp -s state/catalog.json "$scratch/verified-catalog.json" ||
        fail 'Latest catalog content mismatch.'
    fi
    printf '%s\n' 'Run archive uploaded and byte-for-byte verified.'
    ;;
  *) fail 'Unknown storage operation.' ;;
esac

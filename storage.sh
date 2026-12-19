#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077
export HF_HUB_DISABLE_PROGRESS_BARS=1
py="${RUNNER_TEMP:-/tmp}/lab-hf-venv/bin/python"
[[ -x "$py" ]] || py=python
case "${1:-}" in
 prepare) "$py" -m tools.hf_storage prepare ;;
 publish) "$py" -m tools.hf_storage publish "${LAB_STORAGE_SCOPE:?}" ;;
 cleanup) : ;; # HF token only via workflow step environment.
 *) exit 1 ;;
esac

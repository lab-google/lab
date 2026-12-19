#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077
export HF_HUB_DISABLE_PROGRESS_BARS=1
py="${RUNNER_TEMP:-/tmp}/lab-hf-venv/bin/python"
[[ -x "$py" ]] || py=python
case "${1:-}" in
 restore) "$py" -m tools.hf_storage restore ;;
 publish) "$py" -m tools.hf_storage publish-db ;;
 *) exit 1 ;;
esac

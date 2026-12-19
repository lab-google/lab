#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077
export HF_HUB_DISABLE_PROGRESS_BARS=1
py="${RUNNER_TEMP:-/tmp}/lab-hf-venv/bin/python"
[[ -x "$py" ]] || py=python
case "${1:-}" in
 collect-ready) "$py" -m tools.hf_storage collect-ready ;;
 send-input|get-input|send-output|get-output|complete) "$py" -m tools.hf_storage semantic "$@" ;;
 *) exit 1 ;;
esac

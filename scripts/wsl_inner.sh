#!/usr/bin/env bash
# The WSL side of scripts/dev_run.sh on Windows. Called with positional
# arguments, because a Windows shell cannot export variables into WSL:
#
#   bash wsl_inner.sh <kit> <entry> <--check|--full|""> [NAME=value ...]
#
# It exports the NAME=value settings, then runs the same dev-run script in the
# entry repository.
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"
kit="$1"
root="$2"
arg="$3"
shift 3

if [ ! -d "$kit" ]; then
  echo "error: no kit at $kit; set WSL_KIT or see docs/RUNBOOK.md" >&2
  exit 2
fi
export KIT="$kit"
if [ "$#" -gt 0 ]; then
  export "$@"
fi
cd "$root"
exec bash scripts/dev_run.sh ${arg:+"$arg"}

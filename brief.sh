#!/usr/bin/env bash
set -euo pipefail
node="$(ls -d "$HOME"/.nvm/versions/node/*/bin | sort -V | tail -1)"
export PATH="$HOME/.local/bin:$node:/usr/local/bin:/usr/bin:/bin:/snap/bin"
here="$(dirname "$(readlink -f "$0")")"
cd "$HOME/brain"
claude -p "$(cat "$here/brief.md")" --permission-mode bypassPermissions

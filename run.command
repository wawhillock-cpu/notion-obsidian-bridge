#!/bin/bash
set -eu
bridge_dir="$(cd -- "$(dirname -- "$0")" && pwd)"
bridge_python=""
for bridge_candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if [ -x "$bridge_candidate" ] && "$bridge_candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    bridge_python="$bridge_candidate"
    break
  fi
done
if [ -z "$bridge_python" ]; then
  printf '%s\n' 'Python 3.10 or newer is required. Install the macOS version from https://www.python.org/downloads/macos/ and rerun Setup.command.'
  read -r -p 'Press Return to close. ' bridge_done
  exit 1
fi
bridge_exit=0
"$bridge_python" "$bridge_dir/mac_setup.py" "${1:-status}" || bridge_exit=$?
read -r -p 'Press Return to close. ' bridge_done
exit "$bridge_exit"

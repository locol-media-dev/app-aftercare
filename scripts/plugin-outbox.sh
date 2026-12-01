#!/usr/bin/env bash
# List and requeue async plugin deliveries (the plugin_outbox table).
#
#   ./scripts/plugin-outbox.sh list                    # dead deliveries (the default)
#   ./scripts/plugin-outbox.sh list --status pending
#   ./scripts/plugin-outbox.sh requeue 12 13           # retry dead rows 12 and 13
#   ./scripts/plugin-outbox.sh --db /path/to/persistent_data.sqlite list --status all
#
# Envelopes are never printed: they hold emails and redeem links. The work is done by
# plugin_outbox.py next to this script (standard library only), so in a k8s pod you can
# also run it directly:
#   kubectl -n aftercare exec deploy/aftercare -- python3 /app/scripts/plugin_outbox.py list
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if command -v python3 >/dev/null 2>&1; then
  PYTHON=python3
elif command -v python >/dev/null 2>&1; then
  PYTHON=python
else
  echo "error: python3 is required" >&2
  exit 1
fi

exec "$PYTHON" "$SCRIPT_DIR/plugin_outbox.py" "$@"

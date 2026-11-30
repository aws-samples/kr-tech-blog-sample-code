#!/usr/bin/env bash
# Usage: publish_failure.sh REASON STATUS_PUT_URL
# Reports that the scan did not finish.
set -euo pipefail

reason=$1
status_url=$2

status=$(mktemp)
trap 'rm -f "$status"' EXIT

python3 -c 'import json, sys; print(json.dumps({"status": "failed", "reason": sys.argv[1]}))' "$reason" > "$status"
curl --fail --silent --show-error --request PUT --upload-file "$status" "$status_url"

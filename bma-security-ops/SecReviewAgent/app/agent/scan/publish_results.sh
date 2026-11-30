#!/usr/bin/env bash
# Usage: publish_results.sh SCAN_DIR RESULTS_PUT_URL STATUS_PUT_URL
# Uploads the scan output, then reports completion. The status is written last,
# so a completed status always has an archive behind it.
set -euo pipefail

scan_dir=$1
results_url=$2
status_url=$3
here=$(cd "$(dirname "$0")" && pwd)

if [ ! -f "$scan_dir/findings.json" ]; then
  "$here/publish_failure.sh" "findings.json missing" "$status_url"
  exit 1
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

tar -czf "$work/results.tar.gz" -C "$scan_dir" .
curl --fail --silent --show-error --request PUT --upload-file "$work/results.tar.gz" "$results_url"

printf '{"status": "completed"}' > "$work/status.json"
curl --fail --silent --show-error --request PUT --upload-file "$work/status.json" "$status_url"

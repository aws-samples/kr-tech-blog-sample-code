#!/usr/bin/env bash
# Usage: fetch_source.sh SOURCE_URL HEAD_SHA DEST_DIR
# Downloads the source bundle and checks out HEAD_SHA (detached) in DEST_DIR.
# The bundle carries refs/secreview/base and refs/secreview/head.
set -euo pipefail

source_url=$1
head_sha=$2
dest=$3

bundle=$(mktemp)
trap 'rm -f "$bundle"' EXIT

curl --fail --silent --show-error --location --output "$bundle" "$source_url"
git init --quiet "$dest"
git -C "$dest" fetch --quiet "$bundle" 'refs/secreview/*:refs/secreview/*'
git -C "$dest" checkout --quiet --detach "$head_sha"

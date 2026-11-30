#!/usr/bin/env bash
# Usage: runners/register.sh OWNER/REPO
# Gives the runners a fresh registration token (valid for one hour) and restarts them.
# Needs: gh (admin on the repository), kubectl pointed at the runner cluster.
# RUNNER_LABEL sets the label that marks these runners (default: bma-security-ops).
set -euo pipefail

repo=$1
namespace=gha-runner
label=${RUNNER_LABEL:-bma-security-ops}

# Creates the namespace, the network policy and the runners. The runner pods
# wait until the config map and the secret below exist.
kubectl apply -f "$(dirname "$0")/k8s/runner.yaml"

kubectl -n "$namespace" create configmap runner-config \
  --from-literal=url="https://github.com/$repo" --from-literal=labels="$label" \
  --dry-run=client -o yaml | kubectl apply -f -

# The token must not carry a trailing newline: the runner puts it in an HTTP header.
gh api -X POST "repos/$repo/actions/runners/registration-token" --jq .token | tr -d '\n' |
  kubectl -n "$namespace" create secret generic runner-registration \
    --from-file=token=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -

kubectl -n "$namespace" rollout restart deployment/runner
kubectl -n "$namespace" rollout status deployment/runner --timeout=180s

# The pods that were just replaced leave their registrations behind as offline
# runners. Remove this deployment's offline runners (recognized by their label).
gh api "repos/$repo/actions/runners" --paginate \
  --jq ".runners[] | select(.status == \"offline\" and any(.labels[]; .name == \"$label\")) | .id" |
  while read -r id; do
    gh api -X DELETE "repos/$repo/actions/runners/$id" >/dev/null
  done

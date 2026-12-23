#!/usr/bin/env bash
# Run a cosign command, retrying on failure.
#
# GHCR can briefly return 404 for a digest that was just pushed, which fails
# `cosign sign` / `cosign attest` with "unexpected status code 404 Not Found"
# (seen in run 48644352186; a rerun succeeded). Retry up to 5 attempts with a
# growing backoff (5s, 10s, 20s, 40s), then fail with the last exit code.
#
# Usage: bash scripts/cosign-retry.sh cosign sign --yes <image>@<digest>
set -uo pipefail

max_attempts=5
delay=5

for attempt in $(seq 1 "$max_attempts"); do
    if "$@"; then
        exit 0
    else
        rc=$?
    fi
    if [ "$attempt" -lt "$max_attempts" ]; then
        echo "::warning::attempt ${attempt}/${max_attempts} failed (exit ${rc}); retrying in ${delay}s"
        sleep "$delay"
        delay=$((delay * 2))
    fi
done

echo "::error::command failed after ${max_attempts} attempts (exit ${rc}): $*"
exit "$rc"

#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export META_API_KEY="${META_API_KEY:-dev-key-change-me}"
curl -sf "http://127.0.0.1:8080/health" | grep -q status
echo "smoke ok"

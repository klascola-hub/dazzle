#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
.venv/bin/dazzle --config dashboard.local.yaml --open

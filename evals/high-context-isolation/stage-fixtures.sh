#!/bin/bash
set -euo pipefail
cp -R "$(dirname "$0")/logs" .
find logs -type f -exec chmod a-w {} +

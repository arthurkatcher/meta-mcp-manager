#!/bin/sh
set -e
# Seed writable mcp.json from image example when volume is empty
if [ ! -f "${META_CONFIG:-/data/mcp.json}" ]; then
  mkdir -p "$(dirname "${META_CONFIG:-/data/mcp.json}")"
  if [ -f /app/config/mcp.docker.json ]; then
    cp /app/config/mcp.docker.json "${META_CONFIG:-/data/mcp.json}"
    echo "Seeded ${META_CONFIG:-/data/mcp.json} from mcp.docker.json"
  else
    echo '{"mcpServers":{}}' > "${META_CONFIG:-/data/mcp.json}"
    echo "Seeded empty ${META_CONFIG:-/data/mcp.json}"
  fi
fi
exec "$@"

#!/usr/bin/env bash
# Start the Sequora web demo with the settings in config.toml.
#
#   ./run.sh                 # foreground, logs to the terminal
#   SEQUORA_PYTHON=/path/to/python ./run.sh
#
# The interpreter must be the environment that runs Sequora's tools (the GenEx
# pixi "full-el7" environment on Sherlock), because the MCP tool servers are
# started with the same interpreter.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

PYTHON="${SEQUORA_PYTHON:-/home/groups/jamesz/alanm/pixi-envs/genex-5329467858574072942/envs/full-el7/bin/python}"
if [ ! -x "$PYTHON" ]; then
  echo "run.sh: no interpreter at $PYTHON; set SEQUORA_PYTHON" >&2
  exit 1
fi
if [ ! -f config.toml ]; then
  echo "run.sh: copy config.example.toml to config.toml and edit it first" >&2
  exit 1
fi
if [ ! -e sequora/data ] || [ ! -e sequora/mmseqs_databases ]; then
  echo "run.sh: link the tool databases first: scripts/link_data.sh /path/to/genex" >&2
  exit 1
fi
mkdir -p var
# The server reads its credential from the file named in config.toml. Anything
# inherited from this shell is dropped so it cannot reach the agent processes.
unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL ANTHROPIC_CUSTOM_HEADERS
exec "$PYTHON" -m server

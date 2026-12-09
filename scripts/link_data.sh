#!/usr/bin/env bash
# Point the vendored Sequora code at an existing GenEx checkout's databases.
#
#   scripts/link_data.sh /scratch/groups/jamesz/alanm/genex
#
# Sequora's tools look for data/ (BLAST, Pfam, GO, gene references,
# AlphaMissense) and mmseqs_databases/ (Swiss-Prot, UniRef50, GTDB) next to
# genex_mcp/. They are multi-terabyte, so they are linked rather than copied.
set -euo pipefail
src="${1:?usage: scripts/link_data.sh /path/to/genex}"
dest="$(cd "$(dirname "${BASH_SOURCE[0]}")/../sequora" && pwd)"
for d in data mmseqs_databases; do
  [ -d "$src/$d" ] || { echo "missing $src/$d" >&2; exit 1; }
  ln -sfn "$(cd "$src/$d" && pwd)" "$dest/$d"
  echo "linked $dest/$d -> $src/$d"
done

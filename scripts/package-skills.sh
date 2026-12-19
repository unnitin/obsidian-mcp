#!/usr/bin/env bash
# package-skills.sh — Zip each skill in plugin/skills for Claude Desktop or claude.ai.
# Usage: bash scripts/package-skills.sh            (writes dist/skills/<skill>.zip)
# Upload a zip under Settings → Capabilities → Skills. The skills call this
# project's MCP tools, so connect the obsidian-search server there too.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$REPO_ROOT/dist/skills"
mkdir -p "$OUT"

cd "$REPO_ROOT/plugin/skills"
for dir in */; do
  name="${dir%/}"
  [[ -f "$name/SKILL.md" ]] || continue
  rm -f "$OUT/$name.zip"
  zip -q -r "$OUT/$name.zip" "$name"
  echo "    dist/skills/$name.zip"
done

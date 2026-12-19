#!/usr/bin/env bash
# bump-version.sh — bump version across all packages atomically.
#
# Usage:
#   bash scripts/bump-version.sh 0.2.0
#
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${1:-}"

if [[ -z "$VERSION" ]]; then
  echo "Usage: bash scripts/bump-version.sh <version>" >&2
  echo "Example: bash scripts/bump-version.sh 0.2.0" >&2
  exit 1
fi

# Strip leading 'v' if provided
VERSION="${VERSION#v}"

echo "==> Bumping backend to v${VERSION}"

# ── Python backend (pyproject.toml) ───────────────────────────────────────────
PYPROJECT="$REPO_ROOT/packages/backend/pyproject.toml"
sed -i.bak "s/^version = \".*\"/version = \"${VERSION}\"/" "$PYPROJECT"
rm -f "${PYPROJECT}.bak"
echo "    packages/backend/pyproject.toml"

# The package exports __version__ from installed metadata, so pyproject.toml
# is the only place in the Python code. The plugin's manifests carry their own
# copy, which Claude Code reads to offer updates.
for MANIFEST in "$REPO_ROOT/plugin/.claude-plugin/plugin.json" "$REPO_ROOT/.claude-plugin/marketplace.json"; do
  sed -i.bak -E "s/(\"version\": )\"[^\"]*\"/\1\"${VERSION}\"/" "$MANIFEST"
  rm -f "${MANIFEST}.bak"
  echo "    ${MANIFEST#"$REPO_ROOT"/}"
done

echo ""
echo "==> Next: move the CHANGELOG's [Unreleased] section under [${VERSION}]."
echo ""
echo "==> Then verify, commit and tag:"
echo "    git add -p"
echo "    git commit -m \"chore: bump version to v${VERSION}\""
echo "    git tag v${VERSION}"
echo "    git push && git push --tags"

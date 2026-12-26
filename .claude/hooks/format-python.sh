#!/bin/sh
# PostToolUse hook: format the Python file that a Write or Edit touched, and
# sort its imports. Exit status 2 hands stderr back to Claude.
#
# Only the import rules are fixed here. The full set would delete an import
# written one edit before the code that uses it; check-changes.sh reports
# those at the end of the turn.
set -u

fail() {
  printf 'format-python: %s\n' "$1" >&2
  exit 2
}

input=$(cat)
# Most edits are not Python; let them through before requiring jq.
case "$input" in
*'.py"'*) ;;
*) exit 0 ;;
esac
command -v jq >/dev/null 2>&1 || fail 'jq is not installed'
file=$(printf '%s' "$input" | jq -r '.tool_input.file_path // empty') ||
  fail 'jq could not read the hook input'
case "$file" in
*.py) ;;
*) exit 0 ;;
esac
project=${CLAUDE_PROJECT_DIR:-}
[ -n "$project" ] && [ -f "$file" ] && [ ! -L "$file" ] || exit 0
command -v git >/dev/null 2>&1 || fail 'git is not installed'

# CLAUDE_PROJECT_DIR can be another checkout than the worktree being edited,
# so find the checkout from the file, and accept it when both share a
# repository.
dir=$(dirname -- "$file")
top=$(git -C "$dir" rev-parse --show-toplevel 2>/dev/null) || exit 0
common=$(git -C "$dir" rev-parse --path-format=absolute --git-common-dir) ||
  exit 0
ours=$(git -C "$project" rev-parse --path-format=absolute --git-common-dir \
  2>/dev/null) || exit 0
[ "$common" = "$ours" ] || exit 0

rel=$(git -C "$dir" rev-parse --show-prefix)$(basename -- "$file")
# 0 is ignored and 1 is not.
git -C "$top" check-ignore -q -- "$rel"
case $? in
0) exit 0 ;;
1) ;;
*) fail "git check-ignore failed for $file" ;;
esac

cd "$top" || fail "could not enter $top"
command -v uv >/dev/null 2>&1 ||
  fail "uv is not installed, so $rel was not formatted"
out=$(uv run --frozen ruff check --select I --fix -- "$rel" 2>&1) ||
  fail "ruff could not sort the imports of $rel:
$out"
out=$(uv run --frozen ruff format -- "$rel" 2>&1) ||
  fail "ruff could not format $rel:
$out"

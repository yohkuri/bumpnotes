#!/bin/sh
# Stop hook: when Python or Markdown files have uncommitted changes, lint and
# type-check before Claude finishes. A failed check makes Claude continue once;
# scripts/check and CI stop whatever is left. When the hook itself cannot run,
# it tells the user and lets Claude finish.
set -u

fail() {
  printf 'check-changes: %s\n' "$1" >&2
  exit 1
}

input=$(cat)
command -v jq >/dev/null 2>&1 || fail 'jq is not installed'
active=$(printf '%s' "$input" | jq -r '.stop_hook_active // false') ||
  fail 'jq could not read the hook input'
[ "$active" != true ] || exit 0
cwd=$(printf '%s' "$input" | jq -r '.cwd // empty')
project=${CLAUDE_PROJECT_DIR:-}
[ -n "$project" ] || exit 0
command -v git >/dev/null 2>&1 || fail 'git is not installed'

# Check the worktree the session is in, if it is one of this repository's, and
# the project directory otherwise.
common_dir() {
  git -C "$1" rev-parse --path-format=absolute --git-common-dir 2>/dev/null
}
ours=$(common_dir "$project") || exit 0
if [ -z "$cwd" ] || [ "$(common_dir "$cwd")" != "$ours" ]; then
  cwd=$project
fi
top=$(git -C "$cwd" rev-parse --show-toplevel 2>/dev/null) || exit 0
cd "$top" || fail "could not enter $top"

python=$(git status --porcelain --untracked-files=all -- '*.py') ||
  fail 'git status failed'
markdown=$(git status --porcelain --untracked-files=all -- '*.md') ||
  fail 'git status failed'

report=
run() {
  out=$("$@" 2>&1) || report="$report
\$ $*
$out
"
}

if [ -n "$python$markdown" ]; then
  if command -v uv >/dev/null 2>&1; then
    if [ -n "$python" ]; then
      run uv run --frozen ruff check .
      run uv run --frozen ty check
    fi
    # Ruff also formats the Python code blocks in Markdown.
    run uv run --frozen ruff format --check .
  else
    report="$report
uv is not installed, so Ruff and ty did not run.
"
  fi
fi
# It also reports a missing markdownlint-cli2.
[ -z "$markdown" ] || run scripts/check-markdown

# Not exit status 2: Claude Code ignores it when stderr has "No such file".
[ -z "$report" ] || printf '%s' "$report" | jq -Rs \
  '{decision: "block", reason: "The uncommitted changes do not pass:\n\(.)"}'

# bumpnotes

Read, in the terminal, what changed in the software an update just upgraded.

bumpnotes remembers which versions were installed the last time it looked. After
an update it compares them with the versions installed now, and collects the
release notes in between.

**Only `record` and `list` work so far.** They are worth using already, because
past updates cannot be reconstructed later. The other commands below are planned.

This is a personal tool. It covers macOS, Homebrew and mise, and support for
other systems is not planned.

## Install

```bash
uv tool install --managed-python git+https://github.com/yohkuri/bumpnotes
```

`uv tool upgrade bumpnotes` moves it to the latest `main`. Run
`bumpnotes record` once to have something to compare with, and then after each
update.

## Commands

| Command | What it does |
| --- | --- |
| `bumpnotes record` | Record the installed versions and what changed |
| `bumpnotes list` | List the recorded updates |
| `bumpnotes fetch` | Fetch the release notes for the recorded updates |
| `bumpnotes browse` | Pick an update, read its notes, open them in a browser |

`bumpnotes list` goes back five runs that had updates, and `-n` changes that. It
only counts the changes to dependencies, unless `--all` is given.

[docs/design.md](docs/design.md) explains how they are meant to work.

## Development

You need Git, [uv](https://docs.astral.sh/uv/), Node.js 22.12 or later, and
[jq](https://jqlang.org/). Node.js is only for the checks.

```bash
npm ci --ignore-scripts
scripts/check
```

`scripts/check` runs Ruff, ty, the tests and markdownlint. CI runs the same
script, but only on Ubuntu, so run it on a Mac before pushing: nothing else
checks macOS.

`main` is what gets installed, so every change reaches it through a pull request
from a short-lived branch, which is squash-merged once CI passes.

Commit messages follow
[Conventional Commits](https://www.conventionalcommits.org/), in ASCII, with a
header of at most 72 characters. The title of a pull request becomes the header
of the squashed commit, so it has to follow the same rules, and has to fit
together with the pull request number that GitHub appends. To check the commits
on a branch:

```bash
scripts/check-commits origin/main HEAD
```

In Claude Code, one hook formats each Python file as it is edited. Another runs
the linters and the type checker over the repository when Claude finishes with
uncommitted Python or Markdown changes.

## License

[MIT](LICENSE)

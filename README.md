# bumpnotes

Read, in the terminal, what changed in the software an update just upgraded.

bumpnotes remembers which versions were installed the last time it looked. After
an update it compares them with the versions installed now, and collects the
release notes in between.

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
| `bumpnotes open` | Open the release notes in the browser |
| `bumpnotes browse` | Pick an update, read its notes, open them in a browser |

`bumpnotes record` ends with the updates it has recorded, as `list` shows them,
but without the time. If an older record cannot be read, it only counts them and
says why.

`bumpnotes list` goes back five runs that had updates, and `-n` changes that. It
only counts the changes to dependencies, and names the first few, unless `--all`
is given.

`bumpnotes fetch` shows the notes for the latest updates, and `bumpnotes fetch 12`
those for number 12 in the list. It needs the [GitHub CLI](https://cli.github.com/),
logged in. On a terminal, the notes are laid out, and open in a pager if they do
not fit on it. Into a pipe or a file, they go as Markdown.

`bumpnotes open 12` opens the release in the browser if it is still in the cache
of `fetch` and `browse`, and otherwise the page that is known, such as the list
of releases.

`bumpnotes browse` needs [fzf](https://github.com/junegunn/fzf) 0.51 or later. It
shows the notes next to the list of every update, but leaves out dependencies
unless `--all` is given. Enter opens the notes in a pager, and Ctrl-O does the
same as `bumpnotes open`. Of your own settings, only the colors of fzf, and the
mouse, the keys, the history file and the secure mode of less apply there.

Not every project is known to bumpnotes. To say where the notes of something are,
add its repository, or a page to link to, to `~/.config/bumpnotes/sources.toml`:

```toml
"formula:tool" = "owner/repository"
"mise:npm:tool" = "https://tool.example/changelog"
```

The page of a Markdown file on GitHub, such as
`https://github.com/owner/repository/blob/main/CHANGELOG.md`, is not only linked
to: the notes are read from it.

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

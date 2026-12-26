# Design

This describes what bumpnotes is meant to do. Of the commands, `record` and
`list` exist so far.

## Goals

- After an update, show what changed between the version that was installed
  before and the one installed now, without leaving the terminal.
- Stay small and easy to change. The work is mostly calling other commands and
  sorting what they return.

Out of scope: performing updates, systems other than macOS, package managers
other than Homebrew and mise, a full-screen interface of its own, and AI
summaries.

## Implementation

- Python, with the standard library only.
- `gh`, `fzf` and `bat` are called as external commands. Without `fzf` or `bat`,
  the output is plain.
- Installed with `uv tool install`, on a Python that uv manages. A Python from
  mise could disappear in a `mise upgrade` or `mise prune`.
- There are no releases. `main` is what gets installed.

## Files

| Path | Contents |
| --- | --- |
| `~/.config/bumpnotes/sources.toml` | The user's own sources for release notes |
| `~/.local/state/bumpnotes/` | The recorded versions and changes |
| `~/.cache/bumpnotes/` | Fetched release notes |

`XDG_STATE_HOME` moves the second one.

The source of an item's release notes is the first of these that has one:

1. the user's `sources.toml`
2. a table built into bumpnotes
3. a guess from Homebrew's metadata

## Recording

`bumpnotes record` compares the installed versions with the previous record. It
takes no snapshot before an update, so it can run at the end of any update
script. When only part of the versions can be read, it says so, records the rest
and succeeds. It fails when none can be read or the history cannot be used, and
a script that stops at the first error has to allow for that. The first record
is stricter: `brew` and `mise` both have to work, or everything that was missing
would look newly installed the next time.

- One run writes one file, holding both the full list of versions and the
  changes. The file is written under a temporary name and renamed into place, so
  the history and the baseline cannot disagree after an interruption.
- Each file holds the version of its format. File names start with the time in
  UTC and sort in that order, and the last one is the baseline.
- A run that finds no change writes nothing.
- A lock, held from reading the baseline until the rename, keeps two runs apart.
- It needs no network, and turns off Homebrew's automatic update and analytics
  for its own calls. Homebrew still tries a download when its cached list of
  packages is missing.

Items are named like `formula:yazi`, `cask:ghostty` and `mise:python@3.15`. For
mise, the part after `@` is the requested version, which keeps two installed
series of one tool apart.

A change is an upgrade, a revision-only change, a downgrade, an addition or a
removal. An item that could not be read is marked as undetermined and keeps its
previous version, so that a failed read does not look like a removal. When
`brew` or `mise` itself fails, that holds for every item that comes from it: an
item is removed only when a list that was read successfully no longer has it.

The record also keeps each item's repository and homepage, so that the notes of
something removed later can still be found. When that metadata cannot be read,
formulae are recorded without it, and keep what the previous record had. Casks
are then undetermined, because the metadata also says which of them update
themselves.

Whether a formula is a dependency comes from `installed_on_request`.
`brew leaves` is not used: it leaves out a formula that the user installed when
another formula also depends on it.

### Where versions come from

| Item | Source |
| --- | --- |
| Formulae | `brew list --versions --json`: `linked_version`, or else `optlinked_version` |
| Casks | `brew info --installed --json=v2`: `installed` |
| Casks that update themselves | The app's `Info.plist`, through `brew info --installed --json=v2` |
| mise | `mise --version` and `mise ls --current --installed --json` |

The record says which casks update themselves. For those, a change in either the
display version or the build number is an update. The built-in table names the
app, or the command to ask, where the cask's metadata does not lead to it.

The mise commands run in the home directory, without variables such as
`MISE_NODE_VERSION`. Which versions are current depends on both, so a project's
own `mise.toml` or a `mise shell` could otherwise make tools appear removed.

Items whose version is `latest` are left out.

## Listing

`bumpnotes list` shows the upgrades and downgrades, oldest first, so that the
latest ones end up next to the prompt.

- Revision-only changes are only counted. Additions and removals are left out.
- Changes to formulae that are installed only as dependencies are counted too,
  and `--all` shows them. Whether a formula was a dependency comes from the same
  record as the change, so that a later one does not alter what was listed.
- It starts at the fifth-last record that updated more than dependencies, or as
  far back as `-n` says. Every record from there on is included, even if there
  is only something to count. `--all` does not move the start.

Each upgrade and downgrade has a number, for choosing it in the other commands.
Numbers count from the first record on, in the order of the records, and include
what the list leaves out. Nothing stores them, so reading them takes the whole
history: a record that cannot be read is an error, because skipping it would
shift the numbers after it.

Deleting an old record shifts them as well. A number therefore only chooses an
update, and nothing is stored under it.

## Fetching release notes

1. List the repository's releases through `gh api graphql`, newest first. The
   same query returns their text.
2. Find the tag that ends with the new version, without the revision that
   Homebrew appends, such as the `_2` in `1.3.0_2`. What comes before the version
   is the repository's tag prefix, such as `v` or `rust-v`. It must not end in a
   digit or a dot: `v11.2.3` is not a tag for `1.2.3`.
3. Take the stable releases with that prefix, from just after the old version up
   to and including the new one. Versions are compared with digits and letters
   split apart, so that `3.10` follows `3.9` and `3.8a` follows `3.8`. A
   prerelease comes before its release. If the new version is a prerelease,
   prereleases are included.
4. Keep reading pages until one reaches the old version or the list ends. At a
   fixed limit, stop and say that the result is partial.

The cache goes by the repository and the versions, not by the number of the
update.

The result is one of fetched, partial, not found and failed, and each comes with
a link. When no tag matches, bumpnotes says so instead of showing the notes of
another version.

Downgrades get only a link. At first, so do casks that update themselves, and
projects whose release text is only a link to a changelog.

## Showing text from outside

Release notes are written by other people.

- Control characters and terminal escape sequences are removed before display.
- Only `https` links are opened.
- The `fzf` preview command receives an internal number, never a name.

## Checks

`scripts/check` is the one entry point, for a terminal and for CI. CI runs it on
Ubuntu only; macOS is covered by running it on a Mac before pushing. The tests
use neither the network nor the Homebrew on the machine, and their data is made
up instead of copied from a real one.

The Claude Code hooks split the same checks by when they are useful:

- After each edit, `format-python.sh` formats the file and sorts its imports. It
  applies no other fix, because removing unused imports would delete one that
  the next edit is about to use.
- When Claude finishes, `check-changes.sh` lints and type-checks. Type errors
  are normal halfway through a change to several files, so they wait until here.
  It sends Claude back once, and leaves the rest to `scripts/check` and CI.

# Design

This describes what bumpnotes is meant to do.

## Goals

- After an update, show what changed between the version that was installed
  before and the one installed now, without leaving the terminal.
- Stay small and easy to change. The work is mostly calling other commands and
  sorting what they return.

Out of scope: performing updates, systems other than macOS, package managers
other than Homebrew and mise, a full-screen interface of its own, and AI
summaries.

## Implementation

- Python, with the standard library, except for laying out the notes and reading
  a changelog. Those take `rich`, `markdown-it-py` and `pygments`.
- `gh` and `fzf` are called as external commands. Only `browse` needs `fzf`, and
  `list` and `fetch` do the same without it.
- Installed with `uv tool install`, on a Python that uv manages. A Python from
  mise could disappear in a `mise upgrade` or `mise prune`.
- There are no releases. `main` is what gets installed.

## Files

| Path | Contents |
| --- | --- |
| `~/.config/bumpnotes/sources.toml` | The user's own sources for release notes |
| `~/.local/state/bumpnotes/` | The recorded versions and changes |
| `~/.cache/bumpnotes/` | Fetched release notes |

`XDG_CONFIG_HOME`, `XDG_STATE_HOME` and `XDG_CACHE_HOME` move them.

The source of an item's release notes is the first of these that has one:

1. the user's `sources.toml`
2. a table built into bumpnotes, which leaves out what is from a tap other than
   Homebrew's own, because that can be something else by the same name
3. a guess from Homebrew's metadata, which is part of the record

Older records do not say which tap an item is from. It then counts as one from
Homebrew's own, unless nothing but the version is known. Homebrew leaves out the
rest without an error when it does not trust the tap, for example.

The first two name either a GitHub repository or a page to link to. The page is
for projects without releases on GitHub, or whose release text does not say what
has changed, such as when it is only a link to a changelog. `{version}` in it
stands for the new version. A link with it in the built-in table is not used for
a formula installed from the latest commit, whose version is not that of a
release. A mise tool goes by its name without the requested version:

```toml
"formula:tool" = "owner/repository"
"mise:npm:@scope/tool" = "https://tool.example/changelog/{version}"
```

A page that is a Markdown file on GitHub, such as
`https://github.com/owner/repository/blob/main/CHANGELOG.md`, is read as a
[changelog](#reading-a-changelog). What follows `blob/` is the branch or tag, up
to the next `/`, so a branch with a `/` in its name does not work. With a `#` or
a `?` at the end, or with `.` or `..` between two `/`, also when it is encoded,
the page is only linked to.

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
  UTC and sort in that order, and the last one is the baseline. After the clock
  was set back, a record takes the time right after the one before it.
- Each file also holds a checksum of its content. A record that was damaged, or
  changed by hand, is refused instead of compared with or listed.
- A run that finds nothing new to compare with writes nothing. When only
  something other than a version is new, such as a formula that is no longer
  just a dependency, it writes a record without changes: the next run may not be
  able to read that, and then takes it from the last record.
- A lock, held from reading the baseline until the rename, keeps two runs apart.
- It needs no network, and turns off Homebrew's automatic update and analytics
  for its own calls. Homebrew still tries a download when its cached list of
  packages is missing.

After writing a record, `bumpnotes record` counts the changes by their kind, and
shows the updates as [`list`](#listing) does without `--all`, so that they can be
read about right after an update script. The numbers take the whole history. By
then, the lock is released and the counts are written, and nothing that goes
wrong makes `record` fail: if an older record cannot be read, it says so instead
of showing the updates. The output of two runs at the same time can get mixed up
if both go to the same place. Letting one wait for the other could hold it off
for good.

Items are named like `formula:yazi`, `cask:ghostty` and `mise:python@3.15`. For
mise, the part after `@` is the requested version, which keeps two installed
series of one tool apart.

A change is an upgrade, a revision-only change, a downgrade, an addition or a
removal. An item that could not be read is marked as undetermined and keeps its
previous version, so that a failed read does not look like a removal. The rest
of what is known about it is still updated. When `brew` or `mise` itself fails,
that holds for every item that comes from it: an item is removed only when a
list that was read successfully no longer has it. An item whose version could
not be read for the first record is marked as well, so that it does not look
like an addition once it can be read.

The record also keeps each item's repository, homepage and tap, so that the notes
of something removed later can still be found. When that metadata cannot be
read, formulae are recorded without it, and keep what the previous record had.
Casks are then undetermined, because the metadata also says which of them update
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
- The first five names of each count follow it, because a count alone can look
  as if an update was not recorded. More would fill the terminal after a large
  update.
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

`bumpnotes fetch` takes the numbers of updates. Without any, it takes those of
the latest run that updated more than dependencies, and leaves the dependencies
out.

1. List the repository's releases through `gh api graphql`, newest first. The
   same query returns their text.
2. Find the tag that ends with the new version, without the revision that
   Homebrew appends, such as the `_2` in `1.3.0_2`. What comes before the
   version is the repository's tag prefix, such as `rust-` in `rust-v1.3.0`. It
   must not end in a digit or a dot, or have a part of a version in it:
   `v11.2.3` is not a tag for `1.2.3`, `v2-rc1` not one for `1`, and neither
   `Beta1.2` nor `v2.0+build1.2` one for `1.2`. A `v` right before the digits is
   not part of it, because projects start or stop using it. It does separate
   them from a name that ends in a digit: `tool1v2.0` is a tag for `2.0`. A
   version that is only a number of up to three digits has to stand on its own,
   without any other digit or the name of a prerelease in front: `2` can also be
   the end of `r3-rc2` or `v1.0+build2`. With more than one prefix, the
   repository holds several products, and none is chosen, also when one of them
   is a name with a digit in front of such a short version. The same goes when
   only tags with another prefix have the old version. That also leaves out the
   notes of the one update in which a project changed its prefix, because the
   notes of another product would be worse than a link.
3. Take the stable releases with that prefix, from just after the old version up
   to and including the new one. Versions are compared with digits and letters
   split apart, so that `3.10` follows `3.9` and `3.8a` follows `3.8`. A
   prerelease comes before its release. What follows a `+` does not make it one.
   If the new version is a prerelease, prereleases are included. Either the flag
   on GitHub or the version itself makes it one, because not every project sets
   the flag.
4. Keep reading pages until the old version was found, and then until a page has
   no release in between. The list goes by when a release was created, so a fix
   to an older series can come before releases that belong in between. At a
   limit of ten pages, stop and say that the result is partial. That another
   product has the old version does not count then, because it can also be on a
   later page.

Drafts are ignored. Without a release of the new version itself, there are no
notes to show: those in between would pass for the notes of the new version.

The result is one of these, with a link wherever one is known:

| Result | Meaning |
| --- | --- |
| fetched | All the releases in the range |
| partial | Some can be missing: the limit or the end of a changelog came first, or a changelog has a gap |
| not found | No notes for the new version, or no way to tell which they are |
| failed | `gh` failed, or a changelog is too much to read; the exit status is 1, after showing the rest |
| link only | Nothing was fetched |

Downgrades get only a link, and so do updates in which only the build number
differs, and everything whose source is a page other than a changelog.

Fetched and partial results are kept for a day, because release notes are still
edited after they are published. When fetching them again fails, the old ones
are shown and marked as such. When they are no longer found, they are dropped.

That nothing was found is kept for ten minutes, with the reason. The release can
still come, but looking through ten pages takes several seconds, which `browse`
would otherwise spend each time the update is chosen. After that, a failure is
shown as one. Failures are not kept, and leave the cache as it is.

A lock for each file, held while fetching, keeps two runs apart that want the
same notes, such as the preview and the full text. The second one waits, and
then takes what the first one has fetched. Without a cache that can be written,
both fetch. When only the new result cannot be written, the old one is deleted,
or at least emptied where the directory does not allow that. Otherwise, it would
come back later. The files are readable only by the user, because a repository
can be private.

The cache goes by the repository or the changelog and the versions, not by the
number of the update. It holds the text as it was written, so that a change to
how text is cleaned also reaches what was fetched before. A file is fetched
again when its checksum tells that it is damaged, or when it is for another
repository or other versions than its name says. One in an older format is not
used either, not even when GitHub cannot be reached: the format also changes
when other releases would be chosen than before.

### Reading a changelog

The file is fetched with `gh api` as well, and its headings are found with
`markdown-it-py`, which also lays out the notes. The libraries and commands that
read changelogs were tried on the files of 28 projects first. Most of them expect
one format, or the same level for the heading of every version. Some projects
give a patch release a lower heading than the others.

- A version starts at a heading that has it, of any level. The version needs a
  dot: any other number could be something else. A heading for several, such as
  `1.2.x`, `1.1-1.3` or `1.1 – 1.3`, is not one either, but `1.2, 1.1` counts as
  the first.
- `1.2 RC1`, `Beta 1.2` and `1.2 (unreleased)` are not `1.2`, and neither is
  `1.2 (a name) (unreleased)`. With a colon and more words, `1.2: Beta support`
  is, but `1.2 Beta support` is not, because it could be either.
- At most one word can come before the version, such as `Version`, and it has to
  be the same as for the new version. Other headings with a version are a part of
  the notes, such as `Upgrading to 1.2`.
- Below a heading for another version, or for what is `Unreleased`, one with
  another word before the version is about something else. One that goes on in
  words, such as `1.1: regressions`, is a part of the notes there, unless it is
  for a patch release, such as `2.0.1: a fix` below `2.0`.
- When the new version is left with several names, or with and without one, none
  is chosen.
- A version ends at the next one, at a heading of a higher level, or at one of
  the same level that has a digit in it or is for what is `Unreleased`, because
  that could be a version that is written in another way. Other headings of the
  same level are a part of the notes: some projects have `New Contributors` or
  `Bug Fixes` there. One of a lower level only ends it if there is nothing in it
  but versions and dates, such as `1.1.x`, `1.1 RC1` or `Unreleased`. Words such
  as `Release` and `stable` can be there too, and so can the word before the
  version that it is below.
- The versions are chosen as they are for releases. A prerelease is known by its
  version only. What is there twice is shown once.
- The result is partial when the file has neither the old version nor an older
  one, or when there is a heading between the versions in the range that would end
  one but is not one, other than `Unreleased`. Some projects move older versions
  to another file, and leave a heading such as `1.1.x`.
- The date is taken from the heading, if it is written like `2026-01-02` behind
  the version.
- The addresses of links are often together at the end of the file. Those that
  the notes of a version use are added to them as they are written, and those at
  the end of the notes that they do not use are left out. When the notes have
  another address for the same name, the one that counts in the whole file comes
  first. So do all of them when the notes end within a block that is not closed,
  such as code, because they would become a part of it.
- Some text makes the parser go through all of it again and again. Nothing else
  would stop it, because the limit for laying out does not work while fetching
  several at once, so it looks at the time itself, again and again and at the end.
  A file that takes more than five seconds is a failure, and so is one with more
  than five million characters, or whose notes would have more than that with the
  addresses.

When no heading has the new version, such as in a project that does not use
headings for its versions, it is not found, and the page is linked to.

## Browsing

`bumpnotes browse` gives every recorded update to `fzf`, with the latest next to
the prompt. Dependencies are left out unless `--all` is given. There is no limit
on how far back it goes, because `fzf` searches, and the numbers take the whole
history anyway.

The preview and the full text both come from `bumpnotes fetch`, and the browser
is opened by `bumpnotes open`. Each reads the whole history again to find the
number, which takes a fraction of a second even with a thousand records. They
also compare the times of the records that were there when `browse` started. If
an old one has been deleted since, they refuse the number, because it can stand
for another update.

- Notes are fetched when an update is chosen, and not ahead of that. `fzf` ends
  the command of an update that was passed over. Running `bumpnotes fetch` first
  fetches those of the latest run together. Until the notes are there, the
  preview says so, instead of still showing those of the update before.
- The full text always opens in a pager, even if it is short, because `fzf`
  covers what was only printed. That is `less`. The preview is drawn again
  afterwards, because it can have failed before.
- Of the user's own settings, only the colors of `fzf`, and the mouse, the keys,
  the history file and the secure mode of `less` apply here. There are too many
  others that would change the rows, the keys or the search, show something else
  than the notes, or close the pager at once.
- `fzf` waits until the browser was opened. In the background, that would be lost
  when `browse` is left right away. `open` gets ten seconds to answer, after a
  fraction of a second to find the link. Keys pressed meanwhile, such as Esc or
  another Ctrl-O, only count afterwards, one after the other. If `open` does not
  answer, each Ctrl-O therefore adds another ten seconds. If it fails, the header
  says why, and for which update. A long name or reason is cut off there, and
  `bumpnotes open` shows all of it.
- The commands run on the same Python as `browse`, and import nothing from the
  current directory.
- `browse` outlasts Ctrl-C and the closing of the terminal until `fzf` has
  ended. Otherwise `fzf` could stay behind. That the terminal closes can reach
  only `browse`, so it tells `fzf` as well, about a second later. What is still
  being fetched then can go on until it is done, but a pager does not stay open
  after that.

`bumpnotes open` never asks GitHub, so that it does not wait or fail with it. It
opens the release of the new version if that is in the cache, however old, and
otherwise the page that is known. The pages are opened one at a time, to know
which one failed. When `open` does not answer, the rest are not tried.

## Laying out the notes

On a terminal and in `browse`, `rich` lays out the Markdown. Into a pipe or a
file, it always goes as it is.

Only this and reading a changelog have dependencies. Commands that lay out
Markdown were tried first. `glow` joins the paragraphs of a list item without a
space, and breaks lines within names such as `--preview-window`. `mdcat` drops
or changes ordinary text, such as what is between two `$`, so that the Markdown
had to be rewritten for it, and each change to that broke something else. A
library gives the parsed text instead:

- The Markdown itself is never changed before it is parsed, except that comments
  at the start are left out, because GitHub puts one into the notes that it
  generates. What should look different is changed in the parsed text, or in how
  it is drawn.
- Each release is laid out on its own, so that a mistake in one, such as a code
  block without an end, does not change the next. The headings of `bumpnotes`
  are not Markdown, and are shown in reverse to stand out from those of the
  notes.
- The notes are as wide as the preview or the terminal, but not over 100 columns.
  None of their lines is longer than that, so that long names, addresses and
  lines of code are broken. The headings of `bumpnotes` can be longer.
- The lines of a paragraph stay apart, as they do on GitHub.
- `rich` only breaks lines at spaces, which leaves a large gap in front of a
  long text in Chinese or Japanese. In paragraphs and headings, those lines are
  also broken between its characters, but not in front of a mark such as `、`.
- Addresses in the text become links as well, so that each part of one that is
  broken still opens all of it. Which of them are links, where they end and what
  page they open is the same as on GitHub, even where that is odd: one between
  `[` and `]` is not a link, and a wide space does not end one. The library that
  `markdown-it-py` can use for this does not always do the same.
- A link without a text shows its address. A release with a link that is too long
  for a terminal is shown as its Markdown.
- Images are not loaded. Their description is shown, with a link to them. HTML
  is shown as it is written, other than the comments at the start.
- The colors are those of the terminal, and there is nothing to set. `NO_COLOR`
  turns them off. If `UNICODE_VERSION` is set, `rich` takes the width of the
  characters from that version.
- `rich` leaves out what has no space left, such as in many lists within each
  other. If any character of a release is missing in what it gives, or if it
  fails, that release is shown as its Markdown. So is one with code of which the
  library for the colors gives a part twice, such as where a text in it does not
  end. A table with too many columns is shown as its rows.
- What is laid out can have a million characters together, with the addresses of
  the links in each of their lines. After that, releases are shown as their
  Markdown. So is one that gets twice as long as GitHub allows with the addresses
  that are added to it, one with more than about ten quotes within each other,
  or one that `rich` makes too much of, such as in narrow columns or with many
  cells in a table. How much that is cannot be told from the text, so that
  `bumpnotes` counts what the parser and `rich` make, and stops. It stops far above
  what an ordinary release needs.
- Laying out stops after five seconds of processor time, for all releases
  together. The one that it was at, and those after it, are shown as their
  Markdown. Some text makes the parser, or the coloring of code, go through all
  of it again and again. Ordinary text of a million characters takes one or two
  seconds, but on a slow computer, this can also happen at the end of a very
  long text.
  Until then, a text that is made for that can take some hundred megabytes of
  memory.
- `fetch` on its own opens `less` as `browse` does, but only for what `less`
  cannot show at once.

What gets lost was accepted, because showing the Markdown instead would be
harder to read, and Ctrl-O opens the page:

- Links that are not to a web page, such as to a file in the repository, are
  shown without where they go.
- What is broken over several lines is copied with those line ends.
- Formulas are shown with their `$`, and what is in them as other text:
  `$a*b*c$` loses both `*`.
- Cells that a row of a table has too many are not shown. GitHub does the same.
- Footnotes are shown where they are written, and what is indented below one is
  taken for other text.
- `~` within `~~`, or the other way round, can leave both as they are written.
- Tabs become spaces, and spaces at the end of a line of code are left out.
- In a table, lines in Chinese or Japanese are only broken at spaces.

A `lesskey` file, or `LESSKEY_CONTENT`, can also hold options for `less`, such as
one to quit at once. Those apply here as well, because the keys of the user are
in the same place.

## Showing text from outside

Release notes are written by other people, and so are the versions and error
messages that other commands give.

- Control characters, terminal escape sequences and characters that change the
  direction of the text are removed before display, whether it goes to a
  terminal, a pager or a pipe. When the text is laid out, that is done after it
  is parsed, because it could become something else without them. It also goes
  for those that were written as a reference, such as `&#8238;`. Only links to
  web pages become links.
- What has to stay on one line, such as a version, is put on one.
- A character that the standard output cannot hold, such as an arrow in ASCII,
  becomes `?`.
- As the link of an update, only a valid `https` one is shown and opened, and
  none with characters that would be removed. Instead of any other link to a
  release, the page that is known is used. Links in the text of the notes stay
  as they are.
- The `fzf` preview command receives an internal number, never a name.

## Checks

`scripts/check` is the one entry point, for a terminal and for CI. CI runs it on
Ubuntu only; macOS is covered by running it on a Mac before pushing. The tests
use neither the network nor the Homebrew on the machine, and their data is made
up instead of copied from a real one. Most of them replace the other commands
with scripts, except for `less`, which `bumpnotes` takes from the system. Those
for the keys in `browse` need the real `fzf` as well. They are skipped where it
is missing, as in CI.

The Claude Code hooks split the same checks by when they are useful:

- After each edit, `format-python.sh` formats the file and sorts its imports. It
  applies no other fix, because removing unused imports would delete one that
  the next edit is about to use.
- When Claude finishes, `check-changes.sh` lints and type-checks. Type errors
  are normal halfway through a change to several files, so they wait until here.
  It sends Claude back once, and leaves the rest to `scripts/check` and CI.

# Winnow — working notes

Local web app for reading very large delimited files out of SQLite, with the
row-tagging workflow Timeline Explorer gets right. FastAPI + SQLite backend,
dependency-free vanilla JS frontend.

Built for DFIR analysts. Assume the target machine may be **airgapped**: no CDN,
no npm, no build step, no web fonts. If a change would add a network dependency
at runtime, it's the wrong change.

## Branches: develop is where work lands, main is releases only

**Open every PR against `develop`.** It carries the full history and all
the development material.

`main` is still GitHub's **default branch**, deliberately — it is what a
visitor should land on. The consequence is that `gh pr create` and the
GitHub UI both default to `main`, which is the wrong target, so say so
explicitly every time:

```
gh pr create --base develop --title ... --body ...
```

A PR that targets `main` is not a small mistake to fix later: `main` is
protected against non-fast-forward pushes and holds a different set of
files, so merging feature work there puts the two branches into a state
only a release can resolve. `main` holds one commit per release and nothing else — no merge commits,
no feature history — minus `bench/` and this file.

It *does* keep `tests/`, and that is deliberate: main runs the same
required status checks as develop, those checks are `pytest`, and pytest
on a tree with no `tests/` exits 5 ("no tests collected") and fails the
job. Tests also cannot run without `requirements-dev.txt`, since CI
installs from it. A release branch that cannot pass its own checks is
worse than one carrying a few files users never look at.

**What users download is trimmed separately, by `.gitattributes`.**
Release archives are `git archive` output, which honours `export-ignore`,
so `tests/` is present in the branch for CI and absent from the zip an
analyst installs. The branch and the artifact have different jobs; don't
collapse them.

**A release does not merge develop into main, it replaces main's tree
with develop's** (`scripts/release.py`). That is not a stylistic
preference. `main` is orphaned at the first release, so it shares no
ancestor with `develop`; `git merge develop` refuses outright, and with
`--allow-unrelated-histories` it three-way merges against an empty base
and conflicts on every file in the repository, every release, forever.
Replacing the tree has no merge base to disagree with — which is also
what makes "main holds fewer files" free rather than a permanent
re-deletion chore.

To cut one: bump `winnow/version.py` on develop in the commit you want
released, then

```
python scripts/release.py 0.3.0            # dry run, prints the plan
python scripts/release.py 0.3.0 --write    # commit + tag, still local
```

It refuses a dirty tree, a version that disagrees with `version.py`, a
tag that already exists, and a missing source branch; on any failure it
puts you back on the branch you started from. It never pushes — that is
left as commands for a person to type.

**The snapshot lands on main via a PR, not a direct push** (the flow
v0.2.0 established). main's rulesets require a pull request and passing
status checks, and rather than toggling them off per release, the PR
satisfies both — CI validates the release snapshot itself, and the
maintainer gets an approval gate:

```
git push origin v0.3.0
gh release create v0.3.0 --title 'Winnow 0.3.0'   # updaters pull from the release
git branch -f release/v0.3.0 <snapshot-sha>       # the commit --write printed
git push origin release/v0.3.0
gh pr create --base main --head release/v0.3.0 --title 'Release 0.3.0' ...
```

Merge that PR with **"Create a merge commit" only** — squash and rebase
both rewrite the SHA, orphaning the tag main is supposed to contain.
This loosens main's shape to one snapshot + one merge commit per
release; the tagged snapshot stays in main's history, and the next
release commit stacks on the merge commit fine. Delete the release/*
branch after merging — the tag keeps the commit reachable. Note the tag
and the GitHub RELEASE can go out before the PR merges: update.py
follows releases, not main.

The develop-based PR you might reach for instead cannot work: develop
and main share no ancestor (below), so that PR conflicts on every file.
The release/* branch works precisely because --write builds the
snapshot commit on top of main's own tip.

**Beta testers and developers track develop**, via `python update.py
--dev`, which syncs to the branch tip and records `develop@<sha>` in the
install manifest. `main` is not a channel anyone follows; releases are.

## Merging is the maintainer's call, always

**Never merge a PR into main without being asked to.** Open it, push it,
wait for CI, say what it does — then stop. The merge is a separate
instruction every time.

Two things that look like permission and are not. An earlier "merge the
PRs" covers the PRs that existed when it was said, not ones created
afterwards. And approving a *plan* that involves merging is not approval
to merge any particular PR — a plan is agreement about what to build.

The reason is narrow: merging is the only irreversible, outward-facing
step in this workflow. It ships, other installs pull it, and the PR is
the one place the maintainer gets to review before that happens. Everything
short of the merge is cheap to undo, so bias toward doing the work
unprompted and stopping at the gate.

## Layout

```
server.py          FastAPI routes, CLI entrypoint. Thin — logic lives in store.
                    One of only two .py files in the install root, because
                    those two are the only ones an analyst ever runs; the
                    app itself lives in winnow/ (see paths.py before moving
                    anything between them).
browser.py         Opening the UI as an app window (Chromium's --app) rather
                    than a tab, with the default browser as the fallback.
                    Deliberately passes no --user-data-dir: appearance,
                    keybindings and panel sizes live in localStorage, which
                    is per-profile, so a fresh one would silently reset
                    every analyst's settings. Edge leads on Windows because
                    it ships with the OS.
elevation.py       Whether Windows will refuse files dragged in from File
                    Explorer because Winnow runs as administrator (it and
                    its window elevated, the desktop shell not). Drives the
                    startup warning and GET /api/elevation's notice; the
                    page itself never sees a refused drag, so this is the
                    only place it can be noticed. Win32 probes are injected
                    so tests/test_elevation.py can run anywhere.
update.py          Update this install in place. Root, for the same reason —
                    see its fuller entry below.
winnow/            Everything the app is made of. The modules below all
                    live here.
console.py         Console output that cannot stall the server. main()
                    puts a queue in front of sys.stdout/sys.stderr
                    wherever a write could block — a Windows console with
                    a QuickEdit selection open (one stray click), Ctrl+S,
                    a pipe nobody reads — and one thread does the real
                    writes. Before it, the next log line froze whatever
                    thread said it, the event loop included. See
                    docs/notes/server.md.
store.py           All SQLite: ingest, view materialisation, tags, sessions, export.
diskspace.py       A full disk, said as one. Recognizes it anywhere in an
                    exception's chain (ENOSPC/EDQUOT, Windows' disk-full
                    codes, SQLITE_FULL — never "disk I/O error"), and words
                    it twice: brief(), the one line the jobs panel and the
                    507 carry (the emptiest drive, what the import kept),
                    and message(), the log's (every drive it writes to,
                    what to do). Every reader's error wrapper asks
                    stopped_error() first, and a full disk keeps no
                    partial table (Store._settle_failed_ingest drops it).
                    Stdlib only, imports nothing from
                    the app. See docs/notes/ingest.md and server.md.
sqlresults.py      The SQL pane's results, held server-side: a run's rows
                    copied in batches into a scratch SQLite file in the
                    tempdir (the views prefix, flock and sweep), then
                    paged, click-sorted, tag-joined and exported from there,
                    so "no row cap" has a memory bound. Store owns one
                    (`Store.sql_results`); see docs/notes/server.md.
timeparse.py       Timestamp-parsing operations for derived datetime columns —
                    and, since structparse.py, combine.py, decode.py and
                    enrich.py all register into it, the registry of
                    derived-column operations generally. `family` splits
                    them ("datetime", "extract", "decode", "combine",
                    "lookup") so each picker offers
                    only the ops that answer its question. Also the reader for
                    the analyst's own timestamp patterns (compile_pattern, op
                    custom_pattern; the saved ones are workspace.py's
                    timestamp_formats.json). Stdlib only, imports
                    nothing from the app.
structparse.py     JSON/XML field-extraction operations, registered into
                    timeparse.OPERATIONS via register_op (its documented
                    seam) rather than a parallel registry — a derived column
                    needs the same things either way. Also owns the two path
                    syntaxes and the sample-and-enumerate discovery behind the
                    flatten picker. Stdlib only; imports timeparse and nothing
                    else from the app. store.py imports it for the
                    registration side effect.
assoc.py           OS file associations: the catalogue of types Winnow can
                    claim (handler for everything it ingests, "make default"
                    only for types nothing else owns), plus per-user
                    adapters — HKCU registry on Windows (UserChoice honesty
                    included), .desktop + mimeapps.list + a shared-mime-info
                    package on Linux. macOS is out of scope (needs an .app
                    bundle). server.py's /api/assoc/* registration routes
                    and Settings → File associations sit on top of it.
paths.py           INSTALL_ROOT — the one line that knows where the install
                    root is relative to this package. workspace/, the
                    updater's target and the server's static/ all resolve
                    from it, so a wrong answer here is silent and
                    expensive; tests/test_paths.py pins it. Also
                    sqlite_ro_uri(), the only way Winnow opens a SQLite
                    file read-only — a path pasted into `file:...?mode=ro`
                    opens a different file when it holds # ? or % (see
                    docs/notes/ingest.md). For a look at a case this
                    process doesn't have open, sqlite_peek_uri() instead:
                    plain mode=ro leaves a -wal/-shm pair beside a closed
                    case that nothing removes (docs/notes/store.md).
                    Imports nothing from the app.
version.py         The one place Winnow's version number lives. Nothing in
                    it but the string, because update.py reads it out of a
                    downloaded archive it must not execute. Bump it in the
                    commit you tag.
updater.py         Updating in place without losing analyst state, which all
                    lives INSIDE the install dir (workspace/, plugins/,
                    sessions/, often cases/). One rule: an update replaces
                    the files Winnow ships and touches nothing else —
                    updater.PROTECTED mirrors .gitignore's user-state
                    section, so add to both together. Backs up before
                    applying; rollback() undoes. Never checks on its own.
update.py          The CLI front door to updater.py — --check, --dry-run,
                    --from (the airgap path), --download-only, --rollback,
                    and --dev (development: sync to the develop branch tip
                    rather than a release; the install records
                    develop@<sha>; --branch NAME overrides which).
                    Settings → Updates reaches --dev too, by a deliberately
                    unadvertised Alt+right-click (docs/notes/ui.md), and
                    can then restart the server into what it installed
                    (POST /api/restart → server._relaunch: same port, same
                    case, windows reload; docs/notes/server.md).
                    The one that still works when a bad update has broken
                    the UI, since it needs no running server.
pathlist.py        A pasted list of paths, one per line, read into the files
                    it names (the Import window's "Paste a list of paths…",
                    POST /api/ingest/paths/check): each line as written,
                    then without the quotes Copy as path puts round it, and
                    a reason for every line that can't be imported. Stdlib
                    only, imports nothing from the app. See
                    docs/notes/ingest.md.
gzipped.py         One file compressed with gzip (events.json.gz,
                    auth.log.1.gz) for import — read as the file INSIDE
                    it. Routing is by name (inner_name; a .tar.gz is many
                    files and stays archive.py's), decompressing by
                    content (the first two bytes). Every reader wants a
                    real file, so the import writes a decompressed copy
                    into a private tempdir under the inner name — which
                    is where an IIS format and a plugin's log type come
                    from — and reads that; store.reads_gzipped wraps
                    every ingest_* for it and the job worker does it once
                    per job, with progress and a cancel point. The table
                    records the .gz; its file_hash is the content's, so
                    compressed and uncompressed copies of one file match.
                    Stdlib only (gzip/zlib), imports archive.py and
                    diskspace.py. See docs/notes/ingest.md.
xlsxread.py        Excel .xlsx/.xlsm reading for import — a thin typed-cell→
                    TEXT layer over openpyxl's read-only mode (openpyxl is
                    already the XLSX export's writer, so this adds no
                    dependency). Owns the analyst-visible conversions:
                    date-styled cells to ISO text, TRUE/FALSE booleans,
                    numbers without float noise. Legacy .xls is out of
                    scope. See docs/notes/ingest.md.
plasoread.py       Plaso storage (.plaso) reading for import — both on-disk
                    generations (the serialized-event era and the acstore
                    schema-column era), detected by inspection rather than
                    version number. Fixed column shape plus an
                    Attributes (JSON) catch-all the structparse derived-column
                    ops can lift fields out of. Stdlib only.
iisread.py         IIS web server logs (W3C extended, NCSA, IIS native) for
                    import — recognised by the NAME IIS gives them (u_ex…,
                    nc…, in….log; log_format), which every router consults
                    before extensions and before plugin formats. W3C columns
                    are the union of the file's #Fields: lines, each line read
                    against the header in effect where it sits (two passes,
                    as JSON). Stdlib only; imports timeparse. See
                    docs/notes/ingest.md.
kvread.py          Key=value logs (FortiGate and the other Fortinet
                    products) for import — no name of their own, so
                    recognised by the FIRST LINE (looks_like: date=, time=,
                    another pair), and only on a file no reader claims by
                    name; then ahead of plugin formats, as an IIS name is.
                    A column per key, the union across every line (two
                    passes, IIS's shared body), quotes off, date+time joined
                    into a timestamp. Stdlib only; imports iisread and
                    timeparse. See docs/notes/ingest.md.
utmpread.py        Linux login records (wtmp, btmp, utmp) for import —
                    glibc's struct utmp, fixed-size binary records with no
                    header. The record size (384 or 400 bytes: 32- or 64-bit
                    ut_tv) and byte order are read off the file's first
                    records (detect), never assumed; recognized by name
                    (log_kind, which every router asks before extensions,
                    as IIS names are) and, renamed, by their records
                    (looks_like). A row per record, EMPTY slots included,
                    so rid is the record number. Stdlib only; imports
                    nothing from the app. See docs/notes/ingest.md.
bodyread.py        Body files (TSK 3.x, what fls -m writes and mactime
                    reads; UAC's bodyfile.txt) for import — a core reader,
                    not the esxi_logs plugin's. Recognized by name
                    (name_says: bodyfile, bodyfile.txt, *.body) and,
                    under another name, by the first line (looks_like),
                    the way a key=value log is. A row per line under the
                    body file's own headers (TSK's field names in the
                    file's order, or the file's header line when it has
                    one, which is no row), the four epoch times as UTC
                    text; the name may hold "|", so it is split from both
                    ends, and a TSK 2.x line is refused rather than read
                    one column off. Stdlib only; imports iisread.
                    See docs/notes/ingest.md.
secureread.py      Linux secure logs and auth.log (/var/log/secure,
                    /var/log/auth.log) for import — a core reader under
                    fixed columns: the syslog header split, and sshd,
                    sudo, su, PAM, logind and useradd messages read into
                    Event, User, Source IP, Target user, Command and the
                    rest, every pattern a fullmatch from sshd's own tail
                    (user names are attacker-chosen). Recognized by name
                    only (name_says) and, unlike the other built-in names,
                    BELOW a plugin's claim, so esxi_logs keeps feeding the
                    ESXi / UAC triage board. Year-less stamps are dated
                    from the file's mtime (esxi_logs' rule), or a year the
                    analyst sets, and the year is recorded with the table.
                    Stdlib only; imports iisread. See docs/notes/ingest.md.
multiline.py       Multi-line logs (an application's error log with its
                    stack traces) for import — a row per entry under fixed
                    columns: a line that starts with a timestamp starts
                    one, every other line goes into its Details. What
                    counts as a timestamp is SHAPES, a catalog of the
                    layouts loggers write, each with the page that
                    documents it, plus the analyst's saved timestamp
                    formats; all are tried on every line, since files mix
                    them. Recognized by content (looks_like), last of all
                    the readers and BELOW a plugin's claim. The year, the
                    order of a numeric date and the patterns used are
                    recorded with the table, so a session re-import splits
                    the file at the same lines. Stdlib only; imports
                    iisread, secureread and timeparse. See
                    docs/notes/ingest.md.
defaults/          The defaults Winnow ships, as JSON rather than Python:
                    headers.json names the header sets common tools emit
                    (EvtxECmd, MFTECmd, Amcache, ...) and, per set, how to
                    say one of its rows in a line (the `summary` block the
                    Timeline reads — see docs/notes/store.md);
                    filters.json is a working analyst's Timeline Explorer
                    triage set as filter trees. Both are seeded once into
                    workspace/ by ensure_seeded, where they become ordinary records —
                    analyst renames and deletes always win. A filter names
                    its header set and __init__.py resolves it, so the two
                    cannot describe different columns; an unresolvable name
                    fails loudly there and in tests/test_filter_defaults.py.
                    Add entries and bump the file's `version`; never edit an
                    existing header set in place, since files from older tool
                    releases still have to match it.
workspace.py       Cross-case JSON state (case registry and each case group's
                    folders, saved filters, default
                    tag template) — human-readable files in workspace/, outside
                    any single case.db so they survive switching cases.
plugin_api.py      Plugin host: discovery/loading from plugins/, PluginAPI
                    (the register_* extension-point hooks — ingest formats,
                    tabs, routes, row actions, toolbar and page panels,
                    dashboards), the registry server.py's /api/plugins,
                    /plugin_assets/* and /api/plugin/* routes read. The
                    authoring contract lives in its module docstring;
                    docs/writing-plugins.md is the long-form guide built on
                    top of it (keep the two in sync when the contract
                    changes).
docs/              Long-form documentation. writing-plugins.md — the plugin
                    developer guide. notes/ — the per-subsystem working
                    notes ("things that bite"), one file per part of the
                    app; read the one covering what you're about to touch.
                    wiki/ — the user manual, one page per area of the app
                    (Home.md is the index, README.md links into it). A
                    change an analyst would notice updates the page that
                    describes it in the same PR; UI labels there are
                    quoted exactly as the app shows them. It is also the
                    GitHub wiki's source: .github/workflows/wiki.yml runs
                    scripts/build_wiki.py on every develop push that touches
                    it and replaces the wiki wholesale, so edit here, never
                    in the wiki. Every page must be listed under Home.md's
                    "## Pages" (it becomes the sidebar) and every link must
                    resolve; tests/test_build_wiki.py fails otherwise.
                    The same pages are the GitHub Pages site too
                    (winnow.jacson.tech: the domain is set in Settings →
                    Pages, and build_wiki.SITE_DOMAINS names it for
                    site_url), but from
                    main, not develop: it is the manual for the released
                    version, so .github/workflows/pages.yml rebuilds it when
                    a release lands (build_wiki.py --site, then MkDocs;
                    nav from the same "## Pages" list, theme and the
                    front page's banner and feature rows in docs/site/; Home.md's list
                    also becomes the front page's cards, and its
                    "# Title" gives way to the banner). Each feature row
                    links to a site-only page, docs/site/features/
                    (build_wiki.SITE_FEATURES orders them), showing a
                    recording from docs/site/media/; scripts/screenshots.py
                    --only feature-<name> remakes it and its still.
                    docs/site/ is export-ignored, the one part of docs/
                    the release zip leaves out. PRs that touch the
                    docs run its build with --strict, which also catches a
                    link to a missing #anchor — the wiki test checks
                    files, not headings.
                    Pages are written for GitHub's Markdown; the site's
                    Python-Markdown needs 4-space indents for a second
                    paragraph inside a list item.
plugins/           Analyst-installed plugins (gitignored except its README).
                    Managed from Settings → Plugins → Manage plugins…,
                    a two-pane manager (static/js/pluginmanager.js):
                    per-plugin scope (machine default + per-case override
                    that can Follow it), what each one adds, where it came
                    from, and a copy-from-disk installer — no restart.
                    A switched-off plugin still names and describes itself:
                    plugin_api.static_meta reads PLUGIN out of the SOURCE
                    rather than from an import that never happens.
                    Dropping a folder/.py here by hand works too.
examples/plugins/  Committed example plugins covering every extension point
                    but one — treat them as the reference for writing new
                    ones. register_row_action is the gap: its contract
                    lives in docs/writing-plugins.md and in
                    tests/test_plugin_row_actions.py until an example earns
                    its place here. Always in
                    PLUGIN_DIRS (after plugins/, whose same-named entries
                    shadow them), so they're listed in Settings → Plugins
                    with no install step — default OFF via PluginPrefs'
                    enabled_bundled list, the inverse of the installed
                    dir's presence-means-on rule. mft_usn: raw
                    NTFS $MFT/$J parsing (ingest formats, stdlib-only).
                    esxi_logs: an ESXi support bundle or UAC Linux
                    collection read into one shared column schema
                    (register_ingest_format) — line by line the way
                    iisread reads IIS logs, which it imports: per-file
                    columns for whatever else a file's lines carry,
                    one canonical Timestamp, two passes — plus the reference
                    register_dashboard board, offered on its own under
                    Dashboards ▸ Library. The shipped "ESXi / UAC triage"
                    profile is a separate thing in defaults/profiles.json:
                    it carries its own wider board and turns this plugin on.
                    systemd_journal: Linux journal files (regular and
                    compact, XZ/LZ4/zstd fields, damaged .journal~) and
                    journalctl -o export / -o json output, recognized by
                    content, into one column layout (register_ingest_format,
                    stdlib-only — zstd.py decodes zstd where Python < 3.14
                    has no compression.zstd). Finds entries by walking the
                    file's objects, not its entry arrays, so a damaged file
                    still reads; docs/notes/plugins.md says why. Plus a
                    register_dashboard board over the "systemd journal"
                    header set.
                    lateral_movement: a pinned tab following movement
                    between hosts — chain over time, host matrix, by
                    account, pivot, path — from one feed route
                    (register_tab + register_api + a canvas ES module,
                    offline).
                    first_last: a tab that writes a TABLE back
                    (register_tab + register_api) — the bounds of each
                    group of events go through ingest_rows, so the result
                    tags and exports like any other source.
                    pivot: a cross-tab over an ingested table
                    (register_tab + register_api), rows/columns/values
                    dragged into place.
                    top_values: a toolbar panel that follows the grid
                    (register_toolbar_panel, no routes — the built-in
                    histogram strip in static/js/histogram.js is the
                    same shape, and was this hook's example before it
                    was built in).
                    claude_assistant: a Claude chat tab, and the SQL
                    Copilot page panel that writes and runs queries in the
                    SQL pane's own column (register_tab + register_api +
                    register_page_panel; external service from a plugin
                    route; needs network + `pip install anthropic` —
                    deliberately NOT airgap-compatible, which is why it's a
                    plugin). Install via Settings → Plugins or cp -r into
                    plugins/.
static/index.html  App shell. No framework. #home and #app are siblings; only
                    one is ever visible.
static/icons/      The brand mark (three thinning bars — grain kept, chaff
                    fading; winnowing) as SVG, PNGs
                    and a multi-resolution winnow.ico. Serves the favicon
                    and is what OS file associations point at:
                    DefaultIcon on Windows, the .desktop Icon= and the
                    application-x-winnow-case mimetype icon on Linux (see
                    winnow/assoc.py). Ships in the release archive (static/
                    is not export-ignored); PNG/ICO are marked binary.
static/js/         The frontend, one ES module per subsystem (main.js is the
                    entry; core.js and charts.js are the leaves — nothing from
                    the app is imported *into* either).
                    No build step — `<script type="module">` is native, and
                    the plugin host already dynamic-import()s plugin modules.
                    Modules hold declarations only; every top-level side
                    effect lives in main.js, which is what makes their
                    evaluation order and the cycles between them harmless.
                    Boundaries and the rules that keep them safe are in
                    docs/notes/frontend-modules.md — read it before moving
                    code between modules.
static/js/splash.js The launch animation — winnowing, which is what the app
                    is named for: chaff (DFIR noise tokens) blows off the
                    right edge, grain drops out of the toss and lands as the
                    wordmark. Standalone: draws to its own canvas, imports
                    nothing from the app, so it can run before the case list
                    exists and can't be what breaks startup. Runs CONCURRENTLY
                    with boot(), so it fades onto a screen that is already
                    populated. Skippable by any key/click, off via Settings →
                    Appearance, and skipped under prefers-reduced-motion
                    EXCEPT on Windows, where Chromium reports that whenever
                    Animation effects are off — the VM/RDP default — so
                    honouring it there meant nobody saw it
                    (splash.osSkipsSplash). tests/ui/conftest.py disables it
                    for the shared page fixture — a full-viewport overlay
                    would make every click in every other test wait it out.
static/style.css   Token-driven theming: 6 styles (panel/phosphor/blueprint/
                    studio/harvest/jenna) x dark/light, selected via data-style/data-theme.
                    Jenna's theme is the odd one: its DARK half is the
                    primary (Office 2016 Black, which is what was asked
                    for) and the light half is the Colorful/White
                    counterpart — every other skin reads the other way
                    round. It is also the only skin that sets --ui to a
                    named face (Segoe UI, already on every Windows box, so
                    still no web font); --mono is untouched there, so the
                    grid keeps the column alignment it is built on.
                    Its grid is also drawn like the SQL pane's result
                    table (ruled in --line, a closed box, a mixed-case
                    mono header) — the only skin that restyles the grid
                    rather than just recolouring it; the rules are scoped
                    to html[data-style="jenna"] because .row/.cell/.hcell
                    are shared, and tests/ui/test_jenna_grid.py holds
                    both the look and the scoping.
                    tests/ui/test_skin_tokens.py holds every skin to the
                    same token list in both themes.
                    Harvest's dark greys are neutral, the exact values the
                    Pages site uses (docs/site/assets/site.css), so a
                    change to one belongs in both; tests/test_site_palette.py
                    fails otherwise. Not green-cast (what it had before;
                    it read as green) and not brown (a warm grey under a
                    warm accent leaves nothing to separate).
                    on <html>, plus a user accent color. See the file's own
                    header comment for the token contract before adding
                    hardcoded colors.
```

Run: `python server.py` opens the home screen (recent cases, no case loaded
yet). `python server.py --case case.db-winnow --open sample.csv` still jumps
straight into a case, unchanged — that's the documented smoke-test flow below.

## Invariants — don't break these

1. **Source tables are never mutated.** Each import is `src_<id>` with an
   explicit `rid INTEGER PRIMARY KEY`. Tags and notes live in sidecar tables
   keyed by `(source_id, rid)`; layouts are sidecars too, keyed per source
   rather than per row — one row per source. The CSV on disk is never
   written to. This is what makes a session portable and re-import
   non-destructive.

2. **Never page with `LIMIT/OFFSET` over a filtered sort.** Filter/sort changes
   materialise once into a temp-attached `v.view_N(pos, rid)` table; the grid
   pages with `WHERE pos BETWEEN ? AND ?`. This is the difference between 1 ms
   and multi-second scrolling at depth. `Store.build_view` / `fetch_rows`.

   **Carve-out:** an unfiltered view with no sort at all is not a filtered
   sort — its "order" is just `rid`, which `INTEGER PRIMARY KEY` already
   gives for free (verified: `EXPLAIN QUERY PLAN ... ORDER BY rid ASC` is a
   bare `SCAN`, no temp b-tree). `build_view` skips materialisation
   entirely for this one case (`kind: "root_virtual"`, no `v.view_N`
   table), and `fetch_rows` pages the source table directly by `rid`
   *range* (`WHERE rid >= ? AND rid < ?` — an O(log n) seek; contiguous
   rids make the window at `start` exactly rids start+1..start+count).
   Not `LIMIT/OFFSET`, which walks and discards `start` rows first even
   with no filter — measured 26ms vs 0.1ms for a window at the far end
   of 2M rows, a gap that grows linearly with depth. Never on a merge
   (no single source table to page).
   Deliberately narrower than "no filter, sort is absent or index-served":
   any sort at all — even one an index can serve — still materialises
   (see `Store._build_virtual_root_view`'s docstring for why extending it
   to a sorted virtual view is a real materialise-on-tag_positions cost,
   not a free extension). `fetch_rows`/`tag_positions`/`find_position`/
   `tag_view`/`export_view_csv`/`group_summary`/`expand_group` all handle
   `kind == "root_virtual"` directly against the source table — `pos = rid
   - 1` throughout, exact (not a stub) because ingest assigns `rid`
   contiguously from 1 on every ingest path and no source table is ever
   mutated after ingest (invariant #1).

3. **Views live in the `v` database — a named temp file, not the anonymous
   `ATTACH DATABASE ''` it used to be.** Created per Store in `/dev/shm`
   when available (else the platform tempdir), WAL-journalled,
   `synchronous=OFF` (views are re-derivable scratch, never evidence — see
   the comment in `Store.__init__` for why each of those settings is
   load-bearing), deleted in `close()`. Named so that the reader pool
   (invariant #4) can attach it too — that's the entire reason it changed.
   Case files stay clean. Views still die with the process — the frontend
   handles a 409 "view expired" by rebuilding.
   **Two things make "deleted in `close()`" actually true**, and neither is
   optional: server.py's `_lifespan` shutdown hook calls `Store.close()` on
   the way out (nothing did before — `main()` blocks in `uvicorn.run` and
   the only other caller is a case switch, so every Ctrl+C, SIGTERM and
   crash stranded one file per session, permanently, in `/dev/shm` or
   `C:\Windows\Temp`), and `sweep_orphan_views()` runs at startup to
   collect whatever a *hard* kill still left behind. The sweep can delete
   another process's file only because each Store holds an exclusive
   `flock` for its whole life on a `-lock` sidecar beside its own
   (`claim_views_file` keeps that fd open for exactly this), so a live
   second Winnow is never swept — if you change how that file is created
   or named, keep the lock and the `winnow-views-` prefix. The lock is
   never on the database itself: on macOS a flock there blocks SQLite's
   own locks, and no case opens (docs/notes/store.md).

4. **One writer connection guarded by `Store.lock`; reads go through the
   `Store._reader()` pool.** Everything that mutates — ingest, view
   materialisation, tags/notes, FTS/index builds, compact — runs on the one
   shared `self.db` under `self.lock`, exactly as before. But the pure-read
   paths (`fetch_rows` in all its kinds, `tag_positions`, `find_position`,
   `column_values`, `column_max_lengths`, `group_summary`'s aggregate,
   `fetch_timeline_rows`, the CSV/XLSX export streams, the search-all
   counts, and everything a table switch asks for — `list_sources`,
   `get_source`, `_source_lite`, `_resolve_members`, `get_layout`,
   `list_tags`, `tag_counts`, `list_derived_columns`, the folder tree)
   run on pooled read-only connections that never take `self.lock`
   at all — WAL (already on for the case file, set on the views db at
   attach) is what makes that safe, and it's what keeps paging at ~1ms
   while a multi-second `build_view` or ingest holds the writer lock
   (measured: 638 page fetches at idle-baseline speed during a 545ms
   build, vs exactly 1 blocked call before). Two rules when touching this:
   **never use `_reader()` inside an open writer transaction** (a reader
   sees committed data only — code that needs to read back its own
   uncommitted writes stays on `self.db`, e.g. ingest's `get_source`), and
   a read that can race view eviction wraps its queries in
   `_dropped_view_is_expired()` so a dropped `v.view_N` surfaces as the
   KeyError → 409 contract, not a 500. The `_ensure_*` fire-and-forget
   helpers keep their thread registries under `_threads_lock` (not
   `self.lock`) for the same reason `_search_job_lock` exists — a "pure
   read" that brushed the writer lock for bookkeeping would stall behind a
   long build after all.
   `ingest_csv` still takes the writer lock per `BATCH`-sized chunk
   (commit, release, re-acquire) rather than once for the whole file, so a
   multi-minute import doesn't freeze the *write* paths (tagging, other
   imports) for its entire duration. Follow that pattern for any new
   long-running writer — hold the lock for one unit of committed work, not
   for a whole loop over the file.
   **Two exceptions, both for imports of many small files** (1,000 IIS logs
   took 463 s, plain SQLite 4): a file of 1 MB or less is one unit of work
   (`Store._in_one_commit`), and an import's few lookups of the table it
   just made read on the writer (`_reads_on_writer`), because every import
   changes the schema and a pooled reader that finds it changed reads the
   whole case's again. See docs/notes/ingest.md before adding a read or a
   commit to an import.

5. **Column names are user data.** Always run them through `store.q()` for
   quoting; never f-string a raw header into SQL. Headers get sanitised and
   deduped at ingest by `sanitize_columns`.

6. **Only the visible window is ever in the DOM.** `render()` in `static/js/grid.js` builds
   rows for the scroll window plus overscan and positions them with a single
   `translateY`. Don't introduce per-row listeners; the grid uses event
   delegation on `#body`. Both axes: a row holds cells for the columns in
   the horizontal window (plus pinned ones), not for every column
   (`paintedColumns`), and the SQL pane's result table builds only its
   on-screen rows and columns — see docs/notes/grid.md and ui.md.

7. **A tag write records the rows it actually changed, and undo replays
   that.** Every apply/remove — the selection paths, `tag_view`, both
   virtual-view paths — goes through `Store._apply_tag_change`, which
   materialises the *delta* (target rows minus the ones already in the
   wanted state) into a `v.undo_<n>` table and then applies the change
   **from that table**, so the rows recorded and the rows written are the
   same set by construction. Undo is `_write_tag_delta` over that same
   table with the direction flipped.
   The reason this isn't just "re-send the rids with `on` inverted": tags
   overlap. Tagging 200 rows when 40 already carried the tag moves 160; an
   undo that deleted the tag from all 200 would strip it off the 40, and
   nothing would ever tell the analyst. Silent corruption of triage state
   is the worst failure this tool has (see the two-paths-no-third comment
   on `applyTag` for the same reasoning applied one level up). If you add a
   new tag write path, route it through `_apply_tag_change` — don't
   INSERT/DELETE `row_tags` directly.
   History lives in the views database (invariant #3), so it's scratch that
   dies with the process, and it's bounded by both an entry count and a row
   budget (`UNDO_LIMIT` / `UNDO_ROW_BUDGET`) because "tag every row in a
   1.2M-row view" records 1.2M pairs. `delete_tag` drops the entries naming
   it — undoing one would reinsert rows pointing at a dead tag_id.
   `affected` stays "rows targeted" for backwards compatibility; `changed`
   is the delta count.

8. **`workspace/` is not a case file.** It holds UI/workflow bookkeeping only
   (case registry, saved filters, default-tag template) as human-readable
   JSON, never evidence data. Case files stay fully self-contained and
   portable on their own — deleting `workspace/` loses convenience state, not
   analysis.

9. **Merge parity.** Any operation that works on a standard table must work
   on a merged table — filtering (quick, tree, timeframe, tag), searching
   (contains/regex/advanced), sorting (including `__line__`), tagging and
   notes, grouping, the value picker, exports, derived columns — everything
   except merging a merge into another merge. When adding an operation, the
   merge path is part of the feature, not a follow-up: resolve per member
   through `_member_from`/`_member_derived_join` (bare column and `rid`
   references stay legal under the `USING(rid)` join shape) and add a merge
   case to the operation's tests. The original gap list (raw-SQL filter
   fragments, batch derived add, the first_last/pivot/lateral_movement
   plugins) was closed in #53–#55 — the plugins' `_scope()` union shape
   is the pattern to copy for any new per-member read. Structural
   exceptions worth knowing, kept current because this list is where the
   exceptions live: a merge has no `src_N` of its own, so anything that
   writes SQL against a table by name has to handle it. The SQL pane
   *does* — `_pane_connection` creates a `merge_<id>` TEMP VIEW for every
   merge and `sqlassist.js` offers them — but the claude_assistant plugin
   does not, and neither do **dashboards**: `_sources_for_header_set`
   skips merges, `tableOf` emits `src_-3` which `resolve_table_source`
   rejects, the widget editor's From list excludes them, and every "Add
   to dashboard" entry is disabled on one. The Timeline configures real
   sources (a merge's tags live on its members, so they appear
   regardless). The two **whole-case xlsx exports** (tagged rows from
   all tables, all tables) write one sheet per real source and none for
   a merge: every merge row is a member row and lands on that member's
   sheet — only a merge-level derived column doesn't travel. The
   **watchlist scan** skips merges the same way (`_iter_watchlist_scan`;
   `scan_source` of a negative id matches nothing): its hits are keyed
   `(source_id, rid)` on the real table, so a merge's rows are scanned
   and tagged through their members and its hits pane lists real
   tables only — and the client's cache invalidation after a scan
   matches the open merge through its `member_source_ids`, since the
   job names the member. The **search-all sweep** has never scanned a
   merge for the same reason (`_iter_search_all_sources` walks
   `list_sources`, which is real sources only), so **scoping that sweep
   to a merged table expands it to the members**
   (`resolve_search_all_scope`) rather than refusing: "search this
   table" on a merge can only mean the tables its rows live in, the
   hits come back keyed by member so "Open ↦" has a real table to
   filter, and the expansion is reported in the job's `scope` so the
   pane says which tables answered. A **derived column only some
   members have** is shown on the merge like a file column only some
   have, but its **"Show N unparsed rows"** is refused when a member
   without it has one of its inputs (`_check_unparsed_on_merge`): no
   filter fragment can tell the merge's tables apart, so it names the
   tables to open instead.
 **Saving a
   view as a table** (`save_view_as_source`) works on a merge — the copy
   resolves each row through its own member and `subset_rids` records
   the member per row — and the result is a real single source, not a
   merge. On the other side, `_sources_for_header_set` (the `{{all:…}}`
   dashboard union) skips `origin='subset'` sources so a union does not
   count the parent's rows twice, while the Timeline and the whole-case
   tagged xlsx export deliberately do not skip them — a tag put on a
   subset is real work — which is why a subset starts untagged
   (`copy_tags` defaults off; seeding the parent's tags would list every
   finding twice there).

10. **A session is a snapshot, not a dimension.** Named sessions live in
   the case file's `sessions` table as whole `winnow-case-session/1`
   documents — so work an analyst saved, or received from someone else and
   adopted, travels with the `.db` instead of being left behind in a
   `sessions/` directory. A JSON *file* is now only produced to hand work
   to another analyst.

   The live tags and notes stay single-valued: `row_tags` is `WITHOUT
   ROWID` keyed `(source_id, rid, tag_id)`, so adding a session column
   would rewrite the physical layout of the hottest table in the case and
   every one of the ~70 places that read it. Saving snapshots the live
   state; loading restores it. Do not add a session dimension to `row_tags`
   without a reason that survives that cost — diffing, the thing that
   looked like it needed one, does not: a snapshot already holds the full
   tag set, so two of them are compared by reading them.

   **`diff_sessions` matches on `file_hash` and tag NAME, never ids.** Two
   analysts' cases number sources and tags independently, and a QC review
   is precisely the case where the two sides came from different cases —
   comparing ids reports every row as differing even when they agree
   completely. There is a test for exactly that. The hash names the FILE,
   not the table — every table of one SQLite file and every sheet of one
   workbook share it — so load and diff both pick the table within it by
   what the session records (name, columns, row count;
   `_match_session_sources`), and refuse rather than guess when that
   still leaves two candidates (docs/notes/store.md).


## Things that bite

Split by subsystem under **[docs/notes/](docs/notes/)** — same entries, same
text, one file per part of the app instead of 1,300 lines every session had
to page through to find the three that applied to it. Read the one covering
what you're about to touch:

| note | covers |
| --- | --- |
| [docs/notes/store.md](docs/notes/store.md) | view building and paging, FTS/trigram and column indexes, grouping and tag counts, search-all, the reader pool, cancellable ops, `compact()` |
| [docs/notes/ingest.md](docs/notes/ingest.md) | CSV/JSON/SQLite/folder ingest, drag-and-drop, ragged rows, background import jobs |
| [docs/notes/frontend-modules.md](docs/notes/frontend-modules.md) | the `static/js/` module layout and the four rules that keep its import graph loadable |
| [docs/notes/grid.md](docs/notes/grid.md) | the virtualized grid: DOM window, page cache and prefetch, row selection, the spacer cap, the gutter grid, pinned columns |
| [docs/notes/ui.md](docs/notes/ui.md) | right-click menus, the filter row and value picker, saved filters, the timeframe filter, tab strips and sidebar, Settings, keybindings |
| [docs/notes/server.md](docs/notes/server.md) | routes and middleware, one-case-one-Winnow, CSRF header, 400-vs-500, shutdown |
| [docs/notes/derived.md](docs/notes/derived.md) | derived datetime columns end to end |
| [docs/notes/plugins.md](docs/notes/plugins.md) | the plugin host and the example plugins |
| [docs/notes/testing.md](docs/notes/testing.md) | what each test file covers, and working on the suite: the shared UI server, clicks lost to a re-render, waits that don't wait, pipelines that hide a failure |

A new trap goes in the file for its subsystem, not back here — see
[docs/notes/README.md](docs/notes/README.md).

## Backlog, roughly in order

1. **DuckDB ingest path.** Current import is single-threaded Python `csv` at
   ~150k rows/s. `read_csv_auto` into DuckDB then copy to SQLite should be 5–10×
   faster with better type sniffing. Keep SQLite as the store — the sidecar and
   session model depend on it.
2. **Multiple live views per source** (filter tabs). `Store._views` still
   evicts any other view for the same source when a normal build lands —
   but a *held* view (`build_view(hold=True)` + `adopt_view`, what a
   search running in the background builds; see docs/notes/store.md) is
   the first step: a second view already lives beside the live one until
   it is adopted or discarded. Filter tabs need that plus a way to keep
   several adopted at once.
3. `.tle_sess` import, so existing Timeline Explorer sessions carry over.

## Plugin-facing changes ship with their docs

Anything a plugin author can call or receive — a new `PluginAPI`
method, a new key on `PluginRequest`, a new field the `winnow` tab
context exposes, a new option type — lands in the same commit as its
documentation: the `plugin_api.py` module docstring (the contract) AND
`docs/writing-plugins.md` (the guide, including its Reference section).
`tests/test_plugin_docs_current.py` enforces the method half mechanically
(every public `register_*` on `PluginAPI` must appear in both places), so
a hook without docs fails CI rather than shipping as folklore. Bump
`PLUGIN_API_VERSION` when the surface grows, and note it in the guide.

## Testing

`tests/` is a `pytest` suite in three layers, and **CI
(`.github/workflows/ci.yml`) runs all of it on every PR into develop or
main** — the whole suite used to depend on somebody remembering to run it
before merging, which on a repo where changes arrive as whole features is a
lot to leave to memory.

- **Backend** (`tests/test_*.py`) — `store.py`, `server.py`, `workspace.py`.
  The bulk of it; what each file covers is in docs/notes/testing.md.
- **`tests/test_static_syntax.py`** — parses every `static/js/*.js` with
  `esprima` (the Python port) *and* proves each module imports everything it
  uses (`tests/jsscope.py` does the scope analysis; anything left over must be
  a browser global). There's no build step between an editor and the browser,
  so an unbalanced brace — or a function moved between modules without its
  import — ships as a blank page with every backend test still green. esprima
  is ES2017, so `??`/`?.`/bare `catch {` are rewritten before the parse; a
  newer syntax means a line in jsscope's rewrite table.
- **`tests/ui/`** — browser-driven, against a real uvicorn and a real
  Chromium via Playwright. This exists because the class of bug it catches is
  invisible to everything above it: a CSS change that unpinned the filter row
  from its columns, an autofit that measured the wrong thing and could only
  ever grow a column, a "Reset to defaults" button that had never worked.
  Every one of those shipped past a green backend suite and was found by an
  analyst instead. Playwright is `requirements-dev.txt` only and the fixtures
  **skip** (never fail) without it or without a browser, so the airgapped
  target still installs nothing extra — but don't lean on that skip in CI,
  which is why the fast job `--ignore=tests/ui` explicitly and a second job
  installs the browser and sets `WINNOW_UI_REQUIRE_BROWSER=1`, which turns
  a missing Playwright or Chromium into a failure (tests/test_ui_browser_guard.py).
  When a UI test fails, its report carries what the shared server logged
  while it ran ("Captured server log"). Marker: `-m ui` / `-m "not ui"`.

**Lint: `ruff check .`**, pyflakes rules only (ruff.toml): unused imports
and variables, undefined names, redefinitions — the Python half of what
test_static_syntax.py does for static/js. CI runs it once in the backend
job, ahead of that shard's tests, which still run if it fails. `ruff check
--fix .` clears the unused imports; an import kept for its side effect
takes `# noqa: F401`, as store.py's register-into-timeparse imports do.

**CI runs each suite in shards.** `pytest --shard K/N` (tests/sharding.py)
keeps whole files, dealt by test count, and ci.yml runs that as a matrix —
six browser jobs, and two backend on each of Python 3.10 (the minimum the
README promises), 3.12 and the newest release (3.14), plus Windows and a
`shipped archive` job: `git archive` output, installed from
requirements.txt alone on 3.10 and started by tests/smoke_server.py, which
is what an analyst actually downloads. What is too slow or too seldom-changing
for every PR is in .github/workflows/nightly.yml: macOS, one Windows browser
shard a night, last release's updater taking develop and rolling it back
(tests/nightly_upgrade.py), the README screenshots, a report-only flake hunt
under load, and on Sundays a fresh install on every OS. Scheduled workflows
run from main, so it runs on schedule only once a release carries it there;
every job checks out develop. The checks the branch ruleset requires are
the two roll-up jobs at the bottom of ci.yml, not the shards, so N can
change without touching the ruleset. One consequence for `tests/ui`: each
shard starts its own server, so any module can be the first thing a cold
server sees. A test that only passes because an earlier module warmed
something up (a plugin's routes, a cache) fails in whichever shard it
leads. Wait for what you assert on (`wait_for_selector`,
`wait_for_function`) rather than looking once with `is_visible()` right
after waiting on something else — test_firstlast_state.py had exactly that.
The same goes for a fixed `wait_for_timeout` before an assert: conftest has
waits for the usual signals (`until` for Python-side state, `imported` for
an import to finish rather than its table to be listed, `painted`,
`view_rebuilt`, `copied`, `tag_written` and the rest), and
tests/test_ui_test_hygiene.py fails a fixed wait that goes straight into an
assert unless a comment on it says why (a check that something did NOT
happen has nothing else to wait for). A test that needs a browser context
of its own takes `own_page`, which seeds the same first-run state and fails
on an uncaught JS error as `page` does; one that needs a server of its own
starts it with tests/spawn.py, which keeps it out of the developer's real
workspace. The other consequence: every module in a shard shares that server's case,
so what one leaves behind is the next one's starting state. The autouse
`case_left_as_found` fixture (tests/ui/conftest.py) snapshots the case's
tables, tags and tagged rows, derived columns, merges, dashboards, plugin
switches and the rest around each module and fails the module that changed them, at its own
teardown. Clean up in a `finally`, by name or id rather than by repeating
the gesture under test, and note that the `api` fixture raises on a non-2xx
answer (pass `expect=` to provoke one on purpose); the cleanups that used to
404 silently are how #227 went unnoticed.

Run it with:

```
pip install -r requirements-dev.txt
playwright install chromium   # once, for tests/ui
pytest
ruff check .
```

`requirements-dev.txt` (pytest, httpx2 for FastAPI's `TestClient`, esprima,
playwright) is separate from `requirements.txt` on purpose — it's
dev-time-only and must never become a runtime dependency the airgapped
target machine needs.
Every test gets its own `tmp_path`-backed case file and a monkeypatched
`workspace.WORKSPACE_DIR` (see `tests/conftest.py`'s autouse
`isolate_workspace` fixture) — nothing in the suite touches the repo's real
`case.db`, `sample.csv`, or `workspace/`.

What each test file covers, and why the load-bearing tests in them are
the ones they are, is in [docs/notes/testing.md](docs/notes/testing.md),
with the traps that bite when working on the suite itself.

A UI test earns its place by pinning something that *actually broke*, in the
terms it broke in — assert the symptom (a filter cell wider than its header,
a header label whose `scrollWidth` exceeds its `clientWidth`), not the fix,
so it fails again if the fix is refactored away or re-broken from a different
direction. Keep them deterministic: a flaky required check is worse than no
check, because it teaches everyone to re-run until green.

For manual/perf testing outside the suite, generate fixtures rather than
committing large CSVs:

```python
# 1.2M rows ≈ 169 MB; imports in ~8s, trigram FTS build ~30s (backgrounded —
# ingest itself still returns in ~8s; see docs/notes/ingest.md)
```

Smoke path that exercised everything during the first build: ingest → build a
filtered+sorted view → fetch a page 150k rows deep → FTS search → tag rows →
tag a whole view → export session → export CSV → run a SQL query.

## Performance

`bench/` is a separate suite from `tests/` — `pytest` stays a correctness
run measured in seconds (`pytest.ini`'s `testpaths` only covers `tests/`),
and a perf run needs minutes and a fixture two orders of magnitude bigger.
Full docs in `bench/README.md`; the short version:

```
python3 -m bench --vs-ref HEAD --only-changed   # did my change cost anything?
python3 -m bench --size quick                   # ~2 min sanity run
python3 -m bench --save-baseline                # record; later runs diff against it
```

Stdlib only, same rule `requirements-dev.txt` follows — no pytest-benchmark,
nothing new to install. Points worth knowing before editing it:

- **`--vs-ref` cannot cross the winnow/ package move.** It checks out the
  ref as a worktree and drops today's `bench/` into it, so benchmarking
  against a revision from before the move fails on import: today's bench
  does `from winnow import store`, and that revision has `store.py` at the
  top level. Inherent to comparing two layouts; compare against a
  post-move ref, or check out the old ref and run its own `bench/`.
- **`--vs-ref` copies today's `bench/` into the worktree it checks out.**
  Only `store.py`/`server.py`/`workspace.py` come from the ref. Comparing
  HEAD's benchmarks against whatever benchmarks existed at the ref would be
  comparing two workloads and calling the difference a regression.
- **A result is only called a regression if it clears 7%, 0.5ms *and* 2x the
  larger run's stdev.** All three, deliberately conservative — two
  back-to-back runs of identical code flag nothing, which is the property
  that makes the output worth reading. Verified by injecting a `sleep` into
  `fetch_rows`: every paging benchmark flagged, a real +22% on a 176µs
  `get_source` correctly suppressed by the absolute floor.
- **Several benchmarks are only meaningful as a pair**, where the *gap* is
  the measurement: `paging/fetch_rows.head` vs `.deep` (invariant #2 —
  depth must not matter), `search/contains.*_fts` vs `.*_fallback` (what
  the trigram index buys), `search/contains.rare_fts` vs `.common_fts`
  (`detail=none` makes query time scale with result count, so those two can
  be traded against each other), `views/filter.equals_indexed` vs
  `.equals_unindexed`, `grouping/summary.covers_source` vs `.via_view_join`,
  `api/rows.page` vs `paging/fetch_rows.head` (serialisation cost alone).
  Don't delete one half.
- **`footprint/` measures bytes, not time**, and is compared the same way.
  It's in the suite because the index-shape decisions documented above are
  recorded as sizes ("892MB → 143MB", "~1.6x their source CSVs") — a change
  that buys query speed by tripling the index is a regression every timing
  in the suite would miss.
- **The fixture store has background FTS/column-index builds disabled**
  (`fixtures._quiet_background`) after setup. Fire-and-forget threads are
  right in the app and wrong here: the LIKE-fallback benchmarks would build
  the very index they exist to measure the absence of, and anything running
  alongside a build is timed against a busy core. `fixtures.ensure_column_index`
  is how a benchmark asks for one on purpose.
- Generated input files are cached in `bench/.cache` (pure data, independent
  of `store.py` — safe to reuse across code changes and across `--vs-ref`
  worktrees); the **case file is always rebuilt**, since building it is what
  the ingest benchmarks measure. Both `bench/.cache/` and `bench/baselines/`
  are gitignored — a baseline from another machine is worse than none.
- `tests/test_bench_harness.py` covers the harness itself (hook exclusion,
  the significance rules, fixture determinism, an end-to-end run on 400 rows)
  and runs in the normal `pytest` sweep, so the perf suite can't rot into
  reporting "no change" forever without anyone noticing.

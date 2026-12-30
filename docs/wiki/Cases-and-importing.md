# Cases and importing

A case is one investigation: a single file holding a copy of every row you
import and everything you do with them — tags, notes, dashboards. This page
covers the home screen where cases live, what a case file is, and every way
to get evidence into one. Importing never changes the evidence file; Winnow
reads it and copies the rows into the case.

## The home screen

The home screen is what Winnow shows when no case is open. **⚙ Settings**
and **⏻ Shut down** sit beside the Winnow wordmark at the top. Below them
is this machine's list of cases, in the same frame as the Tables manager:
sections down the left, the chosen one on the right. Along the bottom are
**Open existing case file…**, **Quick look at files…** and **+ New case**.

| Section | What it lists |
| --- | --- |
| **Recent** | Cases opened in the last 30 days, and cases never opened yet, most recently opened first. Each row shows its group as a badge. |
| **All cases** | Every case, under a heading for each group with its case count, total rows and when it was last opened. Its side entry says how many case files are missing. |
| *each group* | That group's cases, under the group's folders (see [Group folders](#group-folders)). Groups are listed by when one of their cases was last opened. |
| **No group** | Cases with no group (shown once there is at least one group). |

Each row is one case: its name, with its notes (or *file not found*)
beside it, then **Tables**, **Rows**, **Tagged** (rows with at least one
tag) and **Opened** (*37 min ago*, *yesterday*, *3 days ago*, *Sep 5*).
Hover over the name for the case file's path, and over the opened time
for the exact time. Click a column heading to sort by it. Click a row to
open the case; with the keyboard, ↓ from the filter box walks the names
and Enter opens one.

**Filter cases, groups and notes…** filters the section you are in. When
the case you are after is in another section (an older case, while you
are in Recent), a button under the list says how many more match and
takes you to **All cases**. Escape clears the filter. A case whose file
has gone missing shows ⚠ and *file not found*, and can't be opened until
you fix or forget it.

Inside a case, the brand button at the top left shows the case's name and
takes you back here, to the section you were on. The case stays open in
the server until you open another one.

### Creating and opening cases

**+ New case** opens a dialog with the profiles down the left and the case
on the right. Give it a **Name**, an optional **Group** (an
engagement name, say; it gets its own section on the home screen) and a
**Case file path**. Clicking in **Group**, or its **▾**, lists the groups
your cases already use; typing narrows the list, ↓ and Enter or a click
take one, and Escape closes the list without closing the dialog. A name
that isn't in the list starts a new group. The path is filled in
from the name — `ACME Breach` becomes
`<cases folder>/acme-breach.db-winnow` — until you edit it; **Browse…**
picks another folder and **New folder…** makes one. Picking a group that
has a folder moves the path into the group's first folder, and the line
under the path says so (see [Group folders](#group-folders)).

The list on the left is the profile the case starts with. **None** (chosen
to begin with) keeps this machine's plugins and adds no boards. Below it
are the shipped profiles, such as **KAPE triage**, then **Your profiles**,
each with what it carries under its name (*1 plugin · 10 widgets · 5
IOCs*). Choosing one shows its description and the case variables it asks
for, required ones marked `*`. What you have typed stays put when you
choose another profile, or go to **Browse…** and back. A profile turns its
own plugins on for the case and every other plugin off; see
[Dashboards](Dashboards.md#profiles) for what a profile holds.

**Create case**, or Enter in the **Name**, **Case file path** or a
variable's box, writes the file, opens the case and applies the profile. A
required variable left empty is outlined and the case isn't created.

### Group folders

Each case group has a folder, usually the engagement's folder, with the
case files at the top and the evidence under it, and can have more: a
share the evidence sits on, a triage folder. They are used in two places:

- **+ New case.** Picking the group in **Group** moves **Case file path**
  into the group's first folder (`ACME DC01` in ACME becomes
  `<ACME's folder>/acme-dc01.db-winnow`). The line under the path says
  which folder it is and offers the group's others, by name, to switch
  to. If you **Browse…** somewhere else or type a path, yours stays, and
  the line offers the group's folders to put it back, and **Add this
  folder to** *group* to make yours one of them. Leaving the group puts
  the cases folder back.
- **Importing.** For every case in the group, the folder browser (Import →
  **Add from this machine…**, and **Browse…** in **Import a folder**) lists
  the group's folders at the top under **Pinned**, marked *group*, and
  opens in the first one until you have used another folder. They have no
  ✕: the group pinned them, not you.

The first folder comes from the group's first case: the folder it is saved
in, taken when it is created in the group or moved into it. Creating a
case in a new group says *this folder becomes its folder* under the path.
It stays put after that: later cases saved elsewhere, or the first case
leaving the group, don't move it. A group from before group folders takes
its oldest case's folder.

The group's own section on the home screen lists its folders at the top,
under **Group folder** (or **Group folders**), with the case that set the
first one beside it:

| Button | What it does |
| --- | --- |
| **Add folder…** | Picks another folder for the group in the folder browser. It is added at the end. |
| **Start new cases here** | Makes that folder the first, where **+ New case** files the group's cases. The first one is marked *New cases start here*. Shown once the group has two folders. |
| **Remove** | The group stops using the folder. Nothing on disk changes. With every folder removed, the next case created in the group, or moved into it, gives it its folder again. |

The folders are kept on this machine (the `workspace/` folder), like the
list of cases and their groups, not in the case files.

**Open existing case file…** takes a path (typed, or **Browse…**) and adds
the case to this machine's list as it opens it — for a case someone handed
you, or one you removed from the list. Older cases saved as `.db` open the
same way. A file that is not a Winnow case, such as a browser `History`
database, is refused; open a case and import it instead. A path with no
file at it is refused too (*No case file at …*) rather than creating an
empty case there; **+ New case** makes new cases.

A large case can take a few seconds to open. If you go back to the home
screen in the meantime, Winnow stays there: the case finishes opening out
of sight and appears when you click it again. Clicking a different case
instead opens that one as soon as the first has finished, so the case you
clicked last is the one you end up in.

Each row's **⋯** button, or right-clicking the row, opens its menu:

| Menu item | What it does |
| --- | --- |
| **Open** | Opens the case. |
| **Edit name, group and notes…** | Changes the name, group and notes on this machine's list. **Group** offers the groups already in use, as in **+ New case**. The file keeps its name on disk. |
| **Copy case file path** | Copies the full path of the case file. |
| **Remove from list…** | Forgets the case on this machine; the file is left untouched. |
| **Delete case file…** | Permanently deletes the case file and everything in it. Going back to the case list leaves the last case open, so deleting that one closes it first; the confirmation says so. Refused for a case open in another Winnow. |

### The cases folder

On first run Winnow asks where to keep case files. **Choose a folder…**
picks one; **Use the default** uses the `cases` folder inside the Winnow
folder, beside `server.py` and the launchers, wherever Winnow is started
from; the prompt shows its full path. New cases are proposed
there and quick looks go in its `quicklook` subfolder. No setting changes it
later; the `WINNOW_CASES_DIR` environment variable overrides it. See
[Installation](Installation.md) for where everything else lives.

## Case files

A case file ends in `.db-winnow` and is an ordinary SQLite database. It
holds a copy of every imported row and its search index; tags, row notes
and the Notes page; merges, derived columns and table folders;
the watchlist, dashboards, SQL tabs and sessions; and the case's own
settings, such as which plugins are on for it. Saved filters, header-set
names, folder-import profiles, analysis profiles, the case list and your
appearance and keyboard settings stay on the machine instead.

Because the case holds its own copy of the data, it grows with every import.
Removing a table does not shrink it; **Case ▾ → Compact case file…** does. On
a large case that takes several minutes, the app is unresponsive meanwhile,
and it needs as much free disk space as the case file uses.

**The evidence is never modified.** Files are opened read-only and their
rows copied. Nothing is written beside a SQLite database either: one with an
un-checkpointed `-wal` file is copied, with it, to a private temporary
folder and read there, so those rows are included. A gzipped file is
decompressed into a temporary folder and read from there too (see
[Gzipped single files](#gzipped-single-files)). The only import that
writes near the evidence is an archive, which expands into a new folder
beside itself (see [Archives](#archives)).

**One Winnow per case.** Opening a case another Winnow has open shows who
has it (user, host, since when, last seen) and asks: **Open anyway** or
**Don't open**. Two servers on one case don't see each other's tags, notes or
imports until they reload, and a long write in one starts failing the other.
On the command line the open is refused unless you pass `--force`. A Winnow
that crashed stops counting as a holder about two and a half minutes after
its last heartbeat.

**Keep case files on a local disk.** SQLite's locking does not work over a
network share (SMB, NFS) and the file can be corrupted there. Two analysts
work in separate case files and exchange session files — see
[Sessions and export](Sessions-and-export.md).

**Two cases at once means two Winnows.** A Winnow has one case open, and
every window on it shows that case. To work on a second case side by side,
start Winnow again: the second one takes the next free port (8778, 8779, …)
and opens its own window. Opening another case from **Home** switches every
window on that Winnow instead, and any other window on it says **This window
is out of date** and saves nothing more until it is reloaded.

### Checking a case for misplaced tags

Before this version, two Winnows on one computer could mix up their cases.
A second Winnow started while the first was running opened its window on
the first Winnow's case. And a window left showing one case after another
window opened a different one went on saving: its tags, notes and imports
went into the case that was open then, onto the rows at the same row
numbers. If an analyst did either, check the cases they had open then.

Winnow keeps no record of which window made a tag, so it cannot pick the
misplaced ones out for you. What can:

- **A session saved before the mix-up.** In **Case ▾ → Sessions…**, click
  that session's name to compare it (**From · A**) with **Current work
  (live)** (**To · B**). **B only** counts every row tagged since, and
  clicking the count opens those rows. Untag the ones that don't belong, or
  **Load…** the session from its **⋯** menu to put the whole case back as it was then
  (save the current work first if some of the later tags are real; see
  [Sessions and export](Sessions-and-export.md#comparing-two-sessions)).
- **Tags you know you applied then.** Filter the case by those tags and
  check each tagged row is one you meant. A misplaced tag sits on the row
  with the same **Line** number (the row number in the gutter) as the row
  it was meant for in the other case, usually in the table imported in the
  same order.
- **Tags, tables and notes that don't belong.** A tag name, an imported
  table or a note that belongs to the other case came from a window that
  was showing that case. Delete them here and add them to the right case.

## Quick-look cases

A quick look is a temporary case for looking at a file without filing it.
**Quick look at files…** on the home screen makes one and opens the Import
window to add files to it. Dropping files anywhere on the home screen
except a case row makes one too (dropping them on a case's row imports them
into that case), and so does opening a file through an OS file association
(Windows and Linux;
**Settings → File associations**, see
[Settings and shortcuts](Settings-and-shortcuts.md)).

An associated file imports with no questions: every readable table of a
SQLite database, with likely Chrome timestamps converted, and every sheet of
a workbook that has data. Files opened together share one quick look. A
Winnow on the home screen with no case open takes the file; otherwise a new
Winnow starts in its own window, so a case you have open is never switched
under you. Double-clicking a `.db-winnow` file opens that case.

A quick look never appears in the case list. Its banner reads *Quick look —
this case is temporary and isn't saved anywhere yet.*:

| Button | What it does |
| --- | --- |
| **Save as a case…** | Opens the same dialog as **+ New case** (profiles down the left; **Name**, **Group** and **Case file path** on the right), titled *Save as a case*. **None** keeps the quick look's plugins and boards as they are. **Save case** moves the quick look's file to that path, lists it on the home screen and applies the profile. The path starts in the cases folder. Refused while an import is running, and while a download or a search started before your latest changes is still reading the case: save again when it finishes. |
| **Add tables to an existing case…** | Copies every table, with its tags and notes, into a case you pick. The dialog lists your cases the way the home screen does (**Recent**, **All cases** and your groups down the left); click one, then **Copy N tables into** *case*. Double-clicking a case copies straight away. |
| **Discard…** | Deletes the quick look. |

The brand button asks the same question before leaving, since there is no
way back from the home screen. At startup Winnow deletes quick looks older
than seven days that are not open and hold no tags, notes or other work.

## Ways to import

| Where | What happens |
| --- | --- |
| **Case ▾ → Import…**, or **Import files…** in an empty case | Opens the Import window. |
| Drag files onto an open case | Queues them in the Import window. |
| Drag files onto a case row on the home screen | Opens that case and queues them there. |
| Drag files onto the rest of the home screen | Makes a [quick look](#quick-look-cases) and queues them there. |
| **Paste a list of paths…** in the Import window | Queues every file the list names, one full path per line (see [A list of paths](#a-list-of-paths)). |
| **Import a whole folder…** in the Import window | [Folder import](#folders-and-kape-output). |
| Double-click a file with an association | A quick look, imported straight away. |
| `--open` on the command line | Imports delimited files at startup. |
| **Import files…** on a format in **Settings → Plugins** | Forces files through that plugin's parser. See [Plugins](Plugins.md). |

Drag-and-drop takes files; for a folder use **Import a whole folder…**. If
the pointer turns into a no-entry sign instead, see
[Troubleshooting](Troubleshooting.md#dragging-a-file-in-shows-a-no-entry-cursor).

### The Import window

The Import window is a queue in two panes, like **Import a folder** and the
Tables manager: the queued files down the left, the chosen file's settings
and preview on the right, and the buttons along the foot. Add any mix of
files, set the ones that need it, then **Import N files**. The window closes
and the imports run in the background while you work (see
[Import jobs](#import-jobs)).

- **Add from this machine…** browses the disk Winnow runs on and imports in
  place, with no copy — the fast route for big files. Type a path or click
  down to it; **Filter this folder…** narrows a big folder, and the
  **Name**, **Modified** and **Size** headings sort it (click one again to
  turn it round). Down the left are places to start from: **Home**, the
  **Cases folder**, **This case’s folder** and the folder you **Last used**,
  with ☆ to pin any folder you keep going back to. A case in a group also
  has its [group's folders](#group-folders) pinned at the top, and the
  browser opens in the first. Tick the files, then
  **Add N files**. It only works when the browser runs on the same machine
  as Winnow.
- **Paste a list of paths…** adds many files at once by their full paths,
  one per line, read in place the same way (see
  [A list of paths](#a-list-of-paths)).
- **Upload from browser…** is the browser's own picker. The file is copied
  to the server's temporary folder first, which needs the space and takes
  longer; a file over 1 GB gets a reminder to add it by path.
- **Import a whole folder…** is [folder import](#folders-and-kape-output).

Under each file's name the list says how it will be read: *Delimited ·
auto-detect*, *JSON · nested kept as JSON*, *SQLite · 2 tables*, *Text · one
line per row* and so on. **Filter queued files…** narrows a long queue, and
**✕** takes a file off it. Under the list, **Table folder** is the sidebar
folder every queued file's tables go in (see
[Choosing a table folder](#choosing-a-table-folder)). The chosen file's pane,
from the top:

| Part | What it holds |
| --- | --- |
| **File** | Its name, the folder it is in, its size, *gzip* for a [gzipped single file](#gzipped-single-files), and *read in place* (added from this machine) or *uploaded when it imports*. |
| **Read as** | Only for a file that can be read more than one way: **Delimited**, **One line per row**, **Multi-line log**, **Key=value** or **Body file** for delimited and other text; **Multi-line log**, **Delimited** or **One line per row** for a [multi-line log](#multi-line-logs-and-stack-traces); **JSON** or **One line per row**; **IIS log**, **Delimited** or **One line per row**; **Key=value**, **Delimited** or **One line per row** for a [key=value log](#fortigate-and-other-fortinet-logs); **Login records** or **One line per row** for [Linux login records](#linux-login-records-wtmp-btmp-utmp); **Body file**, **Delimited** or **One line per row** for a [body file](#body-files-tsk-and-mactime); **Secure log**, **Delimited** or **One line per row** for a [secure log or auth.log](#linux-secure-logs-and-authlog); a plugin's format or **One line per row** for an uploaded file a plugin claims, with **Secure log** between them when it is named like one. Delimited and other text can also be read as a **Secure log**, and a text file a plugin claims as a **Multi-line log**. A [gzipped single file](#gzipped-single-files) adds **Archive**, for a tarball whose name doesn't say so. |
| Settings | The reader's own: **Delimiter** (with **Custom** for one you type) and **Header**, JSON's **Nested objects**, an IIS log's **Format**, a secure log's **Year**, a multi-line log's **Entries start with** (and **Year** or **Dates**, when its timestamps leave them open), a plugin format's options. A file read one line per row has **Split each line on a delimiter…**. Plaso files, login records, body files, key=value logs and archives have none. |
| **Preview** | The first 50 rows as they will import, a type picker in each column's heading where the type can be set, and a line under it saying what was detected. A SQLite file or workbook lists its **Tables** or **Sheets** here instead, to tick. |

A setting is kept as you change it, and choosing another file keeps it, so
there is nothing to confirm; a file whose pane you never open imports with
the detected settings. A SQLite file or workbook can't import until its
tables or sheets are ticked: the list says *SQLite · pick tables* in the
accent colour until then, and **Import N files** takes you to it.

An uploaded file previews from its first 1 MB, which is more than the
preview reads. JSON, SQLite and Excel previews need the whole file, so over
32 MB the pane asks first with **Load preview (uploads …)**. A SQLite file's
tables or a workbook's sheets are read once: choosing the file again shows
the same list without sending it again. A file added from this machine
previews in place at any size.

### A list of paths

**Paste a list of paths…** in the Import window is for files that are not
all in one folder, or are only some of what is in it: paste or type one full
path per line. The files go in the queue like any others, read in place, so
each can still be previewed and set up before **Import N files**.

A line can be written the way other programs write it. Quotes around the
path are taken off, so what File Explorer's **Copy as path** gives you for a
selection pastes as it is; `~` is your home folder; blank lines are skipped;
and a file listed twice is added once.

Under the list, Winnow shows what each line names as you edit it. Lines it
can't add come first, in red, with the line number and the reason:

| Reason | What to do |
| --- | --- |
| *no file there* | Nothing is at that path: a typo, a file that was moved, or a drive that isn't connected. |
| *a folder, not a file* | List the files in it, or use **Import a whole folder…**. |
| *not a full path* | Start it from the drive or the root (`C:\Triage\…`, `\\server\share\…`, `/mnt/…`). A bare file name doesn't say which folder to look in. |
| *no permission to read it* | The account Winnow runs as can't open the file. |
| *not a regular file* | A pipe, socket or device from a Linux image, which holds nothing to import. |

**Add N files** queues the files it found and takes you back to the Import
window. The lines that couldn't be added stay in **Paste a list of paths…**,
to fix and add. A list can name up to 5,000 files. Like **Add from this
machine…**, it only works when the browser runs on the same machine as
Winnow.

### Choosing a table folder

Imported tables go at the top of the sidebar's **All tables** list unless you
choose a [folder](Working-with-tables.md#folders) for them. **Table folder**
is under the queue in the Import window and under **Folder** in **Import a
folder**:

- **No folder (top level)**, the default, files nothing.
- A folder from the sidebar, listed by its path (`WS01 / EventLogs`), files
  every table the import makes in it: each file's table, every table picked
  from a SQLite file and every sheet picked from a workbook.
- **New folder…** asks for a name, makes the folder at the top level of the
  sidebar and chooses it. The folder is made when you click **Create**, not
  when the import starts, so it stays if you then close the window without
  importing; delete it from the sidebar if you don't want it. In **Import a
  folder** the name starts as the scanned folder's name.

The choice is for one import. The Import window goes back to **No folder
(top level)** once **Import N files** starts, and **Import a whole folder…**
and an archive's expansion carry the choice into **Import a folder**. Tables
filed this way still open as tabs, as other imports do, and a folder you had
collapsed opens so you can see them.

If the folder is deleted before you click import (from the sidebar or
another window), nothing is imported: a message says *That table folder has
been deleted. Choose another, or none.*, the queue stays as it was and the
choice goes back to **No folder (top level)**. If it is deleted while the
import runs, the tables go at the top level instead and the log says so. If
the import is cancelled or fails part way through a SQLite file or workbook,
the tables it finished are still filed in the folder.

A file headed for the raw-text reader that looks binary (a NUL in its first
8 KB; a UTF-16 byte-order mark is exempt) is dropped from the queue with
*Skipped N binary files (not text)*, so an `.exe` or `.evtx` picked by
mistake is never uploaded. Added by path, it fails when its import starts.
The one exception is a binary file that holds
[Linux login records](#linux-login-records-wtmp-btmp-utmp) under another
name, which is queued as login records instead.

### From the command line

```bash
python server.py --case acme.db-winnow --open Security.csv System.csv
```

`--case` opens the case, creating it if it doesn't exist and adding it to the
home screen. `--open` imports each file before the window opens and prints
row counts and warnings to the terminal; without `--case` it creates
`case.db-winnow` in the current folder. `--open` reads every file as
delimited text, whatever its extension — use the Import window for JSON,
SQLite, Excel, Plaso and the rest. Other options are in
[Installation](Installation.md).

`--folder` puts the `--open` tables in a
[table folder](#choosing-a-table-folder), by name:

```bash
python server.py --case acme.db-winnow --open Security.csv System.csv --folder WS01/EventLogs
```

A folder the case already has is used (the name's case doesn't matter);
otherwise it is made. A `/` nests, so `WS01/EventLogs` is an `EventLogs`
folder inside `WS01`.

## Supported formats

| File | Extensions | You get |
| --- | --- | --- |
| [Delimited text](#csv-tsv-and-other-delimited-text) | `.csv` `.tsv` `.tab` `.psv` `.txt` | One table, columns from the header row. |
| [JSON](#json-and-json-lines) | `.json` `.jsonl` `.ndjson` | One table, one row per record. |
| [SQLite](#sqlite-databases) | `.db` `.sqlite` `.sqlite3` | One table per table you pick. |
| [Excel](#excel-workbooks) | `.xlsx` `.xlsm` | One table per sheet you pick. |
| [Plaso](#plaso-storage-files) | `.plaso` | One timeline table. |
| [IIS web server logs](#iis-web-server-logs) | named `u_ex…`, `ex…`, `nc…`, `in….log` | One table, columns from the log's own `#Fields:` lines. |
| [FortiGate and other key=value logs](#fortigate-and-other-fortinet-logs) | `.log`, `.txt`, no extension…, recognised by the first line | One table, a column per key. |
| [Linux login records](#linux-login-records-wtmp-btmp-utmp) | named `wtmp`, `btmp`, `utmp`, `wtmp.1`, `btmp-20240501`…, or recognized by their records | One table, a row per login record. |
| [Body files (TSK and mactime)](#body-files-tsk-and-mactime) | named `bodyfile`, `bodyfile.txt`, `*.body`, or recognized by the first line | One table, a row per file, its four times in UTC. |
| [Linux secure logs and auth.log](#linux-secure-logs-and-authlog) | named `secure`, `auth.log`, `secure-20240505`, `auth.log.1`… | One table, a row per line, with the event, user, source IP and command read out. |
| [Gzipped single files](#gzipped-single-files) | `.gz` over any of the above: `events.json.gz`, `auth.log.1.gz` | Whatever the file inside it gives. |
| [Archives](#archives) | `.zip` `.tar` `.tgz`/`.tar.gz` `.tbz2` `.txz` `.bz2` `.xz` | A folder, then folder import. |
| [Multi-line logs](#multi-line-logs-and-stack-traces) | `.log`, `.out`, `.txt`, `.1`, no extension…, recognized by their timestamps | One table, a row per entry, with the stack trace or other lines under it in `Details`. |
| [Any other text](#plain-text-and-log-files) | `.log`, `.1`, no extension… | One row per line. |
| [Plugin formats](#plugin-formats) | raw `$MFT` and `$J`, ESXi and UAC logs | Whatever the plugin parses. |

Legacy Excel `.xls` and binary formats such as `.evtx` are refused as
binary. Run EVTX through EvtxECmd first; save an `.xls` as `.xlsx` in Excel.

Every column is stored as text. Winnow guesses a type for each from its
first 500 rows — text, number or datetime: number columns sort numerically,
datetime columns sort chronologically and are the ones the Timeframe
filter, Histogram and Timeline use. A column is recognized as datetime when
its values look like `2024-01-05 13:22:01`, `1/5/2024 1:22:01 PM`,
`05-01-2024 13:22:01` or `Jan 5 2024 13:22:01`. Slashes are read month first
and dashes day first, so `05-01-2024` is the 5th of January. A column of
month-first dates written with dashes (`12-25-2024`) is left as text rather
than misread, unless nearly every day in it is 12 or lower. A column of numbers stays a number column when some
of its cells say `-`, `N/A` or `null` instead, and one that is empty for
all of the first 500 rows (a byte count only later lines of a firewall or
web log carry) is typed from rows further into the file
([Numbers, dates and text](Filtering-and-searching.md#numbers-dates-and-text)
has the details). The type is fixed at import (the delimited-text, IIS and
key=value previews can change it: set a column's type in its heading, and
the columns you leave alone keep the import's own guess); to get a real
datetime out of an epoch or other encoded value, add a
[derived column](Derived-columns.md).

### CSV, TSV and other delimited text

**Delimiter.** The extension is believed first — `.csv` comma, `.tsv` and
`.tab` tab, `.psv` pipe — if the file agrees. For a tab that means the tab
splits at least half of the first 20 rows, so short rows, a title line or a
cell running over several lines don't put a `.tsv` off; a `.tsv` with no
tab in it is sniffed instead. For the others it means that character on
every sampled line, the same number of times on at least 90% of them.
Otherwise, and for `.txt` and extensionless files, the content is sniffed:
tab first, if it is on every sampled line, then comma, semicolon or pipe.
The line under the file's preview says what was found
(*Comma-delimited (detected) · 12 columns · first 50 rows*), and
**Delimiter** overrides it (**Auto-detect**, **Comma**, **Tab**,
**Semicolon**, **Pipe**, **Space**, **Custom**). **Read as** → **One line per row** reads the file as
[raw text](#plain-text-and-log-files) instead. KAPE writes some delimited
output as `.txt`, so `.txt` comes here by default; a `.txt` log wants
**One line per row**, unless it is a
[key=value log](#fortigate-and-other-fortinet-logs) or a
[body file](#body-files-tsk-and-mactime), which are recognized by their first
line, or a [multi-line log](#multi-line-logs-and-stack-traces), which is
recognized by its timestamps.

**Custom delimiter.** **Custom** splits on whatever you type in the box beside
it: a caret, two colons, a pipe with a space on each side, a dash with a space
on each side. Below, `␣` stands for a space, as it does in the Import window:
the line under the preview shows spaces as `␣` and tabs as `⇥`, because
`␣|␣` and `|` look alike in a box. The box starts with what the file is split
on now, so a detected pipe becomes `␣|␣` by typing a space on each side, and
it keeps what you typed if you try a preset and come back.

- **One character** splits the way the presets do: a field in double quotes is
  one field, delimiters and all. That is what makes **Space** work on a web
  access log, where `"GET /index.html HTTP/1.1"` stays in one column.
- **More than one character** splits each line exactly where the text appears
  (*Split on ␣|␣ as written, quotes not special*). A double quote is an
  ordinary character, so a stray one in a log line can't run into the lines
  after it. A line with more fields than the first keeps the rest in its last
  column, delimiters included, rather than losing them: split on `␣|␣` under a
  three-field first line, `08:14:11␣|␣WARN␣|␣failed␣|␣attempt 2` has
  `failed␣|␣attempt 2` as its last field. A line with fewer fields is padded
  with empty cells, as in any delimited file.

A delimiter can't be empty, hold a line break or a NUL character, or be a
double quote on its own (that marks quoted fields); the preview says so in
red, and the file can't import with it.

**Header.** **First row is headers** is on by default, and the first
non-blank line is the header. Off, columns are named `col_1`, `col_2`… and
the first line is data. A blank header becomes `col_N`, a repeated one gets
`_1`, `_2`, and `rid`, `rank` or `rowid` get `_1` because those names are
taken. Each column's heading in the preview has a text / number / datetime
picker, and what you pick is kept as you pick it.

**Encodings.** Winnow decides from the first 1 MB:

| File | Read as |
| --- | --- |
| UTF-8, with or without a byte-order mark | UTF-8. |
| UTF-16 with a byte-order mark (Windows PowerShell 5.1's `Out-File` and `>`) | UTF-16. |
| Not UTF-8 and holding no UTF-8 at all (Excel "CSV" on Windows, older tools) | Windows-1252, said in the preview, the finished toast and the table's hover text. |
| UTF-8 with a few bad bytes | UTF-8; each bad byte is read as its Windows-1252 character rather than lost, and counted. |

UTF-16 without a byte-order mark is not detected; save it as UTF-8 first.

**Ragged rows.** The header sets the width. Short rows are padded with
blanks; long rows are cut to fit and their extra fields lost. No row is
dropped, and the toast counts them (*N ragged rows padded/trimmed*). If the
header itself is short, every longer row is trimmed to it — that count is
the only sign.

**Stray quotes.** An unbalanced `"` folds the following lines into one field
until the next quote, and those rows vanish without an error. Rows that
swallowed ten or more lines are counted: *N rows with very long multi-line
fields — check for a stray quote if the row count looks low*. Properly
quoted multi-line fields, such as EVTX XML payloads, stay under that.

**Large fields and bad lines.** One field can hold up to 64 Mi (67,108,864)
characters, so script blocks and base64 blobs import whole. A field past
that, or any line the reader can't parse, stops the import with an error
naming the line, and the rows before it are kept: *Line 1,010,002: … —
import stopped there; the 1,010,000 rows before it were kept*. If no row was
read, no table is left behind.

### JSON and JSON Lines

`.jsonl` and `.ndjson` hold one JSON value per line and stream. A `.json`
file is one document — an array of records, a single object (one row), or a
bare value — and is loaded whole, so memory grows with its size. A value
that isn't an object lands in a column called `value`. The import reads the
file twice, once to find every column, so it is slower than a CSV of the
same size.

Plenty of tools write JSON Lines under a `.json` name (Velociraptor, cloud
audit-log exports, `jq -c`), so a `.json` is read by what it holds, not its
name: when its first lines are each a whole JSON value, it imports as JSON
Lines, one row per line, and streams like a `.jsonl`. A document laid out
one record per line inside `[ ]` is still one document.

**Nested objects**, in the file's pane, chooses how nested objects become
columns:

| Option | `{"user": {"name": "a", "id": 1}, "tags": ["x"]}` becomes |
| --- | --- |
| **Keep as JSON** (default) | `user` = `{"name": "a", "id": 1}`, `tags` = `["x"]` |
| **Flatten** | `user.name` = `a`, `user.id` = `1`, `tags` = `["x"]` |
| **Flatten to depth** N | Objects unfolded N levels; anything deeper stays JSON text. |

Arrays are never split, at any depth — their length varies record to record
— so they stay as JSON text in one column. Columns appear in the order keys
were first seen, and a record without a key gets a blank cell. To lift a
field out of a JSON cell later, use [derived columns](Derived-columns.md).

- Numbers are kept as written: `1.10` stays `1.10`.
- Two values for one column — a repeated key, or a literal `"process.name"`
  beside a nested `process.name` — are both kept; the second becomes
  `process.name_1`, and the preview and toast count the records affected.
- Past 1,000 columns, the first 999 keys stay columns and the rest go, per
  record, into one `Other fields (JSON)` column.
- A broken line in JSON Lines, whatever the file is named, is skipped and
  counted (*N unreadable records skipped*); a truncated `.json` document
  fails the import.
- The preview reads the whole file, so an uploaded `.json` is uploaded in
  full just to preview it, and past 32 MB the pane asks first. Add big ones
  with **Add from this machine…**.

### SQLite databases

A SQLite file's pane lists every table with its row count where the preview
would be. Tick the ones you want (none are ticked at first; **All** and
**None** tick or clear the lot). Each becomes its own table, named
`<file name>.<table>` such as `History.urls`, and all of them import as one
job.

Chromium browsers store times as microseconds since 1601. A column whose
name contains `time`, `utc` or `date` and whose values look like that gets a
button under its table, after *Convert to dates:*, already pressed. Pressed
columns import as ISO 8601 UTC to the microsecond, as Chromium records them
(`2024-05-01T13:07:00.123456Z`), and a value that doesn't convert keeps its
number; unpress a button to keep the raw number throughout. Under the
default display format the column shows its fraction of a second too, as a
[converted timestamp](Derived-columns.md#timestamps) does.

The database is opened read-only (see [Case files](#case-files) for WAL
databases). BLOBs import as `<N bytes>`. Text that isn't valid UTF-8 gets
`�` in place of the bad bytes, and the toast counts the values. A table this
SQLite can't read, such as a virtual table whose module it lacks, is listed
with *can't be read: …* and can't be ticked; the others still import.

### Excel workbooks

A workbook's pane works the same way: tick sheets, and each becomes a table
(named `<file name>.<sheet>`). Its row counts are estimates from the sheet's
declared size; the import reads every row there is. `.xlsm` imports the same way, and macros never run.

- The header is the first non-empty row, so title rows above it are skipped.
  Data wider than the header lands in `col_N` columns.
- Date-formatted cells become text: `2024-05-01 13:07:00`, or `2024-05-01`
  at exactly midnight, or `13:07:00` for a time of day.
- Numbers lose float noise (`42`, not `42.0`); booleans read `TRUE` and
  `FALSE`.
- A formula imports as its last saved result — empty for a workbook written
  by a tool and never saved in Excel.
- Short rows are normal in Excel and pad silently. A row wider than every
  row before it adds `col_N` columns as it arrives, so no cell is cut, even
  in a workbook that doesn't declare its size.

Folder import skips SQLite files and workbooks, since which tables or sheets
to take is a choice per file.

### Plaso storage files

A `.plaso` file from log2timeline imports as one table, with no options and
no Plaso install. Old and new storage formats both work. The columns are
`Datetime`, `Timestamp desc`, `Data type`, `Parser`, `Source file`, `Host`,
`User` and `Attributes (JSON)`. `Datetime` is UTC to the microsecond and the
rows are in time order, so the unsorted table reads as a timeline.
Everything else an event carries is in `Attributes (JSON)`; pull fields out
with [derived columns](Derived-columns.md). An event that can't be decoded
still gets a row, with an error note in `Attributes (JSON)`.

### IIS web server logs

IIS names a site's logs after their format and how often they roll over, and
Winnow recognises them by that name, wherever they sit (usually
`inetpub\logs\LogFiles\W3SVC<n>\`). No other `.log` is read this way.

| Name | Format |
| --- | --- |
| `u_ex240501.log`, `ex240501.log` | W3C extended, one file a day. Hourly is `u_ex24050113.log`, monthly `u_ex2405.log`, weekly `u_ex240502.log` (the week of the month); `u_extend1.log` rolls over by size or never. |
| `u_nc240501.log`, `nc…`, `ncsa1.log` | NCSA common log format. |
| `u_in240501.log`, `in…`, `inetsv1.log` | IIS native format. |

`u_` means IIS wrote the file as UTF-8; without it the file is in the server's
code page, which reads as Windows-1252 and is said so.

**W3C columns come from the log itself.** Which fields a site logs is its own
setting, so each `#Fields:` line names the columns for the lines under it, and
the table has every field any of them names. IIS writes a new header whenever
the site restarts, and a changed setting changes the fields from that point
on: each line's values land under the field its own header names, and a field
its header doesn't have is blank on that line. The first column,
`Timestamp (UTC)`, joins `date` and `time` (always UTC in a W3C log) so the
Timeframe filter, Histogram and Timeline work straight away; `date` and `time`
stay too. Values are kept exactly as logged, including `-` for an empty field
and `+` for a space in `cs(User-Agent)`.

A line with more values than its header names, or one before any header,
keeps the extras in an `Unnamed values` column, which only appears when a file
needs it; a short line is padded. Both count as ragged rows in the import
toast.

**NCSA** lines become `Timestamp (UTC)` (the logged time with its offset
applied), `Remote host`, `Remote log name`, `User name`,
`Timestamp (as logged)`, `Request`, `Status` and `Bytes`. **IIS native** lines
become `Timestamp (local)` and the format's fifteen fields, `Client IP address`
to `Parameters`; native format logs the server's local time with no offset,
so that timestamp is not converted. In both, a line that isn't in the format
is kept whole in an `Unparsed line` column.

An IIS log's pane previews the first rows as they will import, from the
start of the file; for W3C the line under the preview says when a `#Fields:`
line further in can still add columns. **Format** picks **W3C extended**,
**NCSA common** or **IIS native**: the one the name says is picked, and the
other two are there for a log that was renamed or isn't what its name says.
**Read as** → **Delimited** or **One line per row** reads the file as any
other text file. Each column's type can be changed; a type set here sticks
to that column by name, so a column a later header adds keeps its detected
type.

A server that loses power mid-write leaves a run of zero bytes in its log,
and IIS carries on after them when it comes back. The text either side of the
gap imports as separate rows, and **Case ▾ → Log…** notes that the gap was
there. A log IIS is still writing can be imported in place: the lines it adds
during the import are left for next time.

Default-configured W3C tables, and NCSA and native ones, get a one-line
summary on the [Timeline](Timeline-search-and-watchlist.md): the URL, method,
status and client address.

### FortiGate and other Fortinet logs

A FortiGate writes its logs as `key=value` pairs, one event to a line:

```
date=2026-10-23 time=05:39:00 devname=Main-Firewall type=traffic srcip=192.168.1.50 srcintf="internal" dstip=8.8.8.8 dstport=53 action=accept
```

Downloaded from the GUI or collected by a syslog server, these files have no
name of their own, so Winnow recognises them by their **first line**: it
starts with `date=`, then `time=`, then another pair. A syslog `<189>` and a
syslog header before the pairs are fine, as are quoted dates and FortiOS's
comma-separated form (`set format csv`). Other Fortinet products' logs that
start the same way, such as FortiMail's, are read the same way. Only a file no
other reader claims by its name is looked at: a `.log`, a `.txt`, an
extensionless file. A `.csv` is always delimited and an IIS log is always an
IIS log. The queue says *Key=value log · a column per key* under its name.

**Every key is a column**, in the order keys first appear in the file. A
traffic line and an event line carry different keys, so the table has every
key any line has, and a key a line doesn't have is blank on that line. Keys
are matched whatever their case, and a key that appears twice in one line
gets a second column, `key_1`. Quotes come off a value: `msg="Admin login
successful"` is one value, and so is a quoted value holding spaces, commas or
`=`.

**`date` and `time` are joined into a timestamp**, the first column, so the
Timeframe filter, Histogram and Timeline work straight away; `date` and
`time` stay too. If every line carries a `tz` offset (FortiOS 6.2 and later
write `tz="+0100"`), the times are converted and the column is
`Timestamp (UTC)`. If any line doesn't, the column is `Timestamp (local)`:
the firewall's own clock, as logged, not converted. `eventtime`, an epoch
count, is kept as logged; a **Unix epoch** [derived column](Derived-columns.md)
turns it into a datetime.

Text before the first pair (a syslog header) is kept in a `Line prefix`
column, and words in a line that aren't pairs, or a line with no pairs at
all, in `Unparsed text`. Either appears only when a file needs it, and a line
that needed it counts as a ragged row in the import toast. A file with more
than 1,000 different keys keeps the rest of each line's pairs in an
`Other fields (JSON)` column.

The pane previews the first rows as they will import; the line under it
says when a key further into the file can still add columns. Each column's
type can be changed, and sticks to that column by name. **Read as** →
**Delimited** or **One line per row** reads the file as any other text file,
and **Read as** → **Key=value** reads any delimited or text file this way, for
a key=value log whose first line didn't say so. As with an IIS log, a run of
zero bytes from a power cut is a gap between rows, and a log still being
written imports in place.

### Linux login records (wtmp, btmp, utmp)

Linux keeps its login history in three binary files that share one format:

| File | Holds | Read on the host by |
| --- | --- | --- |
| `wtmp` (`/var/log/wtmp`) | Every login and logout, boot, shutdown, runlevel change and clock change. | `last` |
| `btmp` (`/var/log/btmp`) | Failed logins. | `lastb` |
| `utmp` (`/run/utmp`) | Who was logged in when it was copied. | `who` |

Winnow recognizes them by name: `wtmp`, `btmp` and `utmp`, the rotated copies
logrotate leaves (`wtmp.1`, `btmp-20240501`, `wtmp.1.old`), and a second copy
an archive expansion renamed (`wtmp (2)`). A gzipped rotation such as
`btmp.1.gz` is read as the file inside it (see
[Gzipped single files](#gzipped-single-files)). A copy saved under another name (`evidence.bin`) is recognized by
its records rather than skipped as binary. The queue says *Login records ·
wtmp* under its name. Newer distributions' `wtmp.db` (wtmpdb) is a SQLite
database, and imports as [one](#sqlite-databases).

**Every record is a row**, in file order, so row N is record N:

| Column | Holds |
| --- | --- |
| `Timestamp (UTC)` | When the record was written, to the microsecond. |
| `Type` | `USER_PROCESS` (a login), `DEAD_PROCESS` (a logout), `BOOT_TIME`, `RUN_LVL` (a runlevel change or shutdown), `LOGIN_PROCESS` (a login prompt; in btmp, a failed login, which is how sshd and `login` both write them), `INIT_PROCESS`, `NEW_TIME` and `OLD_TIME` (a clock change), `ACCOUNTING` or `EMPTY`. |
| `User` | The user name. In btmp, whatever was typed at the login prompt, which is sometimes a password typed there by mistake. |
| `Terminal` | `pts/0`, `tty1`, `ssh:notty`; `~` on boot and runlevel records. |
| `Host` | The remote host as logged; the kernel version on a boot record. |
| `IP address` | The remote address the record stores in binary, IPv4 or IPv6. |
| `PID`, `ID`, `Session` | The login's process ID, its terminal suffix or inittab ID, and its session ID. |
| `Exit status`, `Termination status` | How the process ended, where a record says. |
| `Offset` | Where the record starts in the file, in bytes, for finding it in a hex editor. |

Bytes in a user name that aren't UTF-8 are kept as `\xNN` escapes instead of
being replaced, since whoever tried to log in chose them. A time that can't
be a date is kept as its raw numbers. On the
[Timeline](Timeline-search-and-watchlist.md), a tagged record reads as its
type, then user, terminal and host: *USER_PROCESS root · pts/0 · from
203.0.113.9*.

**The record layout is read off the file.** A record is 384 bytes on x86,
x86-64, 32-bit ARM, RISC-V and ppc64le, and 400 bytes on 64-bit ARM and
s390x, in the byte order of the machine that wrote it. Read with the wrong
one, every record after the first is garbage. Winnow tries all four and keeps
the one under which the first records read as login records; the line under
the preview and the table's hover text say which. A crash can cut the last
record short: that partial record is left out, and the preview and the
import toast say how many bytes. An empty `btmp` imports as an empty table.

The pane previews the first 50 records, and there is nothing to set.
**Read as** → **One line per row** is for a file named `wtmp` that turns out
to be text, such as saved `last` output.

The [SQL pane](SQL-pane.md) answers the usual questions. Failed logins by
source, from a btmp table:

```sql
SELECT "IP address", "User", COUNT(*) AS tries,
       MIN("Timestamp (UTC)") AS first, MAX("Timestamp (UTC)") AS last
FROM src_3 GROUP BY 1, 2 ORDER BY tries DESC;
```

### Body files (TSK and mactime)

A body file lists a file system one entry to a line, with each file's
times. The Sleuth Kit's `fls -m` and `ils -m` write one, `mactime` reads one
to make a timeline, UAC collects one as
`bodyfile/bodyfile.txt`, MFTECmd writes one with `--body`, and Volatility's
timeliner and mftparser write one with `--output=body`. Every line has the
same eleven fields, separated by `|`:

```
MD5|name|inode|mode_as_string|UID|GID|size|atime|mtime|ctime|crtime
0|/etc/passwd|1835063|r/rrw-r--r--|0|0|2913|1714557598|1714473600|1714473700|1714000000
```

Winnow recognizes one by name: `bodyfile`, `bodyfile.txt` (UAC's name),
anything ending in `.body`, and a second copy an archive expansion renamed
(`bodyfile (2).txt`). Under any other name it is recognized by its **first
line**, as a [key=value log](#fortigate-and-other-fortinet-logs) is: a
`.txt`, a `.log` or an extensionless file whose first line is a body file
line is read as one. A file whose first line is a header line
(`MD5|name|inode|...|crtime`) is recognized by the line under it. A `.csv`
is always delimited. The queue says *Body file · a row per file* under its
name. You no longer need the **esxi_logs** plugin,
or `mactime`, to read the body file in a UAC collection.

**Every line is a row**, under the body file's own headers: TSK's names for
the eleven fields, in the order the file has them.

| Column | Holds |
| --- | --- |
| `MD5` | The file's MD5 when the tool computed one, else `0`. |
| `name` | The path, as the tool wrote it: `-> target` on a symlink, `(deleted)` on a deleted entry, `($FILE_NAME)` on an NTFS file name attribute. |
| `inode` | The inode, or NTFS's `entry-type-id` (`102345-48-2`). |
| `mode_as_string` | The permissions as written: `r/rrw-r--r--` from fls, `-rw-r--r--` from UAC. |
| `UID`, `GID` | The owner and group IDs. |
| `size` | In bytes. |
| `atime` | When it was last read, if the file system kept it (`noatime` and `relatime` mounts mostly don't). |
| `mtime` | When the file's content last changed. |
| `ctime` | When its inode changed (permissions, owner, a rename) on Linux; when its MFT entry changed on NTFS. |
| `crtime` | When it was created, where the file system records it (ext4, XFS, NTFS, APFS). |

Some tools write a header line above the first file. Its names are the
table's headers, so a tool that writes `md5|file|st_ino|...` keeps those
names, and the header line is not a row. A copy of it further down, where
body files were joined with `cat`, is skipped too.

The four times are converted from seconds since 1970, which is UTC by
definition, to the same `2024-05-01 09:59:58` form every other datetime
column uses. A fraction of a second (UAC's `find` writes ten digits) is kept
to the microsecond. A time of `0` means the file system didn't record it
(ext3 has no creation time) and is left empty, as `mactime` leaves it off
its timeline. A number too large or too small to be a date is kept as
written. `atime` is the first of them, so the table opens sorted by it, and
it is the one the Timeframe filter, the Histogram and the Timeline start
from. To work from `mtime` instead, click its header to sort by it, and
choose it as the Timeframe filter's **Column**, in the Histogram's list, or
as the Timeline's **Timestamp column**.

A file name can contain `|` on Linux, so the name is everything between
the first field and the last nine, and a pipe in a name doesn't shift the
columns after it. A line that isn't a body file line, such as an error fls
wrote into its output, is kept whole in an `Unparsed line` column, which
appears only when a file has such a line. The import toast counts them. The
older TSK 2.x layout (sixteen fields, no creation time) is not read: its
lines go to `Unparsed line` too, rather than landing one or two columns off.

The pane previews the first 50 rows, and there is nothing to set.
**Read as** → **Delimited** or **One line per row** reads the file as any
other text file, and **Read as** → **Body file** reads any delimited or text
file this way, for a body file whose first line didn't say so. On the
[Timeline](Timeline-search-and-watchlist.md), a tagged entry reads as its
name, then size, mode, UID and inode.

Files modified in the hour around an incident, from a body file table, in
the [SQL pane](SQL-pane.md):

```sql
SELECT mtime, name, size, UID
FROM src_4
WHERE mtime BETWEEN '2024-05-01 09:30:00' AND '2024-05-01 10:30:00'
ORDER BY 1;
```

### Linux secure logs and auth.log

Linux writes its authentication events to `/var/log/secure` on Red Hat,
CentOS, Rocky, Alma, Fedora and Amazon Linux, and to `/var/log/auth.log` on
Debian and Ubuntu. Both are syslog text, one line per event, from sshd,
sudo, su, PAM, systemd-logind, useradd and the rest:

```
Nov 19 10:43:56 web01 sshd[2211]: Accepted publickey for alice from 203.0.113.7 port 50122 ssh2
Nov 19 10:44:02 web01 sudo:    alice : TTY=pts/0 ; PWD=/home/alice ; USER=root ; COMMAND=/bin/bash
```

Winnow recognizes them by name: `secure` and `auth.log`, the rotated copies
logrotate leaves (`secure-20240505`, `secure.1`, `auth.log.1`), and a second
copy an archive expansion renamed (`secure (2)`, `auth (2).log`). A gzipped
rotation such as `auth.log.2.gz` is read as the file inside it (see
[Gzipped single files](#gzipped-single-files)). The queue says *Secure log · a row per line*
under its name. Any other text file, such as `messages` or a secure log
saved under another name, can be read as one with **Read as** →
**Secure log**.

**Every line is a row**, under the same columns whichever distribution
wrote it, so the secure logs of a whole estate can be
[merged](Working-with-tables.md#merging-tables) into one table:

| Column | Holds |
| --- | --- |
| `Timestamp` | When the line was logged, as a datetime (see below). |
| `Host` | The host name in the line. |
| `Process` | The program that logged it: `sshd`, `sudo`, `su`, `systemd-logind`, `useradd`… |
| `PID` | Its process ID, where the line has one. |
| `Event` | What happened, read out of the message (the table below). Empty for a message Winnow doesn't recognize. |
| `User` | The account the event is about: the one that logged in or failed to, ran sudo or su, or had a session opened. |
| `Source IP`, `Source port` | Where an SSH connection came from, as logged. With sshd's `UseDNS` on, that can be a host name. |
| `Auth method` | `password`, `publickey`, `keyboard-interactive/pam`… |
| `Target user` | The account the event acted on: the one sudo ran a command as, su switched to, or useradd made. |
| `TTY` | The terminal: `pts/0`, `ssh`, `tty1`. |
| `Command` | The command sudo ran, in full. |
| `Message` | Everything after the program's name, exactly as logged. Nothing is ever taken out of it. |
| `Timestamp (as logged)` | The line's stamp exactly as written. |

| Event | From |
| --- | --- |
| `SSH login`, `SSH login failed`, `SSH invalid user`, `SSH user not allowed`, `SSH too many failures` | sshd's `Accepted …`, `Failed …`, `Invalid user …`, `User … not allowed …`, `Too many authentication failures` and `maximum authentication attempts exceeded` lines. |
| `SSH connection`, `SSH connection closed`, `SSH disconnected`, `SSH no identification`, `SSH negotiation failed`, `SSH bad banner` | sshd's connection lines, including the scanners that never get as far as a login. |
| `SSH server started`, `SSH server stopped` | sshd starting and stopping. |
| `sudo command`, `sudo wrong password`, `sudo refused` | sudo. |
| `su`, `su failed` | su. |
| `Session opened`, `Session closed`, `Authentication failure`, `Unknown user`, `Password changed`, `Account locked` | PAM, for any program. |
| `New session`, `Session removed` | systemd-logind. |
| `Console login`, `Console login failed` | `login` on a local terminal. |
| `User created`, `User deleted`, `User changed`, `Group created`, `Group deleted`, `Group member added`, `Group member removed` | useradd, userdel, usermod, groupadd, groupdel, gpasswd and their kin. |

sshd's `message repeated 3 times: [ Failed password for root … ]` is read
as the line inside the brackets. These logs record text an attacker
chose (an SSH user name is whatever the other side sent), so each message
is read from sshd's own words at its end, and a user name made to look like
`from 10.0.0.1 port 22` can't move the address into `Source IP`.

**The year.** The traditional stamp, `Nov 19 10:43:56`, has no year and no
time zone: it is the host's local time, and Winnow keeps it as such. The
newer RFC 3339 stamp some Ubuntu and Debian releases write
(`2024-04-25T10:12:01.123456+00:00`) has both, and is converted to UTC. For
a traditional stamp, Winnow works the year out from the file's modified
date: the last line was written shortly before the file was last saved, so
it belongs to that year, or the year before when its date hasn't come round
yet in that year. Each place the dates go from December back to January,
the year goes up by one, so a log that runs over New Year has the right
year on both sides of it. The pane shows the result beside **Year**: *of
the first line · blank: 2025, from the file’s modified date (2026-01-05)*.
Type the year of the first line there to set it instead, for a file whose
modified date was lost when it was copied. A file added from this machine
keeps its own date; an uploaded file sends the date the browser sees, and
files inside an archive keep the dates the archive stored. A gzipped log
is dated by the date gzip stored for the log it compressed, which is what
logrotate leaves behind, or else by the `.gz`'s own. The year the
first line got is kept with the table, so reopening a saved session dates
every line the same way. The import toast says when the year came from the
file's date. A date that never happened, such as Feb 29 in a year without
one, leaves `Timestamp` empty; `Timestamp (as logged)` still has it.

A line with no syslog stamp at all is kept whole in `Message`, with the
other columns empty, and the import toast counts them. A file with no
syslog line in it is refused.

**With the esxi_logs plugin on**, a file named `secure` or `auth.log` goes
to the plugin, which reads it into the shared ESXi and Linux host layout
the **ESXi / UAC triage** board counts from. **Read as** → **Secure log**
reads it with Winnow's own reader instead.

On the [Timeline](Timeline-search-and-watchlist.md), a tagged line reads as
its event, then user, source IP, target user, command, process and host:
*SSH login failed  oracle · from 198.51.100.4 · via sshd · web01*.

Failed SSH logins by source, from a secure log table, in the
[SQL pane](SQL-pane.md):

```sql
SELECT "Source IP", COUNT(*) AS tries, COUNT(DISTINCT "User") AS users,
       MIN("Timestamp") AS first, MAX("Timestamp") AS last
FROM src_5
WHERE "Event" IN ('SSH login failed', 'SSH invalid user')
GROUP BY 1 ORDER BY tries DESC;
```

### Multi-line logs and stack traces

An application's error log often runs an entry over several lines: a line
with a timestamp, then the exception it reports, which has none.

```
2024-05-16 19:46:15,123 ERROR [http-nio-8080-exec-3] c.a.Checkout - Payment failed
java.net.SocketTimeoutException: connect timed out
        at com.acme.Checkout.pay(Checkout.java:88)
        ... 42 more
2024-05-16 19:46:16,004 INFO  [main] c.a.Checkout - Retrying
```

One line per row, that is five rows, and three of them say nothing about
when they happened. Read as a **multi-line log** it is two: **a line that
starts with a timestamp starts a row, and every other line belongs to the
row above it**, whatever it looks like. So a search for an exception finds
the entry with its time and level, and a tag marks the whole entry.

Winnow recognizes one by itself. It looks at the start of the file (256 KB)
for at least two lines that start with a date and time, and other lines that
don't. A log with a timestamp on every line is still read
[one line per row](#plain-text-and-log-files), and a `.txt` counts only when
its first line has a timestamp too, since most `.txt` files are tables. The
queue says *Multi-line log · a row per entry* under its name. When the first
stack trace is further in than that, choose **Read as** →
**Multi-line log**.

The columns are the same for every multi-line log, so logs from different
applications can be [merged](Working-with-tables.md#merging-tables) into one
table:

| Column | Holds |
| --- | --- |
| `Timestamp` | When the entry was logged, as a datetime (see below). |
| `Level` | What the entry calls itself, as written: `ERROR`, `WARN`, `Severe`, PostgreSQL's `STATEMENT`… Empty when its first line has none. |
| `Message` | The rest of the entry's first line. When the timestamp is on a line of its own, as in Oracle's alert log, the next line. |
| `Details` | Every other line of the entry exactly as logged, with its line breaks. The [detail pane](Working-with-tables.md#the-detail-pane) shows it laid out as in the file. |
| `Lines` | How many lines the entry takes up. Sort by it to find the stack traces. |
| `File line` | The line of the file the entry starts on. |
| `Timestamp (as logged)` | The start of the line exactly as written. |

**Which timestamps count.** Winnow has a list of the date and time layouts
that common loggers write, taken from their own documentation, and tries all
of them on every line, because one file often mixes two: `catalina.out` has
Tomcat's own beside the application's.

| A line that starts like | Written by |
| --- | --- |
| `2024-05-16 19:46:15,123`, `2024-05-16T19:46:15.123Z`, `2024/05/16 19:46:15` | Log4j, Logback, Python, log4net, NLog, Serilog, PostgreSQL, MySQL 5.7 and later, SQL Server `ERRORLOG`, Oracle 12.2 and later, Elasticsearch, nginx, Go, Laravel |
| `16-May-2024 19:46:15.123` | Tomcat, PHP |
| `May 16, 2024 7:46:15 PM`, `Thu May 16 19:46:15.123 2024` | Java's own logging, WebLogic, Apache httpd, older Oracle |
| `5/16/24 19:46:15:123` | WebSphere, .NET, Spark |
| `20240516T194615,123` | Log4j's basic ISO layout |
| `240516 19:46:15` | Older MySQL and MariaDB |
| `2024 May 16 19:46:15.123` | Cisco NX-OS |
| `2024-05-16-19.46.15.123000-240` | Db2 |
| `May 16 19:46:15` | syslog |
| `E0516 19:46:15.123456` | Kubernetes and other programs using klog or glog |

A bracket, a quote, a syslog priority or a level may stand in front of it
(`[2024-05-16 19:46:15] …`, `ERROR [2024-05-16 19:46:15] …`). An indented
line never starts a row. A line with a date and no time doesn't either: too
much ordinary text starts that way.

**Entries start with**, in the file's pane, changes what counts:

- **Any timestamp**, the default: any layout in the list above, and any you
  have saved.
- **Only the ones like** lists the layouts found in this file, when there is
  more than one. Pick one when the other is inside the entries, such as a
  log that prints another log's lines.
- **Your formats** lists your saved
  [parsing formats](Settings-and-shortcuts.md#parsing-formats), and
  **Custom pattern…** opens a box for one you type, in the letters of
  [Custom patterns](Derived-columns.md#custom-patterns): `dd/MM yyyy HH:mm:ss`
  for a program that writes `16/05 2024 19:46:15`. **Save as a format…**
  beside it keeps the pattern for every case on this machine, and from then
  on a log whose entries start with it is recognized by itself.

The line under the **Preview** says what was found: *Multi-line log ·
420 entries in the file · starting like 2024-05-16 19:46:15,123 and
16-May-2024 19:46:15.123*.

**Time zones, years and dates.** A timestamp with an offset or a `Z` is
converted to UTC. One with a zone's name (`CEST`, `Europe/Berlin`) or none
is kept as logged, and the line under the preview names the zones. Two more
settings appear only for a file that needs them:

- **Year**, when its timestamps have none. Left blank, it is worked out from
  the file's modified date, as for a
  [secure log](#linux-secure-logs-and-authlog).
- **Dates**, when a date such as `03/04/2024` could be read two ways:
  **Auto**, **Month first**, **Day first** or **Year first**. **Auto** goes
  by the other dates in the file (a 16 can't be a month, and the number that
  changes from one day to the next is the day), then by the file's modified
  date. When neither settles it, the pane says *assumed: no date here says
  which*, and the import's toast says so too. Check it against an entry whose
  date you know.

**Lines before the first timestamp**, such as the end of a stack trace in a
log that was rotated in the middle of one, are kept in a first row with no
`Timestamp`. An entry longer than 64 KB goes on in further rows with the
same `Timestamp` and `Level` and an empty `Timestamp (as logged)`. The
import's toast counts both. A file in which no line starts with a timestamp
is refused; read it **One line per row** instead. A log whose entries start
with a time and no date (`19:46:15,123`) isn't recognized by itself, but can
be read with **Read as** → **Multi-line log**: `Timestamp` stays empty, and
`Timestamp (as logged)` has the time.

A plugin that claims the file reads it first, as **esxi_logs** does with
every `.log`. **Read as** → **Multi-line log** reads it with this reader
instead.

On the [Timeline](Timeline-search-and-watchlist.md), a tagged entry reads as
its message, then its level and the line of the file it starts on.

The exceptions a log reports, commonest first, in the
[SQL pane](SQL-pane.md):

```sql
SELECT substr("Details", 1, instr("Details" || char(10), char(10)) - 1) AS exception,
       COUNT(*) AS times, MIN("Timestamp") AS first, MAX("Timestamp") AS last
FROM src_5
WHERE "Level" IN ('ERROR', 'SEVERE') AND "Details" <> ''
GROUP BY 1 ORDER BY times DESC;
```

### Plain text and log files

A file no other reader claims — `hostd.log`, `messages.1`, an extensionless
dump — imports as raw text, unless its entries run over several lines (see
[Multi-line logs](#multi-line-logs-and-stack-traces)): one row per line, the whole line in a single
`Message` column, no header, nothing split. The row number is the line
number: blank lines are kept as empty rows, and only a newline ends a line,
so a carriage return inside a logged value can't fake an extra row. Binary
files are refused. **Read as** → **One line per row**, in the pane of any
file that has a **Read as**, forces that file into this reader.

**Splitting a log into columns.** When the log's fields are set off by
something, such as the pipes in `2026-11-02 08:14:03 | INFO | auth | session opened`,
choose **Split each line on a delimiter…** in its pane. The file is read as
[delimited text](#csv-tsv-and-other-delimited-text) with **Custom** chosen,
the box to type in ready, and **First row is headers** off, since a log
rarely has one. Type the delimiter (a space, a pipe and a space here) and the
preview splits as you type; the columns are named `col_1`, `col_2`… unless
you turn the header on. Any delimiter you can type works, including ones
longer than one character (see
[Custom delimiter](#csv-tsv-and-other-delimited-text)).
In [folder import](#folders-and-kape-output), **Split other text on** does
the same for every file the **other text files** type brings in.

### Gzipped single files

One file compressed with gzip — `events.json.gz`, `hosts.tsv.gz`,
`auth.log.1.gz`, `History.db.gz` — imports as the file inside it, read by
the reader that file would have had uncompressed. There is nothing to
expand and nothing to unzip first: queue it like any other file.

**The name inside decides**, so `.json.gz` is JSON, `.tsv.gz` is split on
tabs, `u_ex240501.log.gz` is an IIS log, `wtmp.gz` is login records,
`auth.log.1.gz` is a secure log, `History.db.gz` lists its tables to pick,
and `messages.gz` — nothing inside its name — imports one line per row.
A file whose first line says what it is (a [key=value
log](#fortigate-and-other-fortinet-logs), a [body
file](#body-files-tsk-and-mactime)), or whose timestamps do (a [multi-line
log](#multi-line-logs-and-stack-traces)), is recognized from inside the
compressed file too.

The queue says *gzip* after how the file will be read (*Delimited ·
auto-detect · gzip*), the pane's **File** row says it too, and the
**Preview** is of the file inside. The table records the `.gz` you pointed
at as where it came from, and its fingerprint is the one the uncompressed
file has — so a [session](Sessions-and-export.md) recorded by someone who
had `events.json` matches your import of `events.json.gz`.

Winnow decompresses the file into a temporary folder when it imports,
reads that copy and deletes it; nothing is written beside the evidence,
and the `.gz` itself is never touched. The copy is the full uncompressed
size, so there has to be room for it on the drive the temporary folder is
on. While it is being made, the jobs panel says *decompressing* with the
progress through the compressed file, and **✕** cancels it then as during
any other import.

- **A tarball is not one file**: `.tar.gz` and `.tgz` hold many, and they
  go through [Archives](#archives) below. A tarball named `collection.gz`,
  without the `.tar`, is recognized by what is in it: added from this
  machine it queues as an archive by itself, and an uploaded one can be
  switched with **Read as → Archive**.
- A damaged or cut-short `.gz` imports nothing and says so, rather than
  leaving a table that looks complete; the message names the file.
  Decompress it yourself (`gzip -d`, 7-Zip) and import what comes out.
- A file that decompresses to more than 32 GB is refused as a
  decompression bomb.
- `.bz2`, `.xz` and `.zst` single files are not supported — only gzip.
  A single-file `.bz2` or `.xz` is not an archive either.

### Archives

`.zip`, `.tar`, `.tgz`/`.tar.gz`, `.tbz2`/`.tar.bz2` and `.txz`/`.tar.xz`
archives expand, then import. A `.bz2` or `.xz` that is a single
compressed file, not a tarball, is not supported; a single gzipped file is
read directly (see [Gzipped single files](#gzipped-single-files)).

**Import N files** expands the archive into a new folder named after it
(`bundle.tgz` → `bundle-extracted`) — beside the archive when added from
this machine, beside the case file when uploaded — and opens
[folder import](#folders-and-kape-output) on it so you choose what to import.
Archives inside are expanded in place, up to six levels deep, and a gzipped
rotated log becomes the plain file. The original is never touched. With
several archives queued, the folder window opens on the first and a toast
names the others' folders.

The toast names the first skipped and first renamed file; **Case ▾ → Log…**
lists them all.

- Members whose path would escape the folder, links and devices in a tar,
  and encrypted zip members are skipped.
- A damaged member is skipped and the rest expand; a truncated archive keeps
  what came before the damage. Large zips made by Windows Explorer can use
  Deflate64, which Winnow can't read — extract those with Explorer or 7-Zip
  and import the folder.
- Two members with one name are both kept; the later becomes
  `name (2).ext`.
- Expansion stops, leaving a partial tree, at 32 GB or 200,000 files.

**ESXi support bundles and UAC collections** are mostly `.log` files, and
folder import's default file types leave `.log` out. Turn the **esxi_logs**
plugin on first: creating the case with the **ESXi / UAC triage** profile
does it and adds that profile's dashboard, or switch it on in
**Settings → Plugins**. It claims `.log` and the ESXi log names, parses them
into one schema, with columns of their own for whatever else a file's lines
carry (hostd's `opID`, a Linux host name; see
[Plugins](Plugins.md#esxi_logs)), and adds a `.log` chip to folder import.
Without it, turn on **other text files** to bring the logs in as raw text.

### Folders and KAPE output

**Import a whole folder…** imports every matching file under a directory — a
KAPE triage output, an expanded archive. The window lists your profiles down
the left and shows the folder, its settings and what the scan found on the
right. It stays the same size whatever you pick or the scan finds.

1. **Browse…** to the folder.
2. Pick a profile on the left, or stay on **Custom (not saved)** to set
   things up yourself. A profile fills in everything below it.
3. Pick **File types**. `.csv`, `.tsv`, `.tab`, `.txt`, `.psv`, `.json`, `.jsonl`,
   `.ndjson`, `.plaso`, **IIS logs**, **wtmp/btmp/utmp**, **body files**, **secure logs** and any extension an enabled plugin claims
   are on; **other text files** (off) adds every other non-binary file as raw
   text. Any of those that reads as a
   [multi-line log](#multi-line-logs-and-stack-traces), and any `.txt` that
   does, comes in as one. **IIS logs** picks up [IIS web server logs](#iis-web-server-logs) by
   name, and a file named like one is read as one however it got in. A
   [FortiGate log](#fortigate-and-other-fortinet-logs) the file types let in
   is read as one: a `.txt`, or a `.log` once **other text files**, or a
   plugin that claims `.log`, is on. **wtmp/btmp/utmp** (on) picks up
   [Linux login records](#linux-login-records-wtmp-btmp-utmp) by name; with
   **other text files** on, a binary file holding login records under another
   name is read as one instead of excluded as `binary`. **body files** (on)
   picks up [body files](#body-files-tsk-and-mactime) by name (`bodyfile`,
   `bodyfile.txt`, `*.body`), and a `.txt`, or another file the file types
   let in, whose first line is a body file line is read as one.
   **secure logs** (on) picks up
   [Linux secure logs and auth.log](#linux-secure-logs-and-authlog) by
   name (`secure`, `auth.log` and their rotations), unless an enabled plugin
   claims them, as **esxi_logs** does.
   **Include subfolders** (on) walks the tree.
   **Split other text on** is how the **other text files** type's files are
   read: blank, one line per row; with a delimiter typed, split on it as the
   Import window's [Custom delimiter](#csv-tsv-and-other-delimited-text)
   does, with **First row is headers** off unless you tick it. A delimiter
   typed there splits multi-line logs too, except a `.txt`. It is off
   while **other text files** is, and it doesn't change which files match.
4. Narrow with **Patterns**: **Include** and **Exclude**, one glob per line,
   case-insensitive. A pattern containing `/` matches the path from the
   chosen folder (`RegistryHives/*`); one without matches the file name
   anywhere (`*_Amcache_UnassociatedFileEntries.csv`). Include patterns only
   narrow what the file types let through.
5. Check the **Preview**, which updates as you type. **Will import** lists
   the matches with a box per file; **Excluded** lists the rest with each
   reason (`extension`, `IIS logs not selected`, `wtmp/btmp/utmp not selected`, `body files not selected`, `secure logs not selected`, `no include pattern matched`,
   `excluded by pattern: …`, `binary`, `unreadable`, `not a regular file`).
   A profile saved before **IIS logs**, **wtmp/btmp/utmp**, **body files** or **secure logs** existed leaves
   those files out until you tick the chip and **Update profile**.
   The line under the list counts them.
6. **Import checked (N)**.

Each table is named after its file. Files in subfolders are filed in table
folders mirroring the tree and arrive closed — open them from the sidebar —
so a hundred files don't become a hundred tabs; files at the top level open
as tabs. Choose a **Table folder** (see
[Choosing a table folder](#choosing-a-table-folder)) and the files at the
top level go in it, with the mirrored folders inside it: `DC01` for a KAPE
output with `EventLogs` and `FileSystem` subfolders gives `DC01`,
`DC01 / EventLogs` and `DC01 / FileSystem`. A file already imported from that path shows *already in case*
and starts unticked. Plugin-claimed files use the plugin's default options.
SQLite files and workbooks are never picked up and archives in the folder are
not expanded; import those on their own. A [gzipped single
file](#gzipped-single-files) is matched by the type inside it, so
`events.csv.gz` comes in with the **.csv** type ticked and
`auth.log.1.gz` with **secure logs**. The scan stops at 5,000 files and
says so.

**Profiles.** **Save as profile…** stores the file types, patterns,
subfolder choice and how other text files are split under a name, for every
case on this machine, and lists it under **Profiles**. With a profile chosen, **Update profile** saves your
changes to it and **Delete profile** removes it; what it held stays on
screen under **Custom (not saved)**.

**Finding a profile.** Type in the **Search…** box at the top of the list to
narrow it. A profile is found by its name or by one of its patterns or file
types, and then says which one under its name: `unassociated` finds a
profile that excludes `*_Amcache_UnassociatedFileEntries.csv` and shows
*excludes \*_Amcache_UnassociatedFileEntries.csv*. The arrow keys move through the
list, and `Enter` in the search box picks the first match. `Esc` clears the
search; with the search empty, it closes the window.

**Pinning favourites.** Point at a profile and click the ☆ beside it to pin
it to a **Pinned** section at the top of the list. Click its ✕ to put it
back. Pins stay in this browser, like the ones in the
[derived column](Derived-columns.md) list.

### Plugin formats

Three bundled plugins add formats; all three ship switched off (**Settings →
Plugins**). **mft_usn** reads a raw NTFS `$MFT` and `$UsnJrnl:$J`, recognised
by name (`$MFT`, `$J`, `*$UsnJrnl*`…), without EZTools. **esxi_logs** reads
ESXi support-bundle and UAC Linux host logs. **systemd_journal** reads Linux
journal files (`.journal`, `.journal~`) and `journalctl -o export` or
`-o json` output, without `journalctl`; see
[Plugins](Plugins.md#systemd_journal) for journalctl output saved as `.json`
or `.txt`, which Winnow's own imports claim. A claimed file shows the
format's name in the queue, and its options, if it has any, in the file's
pane. Built-in extensions always win, so no plugin can take over `.csv` or
`.json`, and neither do built-in names: **esxi_logs** claims `.log`, but an
[IIS log](#iis-web-server-logs) is still read as one, and so are a
[FortiGate log](#fortigate-and-other-fortinet-logs), a
[wtmp or btmp](#linux-login-records-wtmp-btmp-utmp) and a
[body file](#body-files-tsk-and-mactime). A
[secure log or auth.log](#linux-secure-logs-and-authlog) is the exception:
**esxi_logs** reads those into its own layout, and **Read as** →
**Secure log** reads one with Winnow's reader instead. So is a
[multi-line log](#multi-line-logs-and-stack-traces), with **Read as** →
**Multi-line log**. Plugin
imports don't run as background jobs: they show an *Importing …* notice, not
a progress row, and can't be cancelled. See [Plugins](Plugins.md).

## Recognised tool output

Winnow knows the header sets common forensic tools write, and recognises a
table by its column names whatever the file was called (order and letter
case don't matter):

| Tool | Header sets |
| --- | --- |
| EvtxECmd | Event logs (EvtxECmd) |
| AmcacheParser | Amcache — file entries, device containers, device PnPs, driver binaries, driver packages, program entries, shortcuts |
| AppCompatCacheParser | Shimcache (AppCompatCache) |
| PECmd | Prefetch (PECmd), Prefetch timeline (PECmd) |
| RBCmd | Recycle Bin (RBCmd) |
| WxTCmd | Windows Timeline — activity, operations, package IDs |
| JLECmd | Jump lists — automatic, custom |
| LECmd | LNK files (LECmd) |
| SBECmd | Shellbags (SBECmd) |
| MFTECmd | NTFS $Boot, NTFS $MFT, USN journal $J, NTFS $SDS |
| RECmd (batch) | Registry (RECmd batch) |
| SrumECmd | SRUM — app resource use, network usage |
| esxi_logs plugin | ESXi / Linux host logs |
| systemd_journal plugin | systemd journal |
| Winnow's own readers | IIS web logs (W3C, NCSA, IIS native), Linux login records (wtmp/btmp/utmp), Body files (TSK / mactime), Linux secure / auth.log, Multi-line log |

Recognition gets you:

- **A name** in place of a raw column list, in the **Filters** menu and in
  **Merge tables…**.
- **Shipped triage filters** that light up when a matching table opens:
  nineteen for EvtxECmd (logons, RDP, Defender tampering, services, scheduled
  tasks…), five for RECmd batch output, three for MFTECmd `$MFT`. See
  [Filtering and searching](Filtering-and-searching.md).
- **Timeline summaries**: a tagged row reads as one line ("Special privileges
  assigned  svc_backup · WKSTN-4471 · id 4672") instead of the whole row.
  See [Timeline, Search all and the Watchlist](Timeline-search-and-watchlist.md).
- **Shipped dashboards**, such as the KAPE triage profile's, which find their
  tables by header set. See [Dashboards](Dashboards.md).

You can name your own header sets in the table menu's
**Name & merge** section, under **These N columns**.

## Import jobs

Every import runs in the background, tracked in the panel at the bottom
right — the same panel that shows search-index builds.

| Row | Shows | ✕ |
| --- | --- | --- |
| uploading | A browser upload's transfer, in MB. | Cancels the upload. |
| upload failed | An upload the server could not take, and why. It stays until you dismiss it. | Dismisses the row. |
| importing | Progress and rows so far; a multi-table job reads `name — 2/5: table`. | Cancels the import. |
| *N* queued | Imports waiting, which start in the order they were queued. Two run at once. | Cancels all of them. |
| done, error, cancelled | The result. Finished rows clear after a few seconds; errors stay. | Dismisses the row. |
| out of space | An upload or import the disk filling up stopped. See [The disk is full](#the-disk-is-full). It stays until you dismiss it. | Dismisses the row. |
| *N* finished | Files that landed, and their rows together, when there are more than 20. Files that failed keep a row each, up to 20; after that *N* more failed counts the rest, and **Case ▾ → Log…** has the reason for each. | Dismisses them all. |
| indexing | A search index being built. | — |

A folder can hold thousands of files, such as a web server's daily logs. They
are imported in the order the folder lists them, their tables join the list as
they land, and you can keep working meanwhile. As a guide, 1,000 IIS logs
(400,000 rows) take about 15 seconds on a four-core machine, and 3,000 take
about 40. One toast says when a batch is in (*1,000 files imported: 407,255
rows*), and its tables are scanned against the watchlist together.

**Clear all** dismisses every finished row and leaves running work alone.
Reloading the page mid-import picks the jobs back up. Progress counts bytes
for delimited and raw text, records for JSON and login records, and rows for
SQLite, Excel and Plaso.

**Cancelling drops the table entirely**, so a half-imported table never sits
in the list looking complete; a SQLite or Excel job keeps the tables it had
finished. An import that fails with an error keeps what it read before the
problem, and its table appears in the list with the rows it got, except when
the disk is full (below). Opening
another case or shutting Winnow down cancels running imports.

### The disk is full

An import needs room in two places: the drive the case file is on, which
grows by about as much as the file you import (more with its search index),
and the temp folder. **Upload from browser…** needs about twice the file's
size in the temp folder while the file arrives, for the moment it is copied;
**Add from this machine…** reads the file in place and needs none.

When either fills up, the import stops and keeps nothing: the rows it had
read are taken out again, so no partial table is left in the list looking
complete. A toast says *out of disk space*, and the import's row in the jobs
panel says **out of space**, with one line under it naming the drive with
the least room:

> Out of disk space on D: (0 B free). Nothing was imported.

An upload that could not be received at all says *The 2.1 GB file was not
received*, with the temp folder's drive. A SQLite or Excel import keeps the
tables it had finished (*Only the first 2 tables were imported*). The row
stays until you dismiss it and the red badge on **Case ▾** lights. **Case ▾
→ Log…** has the rest: every drive the import writes to, the folders on
each and how much is free, and what to do. Once there is room, import the
file again. In the rare case that the disk is too full even to take the
rows out, the line says they *were left in a partial table that could not
be removed*: delete it (**Remove…** in the table's menu) once there is
room. See [Troubleshooting](Troubleshooting.md#an-import-fails-out-of-disk-space).

A finished import's toast says *name: N rows imported* (or *N files imported:
N rows* for several that finished together, with their warnings added up),
plus any of:

| Warning | Means |
| --- | --- |
| *N ragged rows padded/trimmed* | Rows with the wrong number of fields. |
| *N rows with very long multi-line fields — check for a stray quote…* | A possible unbalanced quote. |
| *N unreadable records skipped* | Broken JSON Lines. |
| *N records with two values for one key — the later kept as &lt;key&gt;_1* | JSON key clashes. |
| *the last N bytes were not a whole login record and were left out* | A wtmp or btmp whose last record a crash cut short. |
| *N lines were not a body file line, kept in Unparsed line* | Lines in a body file that aren't one, such as an error fls wrote into its output. |
| *N lines were not a syslog line, kept whole in Message* | Lines in a secure log or auth.log with no syslog stamp. |
| *N lines were above the first timestamp, kept in the first row* | A [multi-line log](#multi-line-logs-and-stack-traces) that starts part way through an entry, or with a header. |
| *entries over 64 KB go on in N more rows* | Very long entries in a multi-line log. |
| *its dates were read month first, which nothing confirms* | A multi-line log with dates such as `03/04/2024` and nothing in it to say which number is the day. Set **Dates** in its pane if that is wrong. |
| *no year in its stamps, so the first line was dated 2025 from the file’s modified date* | A [secure log](#linux-secure-logs-and-authlog) or multi-line log whose year was worked out, not set. |
| *not UTF-8 — read as Windows-1252* | The whole file was Windows-1252. |
| *N bytes not valid UTF-8, read as Windows-1252* | Stray bytes in a UTF-8 file. |
| *N text values were not valid UTF-8 (shown with �)* | SQLite text with bad bytes. |

**Case ▾ → Log…** keeps every import, failure and warning for the session.
New tables join the tab strip without moving you; turn on
**Settings → Imports → Open new tables when an import finishes** to jump to
the first table of each batch. A column that looks like an encoded timestamp
brings a toast offering **Add datetime column**
([Derived columns](Derived-columns.md)), and a date column with its time
in another column brings one offering **Combine into a timestamp**
([A date and a time in two columns](Derived-columns.md#a-date-and-a-time-in-two-columns)), except a `Timestamp (as logged)`
column beside a timestamp the reader already worked out, and each new table is scanned
against the case's watchlist
([Timeline, Search all and the Watchlist](Timeline-search-and-watchlist.md)).

## The search index

After each import Winnow builds a full-text index of the table in the
background: an *indexing* row in the panel, then *Search index ready for …*.
The table is usable at once; until the index lands, search scans the table —
the same results, slower. The index is what makes **Contains** and
**Advanced** search and **Search all** fast
([Filtering and searching](Filtering-and-searching.md)), and it takes space
in the case file. **Case ▾ → Tables…** shows which tables have one.

A case with more than 200 indexed tables stops building one for small tables
(2,000 rows or fewer), which the Tables manager shows as **not needed**.
Searching such a table takes a few milliseconds without an index, and
thousands of indexes would make everything else in the case slower. **Build**
there makes one anyway.

The build works in short steps, so tagging, undo and grouping stay quick
while it runs; on a large event log it can take a while. Closing the case
before it finishes keeps what is done: the next build, on the first search
or from **Build** in the Tables manager, carries on from where it stopped.

`--no-fts` skips the index for files imported with `--open`; the first
Contains or Advanced search, or Search all, on such a table builds it anyway.
If the SQLite library in your Python is older than 3.45, no index is built
and every search scans.

## Importing the same file again

Importing a file again makes a second, independent table with the same name.
Tags and notes belong to the table they were made on, so the copy starts
clean, and only folder import flags the repeat. To replace a table, import
the new copy and remove the old one in **Case ▾ → Tables…**; renaming, folders,
removing and merging tables are covered in
[Working with tables](Working-with-tables.md).

Winnow records how each file was read — reader, delimiter, header, flatten
mode, table or sheet — so loading a session file into a case that lacks a
table can re-import it the same way, if the file is still at the path it was
imported from. That works for files added from this machine, not uploads:
an upload records only the file's name, so the load says so and you import
the file yourself.
See [Sessions and export](Sessions-and-export.md).

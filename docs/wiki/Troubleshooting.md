# Troubleshooting

This page collects the problems people actually run into with Winnow, what
each one looks like, and what to do about it. Most of them come down to
Winnow being a local server and a browser window that talk to each other:
when something goes wrong, the message usually says which side it came
from. If yours isn't here, [Reporting a bug](#reporting-a-bug) at the end
says what to send.

## Starting Winnow

### The server stops with ModuleNotFoundError

A traceback ending in `ModuleNotFoundError: No module named 'openpyxl'`, or
naming another of Winnow's packages, means a runtime package is missing.
Winnow loads all of them at startup, Excel support included, so it stops
before it starts listening. Install them with the same Python you run
Winnow with:

```bash
python -m pip install -r requirements.txt
```

See [Installation](Installation.md) for the requirements.

### "database is locked" as soon as a case opens (macOS)

On a Mac, Winnow 0.4.1 and every release before it stop the moment a case
opens, with a traceback ending in `sqlite3.OperationalError: database is
locked`, even when nothing else has the case open. Those versions locked
their own scratch file in a way that macOS, unlike Linux and Windows,
also holds against SQLite. Winnow 0.4.2 fixes it. Update with
`python update.py`, which works without the server running (see
[Updating](Installation.md#updating)).

### "Port 8777 is in use … so this one is on 8778"

Not an error. Another Winnow (or another program) already has port 8777,
so this Winnow took the next free one and opened its own window there. Two
Winnows started this way are separate: each has its own case, its own
window and its own tags. Opening a file through a file association works
the same way, on any free port.

### "Winnow can't listen on …"

You gave `--port`, and something else already has that port. Winnow stops
before it opens the case or a window. Leave out `--port` and it picks a free
port by itself, or name another one.

Before this version, a second Winnow started while the first had port 8777
opened its window on the first Winnow, then stopped. The window looked like
the second Winnow's but showed, and saved into, the first one's case.

### "is not a Winnow case file"

You pointed `--case`, or **Open existing case file…**, at a SQLite file
that isn't a Winnow case, such as a browser's `History` database. Winnow
refuses to open it as a case because doing so would write its own tables
into the file. If it's evidence, import it into a case instead (**Case ▾ →
Import…**, see [Cases and importing](Cases-and-importing.md)). To make a
new case, use **+ New case** (or `--case` with a path that doesn't exist
yet).

### "No case file at …"

**Open existing case file…** only opens a case that is already there. Check
the path, and that the drive holding it is connected; to start a new case,
use **+ New case**.

### No app window, or a browser tab instead

Winnow opens itself in a chromeless app window using a Chromium-family
browser: Edge, Chrome, Brave or Chromium (Edge is tried first on Windows).
If none is installed, it opens your default browser in an ordinary tab
instead; Firefox is only ever used that way. Nothing is wrong in either
case.

If no window appears at all, open the address Winnow printed
(<http://127.0.0.1:8777> by default) yourself. `--browser-tab` always uses
an ordinary tab, and `--no-browser` opens nothing. A server started with
`--no-browser` that no browser ever connects to shuts itself down after 15
minutes.

### Double-clicking a file does nothing (Windows)

When Winnow is started through a file association, it runs without a
console window by default, so an error at startup has nowhere to show.
Untick **Settings → Appearance → Start Winnow hidden when a file is
opened** to give association launches their console back. Or start Winnow
from a terminal with `python server.py`, which prints everything, and open
the file from inside the app.

## Case files

### "This case is already open in another Winnow"

A case file is meant to be open in one Winnow at a time. Two servers on
one case don't see each other's tags, notes or imports until they reload,
and a long write in one (an import, or compacting) starts failing the
other. The message names who has it open, on which machine, and when that
Winnow last checked in.

- In the app, the dialog offers **Open anyway** and **Don't open**.
- On the command line, Winnow refuses and exits. `--force` opens it anyway.

If the Winnow it names isn't running any more (it crashed or was killed),
the claim expires on its own: about two and a half minutes after that
Winnow last checked in, the case reads as free again. Use **Open anyway**
or `--force` only when you know the other Winnow is gone, or that nobody
will write to the case from it.

### The case file is on a network share

Keep case files on a local disk. SQLite's locking doesn't work over SMB or
NFS, so two people opening one case from a share can corrupt it. Winnow
doesn't detect a share for you. Copy the case to your own disk to work on
it, and to collaborate, give each analyst their own case and exchange
session files ([Sessions and export](Sessions-and-export.md)).

### Compact fails: not enough free disk space

**Case ▾ → Compact case file…** rewrites the whole file, so it needs about
the case's size plus 256 MB free in the case's folder. Winnow checks first
and refuses with the numbers ("needs about … MB free and … MB is
available") rather than running out of space part-way. Free some space and
try again.

## While you work

### Winnow shut down by itself

Winnow stops its own server when nobody is using it, so a forgotten one
doesn't hold a case open all weekend:

| Situation | Shuts down after |
| --- | --- |
| The last window was closed | 2 minutes |
| Windows went quiet without closing (laptop asleep, browser suspended the tab) | 30 minutes |
| No window ever connected | 15 minutes |

It waits while an import is running or queued, a table is being saved, a
watchlist scan or a search is running in the background, or a download is
still in progress. The terminal shows a line such as `the last window
closed 120s ago — shutting down (disable with --no-idle-shutdown)`.

A window left open after that shows **Lost the connection to Winnow's
server**. Start Winnow again and click **Try again**, which reloads the
page. Everything committed is in the case file.

To keep the server running with no window open, start it with
`--no-idle-shutdown`. The double-click launchers pass no options, so run
`python server.py --no-idle-shutdown` from a terminal in the Winnow folder.

### The console window's title starts with "Select" (Windows)

With QuickEdit Mode on, which is the Windows default, clicking in the
console window Winnow runs in (PowerShell, Command Prompt, or the window
`winnow.bat` opens) starts selecting text, and the window's title then
starts with **Select**. While a selection is open, Windows shows no new
output in that window. Winnow keeps working; what it prints in the
meantime appears once you end the selection with **Esc**, **Enter** or a
right-click. Errors and job messages are in **Case ▾ → Log…** either way.

Winnow 0.3.0 and earlier stopped responding instead, until the selection
ended. If one does, press **Esc** in its console window.

### The grid reloads, or a view "expired"

Each filtered and sorted view is built into a scratch file that lives only
as long as the server. When Winnow restarts, or a newer view replaces the
one a request was using, Winnow rebuilds it for you: you may see the grid
reload, or a brief "That search's view expired — running it again". Your
tags, notes and filters are not affected.

"The case this request targeted has been closed or switched — reload the
page" is different. A server has one case open at a time, and every window
using it shares that case. If another window opened a different case,
reload this one to see what's open now.

### "This window is out of date"

Another window on the same Winnow opened a different case, so the case this
window shows is no longer open there. The window covers itself with this
notice and saves nothing more, so a tag, note or import from it can't land
in the other case. **Reload this window** shows whatever case is open now.
Your work in the first case is saved in its case file; open it again from
the home screen when you need it.

To work on two cases side by side, start Winnow a second time and open the
second case there. Each Winnow has its own port and its own window. Using
**Home** in one window to open another case switches every window on that
Winnow.

Before this version, the other window kept working. It showed the new
case's rows under the old case's tables and saved tags onto the new case's
rows. Tags and notes in a case that was open while another window switched
cases may be on the wrong rows: see [Cases and importing](Cases-and-importing.md#checking-a-case-for-misplaced-tags).

### A regular expression is refused

A pattern that can backtrack catastrophically, such as `(a+)+$` or
`(\w+\.?)+`, is refused with a message starting **Not a usable regular
expression**. One crafted cell could freeze Winnow on such a pattern, and
nothing can interrupt it. The message says how to rewrite it: end each
repeated part at a character it can't match (`(\w+\.)+` instead of
`(\w+\.?)+`), use a character class such as `[ab]` instead of `(a|b)`, or
search with Contains. The same check applies to regex filters, regex
search, `REGEXP` in the SQL pane and regex derived columns. See
[Filtering and searching](Filtering-and-searching.md).

### Searching is slow

Contains and Advanced search use a substring index that builds in the
background after a table is imported, or the first time you search it.
Until it's ready, search still gives the right answers, just by scanning
every row, and the hint in the search box reads `substring · index
building`. **Case ▾ → Tables…** shows each table's index as **indexing…**
or **index ready**. Regex search always scans.

If an index never builds and **Tables…** keeps saying **not indexed yet**, the
Python running Winnow has a SQLite older than 3.45, which can't use the
index. Search still works at scanning speed. Check the version with:

```bash
python -c "import sqlite3; print(sqlite3.sqlite_version)"
```

### A window is slow to show anything while queries run

The browser opens at most six connections to Winnow, and every Winnow
window shares them. The main window always keeps one, a dashboard that is
running uses up to three, and each long SQL query keeps one until it
finishes. When long queries fill the rest, anything else waits for one of
them to end, including a page you open in its own window. Stop a query you
no longer need ([Stopping a runaway query](SQL-pane.md#stopping-a-runaway-query)),
or let it finish.

### Dragging a file in shows a no-entry cursor

Winnow takes any file dragged onto its window. When the pointer turns into
a no-entry sign and the file won't drop, Windows refused the drag before
Winnow saw it, so nothing in Winnow's settings changes it. Drag the same
file onto an ordinary Edge tab to tell which case you're in: if that's
refused too, the cause is the machine, not Winnow. The usual causes:

- **Remote Desktop or a virtual machine.** You can't drag a file from your
  own computer into a Remote Desktop window, or into most virtual machine
  windows unless the VM software's drag-and-drop option is on. Copy the
  file across (copy and paste works over Remote Desktop) and drag it from
  File Explorer inside the session.
- **Winnow or the browser is running as administrator.** Windows doesn't
  let you drag from a program running normally, such as File Explorer,
  into one running as administrator. Starting Winnow from an administrator
  PowerShell or with **Run as administrator** does this, because the window
  it opens runs as administrator too. Winnow warns you when that happens,
  in the terminal and in a notice at the bottom left of its window: close
  Winnow and start it from a normal window instead. If there's no notice
  and drags are still refused, check Edge itself. In Task Manager, open
  **Details**, right-click a column heading, choose **Select columns** and
  tick **Elevated**: if `msedge.exe` says **Yes**, close Edge and untick
  **Run this program as an administrator** on the **Compatibility** tab of
  Edge's properties.
- **Security software.** Some endpoint security and data-loss-prevention
  tools block dragging files into a browser. If Edge refuses drags on
  other websites too, ask whoever manages the machine.

Whatever the cause, **Case ▾ → Import…** (or **Import files…** in an empty
case) still works, and its file picker can reach anything File Explorer
can.

### Imports are slow, or rows look wrong

Winnow parses two imports at a time; the rest wait as **queued** in the
jobs panel at the bottom right, where each can be cancelled. A cancelled
import removes its partial table. An import that fails part-way keeps the
rows before the failure, and the message says how many, unless the disk
filled: then it keeps nothing (see below).

The message when an import finishes flags the usual causes of odd results:
rows padded or trimmed to fit, a row "with very long multi-line fields —
check for a stray quote if the row count looks low", or a file that was
"not UTF-8 — read as Windows-1252". [Cases and
importing](Cases-and-importing.md) explains each.

### An import fails: "Out of disk space"

The drive the case is on, or the one holding the temp folder, filled up
while the import was running. The jobs panel's row says **out of space**,
and the line under it names the drive with the least room and how much is
free on it, so you know which one to clear. **Case ▾ → Log…** lists every
drive the import writes to, with the folders on each. Then:

1. Free some space on the drive it names: empty the Recycle Bin, move old
   case files or exports elsewhere, or clear the temp folder.
2. Import the file again. Nothing of it was kept, so there is no partial
   table to remove first: the rows read before the disk filled were taken
   out again. (If even that failed for lack of room, the message says rows
   *were left in a partial table*: remove it with **Remove…** in its menu
   once there is space.) For a big file, **Add from this machine…** in
   the Import window reads it in place, where **Upload from browser…**
   first copies it to the temp folder (and needs about twice its size
   there for a moment).

A search index the disk stopped is reported the same way in **Case ▾ →
Log…**: the table still works, and searches of it scan the table until
there is room for the index. See
[Cases and importing](Cases-and-importing.md#the-disk-is-full).

### A column of numbers sorts as text

A column sorts as numbers only when it is a number column; the table menu
(`C`) shows each column's type. A column of sizes or byte counts is text
when the first 500 rows hold a cell that is neither a number nor a
placeholder such as `-` or `N/A`: a word, a number with digit grouping
(`1,024`) or a unit (`12 KB`).
[Numbers, dates and text](Filtering-and-searching.md#numbers-dates-and-text)
has the whole rule. When it is a stray word, import the file again and set
the column to **number** in its heading in the import preview: the cells
that aren't numbers then sort before every number. For values with a unit,
add a [Regex capture](Derived-columns.md#regex-capture) derived column that
takes the number out, such as `^([\d.]+)` for `12 KB`; it is a number
column when every value it captures is a number. Digit grouping can't be
read as a number either way, since `1,024` is as often a list of two
numbers as it is a thousand.

### Scrolling is slow over Remote Desktop

Turn on **Settings → Remote session → Remote session mode**. It scrolls the
grid a whole row at a time and stops animations and hover effects, so the
remote display has far less to send. It's saved for the machine.

### Keyboard shortcuts are back to the defaults

Custom shortcuts are stored in the browser, for the address Winnow was
opened at. A different port (a file-association launch can start on one of
its own), a different browser, or `--browser-profile` starts from the
defaults. Appearance settings are also kept by the server, so the theme
follows you; shortcuts don't. See
[Settings and shortcuts](Settings-and-shortcuts.md).

## Using Winnow from another machine

Winnow listens only on `127.0.0.1` unless told otherwise. To reach it from
another computer, start it with `--host 0.0.0.0` (or the address of one
network card). Winnow prints a warning when you do: it has no login and no
access control, so anyone who can reach that address can open, import
into and query any case the server can reach. Only do this on a trusted,
isolated network.

From the other machine, use the server's IP address,
`http://192.0.2.10:8777` for example. A host name is refused with
**Unrecognised Host header. Reach Winnow at the address it printed on
startup, or pass --allow-host if you front it with a name.** Add each name
you use with `--allow-host NAME` (repeatable).

Some things work only from the machine Winnow runs on, and are refused
from anywhere else: picking files in the file browser, creating folders,
quick-look cases, installing plugins, file associations, and
**Settings → Environment**. Paths you type are paths on the Winnow
machine, not yours. Files you drag onto an open case upload normally.

## Sessions and exports

### An Excel export has more than one sheet per table

A worksheet holds 1,048,575 rows of data plus its header. A bigger table
continues on sheets named `Name (2)`, `Name (3)` and so on, and every row is
exported. **Case ▾ → Export… → Every row** asks before it starts when this
will happen; **Current view** as Excel continues the same way. The CSV,
TSV, JSON and other text exports have no row limit. Details, along with how
long cells and sheet names are handled, are in [Sessions and
export](Sessions-and-export.md).

### A column is missing from an export

The workbook exports (**Tagged rows** and **Every row**) and a **Current
view** export that starts from the grid leave out the columns hidden in
the grid. For the current view, tick the column in the Export dialog's
column list to put it in the file without showing it in the grid; the
list also shows which columns are unticked and why. See
[Choosing the columns](Sessions-and-export.md#choosing-the-columns).

### A session load skipped a table

After **Load**, a message names each table the session couldn't place:
the evidence isn't in your case, it was imported with different options,
or several tables could be it. Import the same file the same way, then
load again. [Sessions and export](Sessions-and-export.md) lists every
case.

### A session didn't restore tags on a table made in Winnow

Tables saved from the SQL pane with **Save as table…**, or written by a
plugin tab such as first_last, are matched by an identity Winnow gives them
when they are made. A session saved by an older version of Winnow didn't
record it, so loading that session can't tell which table it meant. Those
tables keep the tags and notes they have, and the message after the load
names them. Save a new session to record them. A session from another
analyst's case never applies to a table you made yourself, even one with
the same name; only a copy of their table matches.

## Plugins

### A plugin failed to load

A broken plugin doesn't stop Winnow or the other plugins. It shows up in
three places:

- **Settings → Plugins** adds "· N failed to load" to its summary line.
- **Manage plugins…** marks the plugin **error**, gives its status as
  "failed to load", and shows the error under **This plugin did not load**.
- If it failed at startup, **Case ▾ → Log…** has a `Plugin FAILED` entry,
  and the **Case** button shows a dot until you open the log.

A plugin can also fail because it needs a newer plugin API than this
Winnow provides; the error says so. Switch it off, fix or remove it, or
update Winnow. See [Plugins](Plugins.md).

## Winnow didn't come back after restarting

A restart from **Settings → Updates** normally takes a few seconds. If the
**Restarting Winnow…** screen changes to **Winnow hasn’t come back**, the
new version did not start on this address. Look at the terminal Winnow was
started from, if there is one, for the reason. Then start Winnow again the
way you usually do: the window reloads by itself if Winnow comes back on the
same address, and your case file is untouched either way. If the new
version will not start at all, roll it back as below.

## An update broke something

Roll back from a terminal in the Winnow folder:

```bash
python update.py --rollback
```

This restores the program files from before the last update, keeping your
cases, saved filters, plugins and settings, the same as an update does. It
needs no running server, so it works even when the update stopped the app
from starting. Restart Winnow afterwards. Rollback is only on the command
line; **Settings → Updates** can install an update but not undo one.
Winnow keeps backups of the last three versions it replaced, in
`.winnow-backup/` in the Winnow folder. See
[Installation](Installation.md) for updating.

## Leftover files after a crash

While a case is open, Winnow keeps its views in a scratch file named
`winnow-views-…` in `/dev/shm` on Linux, or the system temp folder
elsewhere, with a `-lock` file beside it that says the file is in use. A
clean shutdown deletes both. After a crash or a forced kill it
stays behind, and the next Winnow to start deletes it, printing `Cleaned
up N orphaned temp file(s) from previous runs`. A file belonging to a
Winnow that is still running is never touched.

Two other kinds of temp file can be left by a crash and are not cleaned up
automatically: `winnow-export-….xlsx` (an Excel export in
progress) and `winnow-upload-…` folders (a file being uploaded for
import), both in the system temp folder. They are safe to delete when no
Winnow is running.

A crash can also leave `<case>.db-winnow-wal` and `-shm` files and a
`.winnow-lock` file beside the case. Leave them: the `-wal` can hold your
latest work that isn't in the case file yet. The next open uses or
replaces them, and the home screen folds the `-wal` back into the case and
removes both files the next time it lists that case, as long as no Winnow
has it open. Earlier versions also left an empty pair beside every case
the home screen listed; those go the same way.

## Where the log is

**Case ▾ → Log…** shows what happened since the server started, newest
first: imports and exports as they start and finish, and server-side
warnings and errors. **Errors** and **All** switch between just the errors
and everything, and the filter box searches the messages. When an error
arrives that you haven't seen, the **Case** button shows a dot.

The log is kept in memory, the most recent 2,000 warnings and errors and the
most recent 2,000 other entries, and is gone when the server stops.
Winnow does not write a log file. Everything in it is also printed to the
terminal Winnow was started from (on standard error), so to keep a copy,
start Winnow from a terminal and redirect it:

```bash
python server.py 2> winnow-log.txt
```

## Reporting a bug

Open an issue at <https://github.com/jacsonott/Winnow/issues> and include:

- the Winnow version, from **Settings → Updates** (a develop build shows
  its branch and commit there too) or from `winnow/version.py`;
- your operating system, `python --version`, and the browser;
- what you did, what you expected, and what happened instead;
- the relevant lines from **Case ▾ → Log…** (switch to **All**) or from the
  terminal, including any traceback.

Never attach real evidence or a real case file to a public issue. A few
synthetic rows that show the problem are enough.

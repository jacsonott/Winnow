# Derived columns

A derived column is a new column Winnow computes from one that is already
in the table: a sortable time from a Unix epoch or a FILETIME, a field
lifted out of a JSON or XML document, a piece of a value cut out with a
regex, a URL-encoded request or a base64 command decoded, a date and a
time from two columns made into one timestamp, the first non-empty of
three user-name columns, or a value looked up in another table. The original column is never changed, and neither is the evidence
file. Once built, a derived column sorts, filters, groups and exports like
any other.

## What a derived column is

A derived column is marked with **ƒ** in its header; hover it to see what
it was derived from and how. It is stored in the case file, values
included, so it is there the next time you open the case and it goes
wherever the case file goes (see
[Derived columns travel with the case](#derived-columns-travel-with-the-case)).

Things to know before you rely on one:

- **The search box doesn't see it.** Search and **Search all** look at the
  columns the file came with. A derived value is computed from text that
  is already searchable, so search the source column, or filter the
  derived column through its filter box.
- **It works everywhere else.** Column filters, the value picker, sorting,
  grouping, CSV and Excel export and the [SQL pane](SQL-pane.md) all
  include it. A derived datetime column can be chosen in the timeframe
  filter, the histogram and the [Timeline](Timeline-search-and-watchlist.md)
  like any other datetime column.
- **Numbers sort as numbers.** A column of extracted, decoded, combined
  or looked-up values is a number column when every value in it is a
  plain number such as `2048` or `-1.5`, the rule an imported column
  follows, so a byte count captured with a regex sorts by size and
  `>1000` compares numbers. Empty cells and placeholders such as `-` and
  `N/A` don't count either way (the column needs at least one number);
  one value that isn't a number (`1,024`, `0x1F`, `unknown`) keeps the
  column text. The type is decided when the column finishes building, and again
  after **Re-derive…**, and the table menu shows it as `number · derived`.
  On a merged table the column is a number column when no member table's
  copy holds text. A timestamp column is always a datetime column, and
  **Duration between two columns** always a number column.
- **Timestamps can be a datetime column too.** A column of extracted,
  decoded, combined or looked-up values is a datetime column when every
  value in it is written `YYYY-MM-DD HH:MM:SS`, with or without a
  fraction of a second after it (`2024-01-05 13:25:21.1234567`). That is
  how EvtxECmd, MFTECmd and the other EZ Tools write times, and how every
  derived timestamp is written. One value in another shape (a `T` between
  the date and the time, a time zone after it, a US date, a `-`) keeps
  the column text; derive a timestamp from it with **Parse a timestamp**
  to get a datetime column. On a merged table the column is a datetime
  column when no member table's copy holds anything else.
- **First non-empty value over datetime columns is a datetime column,**
  whatever format each of them stores its times in. Two timestamp
  columns can look the same in the grid, since every datetime column is
  shown in the case's timestamp format, while one table stores
  `2024-01-05T13:25:21Z` and the other `1/5/2024 1:25:21 PM`. When every
  column it reads is a datetime column, **First non-empty value** writes
  each time as `YYYY-MM-DD HH:MM:SS`, keeping any fraction of a second,
  so both of those come out as `2024-01-05 13:25:21`. The result sorts by
  time, can be chosen in the timeframe filter, the histogram and the
  Timeline, and is shown in the same timestamp format as the columns it
  came from. A time written with an offset, such as `+02:00`, is
  converted to UTC, as **Parse a timestamp** converts one; a zone written
  as a name (`EST`, `Europe/Paris`) can't be converted, so that value
  isn't read. A value that isn't a time (`-`, `N/A`) is passed over like
  a blank one, and a row that has something in one of the columns but no
  time in any of them is left empty and counted as unparsed. When any of
  the columns isn't a datetime column, every value is copied as stored.
  A column made this way with an earlier version of Winnow holds the
  values as stored until you **Re-derive…** it.
- **It doesn't change what the table is.** Saved filters,
  [Timeline configurations](Timeline-search-and-watchlist.md#choosing-the-timestamp-type-and-body)
  and merging are matched on the file's own columns, so adding a derived
  column never stops a table matching its saved filters or its Timeline
  configuration, or merging with its siblings.
- **It can feed another one.** Once a derived column has finished
  building it appears in the **Parse column** list as `name · derived`,
  so you can chain steps, for example a JSON field that itself holds XML.

## Adding a derived column

| From | Do this |
| --- | --- |
| A column header | Right-click the header → **Derive a column from this…** |
| The table menu | Press `C` (that is Shift+C), or right-click the table's tab and choose **Columns…**, then **Show, hide & order** → **Add derived column…** |
| The detail pane | Right-click a field inside a JSON or XML document → **Add as a column** |
| After an import | When a column looks like a timestamp Winnow can't already read, a notice says so; click **Add datetime column**. When the table has a date in one column and the time in another, the notice offers **Combine into a timestamp** (see [A date and a time in two columns](#a-date-and-a-time-in-two-columns)) |
| A whole document | Right-click the header → **Flatten JSON/XML into columns…**, or right-click a document node in the detail pane → **Flatten this document into columns…** |

**Add as a column** in the detail pane adds the column straight away with
no dialog, named after the field (`user.name`, `LogonType`); if that name
is taken it becomes `LogonType 2`.

### The Add derived column dialog

The dialog has two sides. Down the left is a list of what you can make,
grouped as **Time**, **Extract**, **Decode**, **Combine** and **Join**;
click one and the right side shows everything about it. The dialog stays
the same size and in the same place whatever you pick, so nothing jumps
while you try different options.

1. Pick what to make from the list. Every operation in the tables below
   has its own entry, except the timestamp formats: they share one entry,
   **Parse a timestamp**, and you choose the format from its **Format**
   list: the built-in formats, then **Your formats** (the ones you saved,
   and **Custom pattern** for writing a new one; see
   [Custom patterns](#custom-patterns)).
2. **Parse column** — the column to read. Opened from a header it is that
   column. Opened from the table menu it starts on the first column that
   looks like a timestamp: a datetime column, else one whose values or
   name (`visit_time`, `Created`, `Epoch`) suggest a time, else the first
   column.
3. The settings box under it: a line on what the operation does, then its
   own settings, if any (required ones are marked `*`). When there are
   more settings than fit, the box scrolls and its bottom edge is shaded.
4. **New column name** — prefilled as `Column (parsed)`, `Column
   (extract)`, `Column (decoded)`, `Column elapsed`, `Date + Time` and so on. A name the table already has, in
   any capitalisation, is refused.
5. Check the **Preview**, then click **Add column**.

The dialog opens on **Parse a timestamp**. Winnow tries every format
against the column and picks the best one for you, saying so under
**Format**: *Suggested: Unix epoch — 100% of sampled values parse.* Check
the preview anyway. Some numbers are valid in two formats (see
[Ambiguous numbers](#ambiguous-numbers)). A column of small numbers, such
as a record number or an event ID, gets *No format detected — pick one to
see what it produces.* instead of a suggestion (see
[Counters are not suggested](#counters-are-not-suggested)). Once you pick
a format yourself, changing to a different entry and back keeps it; a new
**Parse column** gets a new suggestion.

**Finding an entry.** Type in the **Search…** box at the top of the list,
where the cursor starts, to narrow it: `json`, `base64`, `lookup`. A
timestamp format is found through **Parse a timestamp**, which then shows
the format that matched (`filetime` shows *Windows FILETIME*); click it
and that format is picked. Your saved formats are found by name the same
way. The arrow keys move through the list, and
`Enter` in the search box picks the first match. `Esc` clears the
search; with the search empty, it closes the dialog.

**Searching the lists.** **Parse column**, **Format** and an operation's
own lists (**Lookup table**, **Its key column**, **Value to bring back**,
**+ column…** and the rest) open with a search box once they hold more
than five choices. Type any part of a name (`user` finds `UserId` and
`UserName`), and `Enter` takes the top match. Every word you type
has to appear, in any order, so `logon type` finds `LogonType`. The
**Format** list also matches its group names, so `your` lists the
formats you saved. Typing on a list that has the focus starts the search
with that letter. `Esc` closes the list and leaves the choice as it was.
More in [Searching a drop-down list](Settings-and-shortcuts.md#searching-a-drop-down-list).

**Pinning favourites.** Point at an entry and click the ☆ beside it to
pin it to a **Pinned** section at the top of the list, in the order you
pin them. A pinned entry leaves its group while it is pinned; click its ✕
to put it back. Pins stay in this browser, for every case, like the tags
pinned to the row menu.

The preview shows up to ten real values and what each becomes; a value
that won't convert shows *can't parse*. **Date and time columns** and
**Combine columns** show every value they read, as in
`05/03/2026 + 13:22:01 → 2026-03-05 13:22:01`. The verdict under it counts
the failures in a sample of up to 200 values. **This view** samples the
rows your current filters leave and **Whole table** samples from the top of
the table; the dialog starts on **This view** when you have filtered.
Operations that read several columns at once (Combine, Compare) always
preview against the whole table, and the dialog says so.

### While it fills in

The new column appears at once, right after the column it was derived
from, and the tooltip on the ƒ beside its name says *building…* while
Winnow works through the table. When the job finishes the values appear where you are, without
switching tables; your scroll position and picked rows stay as they were.
Progress shows in the jobs panel, the same place imports appear, on a row
marked **deriving** (an import's row says **importing**), and the ✕ on
that row cancels. Winnow builds columns and imports files two at a time
between them, so a column can wait for a turn behind a large import; the
jobs waiting are counted on a **queued** row, which says "waiting to
derive" when they are all columns. Cancelling an add removes the column;
you can add it again at any time.

When the job finishes, a notice gives the number of rows read and, if any
failed, how many values were not found. A row whose input was blank is not
a failure. If some values failed, the header's right-click menu offers
**Show N unparsed rows** (for a timestamp) or **Show N rows without this
field** (for an extracted or looked-up value), which filters the grid to
exactly those rows.

## Timestamps

Every timestamp operation writes the same shape: `YYYY-MM-DD HH:MM:SS`,
with a six-digit fraction (`.ffffff`) when the source carries sub-second
precision. That is what makes the column sort correctly as text, from an
index, and line up with every other datetime column in the case. Rows in
the same second sort by their fraction. A column
the import already recognized as datetime (US-style `1/5/2024 1:22:01 PM`,
for one) sorts chronologically without one; deriving it is still worth it
for a very large table you sort often, since an ISO column sorts faster. How it is *displayed* is
a separate choice: right-click the header to pick a display format, or set
the default in [Settings](Settings-and-shortcuts.md).

**Fractions of a second are shown.** When the column's values carry a
fraction of a second, the default display format, `YYYY-MM-DD HH:MM:SS`,
shows it: to the millisecond (`2025-11-25 19:46:40.087`) when no value
goes past the millisecond, otherwise to the microsecond
(`2025-11-25 19:46:40.087123`). A Unix epoch in milliseconds shows its
milliseconds this way, rather than every row in a second showing that same
second. A column whose values are all whole seconds is shown to the second,
and so is a fraction of all zeros, such as the `.000000` FILETIME writes for
a whole second. Every other display format is kept as it is: a case set to
`MM/DD/YYYY HH:MM:SS` shows the column that way, and one set to
`YYYY-MM-DD HH:MM:SS.mmm` shows milliseconds. To see the column to the
second, pick `YYYY-MM-DD HH:MM:SS` from its header's right-click menu. The
menu ticks the format the column is shown in.

**Time zones.** Epoch-style values (Unix, FILETIME, WebKit, Mac, .NET) are
UTC by definition. A value that carries its own offset (`Z`, `UTC`, `GMT`,
`+02:00`, `+0200`, `+02`) is converted to UTC. A value with no zone is kept
exactly as written, unless you fill in **Source UTC offset** (`-05:00`,
`+0530`, `+5`), a fixed offset Winnow subtracts to reach UTC. An offset in
the value wins over the setting. Winnow never guesses daylight saving: in
the ISO 8601, dd Mmm yyyy, Mmm dd yyyy and US formats and in custom patterns, a value ending in a zone it
can't convert, such as `EST` or `Europe/Paris`, counts as unparsed rather
than being read as if it were UTC. RFC 2822 dates convert the zones that
standard defines (`UT`, `GMT`, `Z`, `EST`/`EDT`, `CST`/`CDT`, `MST`/`MDT`,
`PST`/`PDT` and `+hhmm` offsets, plus `UTC`); any other zone, such as `CET`,
`AST` or a single military letter, counts as unparsed. `-0000` means the
time is UTC and the sender's own zone is unknown, so it is kept as UTC and
**Source UTC offset** doesn't shift it.

| Operation | Accepts | Example input → output |
| --- | --- | --- |
| **Unix epoch** | Seconds, milliseconds, microseconds or nanoseconds since 1970, with an optional fraction. Nanoseconds are kept to the microsecond, the finest the stored shape holds. **Unit**: `auto`, `s`, `ms`, `us`, `ns` | `1704461121` → `2024-01-05 13:25:21`<br>`1704461121087` → `2024-01-05 13:25:21.087000`<br>`1704461121.5` → `2024-01-05 13:25:21.500000` |
| **Windows FILETIME** | 100-ns ticks since 1601: decimal, `0x` hex, or bare hex that contains a letter | `133489347210000000` → `2024-01-05 13:25:21.000000`<br>`0x01DA3FD5B5A3E000` → `2024-01-05 12:50:06.885068` |
| **WebKit/Chrome epoch** | Microseconds since 1601 (Chromium History, Cookies, Downloads) | `13348934721000000` → `2024-01-05 13:25:21.000000` |
| **BSD syslog (Mmm dd hh:mm:ss)** | Year-less syslog lines. **Year of first line** is required | `Dec 31 23:59:59 host sshd[2]: …` → `2023-12-31 23:59:59` |
| **ISO 8601** | `YYYY-MM-DDThh:mm[:ss]`, `T` or a space, fraction with `.` or `,`, optional zone | `2024-01-05T13:22:01+02:00` → `2024-01-05 11:22:01`<br>`2024-01-05T13:22:01.5Z` → `2024-01-05 13:22:01.500000` |
| **dd Mmm yyyy hh:mm:ss** | `05 Jan 2024 13:22:01` or `5-Jan-2024 …`, English month names, optional zone | `5-Jan-2024 13:22:01 +0200` → `2024-01-05 11:22:01` |
| **Mmm dd yyyy hh:mm:ss** | Month first, abbreviated or in full, the day plain or with `st`/`nd`/`rd`/`th`, optional comma, seconds and fraction optional, optional AM/PM and optional zone | `Jul 28th 2026 01:02:22` → `2026-07-28 01:02:22`<br>`July 28, 2026 1:02 PM` → `2026-07-28 13:02:00` |
| **Compact YYYYMMDDhhmmss** | 14 run-together digits | `20240105132201` → `2024-01-05 13:22:01` |
| **Mac absolute (Cocoa) time** | Seconds since 2001-01-01; negative for earlier dates; `0` counts as unparsed | `726153721` → `2024-01-05 13:22:01` |
| **Excel serial date** | Days since 1899-12-30, fraction = time of day, rounded to the second | `45296.5576` → `2024-01-05 13:22:57` |
| **.NET ticks** | 100-ns ticks since 0001-01-01 (`DateTime.Ticks`), decimal | `638400581210000000` → `2024-01-05 13:28:41.000000` |
| **Apache access log** | `dd/Mmm/yyyy:hh:mm:ss +zzzz`, brackets optional | `[05/Jan/2024:13:22:01 +0100]` → `2024-01-05 12:22:01` |
| **RFC 2822 (email date)** | Email and HTTP dates; two-digit years 50–99 are 19xx, 00–49 are 20xx; a zone RFC 2822 doesn't define (`CET`, `IST`…) counts as unparsed | `Fri, 05 Jan 2024 13:22:01 -0500` → `2024-01-05 18:22:01` |
| **US MM/DD/YYYY hh:mm:ss** | US dates, seconds optional, optional AM/PM in any common spelling (`PM`, `pm`, `p.m.`) and optional zone | `1/5/2024 1:22:01 PM` → `2024-01-05 13:22:01` |
| **dd-mm-yyyy hh:mm:ss** | Day-first dates with dashes, the day and month one or two digits, seconds and fraction optional, optional AM/PM and optional zone. Dashes are read day first and slashes month first (the US operation above) | `23-06-2026 13:05:01` → `2026-06-23 13:05:01`<br>`5-1-2026 1:05 PM` → `2026-01-05 13:05:00` |
| **Custom pattern** | Any layout you write as a pattern (see [Custom patterns](#custom-patterns)), with optional zone | `14.03.2026 13:22:01,482` with `dd.MM.yyyy HH:mm:ss,fff` → `2026-03-14 13:22:01.482000` |

The text formats, custom patterns, BSD syslog and Excel serial dates also take **Source UTC
offset**; Unix, FILETIME, WebKit, Mac and .NET values are UTC already and
don't. With it set to `-05:00`, the ISO value `2024-01-05 13:22:01` becomes
`2024-01-05 18:22:01`.

### A date and a time in two columns

Many logs keep the date in one column and the time of day in the next.
**Date and time columns** (under **Combine** in the dialog's list) makes
one timestamp of the two in one step:

1. Right-click either column's header → **Derive a column from this…**.
2. Winnow sees what the two columns are and says so under **Format**:
   *“Date” holds dates and “Time” holds times of day.* Click **Combine
   them into one timestamp**.
3. Check the preview, then click **Add column**.

If you pick **Date and time columns** from the list yourself, its settings
start filled in the same way, or with **Combine with** on *Pick a column…*
when no column looks like the other half. After an import, a notice offers
the same thing when a table has such a pair and no complete timestamp of
its own.

| Setting | What it does |
| --- | --- |
| **Combine with** | The column holding the other half. The **Parse column** can be the date or the time; the order doesn't matter. With several pairs, Winnow picks the one named alike: `Created Time` for `Created Date` |
| **Date order** | How a date written all in numbers with the year last is read. `auto` reads slashes month first, and dashes and dots day first, so `1/5/2024`, `5-1-2024` and `5.1.2024` are all January 5. `month first` and `day first` apply to all three. Dates with the year first or a month name don't need it |
| **Source UTC offset** | As for the other timestamp formats, for a time with no zone of its own |

Winnow sets **Date order** from dates across the whole table, so one
`25/12/2024` anywhere it looks makes the column `day first`. When every day
in the log is 12 or lower, nothing in the data says which number is the
month, and it stays on `auto`: check the first dates in the preview.

| Half | Accepts |
| --- | --- |
| Date | `2024-01-05`, `2024/1/5`, `1/5/2024`, `05.01.2024`, `01/05/24` (50–99 are 19xx, 00–49 are 20xx), `20240105`, `5-Jan-2024`, `Fri, January 5th, 2024`. A two-digit year with dashes (`24-01-05`) is read only once you choose a **Date order** |
| Time | `13:22`, `13:22:01`, `1:22:01 PM`, a fraction after `.`, `,` or `:` (`13:22:01:123`), and `132201` or `92201` for 09:22:01. A zone after it is converted to UTC, as in the other formats |

A spreadsheet or a database often gives a date column a midnight
(`2024-01-05 00:00:00`) and a time column a day of its own (`1899-12-30
13:22:01`, or 1900-01-01 or 1970-01-01). Winnow leaves both out, so those
two make `2024-01-05 13:22:01`.

Everything else is left empty and counted as unparsed rather than guessed
at: a row with a date and no time, a date column that has times of its
own, four digits such as `1322` (13:22 in one tool, 00:13:22 in another),
or a zone such as `EST`. For a layout this doesn't read, join the two with
**Combine columns** (see [Combining columns](#combining-columns)), then
derive a timestamp from the result with a
[custom pattern](#custom-patterns).

### Custom patterns

When no built-in format reads a column, choose **Custom pattern** at the
bottom of the **Format** list and write the layout in **Pattern**, the way
Timeline Explorer and the EZ Tools take one: `dd.MM.yyyy HH:mm:ss` reads
`14.03.2026 13:22:01`. The line under the box says what the pattern reads,
written for 14 March 2026 at 13:22:01 (*Reads values like 14.03.2026
13:22:01*), so you can see which number is the day and which the month,
or says what is wrong with it. The preview shows what it makes of the
column.

| Letters | Read as | Example |
| --- | --- | --- |
| `yyyy`, `yy` | Year: four digits, or two (`50`–`99` are 19xx, `00`–`49` are 20xx) | `2026`, `26` |
| `MM`, `M` | Month as a number | `03`, `3` |
| `MMM`, `MMMM` | Month name in English, abbreviated or in full (either is read for either) | `Mar`, `March` |
| `dd`, `d` | Day of the month | `14` |
| `ddd`, `dddd` | Weekday name, read and skipped | `Sat`, `Saturday` |
| `HH`, `hh`, `H`, `h` | Hour | `13`, or `01` with `tt` |
| `mm`, `m` | Minute | `22` |
| `ss`, `s` | Second | `01` |
| `fff` (any number of `f`) | Fraction of a second, any number of digits | `482` |
| `tt` | AM or PM, in any common spelling (`PM`, `pm`, `p.m.`) | `PM` |
| `zzz`, `Z`, `K` | Time zone: `Z`, `UTC`, `GMT` or an offset (`+02:00`, `+0200`, `+02`, `GMT+2`) | `+01:00` |
| `'text'` | Text the values carry, as written; `\` before one character does the same | `'at'` |
| `T` | A literal `T`, as in `yyyy-MM-ddTHH:mm:ss` | `T` |
| a space | One or more spaces or tabs | |
| anything else | Itself: `-`, `/`, `.`, `:`, `,`, `[` and so on | |

The letters are read the way people write a layout, not only the way .NET
reads them:

- **`mm` is the minute next to an hour or a second, and the month
  anywhere else**, in either case. `dd-mm-yyyy hh:mm:ss` and
  `dd-MM-yyyy HH:mm:ss` mean the same thing, and so does
  `YYYY-MM-DD HH:MM:SS`, the way Winnow's display formats are labelled.
- **`hh` and `HH` are the same.** An hour is read from 0 to 23, and made
  12-hour only by an AM/PM in the value, which the pattern reads with `tt`.
- **A number next to another number is its full width.** In
  `yyyyMMddHHmmss`, `MM` is always two digits. Elsewhere `dd` also reads
  `5`, and `d` also reads `14`.
- **A fraction may be missing.** In `ss.fff`, a value without the dot and
  the digits still reads, and either `.` or `,` may come before them.
- **Upper case `YYYY`, `DD` and `SS` work too.** Three or more `S` are a
  fraction, as in Java's `HH:mm:ss.SSS`.

A pattern written with `%` signs is read as strftime instead (Python, C,
plaso): `%d-%m-%Y %H:%M:%S`. Winnow reads `%Y %y %m %b %B %d %e %a %A %H
%I %M %S %f %p %z %Z`, the shorthands `%T` (`%H:%M:%S`), `%R`, `%F`
(`%Y-%m-%d`) and `%D`, and `%%`. Other letters in a strftime pattern are
literal text.

A pattern needs a year, a month and a day. Text that isn't one of the
letters above has to be quoted: `dd MMM yyyy 'at' HH:mm` reads
`14 Mar 2026 at 13:22`, and an unquoted word is refused with a message
saying to quote it. A year-less syslog stamp is read by **BSD syslog**
instead.

The pattern has to cover the whole timestamp, so a value that goes on
past it counts as unparsed rather than losing part of its time:

- A date-only pattern such as `dd-MM-yyyy` doesn't read
  `14-03-2026 13:22:01`. Reading it would put every row at midnight.
- A pattern without `tt` doesn't read `1:22:01 PM`, which would come out
  twelve hours early.
- A pattern that stops at the minutes or the seconds doesn't read a value
  with seconds or a fraction after them. Add `:ss` or `.fff`.

Anything else after the timestamp is left alone, so a pattern can read the
start of a whole log line. A zone after it is converted to UTC, as with
the built-in formats, and **Source UTC offset** shifts a value that has no
zone.

**Save as a format…** beside the pattern keeps it: name it, and it joins
the **Format** list under **Your formats** for every case on this machine,
and Winnow tries it when it suggests a format. A saved format wins a tie
with a built-in one, so `dd/MM/yyyy` is suggested over the US format for a
column where every day is 12 or under, which both read. Saved formats are
listed, edited and deleted in
[Settings → Timestamps](Settings-and-shortcuts.md#parsing-formats).

A column made with a pattern keeps the pattern, not a link to the saved
format: its ƒ tooltip shows it (*Custom pattern dd.MM.yyyy HH:mm:ss,fff*),
**Re-derive…** lets you correct it, and it travels in a session to a
machine that has never seen the format. Editing or deleting the saved
format changes no column.

### Auto-ranging epochs

With **Unit** on `auto`, Winnow tries seconds, then milliseconds, then
microseconds, then nanoseconds, and keeps the one unit whose result falls
between 1990 and 2100. The units are a thousand times apart, so at most one
fits. The same 1990–2100 window applies to every numeric format (Unix,
FILETIME, WebKit, Mac, Excel, .NET) and to Compact and RFC 2822 values: a
value outside it counts as unparsed even if you pick the unit yourself.
That is deliberate. A `0`, a `-1` or a stray counter in a timestamp column
should show up as a failure, not as a date in 1970.

### Ambiguous numbers

Some numbers are valid in two formats. Unix seconds and Mac absolute time
overlap, and so do nanosecond Unix epochs and .NET ticks. Both formats
then report a high match rate, and the suggestion is only the first of
them. Compare the preview with a time you already know for one row before
you add the column.

### Counters are not suggested

Mac absolute time counts seconds from 2001-01-01, which is inside the
1990–2100 window, so any small number converts: `1` becomes
`2001-01-01 00:00:01`. A record number, an event ID, a process ID or a
duration would all match it completely. The suggestion, and the notice
after an import, therefore skip Mac absolute time for values below
`100000000` (March 2004), and skip Excel serial dates for whole numbers,
which in a log are far more often IDs or ports than dates. Both formats
still convert those values when you choose them yourself under
**Format**.

### Year-less syslog

BSD syslog lines carry no year. Set **Year of first line** (it starts as
the current year) and Winnow works down the table in file order, adding a
year each time the month goes backwards, so `Dec 31` followed by `Jan 1`
lands in the next year. This assumes the lines are in the order they were
written: an out-of-order line whose month is earlier than the line before
it is put in the following year. `Feb 29` in a year that isn't a leap year
counts as unparsed. If the year was wrong, use **Re-derive…** (below) to
change it in place.

## Extracting part of a value

The entries under **Extract** pull one piece out of each row:
**JSON field**, **XML field** or **Regex capture**. A row that doesn't
have the field, or doesn't match, is left empty and counted in **Show N
rows without this field**.

The easiest way to get a path right is not to type it: open the detail
pane (`d`), right-click the field inside the document, and choose **Add as
a column** or **Copy path**.

### JSON paths

| Path | Means | From `{"user":{"name":"alice"},"items":[{"id":7}],"odd.key":{"value":"x"},"props":[{"Name":"UserAgent","Value":"curl"}]}` |
| --- | --- | --- |
| `$.user.name` or `user.name` | A key inside a key. The leading `$` is optional | `alice` |
| `items[0].id` | Array item by position, counting from 0; `[-1]` is the last | `7` |
| `["odd.key"].value` | A key that contains a dot, bracket or quote, quoted | `x` |
| `props[Name='UserAgent'].Value` | The entry of a list whose `Name` is `UserAgent`, wherever it sits in the list | `curl` |
| `user` | A whole object or array comes out as JSON text | `{"name": "alice"}` |

A JSON `null` gives an empty cell; a missing key gives no value at all.

The `[Name='…']` form is for lists of Name/Value pairs, such as an M365
audit record's `ExtendedProperties`, an EvtxECmd `Payload`'s
`{"@Name": …, "#text": …}` entries, or Azure AD's `ModifiedProperties`.
The order of their entries changes from one row to the next, so
`props[3].Value` can be a different field in every row, where
`props[Name='UserAgent'].Value` is always the same one. When you click or
flatten, Winnow writes this form for you when every entry of a list has a
`Name` or `Key` (in any case, with or without a leading `@`), no two
entries share a name, and at least one entry has a value beside its name:
`Value`, `#text`, or another key with "value" in it, such as `NewValue`.
The column is named after the entry: `props[Name='UserAgent'].Value` is
`UserAgent`, `Data[@Name='LogonType'].#text` is `LogonType`, and
`ModifiedProperties[Name='StrongAuth'].NewValue` is `StrongAuth.NewValue`.
Any other list, such as a list of files that each have a `name` and a
`size`, is addressed by position.

JSON fields are also read from values that are nearly JSON, when the whole
value is one document: Python-style lists and dicts
(`[{'Name': 'UserAgent', 'Value': None}]`, where `None` gives an empty
cell), a raw line break in a string, an unescaped backslash, and a trailing
comma. Such a value is read up to 1,000,000 characters; strict JSON is read
up to 8 MB. Reading these is slower than reading strict JSON, so a column
of them takes longer to fill.

### XML paths

| Path | Means |
| --- | --- |
| `Event/System/EventID` | Elements from the root down, separated by `/` |
| `Event/System/Provider@Name` | A trailing `@` reads an attribute instead of the text |
| `Event/EventData/Data[@Name='LogonType']` | The `Data` element whose `Name` attribute is `LogonType` |
| `Event/EventData/Data[1]` | The second `Data` element (positions count from 0) |

Paths start at the document's root element and are case-sensitive.
Namespaces are ignored, so you write `Event`, never
`{http://schemas.microsoft.com/…}Event`. A cell holding several top-level
elements is read too, and its paths start at the first of them.

The `[@Name='…']` form is what makes Windows event XML usable. Every field
in `EventData` is a `<Data Name="…">` element, and positions shift from one
event ID to the next, so `Data[@Name='LogonType']` gives a column that
means the same thing in every row, where `Data[8]` would not. When you
click or flatten, Winnow writes this form for you whenever a repeated
element has a `Name`, `Key` or `ID` attribute that tells its copies apart,
and names the column after the attribute value (`LogonType`).

A document containing `<!DOCTYPE` is never parsed and counts as having no
fields, and so does a cell over 8 MB.

### Flattening a whole document

**Flatten JSON/XML into columns…** samples 200 rows of the column and lists
every field it found, with its path, an editable column name, how many of
the sampled rows had it (**coverage**) and an example value. Fields present
and non-empty in every sampled row start ticked; use **Select all** and
**Select none** for the rest, then **Add columns**. All the ticked columns
are built in one pass over the table, and the batch is all-or-nothing: if
one name collides, nothing is added. The header menu offers Flatten only
when the cells on screen start like a document (`{`, `[` or `<`), and only
on a single table, not a merged one.

### Regex capture

**Regex** is searched for anywhere in the value, using Python syntax, and
is case-sensitive unless it starts with `(?i)`. What lands in the column
is the first capture group, or the whole match if there is no group.
**Capture group** picks a different numbered group; **Named group** picks
a `(?P<name>…)` group by name, which keeps working if you later edit the
pattern and the numbers shift. Patterns are limited to 512 characters.
A capture that is always a number, such as a size, a count or a status
code, gives a number column that sorts by value (see
[What a derived column is](#what-a-derived-column-is)).

| Regex | Input | Output |
| --- | --- | --- |
| `^\w+://([^/:]+)` | `https://evil.example.com:8443/x` | `evil.example.com` |
| `(?P<method>\w+) (?P<path>\S+) (?P<status>\d+)` with **Named group** `status` | `GET /index.html 200` | `200` |

When a pattern names its groups, the dialog offers *This pattern names 3
groups — make a column for each?*, with a box and a name per group and
sample values under each. Leave them ticked and the button becomes **Add 3
columns**: one pass over the table, one column per group. **New column
name** steps aside while any are ticked, since each group's column takes
the name beside it.

### Patterns Winnow refuses

Some patterns can take minutes on a single unlucky value, and Python's
regex engine can't be interrupted once it starts. Winnow refuses those
before they run, with a message saying why. The shape to avoid is a
repeated group whose repetitions could divide the same text up in more
than one way:

| Refused | Use instead |
| --- | --- |
| `(\w+\s?)*` | `(\w+\s)*`, or one class: `[\w\s]*` |
| `(\w+\.?)+` | `(\w+\.)+` |
| `(\w+\s?){0,50}` | A fixed limit doesn't help; end each repetition at a character it can't match |

The common delimited shapes pass: `(\.[a-z]+)*`, `([a-z0-9-]+\.)+`,
`(?:[^,]*,)*`, `(\S+\s+){3}`. The same check applies to the regex filter,
search and `REGEXP` in the SQL pane.

## Decoding a value

The **Decode a value** type turns an encoded value back into the text it
stands for: **URL decode** or **Base64 decode**. Neither empties a value it
can't decode. That value is copied unchanged, so these columns never have
unparsed rows.

### URL decode

**URL decode** turns percent-encoding back into the text it stands for,
the way the web server read the request:

| Input | Output |
| --- | --- |
| `cmd%3Dwhoami%26x%3D%2Fetc%2Fpasswd` | `cmd=whoami&x=/etc/passwd` |
| `q=hello+world%21` | `q=hello world!` |
| `caf%C3%A9` | `café` |

**Treat + as a space** is on by default, which is right for a query string
or a form post. Turn it off for a URL path, where `+` is a plus. An encoded
plus, `%2B`, is a plus either way.

Nothing in a value is lost. Text that isn't an escape (`100%`, `%zz`) stays
as it is, and so does an escape that isn't valid UTF-8, such as Latin-1's
`caf%E9` or the overlong `%C0%AE` of a directory traversal:
`%C0%AE%C0%AE%2Fetc` becomes `%C0%AE%C0%AE/etc`.

Each value is decoded once, so a double-encoded `%252F` comes out as
`%2F`. To decode it again, derive a second **URL decode** column from the
first.

### Base64 decode

**Base64 decode** reads both alphabets, standard (`+` and `/`) and
URL-safe (`-` and `_`, as in a JWT), with or without the `=` padding, and
ignores line breaks.

| Input | Output |
| --- | --- |
| `aGVsbG8gd29ybGQ=` | `hello world` |
| `eyJhbGciOiJIUzI1NiJ9` | `{"alg":"HS256"}` |
| `SQBFAFgAIAAoAE4AZQB3AC0ATwBiAGoAZQBjAHQAIABOAGUAdAAuAFcAZQBiAEMAbABpAGUAbgB0ACkA` | `IEX (New-Object Net.WebClient)` |

**Text encoding** is **auto** by default. It reads UTF-8, or UTF-16LE when
the bytes look like it. PowerShell's `-EncodedCommand` is UTF-16LE, so it
comes out as the command. A UTF-16LE value in a script other than Latin,
such as Cyrillic, isn't recognised automatically; choose **utf-16le** for
it.

A value that isn't base64 (`hello world`, `C:\Windows`) is copied
unchanged, and so is one that decodes to something other than text, such
as binary or `AAAA`, which is three zero bytes. A short ordinary value can
still be valid base64 by accident: `WS01` decodes to `Y-5`. Use this on a
column that holds base64, and check the preview.

The value has to be base64 as a whole. For a command line such as
`powershell -enc SQBFAFgA…`, first take the encoded part out with a
**Regex capture** such as `(?i)-(?:e|ec|enc|encodedcommand)\s+(\S+)`, then
derive **Base64 decode** from that column.

## Combining columns

| Operation | What it does | Example |
| --- | --- | --- |
| **Date and time columns** | One timestamp from a date column and a time column (see [A date and a time in two columns](#a-date-and-a-time-in-two-columns)) | `Date` = `1/5/2024`, `Time` = `1:22:01 PM` → `2024-01-05 13:22:01` |
| **Combine columns** | The **Parse column**, then each column under **Then add**, in order, as one piece of text with the **Separator** between them. The separator is used exactly as you type it: it starts as a space, and an empty box puts nothing between the values. **Skip empty cells** (on to start with) leaves a blank cell and its separator out; turn it off to keep every column's place. All blank stays blank | `Domain` = `CORP`, `User` = `jdoe`, separator `\` → `CORP\jdoe`; `Domain` blank → `jdoe` |
| **First non-empty value** | The **Parse column**, then each column under **Then try**, in order; the first that isn't blank wins. All blank stays blank. When every column is a datetime column, the first time wins and the result is a datetime column, whatever format each column stores its times in (see [What a derived column is](#what-a-derived-column-is)). On a merged table the columns can each be in different tables (see [Derived columns on merged tables](#derived-columns-on-merged-tables)) | `SubjectUserName` blank, then `TargetUserName` = `alice` → `alice`; `TimeCreated` blank, then `Timestamp` = `1/5/2024 1:25:21 PM` → `2024-01-05 13:25:21` |
| **Row as JSON** | The **Parse column** plus the listed **Columns** as one compact JSON object per row, for pasting into a ticket or a note. Every other column starts listed; remove what you don't want. **Skip empty cells** leaves blanks out. On a merged table the list includes the **From table** column, so each object can say which table its row came from | `{"Host":"WS01","EventId":4624,"Code":"007"}` |

In **Row as JSON**, a cell is written as a bare number only when that
number reads back exactly as the cell did, so `4624` is a number while
`007` and `1.10` stay strings.

On a merged table with a **From table** column, that column starts in
**Row as JSON**'s list like the others. Each row's object then names its
table the way the merge does, by its nickname if it has one:
`{"Host":"WS01","From table":"DC01 Security","EventId":4624}`. Remove
**From table** from the list to leave it out. If you rename a table
later, Winnow recomputes the column on that table so the name in the
JSON stays the same as the **From table** column.

## Comparing two times

**Duration between two columns** (under **Time** in the dialog's list) stores
**Parse column** minus **Subtract column**, in seconds, negative when the
first is earlier. Both inputs should be datetime columns in ISO or US form,
which every derived timestamp is. Right-click the header to show it as `1h
23m 45s` or as plain **Seconds**: `2024-01-05 13:25:21` minus `2024-01-05
13:00:00` is `25m 21s`.

## Looking values up in another table

**Look up from another table** (under **Join** in the dialog's list) works
like VLOOKUP. The **Parse column** holds the key; choose the **Lookup
table**, **Its key column** and the **Value to bring back**.

| If several rows match | Host `SRV01`, with two `SRV01` rows in the lookup table |
| --- | --- |
| `first` — the earliest matching row | `carol` |
| `all` — every distinct match, comma-separated | `carol, dave` |

Keys match exactly, capitalisation included, and a blank key matches
nothing. A key with no match leaves the cell empty and counts in **Show N
rows without this field**. The lookup table must be a real table, not a
merge or the table you are adding the column to, and can have at most
2,000,000 rows.

## Changing and removing a derived column

All of these are on the derived column's header right-click menu.

- **Re-derive…** reopens the dialog with the column and operation fixed
  (the list shows the operation, and the rest of it is greyed out) and
  the settings editable: the wrong syslog year, a forgotten UTC
  offset, another column to try. It is offered for every derived column
  except a JSON or XML field: timestamps, combined columns, durations, a
  **Regex capture**'s pattern and group, a **URL decode**'s **Treat + as a
  space**, a **Base64 decode**'s **Text encoding**, and a lookup's table and
  columns.
  The column keeps its name, position and width. Any
  derived column built from this one is recomputed after it, and the
  notice names them.
- **Change the field path…** takes the place of Re-derive for a JSON or
  XML field: edit the path and click **Recompute**.
- **Rename derived column…** asks for the new name. The values stay as
  they are, nothing is recomputed, and the column keeps its position,
  width, display format and sort. A filter, grouping or timeframe set on
  it stays applied under the new name. Derived columns built from this
  one, including a lookup on another table that reads it, are pointed at
  the new name. The name can't be one the table already has, and Winnow
  refuses while the column, or one built from it, is still building.
  Only derived columns can be renamed; the file's own columns keep their
  names.
- **Remove derived column…** asks first, then removes it. Winnow refuses
  while another derived column is built from this one; remove that one
  first.

A rename doesn't change saved filters, default layouts, Timeline settings
or SQL queries that use the old name. Those are kept outside the case or
written by you, so update them yourself.

Cancelling a re-derive from the jobs panel keeps the column with whatever
it had computed. Its ƒ tooltip then says *incomplete — re-derive to
finish*.

## Derived columns on merged tables

A [merged table](Working-with-tables.md) shows its tables' derived columns
along with their other columns. With **Keep every column**, a column
derived on only some of the tables is shown too, and is empty in the rows
of the others, just like a column only some of the files have. With
**Only shared columns**, it's shown only when every table has a derived
column of that name. A column you derive on one table later appears in
every merge that table is in, with no need to edit the merge.

Add one while the merge is open and Winnow adds it to each member table, checking all of them first,
so a name clash on one member stops it everywhere. One job fills it in,
working through the member tables one after another; its row in the jobs
panel says which table it is on, such as `User — 2/4: b.csv`. Cancelling
it removes the new column from every member table.

The columns it reads can be any of the merge's columns, including one only
some of its tables have. A table without that column reads it as empty,
just as the merge shows that table's rows. This is what makes
**First non-empty value** useful on a merge of two tools' output: with
EvtxECmd's `TimeCreated` in one table and MFTECmd's `Created0x10` in
another, **First non-empty value** of `TimeCreated` then `Created0x10`
gives one **When** column that holds each row's own time, and a datetime
column that sorts both tables' rows together. The tables don't have to
store their times the same way: a table of ISO times with a `Z` and one
of US dates combine into one datetime column too (see
[What a derived column is](#what-a-derived-column-is)). Each table is
judged on the columns it has, so a table with only `TimeCreated` and one
with only `Created0x10` both count as all datetime columns.
A table that has none of the columns gets an empty column, which is not
counted as unparsed. The merge's **From table** column can't be derived
from, since none of the tables holds it. The exception is **Row as JSON**,
which can include it (see [Combining columns](#combining-columns)).

The preview samples the first member table that has the column, or the
merged view under **This view**. For an operation that reads several
columns, such as **First non-empty value**, it samples rows from every
member table that has any of them, so you see each column answer.

A derived column on one member table is never shown as another member's
column from its file, even when the two have the same name. If `b.csv`
derives a column called `Host` and `a.csv` has a `Host` column of its own,
the merge's **Host** is `a.csv`'s, and `b.csv`'s rows are empty there.

Two things work differently on a merge:

- **Flatten** isn't offered. Open a member table to flatten its documents.
- A lookup's **Lookup table** must be a real table, never a merge.

**Re-derive…**, **Change the field path…**, **Rename derived column…** and
**Remove derived column…** on a merge change the copy in every member table
that has the column, and leave the other tables alone.
Winnow checks all of them first: if another derived column on any member
is built from it, or the members compute it with different operations,
nothing changes. The members are recomputed by one job, one table after
another; the merged column's ƒ
tooltip says *building…* until all of them finish, and its **Show N unparsed rows**
count covers every member. Cancelling that job part-way keeps the tables it
finished, marks the one it was on *incomplete*, and leaves the rest as they
were. **Remove derived column…** says which tables it removes the column
from: all the tables in the merge, or the ones that have it. A rename on a
merge checks the new name against every member table, including one
without the column.

**Show N unparsed rows** on a merge counts the tables that have the
column. When only some tables have it and one without it has a column it
reads, the merge can't tell that table's rows from unparsed ones, so
Winnow says which table to open instead of filtering.

## Derived columns travel with the case

Definitions and values both live in the case file, so a case handed to
another analyst opens with its derived columns built. A
[session file](Sessions-and-export.md) carries the definitions only, and
loading it rebuilds the columns from the receiving case's own data. A
column whose name is already taken there is skipped with a warning. A
lookup column is recreated only if the receiving case has a table that
matches the lookup table it was built from; for a lookup table made inside
Winnow, that means the same table or a copy of it.

Saving a view as a new table copies a derived column's values into it as
an ordinary column. Winnow refuses the copy while one of the table's
derived columns is still building, because its values would come across
blank.

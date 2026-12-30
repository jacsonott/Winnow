# Ingest: CSV, raw text, JSON, SQLite, Excel, Plaso, IIS logs, key=value logs, login records, body files, secure logs, multi-line logs, gzipped files, archives, folders, drops, jobs

Every path that turns a file on disk into a `src_<id>` table, and the
background-job machinery all of them run through. Invariant #1 (source
tables are never mutated) is what they all exist to preserve.

Part of the working notes split out of [CLAUDE.md](../../CLAUDE.md) —
see [docs/notes/README.md](README.md) for the whole set.

---

- Ingesting a table out of an *external* SQLite file (Chromium's History/
  Cookies/Web Data/..., or any other .db — `ingest_sqlite_table`/
  `preview_sqlite_tables`, "Import SQLite tables…") opens that file with
  `mode=ro` — a second, separate connection from `self.db`, never touched —
  and copies rows into a normal `src_<id>` table with the same all-TEXT
  convention as CSV ingest. A column gets converted from a WebKit/Chrome
  timestamp (microseconds since 1601-01-01 — Chromium's own convention for
  every `*_time`/`*_utc` column) to a readable ISO datetime only if the
  analyst opts in per column (`timestamp_columns`, pre-checked by
  `preview_sqlite_tables`' heuristic when a column's name and sampled
  values look like one, via `_webkit_to_iso`) — never automatically, and
  never in place in the source file. The conversion keeps every
  microsecond, in integers (`…T13:07:00.123456Z`): it went through the
  float `unix_us / 1_000_000` and was then cut to the millisecond, so
  visits a few hundred microseconds apart imported as one time. A
  converted column records `subsecond` on its column entry, as a derived
  timestamp column does (docs/notes/derived.md), so the default display
  shows its fraction; a column this import did not convert carries no
  such key. A BLOB value becomes `<N bytes>`
  rather than attempting to stringify binary data. A TEXT value that is
  not valid UTF-8 is decoded with U+FFFD (`_lenient_text_factory`) and
  counted (`undecodable_values`, in the jobs toast and the log): sqlite3's
  default factory raised "Could not decode to UTF-8" mid-read, and the
  batch it was in plus every row after it were gone. And a table that
  fails before its first batch commits is dropped rather than left with
  0 rows, which is indistinguishable from a real empty import. That
  includes a failure on the very first row, which on Python 3.10 is
  raised by the SELECT's `execute()` rather than the first `fetchmany`
  (before 3.11, `execute()` steps to the first row and decodes it), so
  the `execute()` sits inside the try that drops the table too. The
  preview reads each table on its own: one this SQLite can't read (a
  virtual table whose module it lacks — Thunderbird's message index)
  comes back with an `error` and `row_count: null`, shown but not
  pickable, instead of failing the preview of the whole file. Columns come from
  `PRAGMA table_xinfo`, not `table_info` (`_sqlite_table_columns`):
  `table_info` omits GENERATED columns, so those were silently missing
  from every import; a virtual table's hidden columns stay out.
  **`mode=ro` still writes beside a WAL database** — its `-shm`, and a
  `-wal` when the copy came without one — which put files in the
  analyst's evidence folder and littered the temp folder beside every
  uploaded spool. `_open_evidence_sqlite` opens a WAL-mode file with no
  `-wal` as `immutable=1`, appended to the `sqlite_ro_uri` URI below
  (nothing to replay, and no live writer can be holding it), and one WITH
  a `-wal` by copying the pair into a private temp directory first —
  those un-checkpointed rows are evidence, so
  `immutable` (which ignores the WAL) is not an option there. Plaso
  storage still opens plain `mode=ro`; plaso writes its files closed.
- **Every read-only open is a URI, and the URI comes from
  `paths.sqlite_ro_uri` — never `f"file:{path}?mode=ro"`.** `mode=ro`
  only exists in URI form, and in a URI `#` starts a fragment, `?` the
  query and `%` an escape, so a pasted-in path does not fail on those
  characters, it opens a different file: `History#1.db` was opened as
  `History`, read-WRITE (the `?mode=ro` went with the fragment), which
  created an empty file of that name in the evidence folder and listed
  no tables; `a%41.db` opened a real neighbour called `aA.db`. Same for
  the case itself (a case under `Case #5/` read every table as missing),
  the Plaso reader, the multi-case readers and server.py's peeks at
  case files. The helper percent-encodes the path and spells Windows
  drive and UNC paths the way SQLite reads them (`file:///C:/...`,
  `file:////server/share/...` — not `Path.as_uri()`, whose
  `file://server/` SQLite refuses). An ATTACH of a URI also needs the
  ATTACHing connection opened with `uri=True` (multicase's `:memory:`
  one included): whether SQLite reads ATTACH names as URIs otherwise is
  a compile option the Linux CI build has and a Windows Python's need
  not. `tests/test_path_characters.py`, which also fails on any new
  pasted-in `file:{` in the tree.
- Excel ingest (`ingest_xlsx_sheet`/`preview_xlsx_sheets`, xlsxread.py) is
  the sheet-shaped sibling of the SQLite path — one workbook, N picked
  sheets, one background job, the same `{tables: [{table, name?}]}` option
  shape and the same frontend list (`buildUnitSettings` serves both). It
  reads through **openpyxl's read-only mode** (already a runtime dependency
  — the XLSX *export* writes through it), not a hand-rolled parser; what
  xlsxread.py owns is the typed-cell→TEXT conversion. Three traps worth
  knowing: date-styled cells convert to ISO text *unconditionally* (no
  per-column opt-in like SQLite's WebKit chips — a day-serial means
  nothing in any downstream surface) — except a serial past year 9999,
  which keeps its number: openpyxl's parser would have replaced it with
  the string "#VALUE!", so xlsxread takes the conversion over from it
  (`_own_date_conversion`, reading cells rather than values_only), the header is the first *non-empty*
  row (hand-made workbooks put titles above it) with the table sized to
  max(header, declared width) so extra data lands in `col_N` instead of
  being cut, and a formula cell in a workbook that was never opened in
  Excel imports as "" (data_only=True reads the cached result, and a
  file written by a tool has no cache). And the sheet's declared
  `<dimension>` is reset before reading (`reset_dimensions()`, in the
  reader and the picker): read-only mode treats it as the edge of the
  data, and a stale A1:B10 over 3 columns and 101 rows imported 2
  columns and 9 rows with ragged 0. The declared size is still the
  picker's row estimate and a floor on the width — so the picker can
  under-count a sheet whose declaration is stale, but the import can't.
  A sheet that declares no size at all (openpyxl's write-only mode and
  many tools' writers leave it out) is counted off its `<row>` tags in
  the raw XML (`_count_rows`), not through `iter_rows`: openpyxl builds
  every cell to be counted and thrown away, 16 of the 20 s a 33 MB
  workbook took to list, holding the GIL so a 1 s CSV import beside it
  took 18. Note openpyxl's own `load_workbook` still parses the whole of
  such a sheet once looking for the `<dimension>` (its
  `parse_dimensions` waits for `</sheetData>`), and a workbook's shared
  strings are read in full on open — the rest of the listing's time,
  out of reach without bypassing openpyxl. Rows shorter than the header are
  normal Excel storage (trailing empties aren't stored) and pad silently;
  only wider rows count as ragged. `.xlsm` imports (same container,
  macros never executed); legacy binary `.xls` is deliberately out of
  scope. Like SQLite files, workbooks are excluded from directory import
  — which sheets to pull is a per-file choice.
- **A gzipped single file** (`winnow/gzipped.py`) is read as the file
  inside it, by the reader that file's NAME asks for: `events.json.gz` is
  json, `u_ex240501.log.gz` an IIS log, `hostd.0.gz` the esxi_logs
  plugin's, `messages.gz` raw text. Two rules, deliberately split:
  **routing is by name** (`inner_name`/`routing_name`, whose one job is to
  refuse a TARBALL — `.tar.gz` and `.tgz` are many files and stay
  archive.py's), **decompressing is by content** (`is_gzip`: the first two
  bytes, so a gzip stream under any name is unwrapped and a `.gz` that
  isn't one is read as it is). The client keeps the same split
  (merge.js's `gzipInner`, `importKindFor`).
  Every reader wants a real file on disk — JSON's two passes, an encoding
  sniff that seeks, sqlite3 and openpyxl, a plugin parser that takes a
  path — so the import writes a decompressed copy into a private mkdtemp
  under the INNER name and reads that: the name is where an IIS format, a
  SQLite table's `<stem>.<table>` default name and a plugin's log type
  come from. **Where the decompression happens is two places on purpose.**
  `reads_gzipped` wraps every `Store.ingest_*` that takes a path, so the
  by-path routes, a session re-import and the association quick look all
  work without remembering to; the JOB WORKER decompresses first (one
  copy for a multi-table sqlite/xlsx job, a progress bar and a cancel
  point while it runs), which makes the decorator a two-byte check there.
  The table records the `.gz`, not the copy — `recorded_path`, the
  mechanism an upload's spool already uses, in a `finally` so rows a
  failed read kept say so too.
  **`file_hash` is the hash of the CONTENT** (the copy's), so the same
  evidence has one fingerprint compressed or not and a session recorded
  against `events.json` matches a case that imported `events.json.gz`;
  `_content_hash` is what re-checks a path that way
  (`_reimport_session_source` compares it before reading, and would
  otherwise refuse every gzipped source it was asked to re-import).
  Two tables sharing a hash is already handled — invariant #10 tells them
  apart by name, columns and row count.
  Untrusted input, so: the decompressed size is counted as it is written
  and stops at archive.py's 32 GB cap (`MAX_BYTES`, read inside
  `decompress` rather than bound as a default argument so a test can
  lower it), damage is a `GzipError` (a ValueError → 400 / a job error)
  with nothing imported and no partial copy — archive.py's rule, since a
  truncated file imports as if it were whole — and a disk-full OSError is
  let out as itself for diskspace.py to word. The probes that say what a
  file IS read inside it too (`looks_binary` first of all: compressed
  bytes are full of NULs, so every `.gz` was turned away as binary by the
  "other text files" gate), and the previews read a bounded DECOMPRESSED
  head (`head_and_end`, `inflate_head` for an upload's compressed head)
  with `complete` meaning "the stream ended in it" rather than "shorter
  than the cap". `_read_head` uses `read1`, not `read`: a buffered
  `read(n)` keeps going until it has n bytes, so a damaged stream raised
  with everything it had decompressed still in the buffer and a preview
  of it showed nothing at all. The folder scan matches by the inner
  extension (`events.csv.gz` under `.csv`), and the browser inflates a
  picked file's head itself with `DecompressionStream` — native, so the
  airgap rule holds — to recognise a compressed FortiGate log or a
  renamed wtmp before it uploads. tests/test_gzip_import.py,
  tests/ui/test_gzip_queue.py.
- Archive expansion (`expand_archive`, winnow/archive.py) is how support
  bundles and UAC collections come in: zip/tar/tgz/gz expand RECURSIVELY
  (per-subsystem tgz inside the bundle, gzipped rotated logs) into a
  fresh `<name>-extracted` directory beside the archive (uploads: beside
  the case file), then the DIRECTORY-IMPORT flow takes over — it already
  owns the extension/pattern gates and the sidebar folder mirror, so
  nothing is ingested by the expansion itself. Safety lives in
  archive.py, not in callers: zip-slip refused, absolute member paths
  defanged (leading slash stripped), tar non-regular members skipped,
  byte budget enforced DURING decompression (headers are never trusted),
  file-count and nesting-depth caps → `truncated: true` with a valid
  partial tree. Inner archives are deleted after expanding — the tree
  holds only real files; the original archive is never touched.
  **Damage is per member, never the whole expansion.** What a damaged
  archive raises — EOFError (a cut-off .tgz), zlib.error (a corrupt
  inner .gz; it is not an OSError), BadZipFile/TarError, LZMAError,
  NotImplementedError (Deflate64, which Windows Explorer writes for big
  members) — is none of it an ArchiveError, so each used to escape as a
  500 with half the tree on disk and every later member unextracted.
  Now a member that cannot be read or written (name too long, a file
  where a directory must go) is skipped with a reason and the rest go
  on; a partial member is deleted (a truncated file would import as if
  whole); a tar whose stream ends early keeps every member before the
  cut; an inner archive that cannot even be opened stays in the tree
  unexpanded and is not retried; only an archive that yields NOTHING is
  an ArchiveError (400). "Is it a zip" is not `zipfile.is_zipfile` alone:
  from Python 3.14 that reads the central directory as well as the end
  record, so a zip whose directory is damaged is not a zip there, and an
  inner one was left in the tree without a word while an outer one was
  refused as "not a zip, tar or gzip archive". `_kind` also takes a first
  local-file header (`PK\x03\x04`) as a zip, so opening it fails and is
  reported as damage on every Python. Disk-full stops the expansion rather than
  failing every later member. **And nothing is overwritten**: two
  members with one name, or `messages` beside `messages.gz`, used to
  leave whichever came last — the attacker-activity copy gone without a
  trace. The later one takes `name (2).ext` (`_Budget.free_path`,
  numbered per path so 200,000 repeats of one name stay linear) and is
  listed under `renamed`. The import toast names the first skipped and
  renamed member and the server log keeps them all.
  Member names are made to fit the OS they land on
  (`_member_name_for_os`): a no-op on POSIX, but on Windows a `:`
  would write an alternate data stream of the file before it and
  `?*<>|"` raise, so those, trailing dots/spaces and reserved device
  names (`aux.log` included) are rewritten with `_` — two that come
  out the same are kept apart by `free_path` like any other clash.
  Tested with the Windows rules forced, since the suite runs on POSIX.
  **Every member keeps the date the archive stored** (`_copy_stream`'s
  `mtime`: tar's `member.mtime`, zip's `date_time`, a gzip header's
  MTIME, else the `.gz` file's own). Extraction used to stamp everything
  "now", which nothing read until the secure log reader dated its
  year-less stamps from the file's modified time: an auth.log from a
  UAC tarball expanded in January dated its December lines a year late.
  The date is set on the path the member actually landed at, which
  `free_path` may have renamed. tests/test_archive_ingest.py.
- Plaso ingest (`ingest_plaso`, plasoread.py) reads a `.plaso` storage
  file — a SQLite db of serialized attribute containers — as ONE flat
  timeline table, no plaso install involved. Both on-disk generations are
  handled by looking at the `event` table's columns (`_data` JSON blobs,
  zlib-compressed when the metadata says so, vs the acstore era's real
  schema columns), never by trusting `format_version`. Fixed columns
  (Datetime/Timestamp desc/Data type/Parser/Source file/Host/User) plus
  one `Attributes (JSON)` cell for everything else — event_data's
  attribute set varies per data_type, and the JSON-extraction derived
  columns are the tool for the long tail. Events stream out ORDER BY
  timestamp, so rid order is chronological and the unsorted view stays on
  the root_virtual fast path. Unlike SQLite files and workbooks there is
  no picker — one file is one table — so `.plaso` participates in
  directory import (kind "plaso") and drag-drop directly. A malformed
  event_data row degrades to an error note in its Attributes cell, and so
  does a malformed (or NULL) EVENT row — it lands as a row with the event
  table's own timestamp and an `_winnow_error` note, so the table always
  holds every event in the file (it used to be skipped uncounted, and a
  NULL `_data` failed the whole import with a TypeError); cancel
  drops the partial source like every other ingest.
- JSON/JSONL ingest (`ingest_json`/`preview_json_file`/`_flatten_json`) has
  no fixed header row the way CSV's first line is one, so it can't type
  columns from row 1 alone — it makes **two full passes** over the file:
  pass 1 flattens every record just far enough to collect the union of
  column keys (in first-seen order), pass 2 re-reads and inserts against
  that now-fixed column set, padding "" for any key a given record doesn't
  have (same convention as a short CSV row). `_flatten_json`'s `max_depth`
  unfolds nested **objects** into dotted columns (`user.name`) but never
  arrays, at any depth — an array is always JSON-stringified into one
  column as-is, since its length can vary record to record and
  index-expanding it would make the column set itself unstable the way a
  nested object's key set usually isn't. `.jsonl`/`.ndjson` streams line by
  line (each pass); a single `.json` document has to be `json.load()`ed
  whole (no generic streaming parser in the standard library) — memory use
  scales with file size for that shape specifically.
  **A `.json` is read by its content, not its name** (`_json_file_is_lines`):
  Velociraptor, cloud audit-log exports and `jq -c` all write JSON Lines
  as `.json`, and read as one document those failed at line 2 with
  "Extra data". The first `JSON_SHAPE_PROBE_BYTES` (the encoding probe's
  1 MiB) decide: JSON Lines when the first non-blank line is a whole
  JSON value with more after it, or two non-blank lines in a row each
  are one (`_head_is_json_lines`). Neither can happen in a document json
  would accept — values end where they end, strings can't span lines,
  and two values in a row need a comma — so the check never takes a
  valid document away from the document reader; that is the property to
  keep if it is ever loosened (a fuzz over pretty-printed random
  documents flagged none). The second rule is what lets a file whose
  FIRST line is broken (a cut-off write, a tool's header line) still
  read as lines, with that line counted bad. A first line longer than
  the whole probe can't be judged from it, so the document read catches
  it instead: json's "Extra data" after a value that sat on one line,
  with the extra starting on a later line, re-reads the text already in
  memory as lines (`_json_lines_after_all`). Pretty-printed values back
  to back also stop at "Extra data" but keep that error — line by line
  they would only be every line unreadable. `.jsonl`/`.ndjson` are
  never asked: lines by name, as before. The probe decodes with
  `errors="replace"`, not `TEXT_DECODE_ERRORS`, because the cp1252
  fallback count is the import's report of what it read.
  **The column set is capped at `JSON_MAX_COLUMNS` (1,000).** SQLite
  refuses a table past 2,000 columns, and ONE record with more keys than
  that (attacker-chosen HTTP header names, an environment dump) failed
  the whole import. Past the cap, the first 999 keys (first-seen order)
  stay columns and every later key folds into one `Other fields (JSON)`
  cell per record — a JSON object of just that record's overflow keys,
  empty when it has none — so nothing is dropped and the structparse
  ops lift any of them back out. `_json_column_plan` builds the same
  plan for preview and ingest, so the preview shows the real table.
- **A JSON cell holds what the file said, all of it.** Every evidence
  read goes through `_json_loads`/`_json_load`, never a bare
  `json.loads`, for two reasons. *Numbers* are parsed to `_JsonNumber`,
  a str holding the literal: through float() 1.10 became 1.1, 1e5
  became 100000.0, 1E400 became inf, and an integer past Python's
  4,300-digit limit raised and failed the file. Inside a container that
  is stored as JSON text a number must still be written unquoted, and
  json.dumps cannot write a value raw, so `_json_text` is a writer of
  our own — byte-for-byte json.dumps(ensure_ascii=False) otherwise,
  pinned by a test, because every existing import's cells have that
  shape. It recurses (measured twice as fast as an explicit stack, and
  faster than the per-call json.dumps it replaced) for 200 levels, then
  hands off to an iterative copy, since json accepts documents thousands
  of levels deep. *Two values for one column* — a key named twice in one
  object (json.loads keeps the last), or a literal `"process.name"` key
  beside a nested `process.name` — used to keep whichever came last, so
  whoever wrote the record chose what the analyst saw. The first keeps
  the name, the next takes `_1`, `_2`… (sanitize_columns' suffix), and
  `key_collisions` counts the records it happened in (preview status
  line, jobs toast). A duplicated key inside a container stored as text
  is written twice, as the file had it.
- **IIS web server logs are recognised by name, not by extension**
  (`iisread.log_format`, `Store.ingest_iis`, kind `iis`). Their `.log` is
  every log's, and the name is the one thing IIS makes distinctive:
  `u_ex240501.log` (W3C extended, daily; `u_` = UTF-8), `ex24050113.log`
  (hourly), `ex2405.log` (monthly), `u_extend1.log` (by size), `nc…`
  (NCSA), `in…` (native). The dated stem must be a date, so `in1234.log`
  is not one. Every router asks the name FIRST — `_ingest_kind_for_path`,
  `importKindFor` (merge.js keeps a twin of the regex and the date
  check), `_guess_session_reader`, the folder scan — and asks it before
  plugin formats too (`pluginFormatFor`, `_assoc_ingest`): esxi_logs
  claims `.log`, and an IIS log routed to it came out as one ESXi
  `Message` per line. In the folder scan the `iis` token
  (`IIS_IMPORT_TYPE`) is the chip that admits them by name, on in the
  defaults; a file named like one that got in any other way (a `.log`
  chip, `*`) is still kind `iis`. A profile saved before the chip lacks
  the token, so its scan excludes them as "IIS logs not selected".
  **W3C columns are the file's `#Fields:` lines, never a fixed list.** A
  site logs the fields it is configured to, IIS writes a new header on
  every restart, and a changed setting changes the fields mid-file. So
  `ingest_iis` makes two passes, JSON's shape: `plan` collects the union
  of every directive's fields (case-insensitive, first-seen order) before
  the source exists — a cancel there has nothing to drop — and `rows`
  reads each line against the directive in effect where it sits. The
  second pass reads exactly as many lines as the first (`islice` on the
  first pass's count), because a live server's current log grows while
  it is imported in place, and a header the plan never saw would have
  nowhere to go; a last line that grew between the passes raises
  `FileChanged` instead of landing in the wrong column. Values the
  header in effect doesn't name (more values than fields, or a line
  before any header) go to an `Unnamed values` column that exists only
  when a file needs it — NCSA/native's equivalent is `Unparsed line`,
  the whole line — and count as `ragged_rows`. Values stay as logged:
  "-" for empty and "+" for a space are IIS's substitutions, which the
  file cannot tell from a literal "-" or "+", so decoding them would
  invent certainty. The one added column is the timestamp
  (`Timestamp (UTC)` for W3C's always-UTC date+time and NCSA's
  offset-bearing time, `Timestamp (local)` for native, which logs no
  offset) — declared, not sampled, and the raw date column of native
  format is pinned to text so it is not offered beside it. **NUL runs
  are gaps**: a server that loses power leaves zeros where its unflushed
  tail was and resumes writing after them, so a run can sit mid-line,
  glued to the restart's header block; `logical_lines` splits there,
  drops the zeros, and the import logs that it happened. There is no
  binary refusal for this kind, for the same reason. The three formats'
  header sets in defaults/headers.json give them Timeline summaries
  (W3C's by containment, so any site that logs the default fields).
  **The preview's column types are a `{column: type}` map, not
  ingest_csv's list.** The preview reads only the start of the log, and
  a `#Fields:` line further in can add columns ahead of the ones it saw
  (`Timestamp (UTC)` arrives at position 0 once any header has date and
  time), so a list by position would type the wrong columns. The map
  rides through the jobs routes and the ingest record (`column_types`,
  with the picked `log_format`), so a session re-import types the same.
  tests/test_iis_logs.py.
- **The import preview sends only the types the analyst picked**
  (importer.js: `picked`; a `{column: type}` map for IIS and key=value,
  a positional list with `null` for every untouched column for delimited
  text, which `_given_types` reads as "infer"). It used to send its own
  reading of its first 50 rows for EVERY column the moment one heading
  was changed, and an explicit type overrides the import's inference, so
  setting the timestamp column's type made every byte count the preview
  happened to see as empty a text column for good: no 500-row sample, no
  look past it (`_type_past_sample`, docs/notes/store.md). `IngestPath`
  and `IngestJsonPath` take `list[str | None]` for it.
  tests/test_number_columns.py.
- **Key=value logs (FortiGate, the other Fortinet products) are
  recognised by their first line** (`kvread.looks_like`,
  `store.looks_like_kv_log`, `Store.ingest_kv`, kind `kv`). They have no
  name of their own — `fortigate.log`, `export.txt`, `syslog-10.0.0.1` —
  so the rule is content: the first non-blank line starts, after an
  optional syslog `<PRI>` and any words without `=` (a syslog header),
  `date=YYYY-MM-DD`, then `time=HH:MM:SS`, then another pair; spaces or
  FortiOS's `set format csv` commas between them. Requiring the third
  pair keeps a CSV header and an auth.log out. Content means opening the
  file, so only a file no reader claims by NAME is asked: one that would
  be raw text, or a `.txt` (which would be sniffed as delimited) —
  `_ingest_kind_for_path`, the folder scan (only among files the chips
  already let in: `.txt`, other text, a plugin's extension; it never opens
  a file just to see), `kvCandidate` + `looksLikeKvLog` in merge.js (a
  twin of the regex) over an upload's first `KV_PROBE_BYTES`, and
  `POST /api/ingest/recognise` for path items, so the queue shows the
  kind before the import rather than routing invisibly. Recognised, it
  wins over a plugin's claim on the extension, as an IIS name does
  (`_assoc_ingest`, queueFiles/queuePaths pass `fmt=null`): esxi_logs
  claims `.log`. **Columns are the union of every line's keys**, never
  the first line's: a traffic line and an event line carry different
  keys, and a reader that took the first line as a header put the event
  line's values under the traffic line's names. Two passes through
  `_ingest_planned_lines`, the body `ingest_iis` and `ingest_kv` share:
  `plan` collects keys case-insensitively in first-seen order (first
  spelling kept; a key repeated within a line takes `_1`), `rows` places
  each line's values by key. **Quoting** is the load-bearing part: FortiOS
  quotes string values that may hold spaces (`msg="Administrator admin
  logged in"`), so the split is pair-by-pair, never on spaces; `\"`
  inside a quoted value is an escaped quote only when that reading closes
  the value at a pair boundary, and an unterminated quote takes the rest
  of the line. Clean lines take a fast path (one fullmatch + findall,
  and `_Splitter` caching a compiled regex per line shape), anything
  else the careful scanner. Text before the first pair goes to `Line
  prefix`, words that aren't pairs (or a line with no pairs) to
  `Unparsed text`, both only when a file needs them and counted as
  `ragged_rows`; past `MAX_COLUMNS` keys the rest go to `Other fields
  (JSON)`. A file with no pair anywhere is refused, not imported as one
  Unparsed text column. **Timestamp**: `date` + `time` become the first
  column, `Timestamp (UTC)` only when every dated line also has a valid
  `tz` (FortiOS 6.2+ writes `tz="+0100"`; 6.0 writes none) and
  `Timestamp (local)` — the device clock, unconverted — when any line
  lacks one, because a column that is UTC on some rows and local on
  others can't be ordered. `tz` is pinned to text (it infers as a
  number; `kvread.TEXT_KEYS`, which the open-time number typing pass
  skips by name too). A key only traffic lines carry (`sentbyte`,
  `rcvdbyte`) is empty for every event line before them, so it is typed
  past the sample (docs/notes/store.md). NUL runs, the live-file second pass (`FileChanged`) and the
  `{column: type}` map are IIS's, for the same reasons. Folder imports
  and session re-import (`_SESSION_READERS`, the ingest record's
  `column_types`) carry kind `kv`. tests/test_kv_logs.py,
  tests/ui/test_kv_queue.py.
- **Linux login records (wtmp, btmp, utmp) are binary, and their layout
  is read off their bytes** (`utmpread.detect`, `Store.ingest_utmp`, kind
  `utmp`). The three share glibc's `struct utmp`: fixed-size records, no
  header, no magic, no count. Two things vary by the machine that wrote
  them, and a reader that assumes either reads every record after the
  first as garbage: the byte order, and the record size —
  `__WORDSIZE_TIME64_COMPAT32` in glibc's `bits/wordsize.h` keeps
  `ut_session` and `ut_tv` 32-bit (384 bytes) on x86-64, ppc64, sparc64,
  mips64, RISC-V and every 32-bit target, and lets them be a `long` and a
  `struct timeval` (400 bytes) on 64-bit ARM and s390x. The offsets were
  checked against gcc's `offsetof` for both forms, and the 384-byte one
  against util-linux's `utmpdump -r` (which a test runs where it is
  installed). `detect` scores all four layouts over the first 64 records
  (a defined type, a PID under PID_MAX_LIMIT, a time in 1980–2100 with
  sub-second microseconds) and keeps the best; `size` breaks a tie, and a
  file with nothing to judge (empty, all-zero slots) gets the most common
  layout that fits it. The 32-bit seconds are UNSIGNED, as glibc now
  declares them (the 2038 fix).
  **Recognized by name first** (`utmpread.log_kind`: `wtmp`, `btmp`,
  `utmp`, logrotate's `.1`/`-20240501`/`.old` suffixes, an expansion's
  ` (2)`), at every router IIS names are asked at — `_ingest_kind_for_path`,
  `importKindFor` + `utmpFileKind` in merge.js (a twin of the regex),
  `pluginFormatFor`, `_assoc_ingest`, the folder scan (its own chip,
  `UTMP_IMPORT_TYPE`, on by default; a profile saved before it excludes
  them as "wtmp/btmp/utmp not selected"), `_guess_session_reader`. Only a
  digit-led or `.old` suffix counts, so wtmpdb's `wtmp.db` stays SQLite.
  **Renamed, by their records** (`utmpread.looks_like`,
  `store.looks_like_utmp`, `looksLikeUtmp` in merge.js over the same
  8 KB): stricter than `detect` — the file a whole number of records,
  every sampled record reading cleanly, EMPTY slots with leftovers and
  bytes after a string's NUL counting against — and asked about the same
  files a key=value log is (a name no reader claims), plus, in the folder
  scan, a binary that got in by "other text files" before it is excluded
  as `binary`. That is what keeps a renamed wtmp from being dropped by the
  browser's binary skip (`queueFiles`) or by the scan.
  **Every record is a row**, EMPTY slots included, so rid N is record N
  and `Offset` is its byte offset. A tail shorter than a record (a write
  cut off by a crash) is left out, never padded into a row that reads as
  real: counted as `torn_bytes` in the result (it has to be named in the
  job's result whitelist to reach the toast), the jobs toast and the log,
  and kept with the layout in `origin_meta` (`{record_layout,
  torn_bytes?}`), which the table's hover text reads. C strings are cut at
  their first NUL and decoded as UTF-8 with `backslashreplace`, not the
  cp1252 fallback text evidence gets: a btmp user name is bytes the remote
  side sent, and `\xff` says so where `ÿ` would hide it. The layout is
  recorded in the ingest record and a session re-import passes it back
  (`layout=`), so the rows match even if detection changes. Previews read
  the head only — the path route from disk, the upload route from the
  1 MB head with the real `size` sent beside it. A zero-byte btmp imports
  as an empty table; anything shorter than one record, or that reads
  under no layout, is a ValueError naming why. headers.json (version 5)
  gives the table a Timeline summary. tests/test_utmp_logs.py,
  tests/ui/test_utmp_queue.py.
- **Body files (TSK 3.x / mactime) are a core reader, not a plugin's**
  (`bodyread.py`, `Store.ingest_bodyfile`, kind `bodyfile`). The format is
  `MD5|name|inode|mode|UID|GID|size|atime|mtime|ctime|crtime`, written by
  `fls -m`, UAC (`bodyfile/bodyfile.txt`), MFTECmd `--body` and
  Volatility `--output=body`. It used to have no reader at all: a
  `bodyfile.txt` was sniffed as pipe-delimited with `/etc/passwd`'s line
  for a header and its times left as epoch integers. **Recognized by name
  first** (`bodyread.name_says`: `bodyfile`, `bodyfile.txt`, `*.body`, an
  expansion's ` (2)`; not `bodyfile.gz`, which is an archive, nor
  `bodyfile.csv`, which may well be mactime's CSV) at every router a wtmp
  name is asked at, with its own folder-scan chip
  (`BODYFILE_IMPORT_TYPE`, on by default, "body files not selected" when
  a saved profile leaves it out). **Under another name, by the first
  line** (`bodyread.looks_like`, `store.looks_like_bodyfile`,
  `looksLikeBodyfile` in merge.js), asked about the same files a
  key=value log is and right after it, `/api/ingest/recognise` included.
  **The name may hold `|`** (Linux allows it), so the line is split as
  MD5 = first field, the nine after the name = the last nine
  (`rsplit("|", 9)`), name = the rest; a fixed split shifts every field
  after it. One regex with the name as `(.*)` did the same job at 5.6 µs
  a line, from backtracking over every name, against 1.5 µs split;
  a whole-disk body file is millions of lines. **A TSK 2.x line is
  refused, not misread** (`_TSK2`): its sixteen fields read as 3.x put
  the 2.x mode string and link count into the name and every later field
  one or two columns off, and all of them are numbers that pass 3.x's
  checks; it is only asked about a line whose name already holds a pipe.
  **Columns are the body file's own headers** (no `column_types`
  anywhere): TSK's names for the eleven fields, in the file's order
  (`MD5|name|inode|mode_as_string|UID|GID|size|atime|mtime|ctime|crtime`).
  The first version renamed them (`Modified (UTC)`, `Name`, …) and put
  the times first in MACB order so mtime would be the first datetime
  column; that was reported as the reader "not retaining the headers", so
  the names and order are the file's, and atime is what the Timeframe
  filter, histogram and Timeline default to until mtime is picked. **A
  header line** (`bodyread.header_names`: eleven names, the first naming
  the hash, none a number, so no file's line passes for one; merge.js's
  `isBodyfileHeader`) as the first line names the columns — a tool's own
  `md5|file|st_ino|…` keeps its words — and is no row; `plan` returns it
  as `header` and `rows` skips it and any copy of it (body files joined
  with `cat`). `looks_like` reads past it to the line under it, so a
  header alone, or over a line that isn't one, is not a body file.
  Before this, a header line was an `Unparsed line` row and kept the
  file from being recognized by content at all. size, UID and GID are
  numbers, inode text (NTFS `entry-type-id`). Times are epoch seconds,
  converted with `time.gmtime` (datetime below 1970 and past the year
  3000, where Windows' gmtime stops) and a per-import cache, since a
  disk's files share a few install and update times; a fraction (UAC's
  `find -printf %T@` writes ten digits) is truncated to six, never
  rounded into the next second, and `.000000` is kept as a tell. `0`,
  `-` and empty are "not recorded" and stay empty, as mactime leaves
  them off; a number no datetime can hold is kept as written. A line
  that isn't one goes whole to `Unparsed line` (a column only a file
  that needs it gets; `plan` reads every line to know), counted as
  `unparsed_lines` in the result — in the job result whitelist, the
  jobs toast and the log — and a file with no body line at all is
  refused. Read through `_ingest_planned_lines`, so the encoding sniff,
  NUL gaps, CRLF and the live-file second pass are IIS's. headers.json
  (version 6) has the set "Body files (TSK / mactime)" for a Timeline
  summary (name, then size, mode_as_string, UID, inode), matched on
  TSK's names, so a file whose header line uses other names gets none. The esxi_logs plugin never
  read body files and still doesn't; a UAC collection's
  `bodyfile.txt` is this reader's whether the plugin is on or not.
  tests/test_bodyfile.py, tests/ui/test_bodyfile_queue.py.
- **Linux secure logs and auth.log are a core reader that ranks BELOW a
  plugin's claim** (`secureread.py`, `Store.ingest_secure`, kind
  `secure`). Recognized by name only (`secureread.name_says`: `secure`,
  `auth.log`, logrotate's `-YYYYMMDD`, `.N`, `.old`, an expansion's
  ` (2)`; `secureLogNamed` in merge.js is its twin and
  tests/ui/test_secure_queue.py holds the two to one list), never by
  content: a syslog line is what half of /var/log looks like, and
  `messages` would read as a secure log that classifies nothing. Every
  other built-in name (IIS, utmp, bodyfile, a kv first line) wins over
  a plugin's extension claim; this one doesn't, deliberately. esxi_logs
  claims `secure*`, `auth*` and every `.log`, and its shared schema is
  what the shipped "ESXi / UAC triage" board counts SSH logins from;
  taking those files off it when the plugin is on would empty that
  board. So `_assoc_ingest` leaves `secure` out of the tuple of kinds
  that skip plugin formats, the folder scan checks `by_ext or
  by_filename_pattern` before `is_secure`, and `queueItem`'s
  `pluginFormatFor` runs first. **Read as** is the way back: a plugin
  item named like a secure log gets [plugin, secure] (an upload adds
  text, as any plugin upload does), and csv/text get Secure log at the
  end of their list. **Fixed columns** (`COLUMNS` + `COLUMN_TYPES`,
  passed as `column_types`), so every secure log in a case merges and
  matches one header set ("Linux secure / auth.log", headers.json
  version 7). `classify` reads the message into Event, User, Source IP,
  Source port, Auth method, Target user, TTY and Command; Message keeps
  everything after the tag untouched. **Every pattern is a fullmatch
  anchored on sshd's own words at the END of the line**, because the
  user name in the middle is whatever the client sent: an
  `Accepted … for x from 1.2.3.4 port 22 from 10.0.0.1 port 5 ssh2`
  must put the real tail in Source IP, and tests/test_secure_log.py
  has the attacker names. A line with no syslog stamp goes whole to
  Message and is counted as `unparsed_lines`, toasted as "not a syslog
  line, kept whole in Message" (jobs.js picks the wording by kind).
  **The year.** BSD stamps have none. The rule is esxi_logs'
  `_SyslogYears`, so the two readers agree on the same file: walk the
  lines, count Dec→Jan wraps, and the LAST stamp is in the year of the
  file's mtime, or the year before if it falls more than a day after
  that mtime (`first_year`). The first line's year is the answer; an
  analyst's `year` overrides it (the pane's **Year**, "of the first line",
  1970–2100, validated in `_ingest_job_options` and `ingest_secure`).
  `plan` returns it with `year_from` ("set" / "modified"), and the
  ingest record is built from the PLAN (`_ingest_planned_lines` takes a
  callable `ingest`), so a session re-import passes `year=` and dates
  every line the same way however the file's mtime has moved since.
  `_guess_session_reader` does not guess `secure`: a session with no
  ingest record predates this reader, so its secure log was read as
  text, and text is what reproduces its rows (and the rids its tags
  name). **The mtime has to survive the
  trip**: a path item reads the file's own; an upload's spool would be
  "now", so the import window sends the browser's `lastModified` as a
  `modified` form field (preview and job upload both) and the job route
  `os.utime`s the spool with it; archives keep member dates (above).
  RFC 3339 stamps (rsyslog's FileFormat, Ubuntu 23.10+) carry a year and
  an offset and are converted to UTC; ESXi's own `auth.log` puts a
  severity `In(38)` after the stamp and no host, which `split_line`
  skips. Feb 29 in a non-leap year leaves Timestamp empty; "Timestamp
  (as logged)" always keeps the raw stamp. tests/test_secure_log.py,
  tests/ui/test_secure_queue.py.
- **A multi-line log is a row per entry, and what starts an entry is
  looked up in a catalog, never one format settled on per file**
  (`multiline.py`, `Store.ingest_multiline`, kind `multiline`). A line
  that starts with a timestamp starts a row; every other line goes into
  the row above, whatever it looks like. `SHAPES` holds the layouts, each
  with the loggers that write it and the page (or code) that documents
  it: adding one means adding all of that, and its `example` is a test.
  Every layout is tried on every line because files mix them (catalina.out
  has Tomcat's stamp and the application's): settling on the commonest
  would fold the other's entries into it, and an event hidden under
  another event's time is the failure to avoid here. Trying all of them
  can at worst split an entry that quotes a full timestamp at the start of
  a line, which shows, and which **Entries start with** in the pane fixes
  (`start_format` holds the file to one layout, `start_pattern` to one
  written in timeparse's letters). The analyst's saved timestamp formats
  (`workspace/timestamp_formats.json`) are asked first, before the
  catalog: whoever wrote `dd/MM/yyyy` knows which way round it is. The
  store doesn't read workspace/, so every caller passes them
  (`server._start_patterns`).
  **Recognized by content, and last.** `looks_like` wants two dated
  entries and a line that isn't one in the first 256 KB (`PROBE_BYTES`; a
  server logs its whole start-up before its first exception). It ranks
  below every built-in name and first line, and, like a secure log and
  unlike a kv log, BELOW a plugin's claim: it says how a file is laid
  out, not what wrote it, and esxi_logs has its own folding. A `.txt` has
  to start with an entry, or a table with a timestamp column and one
  wrapped cell would come in as a log. The other probes have a twin in
  merge.js; this one has none on purpose, because the twin would be a
  catalog plus the saved formats: `askMultiline` sends the head of each
  upload that would otherwise be plain text to
  `POST /api/ingest/recognise/heads`. That is why `queueFiles` is async
  and collects its items before pushing them: whatever opens the dialog
  has to await it, and the home screen's drop didn't (it opened on an
  empty queue for any file that needed a probe).
  **A date is required** with the time, so a paragraph that starts with a
  date starts nothing. A time alone (`clock`) starts entries only in a
  file with no dated stamp, and never by itself.
  **Which number is the day** (`_DateOrder`) is one answer for the whole
  file: a number past 12, then the number that moves while the other two
  stay, then the reading that puts the last date on the day the file was
  modified, then the usual one, which the toast and the log call a guess.
  The year of a stamp with none is `secureread.first_year`, so both
  readers date one file alike.
  **The ingest record keeps what was settled**: `year`, `date_order`,
  `start_format`/`start_pattern`, and the saved patterns that read
  something (`patterns`, only those). A session names rows by rid, and a
  re-import on another machine has other saved formats and another mtime;
  without them it would split the file at other lines and move every tag.
  `_guess_session_reader` does not guess `multiline`, for the reason it
  doesn't guess `secure`.
  **Entries have no size limit in the file, so there are two here.** One
  stops growing at `DETAILS_MAX_CHARS` (64 KB, esxi_logs' figure) and goes
  on in another row (`continued_rows`), and `_ingest_planned_lines` ends a
  batch after `BATCH_BYTES` of file as well as after `BATCH` rows, since
  20,000 rows of thread dumps don't fit in memory. That function takes
  `lines_of` because the default drops blank lines, and a blank line
  inside a trace is part of it; `numbered_lines` also numbers them, for
  **File line** (not "Line number": the grid's own row number is that).
  `_LEAD`'s `\s{0,8}` are bounded on purpose: two open runs of spaces side
  by side took a line of nothing but spaces quadratic time.
  tests/test_multiline_logs.py, tests/ui/test_multiline_queue.py.

- Ragged rows are padded/trimmed to the header width, never dropped, and
  counted — `ingest_csv`'s return dict has a `ragged_rows` count surfaced to
  the analyst (toast in the UI, printed in the CLI path). If that first row
  (header, or first data row when `has_header=False`) happens to be short,
  every other row gets trimmed to match it; there's no whole-file pre-scan to
  pick a "correct" width, so this count is the only signal something's off.
  "First row" means first NON-BLANK row (`_first_nonblank_row`, ingest and
  preview alike): a leading blank line used to be read as a header of zero
  columns, and the import died on `CREATE TABLE ... (rid ..., )`. Blank
  rows after it are still kept as padded rows.
- **Directory import** (`Store.scan_import_directory`, `POST
  /api/ingest/dir/scan`, the "Import a folder…" modal) is a preview-then-
  commit design, not a bulk-ingest endpoint — the scan step never touches
  `self.db` beyond one cheap `SELECT path FROM sources` (to flag
  `already_imported`), so it's safe to re-run live on every pattern edit.
  The frontend decides what actually gets imported and does it by looping
  over `/api/ingest/path` / the new `/api/ingest/json/path` sibling, one
  file at a time — same per-file, try/catch, toast-per-file loop
  `openImportModal`'s import (`importQueued`) already used, just fed by the
  scan's matches instead of a manual file picker. A pattern containing `/`
  matches the file's path relative to the scan root; one without matches
  the bare filename anywhere in the tree — this is what lets
  `*_Amcache_UnassociatedFileEntries.csv` (KAPE/Amcache's list of
  executables that merely shipped with Windows, not triage signal) work as
  a simple glob while `RegistryHives/*` can still exclude a whole
  subfolder. Matching is case-insensitive (EZTools output casing isn't
  consistent enough to make an analyst type it exactly). `already_imported`
  never blocks a re-import (no hard skip server-side) — it's only the
  frontend's default-uncheck signal, so pointing the same import at the
  same folder twice doesn't silently duplicate every table, but re-
  importing on purpose (e.g. the source file changed) is still one click
  away. Saved patterns (`workspace.ImportProfiles`, `import_profiles.json`)
  are named and cross-case like `TimelineTemplates`/`ColumnLayouts`, but
  upsert-by-id like tags rather than keyed by an implicit natural key —
  there's no "header set" to key on before anything's been scanned yet.
  `openDirectoryImportModal` is the one `open*` modal function that's
  `async` at its own top level (every other one stays synchronous and does
  async work via inner handlers) — `S.importProfiles`, unlike
  `S.savedFilters`/`S.tags`/etc., has no earlier source-open-triggered load
  point to piggyback on, so it just awaits a fresh copy before building the
  profile list at all. The dialog is the derive dialog's frame (`sideRail`,
  `.side-*`; see ui.md): the profiles down the left, and a pick fills the
  settings in place rather than reopening the dialog, so the list keeps
  the focus and the arrow keys can walk it. Only Browse… still reopens it,
  because the folder browser borrows the modal — that round trip is what
  `state` carries.
- **The table folder chosen at import is one `folder_id`, filed by
  `Store.file_imported_sources`.** Every import route takes it — the job
  routes (`/api/ingest/jobs/path`, `/jobs/upload`), the synchronous ones
  (`/api/ingest/path`, `/json/path`, `/upload`) and the plugin ones — and
  `_check_import_folder` refuses an id the case doesn't have *before*
  anything is read (an upload route before its spool copy), so a folder
  deleted in another window is a 400 the import window can show rather
  than tables quietly landing somewhere else. The job carries it in its
  options and the worker files the tables when they finish, with a
  directory import's `folder_path` reproduced *beneath* it (the chain is
  found or created under `folder_id`, not at the root). Filing is one
  locked transaction that checks the folder still exists and falls back
  to the top level (with a `warn` in the log) if it doesn't: a long
  import can outlive the folder it was aimed at, and failing a job whose
  rows are committed — or hanging the mirrored chain off a parent id no
  longer in `source_folders`, where no sidebar ever shows it — are both
  worse than a table at the top. For the same reason
  `_file_job_results_quietly` never fails the job, and it runs on the
  cancel and error paths too: the worker keeps `results` in the
  function's own scope so a SQLite/Excel job's finished tables are filed
  even when a later table fails or the job is cancelled. Only
  `folder_path` closes the tabs (a subfolder's file in a directory
  import); a chosen `folder_id` alone leaves them open, since the analyst
  imported them to look at them. `--folder NAME` on the command line goes
  through the same method by NAME (`folder_path`, find-or-create,
  case-insensitive), since a shell has no ids. In the browser the choice
  is `tableFolderPicker` in importer.js, shared by both windows; "New
  folder…" makes the folder on Create, not at import, and both windows
  re-fetch `/api/folders` just before importing (`tableFolderStillThere`)
  so a deleted folder stops the import with the queue intact.
- **Raw text is the catch-all importer, and it is a different reader.**
  `Store.ingest_text` (kind `text`): one row per physical line, the whole
  line in the one `Message` column (`TEXT_COLUMN`), no header, nothing
  split — a line iterator, not the csv module, so there is no field
  limit and a stray quote swallows nothing. Blank lines are kept
  as empty rows so `rid` is the line number — and for the same reason a
  line ends at `\n` and nowhere else (`_text_line`; the file is opened
  with `newline="\n"`). Python's default universal newlines, and
  `str.splitlines()` in the preview, also break at a lone `\r`, so a CR
  inside a logged value (an attacker-chosen username) forged a row that
  read like a real entry and shifted every rid after it. One `\r` before
  the `\n` is a CRLF's and comes off; any other is the line's own text.
  The preview splits the same way. `_ingest_kind_for_path`
  (server) and `importKindFor` (client) send any name no built-in claims
  here — `hostd.log`, `messages.1`, an extensionless dump — *after* plugin
  formats have had their say (`queueItem` / `_assoc_ingest` consult them
  first). `.txt` keeps the delimited path on purpose (KAPE emits
  delimited `.txt`); the CSV preview's **Lines** option forces any file
  into raw text, and that choice rides on the queue item as `kind`.
  The only refusal left is the binary check, and it stands on both sides.
  A file the browser hands over is probed before anything is uploaded —
  `looksBinaryFile` in importer.js, the same rule as `looks_binary`: a NUL
  in the first 8 KB, a UTF-16 BOM exempt — and one that trips it is dropped
  from the queue under a "Skipped N binary files (not text)" toast, so an
  .exe or an .evtx picked or dropped by mistake is never copied up at all.
  A path item has no bytes to probe — the server has them, the browser
  doesn't — so there, and for a binary that routes to some kind other than
  `text` (one named `.csv`, or one a plugin format claims), `looks_binary`
  at ingest makes it a job error instead, not a silent skip. Folder
  import stays extension-gated: the `*` chip ("other text files", off by
  default) admits everything non-binary as kind `text`, with binaries
  excluded under their own reason; profiles carry `*` in their extension
  list.
- **The folder scan never opens anything that isn't a regular file.**
  `os.walk` lists FIFOs, sockets and device nodes among the files, and a
  mounted *nix image is full of them. `open()` on a FIFO blocks until a
  writer appears, which on an image is never: with `*` on, the binary
  probe hung the scan for good, and a FIFO named `*.csv` was matched and
  hung the import instead. The scan checks `S_ISREG` on the stat it
  already makes, before any gate that reads the file, and excludes the
  rest as "not a regular file". It uses `os.stat`, not `lstat`, so a
  symlink to a real file still imports and one to a FIFO does not.
- **Include patterns narrow; they never widen.** The folder scan's
  extension gate runs first, and a file it drops is gone before
  `include_patterns` are consulted — so `*.log` in the include box cannot
  admit a `.log` the chips don't carry. The two ways past the gate are a
  chip (built-in extensions plus every extension a loaded plugin format
  claims) and a plugin's bare-name `filename_patterns`. That is why the
  esxi_logs plugin claims `.log` by extension as well as its fourteen
  stems by name: patterns alone left `vmkwarning.log`, `clomd.log` and
  the rest of a bundle behind, "unrecognized" with the plugin enabled,
  while the parser had an "other" type for them all along. A plugin that
  parses a whole family of files claims the extension; patterns are for
  the extensionless ones. Also: `extensions=[]` on the scan means no
  chips (nothing but patterns gets through), `None` means the defaults —
  `or` used to conflate them.
- **There is one import entry point** — the Case menu's "Import…" →
  `openImportModal`, whose queue now takes CSV/TSV, JSON/JSONL *and*
  SQLite files (`importKindFor` routes by extension; a sqlite item's
  pane lists its tables to tick, `buildUnitSettings`, storing
  `{tables: [{table, timestamp_columns}]}` on the queue item). The
  directory-import modal is reached from inside it ("Import a whole
  folder…") and both flows start background jobs rather than awaiting
  sync uploads — "Import N files" closes the modal immediately and a
  detached async chain uploads sequentially (one disk, one spool at a
  time) while the jobs panel tracks everything. Don't add a second
  menu entry per format again; the queue is the router.
  Every queue item carries its transport explicitly — `{file: File}` for
  a browser pick/drop, `{path}` for one added from the server's own disk —
  and the import loop and the pane's previews (`fetchPreview`) all branch
  on which field is set. A path item reads **in place**
  (`/api/ingest/jobs/path`, `/api/ingest/preview/path` — no upload leg, no
  tempfile spool, no 50 GB copied to produce a file already on the disk;
  the preview half matters most for JSON, whose upload preview round-trips
  the whole file). An upload's delimited, text or IIS preview sends only
  its first `PREVIEW_HEAD_BYTES` (1 MB, more than the server's 512 KB
  sample); a JSON, SQLite or Excel one needs the whole file, and past
  `AUTO_PREVIEW_UPLOAD_BYTES` (32 MB) the pane asks before sending it,
  since the preview loads when a file is chosen, not on a button. The visible door to the path transport is the import
  modal's **"Add from this machine…"** (`openFolderBrowser` in files
  mode → `browse_dir?files=true` → `queuePaths`), deliberately listed
  first: browser and server are the same machine here, so the path
  transport is the right default and the upload is the convenience.
  files=true is loopback-gated (a disk-wide name+size enumeration is a
  bigger gift to a LAN scanner than the folder listing ever was), lists
  dot entries on purpose (on a mounted *nix image, `.bash_history` IS the
  evidence), answers a typed FILE path with a `picked` stat instead of a
  400 (server-side os.path is what makes pasted Windows paths and
  files past the listing cap work), and caps both lists at
  `BROWSE_LIST_CAP`, returned in the response so the truncation notice
  can't lie. **"Paste a list of paths…"** (`openPathListModal`) is the
  second door to the same transport, for files a list already names: the
  text goes to `POST /api/ingest/paths/check` (`winnow/pathlist.py`,
  loopback-gated as files=true is) on each edit, and what it finds goes
  through `queuePaths` like a browsed pick. The server reads the lines
  because only it can: `os.path` decides what is a full path, and a line
  is tried as written before its quotes or trailing space come off, since
  both can be part of a name on Linux. A relative path is refused rather
  than resolved, because the folder it would resolve against is wherever
  Winnow was started, which the analyst can't see. A line that can't be
  added is shown first with its reason and stays in the box
  (`S.pathListText`) after the rest are queued: a file quietly missing
  from an import is the failure to avoid here. A list can hold more files
  than a folder listing (`PATH_LIST_CAP`, 5,000, against
  `BROWSE_LIST_CAP`), so `queuePaths` asks `/api/ingest/recognise` in
  batches; one request over its cap is a 400 that reads as "no answer",
  and every key=value and multi-line log in the list would come in as
  raw text. The same question reads up to 256 KB of a log (the multi-line
  probe), about 20 ms each, so the dialog says "Adding…" for as long as a
  long list takes and doesn't reopen itself if it was closed meanwhile.
  Plugin-format items route per transport: path →
  `/api/ingest/plugin/path`, browser file → `/api/ingest/plugin/upload`
  (jobs/upload knows csv/json/sqlite only) — and both are *synchronous*
  ingests with no job record, so the import loop counts them and calls
  `loadSources()` after, exactly like the directory-import loop; miss
  that and a successful plugin import looks like a silent no-op. The
  queue-item shape itself has one producer, `queueItem()` — per-kind
  defaults live there and nowhere else.
  Files over `UPLOAD_ADVISORY_BYTES` (1 GB) queued through the browser
  get a toast pointing at the path route — advisory, never a gate.

  **History, because this reversed twice and the next session shouldn't
  re-reverse it**: the first design was a visible server-disk picker;
  it was replaced on request by an *invisible* resolver
  (`/api/ingest/resolve_local`) that fingerprinted every browser-picked
  file (name+size+mtime+head/tail bytes) and searched candidate dirs for
  a same-content file to import in place — "one Import button, two
  transports, no user decision." That resolver is now deliberately
  **removed**, also on request: its hit rate depended on the file
  happening to sit in a guessable directory, and a transport that
  silently works only sometimes made the upload path untrustworthy ("did
  it copy or not?"). The lesson recorded here is the *pair*: implicit
  transport selection traded a click for uncertainty, and the click won.
  If a resolver-like idea comes back, it must be visible in the queue
  the way the pane's *read in place* is now.
- **Dragging a file from the OS onto the window** (`wireFileDrop`,
  `handleDroppedFiles`) is an alternative entry point into the *existing*
  import flows, not a new one — every dropped file (CSV/JSON *and*
  SQLite) queues into the same `S.importQueue`/`openImportModal` a picked
  file does (via `queueFiles`, factored out of the file `<input>`'s own
  `onchange`); a queued SQLite item still has to have its tables ticked
  in its pane before it can import — which
  table(s) to pull out is a real choice, so it can't just auto-import the
  way CSV/JSON does. There is nothing for the drop itself to
  recognize: `handleDroppedFiles` puts every dropped file through `queueFiles`
  and opens the modal, and what each one *is* gets decided later, per queue
  item, by `importKindFor` — sqlite, xlsx, plaso, archive, json, csv, and raw
  `text` for any name no built-in or plugin format claims. The extension lists
  (`RECOGNIZED_IMPORT_EXTENSIONS`/`SQLITE_IMPORT_EXTENSIONS`/`XLSX_`/
  `PLASO_`/`ARCHIVE_`) drive that routing and the directory-import chips,
  but nothing gates a drop; the import modal's own picker carries no
  `accept` either, deliberately, so the picker isn't the one entry point
  where a `.log.1` can't be chosen. Every listener in `wireFileDrop`
  gates on `e.dataTransfer.types.includes('Files')` — an OS file drag
  carries a `'Files'` type; every *internal* drag (`wireDragReorder`,
  column-header reorder, the group-by pill drag) only ever carries
  `'text/plain'` — so dragging a tab or a sidebar row never triggers the
  drop overlay or fights with those handlers' own dragover/drop listeners
  on the same window-level events. The overlay's shown/hidden state is a
  depth counter, not a boolean: `dragenter`/`dragleave` fire on every
  element boundary a drag crosses, not just the window's, so a naive
  enter-shows/leave-hides flickers as the pointer crosses any child
  element underneath.
- **A drop Windows refuses never reaches the page.** Started from an
  administrator PowerShell, Winnow and the app window it opens run
  elevated, and Windows (UIPI) won't let a normal File Explorer drag into
  an elevated window: a no-entry cursor, and not one drag event for
  `wireFileDrop` to see, so no handler change can detect or fix it.
  `winnow/elevation.py` asks Windows instead (this process elevated, the
  desktop shell not), and the server warns at startup while
  `GET /api/elevation` drives `maybeWarnElevated`'s notice in the window.
  The shell half is what keeps it quiet with UAC off, where Explorer is
  elevated too and drops work. It's only "may": a browser that was
  already open runs the window with its own rights, not Winnow's.
- **Many small files is its own workload, and every per-file cost shows.**
  A folder of 1,000 IIS logs (407k rows, 59 MB) took 463 s, or over an
  hour for 3,000, where plain SQLite with a table per file took 4 s and
  13 s. Now 11 s and 36 s (4-core Linux; in a real window 14 s and 41 s).
  What it was, dearest first:
  - **Any read after a schema change re-reads the whole schema.** Every
    import creates a table and indexes, so every other connection finds
    the schema changed, and the first thing it is asked makes it parse
    every table, index and view in the case. An import asked about seven
    questions on the reader pool once its rows were in, so each file cost
    more than the one before: 0.07 s for the first hundred, 0.85 s for the
    last. The writer made the change and has nothing to re-read, so an
    import's own lookups run on it: `_reads_on_writer`, around
    `_land_import` (the tail every reader shares) and `_type_past_sample`.
    A new reader ends in `_land_import`; a new lookup in an import goes
    inside one of those blocks. `test_an_import_never_reads_through_the_pool`.
  - **A search index is five tables and a view, and loading a schema costs
    with the square of how many there are**: 9 ms with 200, 150 ms with
    1,000, 0.8 s with 2,000. Past `FTS_MANY_TABLES` (200) a table of
    `FTS_SMALL_ROWS` (2,000) rows or fewer gets none, on import or on
    search (`_index_not_worth_it`, which has what searching without costs:
    nothing visible). `list_sources` says so as `fts_skipped`, so the
    Tables manager doesn't count it as missing; **Build** there still
    builds one (`asked`).
  - **A dozen commits a file**, each writing whole 64 KB pages. A file of
    `ONE_COMMIT_MAX_BYTES` (1 MB) or less is one transaction,
    `_in_one_commit`: `Store.db` is a `_WriterConnection`, whose
    `with self.db:` blocks commit nothing while it is `held`. Any failure
    rolls all of it back and imports the file again the ordinary way, so
    what a failed import keeps is still decided in one place, and a file
    that fails is read twice. **So nothing in an import may commit by
    hand** (`self.db.commit()`): it would end the transaction early, and
    the second pass would import the file twice. The writer lock is held
    while such a file is parsed (about 60 ms at most, and only after its
    bytes have been read once, so a slow share is waited for without it).
  - **`infer_type` tested every sampled cell.** It tests each distinct
    value now.
  Committing several files together was tried and bought another 7%, for
  a failure that would have undone its neighbors; not worth it.
- **Imports land in the order they were queued** (`_wait_for_place`). Two
  run at once, and when both are small the later one often had its table
  first: one log in six was out of order in a folder that lists by date.
  An import waits, half a second at most, until the ones started before
  it have a table.
- **The job list is asked what is new, not for everything.** `GET
  /api/ingest/jobs?after=N` leaves out the ones that finished no later
  than the one numbered N (`finished_no`, which counts from the clock so
  that a page left open across a restart isn't ahead of the server).
  Finished jobs are kept for `INGEST_JOB_KEEP_SEC` (ten
  minutes) and the newest `INGEST_JOB_KEEP` for good: keeping only the
  newest 20 meant that a folder finishing thirty files a second dropped
  failures no window had been told of. The page's half is in
  [ui.md](ui.md) ("A batch is announced, scanned and refreshed once").
  `POST /api/ingest/jobs/paths` queues many files in one request, and
  `/api/ingest/jobs/cancel` cancels many.
- **Every import runs as a background job** (`Store.start_ingest_job` /
  `_ingest_job_worker`, `POST /api/ingest/jobs/{path,upload}`, `GET
  /api/ingest/jobs`, per-job cancel) — the search-all job pattern made
  plural, since a directory import legitimately starts many at once
  (`MAX_CONCURRENT_INGESTS` run at a time; the rest sit `queued`, without
  a thread, until `_start_waiting_jobs` gives them one). The three
  `ingest_*` paths' per-BATCH `progress` callback (the one backlog item 5
  said nothing consumed) feeds the job record —
  and consuming it exposed that it never worked: `fh.tell()` on a text
  file being iterated raises "telling position disabled by next() call"
  the moment csv.reader drives the iterator. `fh.buffer.tell()` (the
  BufferedReader's byte position, ahead by at most the 1 MB read buffer)
  is the legal spelling; CSV progress is therefore bytes/size — a
  percentage with no pre-scan — while JSON reports records (pass 1 already
  counts them) and SQLite rows (`COUNT(*)` known up front). Cancellation
  is cooperative per BATCH, and **a cancelled ingest drops its partial
  source** — the deliberate opposite of a mid-file *error*, which keeps
  what committed: the analyst asked for the source not to exist, and a
  half-table looks exactly like a complete import in every list.
  `Store.close()` cancels and joins running jobs so a case switch can't
  strand a worker on a closed connection — and, in the same locked step
  as that snapshot, sets `_closing`, which `start_ingest_job` reads:
  a job asked for after the snapshot is refused with `OpCancelled` (499
  on a route) instead of started, since nothing would ever cancel or
  join it. The caller that makes this real is
  `_cascade_dependent_derives`, which starts a child backfill from
  inside a derive worker close() is already draining; it treats the
  refusal like any other failure — the child is marked `partial` (its
  values predate the parent's change, and the header says "incomplete —
  re-derive to finish") and the reason is written to the log, rather
  than being left stuck `building`. The three paths that commit a
  definition *before* asking for the job — `add_derived_column`,
  `add_derived_columns`, `rederive_column` — roll that definition back
  instead and let the refusal out: a create drops the column (what its
  `drop_on_cancel` already promises), a re-derive restores the
  definition it had just overwritten. One sqlite job takes N tables
  from one spooled upload (`options["tables"]`) rather than re-uploading
  the file per table. Upload spools are deleted when the job ends —
  the old sync upload endpoints (kept for compat, same `finally` added)
  leaked the full file size in the OS tempdir on every upload, found as
  a stray 50 GB tempfile. `/api/ingest/plugin/upload` was the one that
  still leaked (no `finally` at all), and it recorded the spool's
  `tmpXXXX` path as the source's path. The archive upload had the
  opposite problem: it renamed its spool to `<tempdir>/<client
  filename>`, so two uploads of `bundle.tgz` at once shared one file,
  and a same-named file already in the tempdir was overwritten and then
  deleted. Every upload that imports now goes through `server._upload_spool`: a private
  `mkdtemp` per upload holding the file under its uploaded basename,
  removed in `finally` by `_remove_spool` (the job route hands both to
  the job — `delete_after` + `spool_dir` — which removes them when it
  ends). That is an unlink and an
  rmdir, not `rmtree`, because the routes are async and a tree walk is
  blocking work (test_event_loop_blocking). That basename is load-bearing for plugins,
  whose parsers read meaning from the file name (esxi_logs' `Log` column
  came out `other` for every uploaded file) — and for the built-in
  readers too: a SQLite table's and a workbook sheet's default name is
  `<file stem>.<table>`, built from the path, so while `jobs/upload`
  still spooled through `mkstemp` an uploaded History's `urls` came in
  as `tmp3z2vauq7.urls` beside the `History.urls` a path import makes.
  The path the source records is the uploaded name, never the spool's:
  `_ingest_via_plugin`'s `recorded_path` for plugin uploads, and
  `Store.record_upload_path` for the built-in ones (the job's
  `recorded_path`, and `_ingest_spooled` for the sync routes). It used to
  be the spool's `tmpXXXX` path for every kind, so a session saved
  against an uploaded table sent its re-import looking for a temp file
  that was gone; now it names the file, which the re-import refuses as
  not a local path and asks the analyst to open. `record_upload_path`
  updates by the spool's path rather than by id so it also reaches the
  rows a failed upload kept and the tables a multi-table job finished
  before one failed (tests/test_upload_names.py). Frontend: `uploadWithProgress` (XHR — fetch
  can't report upload progress) plus `pollJobs`/`renderJobsPanel`, the
  bottom-right panel that also surfaces `fts_building` — background index
  builds used to be invisible, and a server restart kills one silently
  (`_build_fts_worker` swallows everything; the next search retries).
  `boot()` restarts the poll so a reload mid-import picks the job back up.
  **A failed poll changes nothing.** It used to empty the jobs list, so
  nothing read as running and the poll's own reschedule stopped it for
  good — one 500 mid-import and the finished table never reached the tab
  strip until a reload. Now the panel keeps the last good answer and the
  poll retries with back-off (900ms doubling to 15s, logged once per run
  of failures); `startJobsPoll` cuts a back-off short, since whoever calls
  it just started work. Only the case list (no `#app`) lets it lapse.
  `tests/ui/test_jobs_panel.py`.

- **Keep-what-committed is really keep-what-PARSED.** When a bad line
  hard-stops the csv reader mid-file, the rows sitting in the pending
  batch parsed fine — the failure is the line *after* them — so the error
  path commits them before re-raising (best-effort: if the failure *was*
  the commit, what already landed still stands). Before this, an error at
  row N silently discarded up to BATCH−1 (19,999) good rows immediately
  before it. The raised error names the file line and the kept count
  ("Line 1,010,002: … — the 1,010,000 rows before it were kept"), and if
  *nothing* committed the source row is dropped entirely — a 0-row husk
  in the table list reads as a real empty import. Pinned by
  tests/test_ingest_broken.py.

- **A full disk is said as one, and it reaches the import as half a
  dozen other errors** (`winnow/diskspace.py`). Reported from the field as
  an import that "failed silently", and reproduced on a small tmpfs both
  ways a full disk stops one:
  - **The temp folder fills while a browser upload is still arriving.**
    Starlette writes the form's file to a temp file *before the route
    runs*, and FastAPI answers any failure there with a bare 400 "There
    was an error parsing the body", the `OSError` only in `__cause__`,
    and nothing logged. The page showed that in a six-second toast and
    took the upload's row out of the jobs panel. An upload needs about
    **twice** the file's size in the temp folder for a moment: Starlette's
    copy, then the route's own copy into its spool (`_upload_spool`).
  - **The case's drive fills mid-import.** The commit raises SQLite's
    "database or disk is full", and the reader's wrapper prefixed it with
    the line it had got to ("Line 40,001: …"), which is a batch past the
    commit that failed and reads as if that line were the problem. The
    partial table it kept was not even listed until something refreshed
    the sidebar: the jobs poll only reloaded the list for a `done` job
    (it reloads after a failed one too now, which still matters for the
    tables a multi-table job finished).

  So every reader's error wrapper (`ingest_csv`, `ingest_text`,
  `_ingest_planned_lines`, `ingest_json`, `ingest_rows` and `_kept_error`
  for the rest) asks `diskspace.stopped_error(e, total)` first, which
  returns a `DiskFullError` or None for any other error, so their own
  messages are untouched. **A full disk keeps nothing**, unlike every
  other mid-file failure (the keep-what-committed entry above): each
  reader ends in `Store._settle_failed_ingest`, which drops the table it
  was writing and sets the error's `kept` to 0. Kept, the partial table
  sat in the list looking like a complete import, and the analyst had to
  find and delete it before importing the file again in full, which they
  must do anyway; the analyst who reported this asked for it gone. The
  drop writes to the full disk too (WAL pages for sqlite_master and the
  freelist), so it can fail: then the rows stay, `kept` still counts
  them, the message says they "were left in a partial table that could
  not be removed", and the failed drop is logged as a warning. On a full
  tmpfs it went through. A multi-table job keeps the tables it finished,
  which are whole. The job worker says it at two lengths. `job.error` is
  **one line**, `diskspace.brief`: the drive with the least room of those
  the import writes to (`Store.storage_places`: the case's folder and the
  temp folder; a drive letter on Windows, the mount point elsewhere) and
  what became of the import — "Out of disk space on D: (0 B free).
  Nothing was imported." The log gets `diskspace.message`: every
  drive with the folders on it, what to do, and the raw error. The first
  version put the log's account in the panel row and the toast, and the
  analyst who asked for it found it too chatty to read there; the toast
  for a row that stays in the panel now says only "out of disk space"
  (`failureReason` in jobs.js). The worker also sets `job.error_kind =
  "disk_full"`, which the jobs panel's badge reads ("out of space").
  `is_disk_full` walks the exception chain (`__cause__`,
  else `__context__` unless suppressed) and believes only ENOSPC/EDQUOT,
  Windows' two disk-full codes and SQLITE_FULL — never "disk I/O error",
  since telling an analyst to free space on a failing drive sends them
  the wrong way. The search index and the import's own indexes fail the
  same way after the rows are in: those log one **error** (the Case ▾
  badge) rather than a warning per column. The HTTP half (the 507, and
  which HTTPExceptions get rewritten) is in [server.md](server.md); a
  failed upload keeping its row is `failedUploadRow` in jobs.js. Pinned by
  tests/test_disk_full.py and tests/ui/test_disk_full_ui.py, against a
  faked disk: CI cannot mount a filesystem small enough to fill.

- **A source's row count is final before its columns are.** Each batch
  commits `sources.row_count` with its rows, so the count a source list
  reads grows while the file is read. The typed column list is the import's last write
  (`_finish_source_columns`), in a transaction of its own that waits for
  the writer lock again, and until it lands the row holds the
  `columns = '[]'` placeholder. So for a moment `list_sources` reports
  every row and no columns, and a table opened then has an empty header.
  The job reaching `done` is what says the table is complete. A UI test
  that queues an import from outside the page and polls the source list
  waits for `columns.length` as well as the count:
  test_value_picker_fills_the_box.py waited on the count alone, and
  opened `picks.csv` in that gap once the browser shards were dealt
  differently.

- **The file's extension names the delimiter, and it is read before the
  content is sniffed** (`EXTENSION_DELIMITERS`, `Store._sniff`). `.tsv`,
  `.tab`, `.csv` and `.psv` each say what they are; `.txt` and an
  extensionless dump say nothing and are sniffed as before.

  `csv.Sniffer` alone got real exports wrong. It scores each candidate by
  how consistently it appears per line, and when two of them tie it breaks
  the tie with **CPython's own `preferred` list, which starts with the
  comma**. A single comma on every line is enough to tie — and a column
  named `Last Modified (UTC, local)` puts one on the header as well as the
  body, so a 3-column `.tsv` imported as 2 columns with the header split
  down the middle of a column name. Analysts were setting Tab by hand in
  the preview on every import.

  The name is **evidence, not an instruction**: `_looks_delimited_by`
  requires the named character on every sampled line with a consistent
  count (90%, for the ragged rows this importer pads rather than refuses),
  so a `.csv` or `.psv` whose bytes don't agree with its name still falls
  through to the sniffer. An explicit `delimiter=` from the preview still
  beats both.

  **A name that says tab is held to a looser test**
  (`_splits_most_records`): the tab has to split at least half of the
  first 20 *records*, parsed the way the import reads them. "Every line,
  the same number of times" sent real `.tsv` files straight back to the
  comma — an exporter that leaves empty trailing fields off, a title line
  above the header, a quoted cell running over two lines — and the
  analyst saw *Comma-delimited (detected)* again. The asymmetry is the
  point: a comma inside a TSV's text is routine, a tab inside a CSV's is
  not. A CSV saved as `.tsv` has no tab to split on, so it still fails and
  is sniffed. For the same reason, on content alone (`.txt`, no
  extension) a tab passing `_looks_delimited_by` is taken before
  `csv.Sniffer` is asked — Excel's *Text (Tab delimited)* is a `.txt`.

  **The preview and the import read the same head** (`SNIFF_HEAD_CHARS`,
  64K characters). The preview used to sniff its first 8 KB, so with wide
  rows its 20-record sample was cut short where the import's was not.

  **The name has to reach both ends.** `ingest_csv` passes `path` rather
  than `name` — the display name is the caller's to override and often
  carries no extension — and both preview routes pass theirs
  (`file.filename`, `body.path`), because a preview that sniffed without
  the name would show a table the import then would not build.
  tests/test_tsv_delimiter.py.

- **A typed delimiter longer than one character is split as written, not
  by csv** (`check_delimiter`, `_LiteralRows`, `_delimited_rows`). The
  import window's **Custom** (and folder import's *Split other text on*)
  takes any text, for the log no reader claims whose fields are set off
  by `" | "`, `" - "` or `"::"`. csv takes exactly one character, so one
  character still goes to csv — quotes group a field, which is what makes
  a space work on an access log's `"GET / HTTP/1.1"` — and anything
  longer goes to `_LiteralRows`, which is three deliberate differences:

  - **Quotes are ordinary characters.** A log line carries a lone `"`
    routinely (a failed password for `"admin`), and in csv that opens a
    field that swallows every line up to the next quote (see the
    unbalanced-quote entry below). A literal split can't do that.
  - **A line ends at `\n` alone**, as raw text's does (`_text_line`; the
    file is opened with `newline="\n"` when the delimiter is longer than
    one character, `""` otherwise). A `\r` in a logged value forged a row
    in raw text once; a log split on a delimiter is the same evidence.
  - **A longer line keeps its extra fields in its last column** (`fit`,
    told the width once the header or first row is read, then
    `str.split(delim, width - 1)`). csv's ragged rows are trimmed to the
    first row's width, and a log's last field — the message — is exactly
    the one that holds the delimiter by accident, so trimming would cut
    evidence off. A shorter line is padded and counted ragged, as csv's.

  Both `ingest_csv` and `preview_csv_text` go through `_delimited_rows`,
  so the preview is the table the import builds. A delimiter neither
  reader could split on is refused in words before anything is made —
  empty, holding a line break (csv refuses those, and a line is what's
  being split), the double quote alone (csv's quote character), and NUL
  or the two noncharacters `_csv_rows` uses to carry NULs past 3.10's
  parser. The job routes check it in `_ingest_job_options`, so a bad one
  is a 400 the window shows rather than a job that starts and fails.
  `sources.ingest` records the delimiter used, so a session re-import
  splits the same way. tests/test_custom_delimiter.py,
  tests/ui/test_custom_delimiter_ui.py.

- **UTF-16 is a routine input, not an edge case.** Windows PowerShell
  5.1's `Out-File`/`>` write UTF-16LE by default. Decoded as
  utf-8-sig-with-replacement, the header becomes NUL-riddled garbage and
  CREATE TABLE aborts with "the query contains a null character".
  `sniff_text_encoding` checks the two-byte BOM and opens UTF-16 files
  properly (csv, text, jsonl, and both server preview paths via
  `_decode_preview_bytes`); `sanitize_columns` also strips C0 control
  characters from header NAMES as a backstop — cells keep whatever bytes
  they had, names must be quotable. BOM-less UTF-16 is deliberately left
  alone: guessing without a BOM mislabels legitimate files.

- **So is Windows-1252, and a file that isn't UTF-8 says so.** Excel on
  Windows saves "CSV" in the ANSI code page (cp1252 in the west), and so
  do older tools; decoded as UTF-8-with-replacement, "José" imported as
  "Jos\ufffd" with no warning and the byte was gone. Two parts, both in
  store.py:
  - `sniff_text_encoding` probes the first `ENCODING_PROBE_BYTES` (1 MB).
    Valid UTF-8 is UTF-8; *invalid* UTF-8 that holds no well-formed
    multi-byte sequence at all is cp1252, read with Python's own codec.
    Invalid UTF-8 that *also* holds real multi-byte UTF-8 stays UTF-8 —
    it is a UTF-8 file with a few bad bytes, and reading it all as cp1252
    would turn every genuine "é" in it into "Ã©".
  - Every text evidence read opens with `errors=TEXT_DECODE_ERRORS`, a
    registered handler (`_cp1252_fallback`) that reads an undecodable
    byte as its cp1252 character instead of U+FFFD — so a stray byte past
    the probe, or in a mostly-UTF-8 file, keeps its meaning — and maps
    the five bytes cp1252 leaves undefined to the Latin-1 controls of the
    same value, so no byte is ever lost. It counts per THREAD
    (decoding happens on the thread iterating the file), which is how an
    import reports `cp1252_bytes`; take the snapshot after any
    `seek(0)` re-read or the head counts twice (ingest_csv does; JSON
    counts pass 2 only).
  An import reports `encoding` (utf-8 / utf-16 / cp1252) and
  `cp1252_bytes`, the jobs toast and the CLI say so, the previews decode
  through `decode_text_sample` (the path preview with the file's own
  sniff) and say so, and the source keeps it in `origin_meta`
  (`{encoding}` — origin_meta is NULL for a clean import) where the
  table's hover text reads it: how evidence bytes were interpreted
  belongs with the table they became, not only in a toast.

- **An unbalanced quote swallows lines silently, and ragged can't see
  it.** A stray `"` folds every following line into one field until the
  next quote (or the end of the file, or `CSV_FIELD_LIMIT` — see the next
  entry). The rows vanish from the grid, `ragged_rows` reads 0, and
  nothing errored. `suspect_quote_rows`
  counts rows that consumed ≥10 PHYSICAL file lines — `reader.line_num`
  minus the previous row's, one int compare per row, because a per-cell
  newline scan here benchmarked ingest 11% slower — which is the swallow's
  signature, and the jobs toast / CLI print a check-your-file warning. The
  count is per ROW across all of its fields rather than per field, so two
  fields holding five newlines each trip it and a legitimately quoted
  record spanning ten lines is counted too. Ordinary multi-line payloads
  (EVTX XML) sit under the threshold. It's a heuristic on purpose: csv's
  parse is *correct* for properly-quoted multi-line fields, so this can
  only ever be a warning.

- **The csv field limit is raised, not removed** (`CSV_FIELD_LIMIT`,
  set process-wide when store.py is imported). csv's own default is
  131072 characters, and one field past it stopped the import at that
  line with "field larger than field limit" — an EvtxECmd payload with a
  PowerShell script block in it, or a base64 blob in a column, is bigger
  than that. The cap (64 Mi characters) stays because it is also the
  only bound on a stray quote with no partner: csv folds the rest of the
  file into one field, built at four bytes a character, and on a 20 GB
  export unlimited means running the machine out of memory. Two
  consequences: a swallow under the cap no longer errors out, so
  `suspect_quote_rows` above is now the signal for it rather than a
  backstop; and the obvious `field_size_limit(sys.maxsize)` is wrong —
  the limit is a C long, 32 bits on Windows, and that call raises
  OverflowError there. tests/test_ingest_broken.py's poison-line tests
  lower the limit for their duration rather than write a 64 MB line.

- **One broken JSONL line costs one line, not the file.** ingest_json's
  two-pass shape used to make any malformed line an all-or-nothing
  failure — a million good lines refused because line 1,000,001 was cut
  off mid-write — with json's own "line 1" (the position inside the one
  line) as the reported location. `_iter_json_records` now takes a `bad`
  collector: malformed lines are skipped and counted (`bad_records`,
  `first_bad_line`, surfaced in the jobs toast), and when a caller passes
  no collector the raise carries the real FILE line number. A truncated
  `.json` *document* is still a hard error — half of one JSON value is
  not a partial table. A lone surrogate escape (`"\udc80"`, legal JSON,
  and how Plaso's serializer writes an NTFS name holding one) is not a
  broken line either: it decodes to a string with no UTF-8 form, whose
  batch insert raised "surrogates not allowed" and stopped the import —
  in a key, before the first row. `structparse.utf8_text` (store's
  `_utf8_text`, and a twin in plasoread, which imports nothing from the
  app) writes it back as the six-character escape the file held, so the
  value is recoverable and a JSON-text cell stays valid JSON. The same
  escape in a JSON *column* reaches the flatten picker as a real
  surrogate again (json.loads undoes it): discovery's samples and
  suggested names go through `utf8_text`, and a key holding one is
  spelled `["\uXXXX"]` in its path — `parse_json_path` reads that back
  as the same key — because the path is stored in a column definition
  and the picker's route could not encode its response at all.

- **Python 3.10 reads the same evidence 3.12 does only because store.py
  works around two stdlib differences.** 3.10's csv refuses any line
  holding a NUL ("line contains NUL"), so a file with one NUL failed at
  that line; `_csv_rows` escapes NULs past the parser there and
  unescapes the cells, exactly (the escape characters themselves round
  trip). And before 3.12 json's C scanner spends the interpreter's
  recursion limit on nesting, so a document ~1,000 deep raised
  RecursionError; `_json_loads` retries once under a raised limit
  (`_JSON_DEEP_RECURSION_LIMIT`, sized against the smallest thread
  stack). Past what any Python can nest it raises JSONDecodeError, so a
  JSONL import counts the line as bad instead of losing the file. 3.11+
  skips the csv escape and 3.12+ the retry; the backend suite runs on
  3.10 in CI so a third difference shows up there.

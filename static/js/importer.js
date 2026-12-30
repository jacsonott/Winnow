/* Every way a file becomes a source: the import modal and its queue, the
SQLite table picker, folder import, and OS drag-and-drop.

   Split out of the former single static/app.js — see CLAUDE.md. */
import { $, api, debounce, dragHas, el, post, toast } from './core.js';
import { maybeOfferAssociation } from './assoc.js';
import { savedTimestampFormats } from './derived.js';
import { openFolderBrowser } from './home.js';
import { DISK_FULL_STATUS, failureReason, startJobsPoll, uploadWithProgress } from './jobs.js';
import { ARCHIVE_IMPORT_EXTENSIONS, BODYFILE_IMPORT_TYPE, IIS_FORMAT_LABELS, IIS_IMPORT_TYPE, KV_PROBE_BYTES, PLASO_IMPORT_EXTENSIONS, RECOGNIZED_IMPORT_EXTENSIONS, SECURE_IMPORT_TYPE, SQLITE_IMPORT_EXTENSIONS, UTMP_IMPORT_TYPE, XLSX_IMPORT_EXTENSIONS, bodyfileNamed, extOf, gzipInner, iisLogFormat, importKindFor, importRoutingName, kvCandidate, looksLikeBodyfile, looksLikeKvLog, looksLikeUtmp, secureLogNamed, utmpFileKind } from './merge.js';
import { renderPluginTabs, renderPluginPanelButtons } from './plugins.js';
import { fmtBytes, plural } from './tables.js';
import { foldersFlattened, loadSources, renderSidebar, revealFolder } from './sources.js';
import { S } from './state.js';
import { tableMenuSeg } from './timeframe.js';
import { confirmDialog, modal, oneAtATime, promptDialog, sideRail, sideRailMatch } from './ui.js';

/* ------------------------------------------------------------- plugins */

/* Loaded once at boot — plugins are app-level (loaded by the server at its
   own startup), not per-case. Failing the fetch just means no plugin
   routing; every built-in import path works without it. */
export async function loadPlugins() {
  try {
    const r = await api('/api/plugins');
    S.plugins = r.plugins || [];
    S.pluginFormats = r.formats || [];
    S.pluginTabs = r.tabs || [];
    S.pluginRowActions = r.row_actions || [];
    S.pluginDashboards = r.dashboards || [];
    S.pluginPanels = r.panels || [];
    S.pluginPagePanels = r.page_panels || [];
    S.pluginDirs = r.dirs || [];
    S.pluginsCaseOpen = !!r.case_open;
    S.pluginApiVersion = r.api_version ?? null;
  } catch { S.plugins = []; S.pluginFormats = []; S.pluginTabs = []; S.pluginRowActions = []; S.pluginDashboards = []; S.pluginPanels = []; S.pluginPagePanels = []; S.pluginDirs = []; S.pluginsCaseOpen = false; S.pluginApiVersion = null; }
  renderPluginTabs();
  renderPluginPanelButtons();
}

/* fnmatch-lite for plugin filename_patterns ($MFT, *$UsnJrnl*) — the same
   case-insensitive bare-filename semantics plugin_api.IngestFormat.matches
   applies server-side, so a file routes the same way whichever side asks. */
export function globMatches(pattern, name) {
  const rx = pattern.toLowerCase().replace(/[.+^${}()|[\]\\]/g, '\\$&')
    .replace(/\*/g, '.*').replace(/\?/g, '.');
  return new RegExp(`^${rx}$`).test(name.toLowerCase());
}

/* The plugin format claiming this filename, or null. Built-in extensions
   win outright — a plugin claiming .csv doesn't hijack default routing; it
   stays reachable through the Plugins modal's explicit per-format picker.
   So do built-in names: an IIS log is .log, which esxi_logs claims, a
   wtmp or btmp is the login-records reader's whatever a pattern says, and
   so is a bodyfile or *.body the body file reader's. A secure log or
   auth.log is the exception, on purpose: esxi_logs reads those for the
   ESXi / UAC triage board, so a plugin's claim keeps them (the Read as
   switch offers the built-in reader instead; secureread.py says why). */
export function pluginFormatFor(filename) {
  // The name inside a gzipped single file, as every router reads it
  // (importKindFor, server._ingest_kind_for_path): hostd.0.gz is the
  // esxi_logs plugin's, as hostd.0 is.
  const base = importRoutingName(filename.split(/[\\/]/).pop());
  const ext = extOf(base);
  if (RECOGNIZED_IMPORT_EXTENSIONS.includes(ext) || SQLITE_IMPORT_EXTENSIONS.includes(ext) || XLSX_IMPORT_EXTENSIONS.includes(ext) || PLASO_IMPORT_EXTENSIONS.includes(ext) || ARCHIVE_IMPORT_EXTENSIONS.includes(ext)) return null;
  if (iisLogFormat(base) || utmpFileKind(base) || bodyfileNamed(base)) return null;
  return S.pluginFormats.find((f) =>
    (ext && (f.extensions || []).includes(ext))
    || (f.filename_patterns || []).some((p) => globMatches(p, base))) || null;
}

export const pluginFormatById = (id) => S.pluginFormats.find((f) => f.id === id) || null;

/* Extensions plugins add beyond the built-in list — merged into the import
   pickers' accept attributes and the directory-import chips. Extension-less
   plugin targets ($MFT, $J) can't ride an accept attribute at all; they
   arrive by drag-drop, folder import (filename_patterns), or the Plugins
   modal's own unrestricted picker. */
export function pluginExtensions() {
  const out = [];
  for (const f of S.pluginFormats) {
    for (const e of f.extensions || []) {
      if (!RECOGNIZED_IMPORT_EXTENSIONS.includes(e) && !out.includes(e)) out.push(e);
    }
  }
  return out;
}

export function pluginFilenamePatterns() {
  const out = [];
  for (const f of S.pluginFormats) {
    for (const p of f.filename_patterns || []) if (!out.includes(p)) out.push(p);
  }
  return out;
}

export function defaultPluginOptions(fmt) {
  const out = {};
  for (const o of fmt.options || []) out[o.name] = o.default ?? (o.type === 'bool' ? false : '');
  return out;
}

/* Appends File objects to S.importQueue with each one's default settings —
   shared by openImportModal's own file-picker (addInput.onchange) and
   wireFileDrop, so a dropped file and a picked one queue identically. Not
   gated on the modal being open: S.importQueue is app-level state that
   openImportModal just happens to render, so this can be called before
   the modal even exists yet and it'll show up correctly whenever it opens. */
/* Files this large are cheaper to add by path: the browser upload copies
   every byte through a multipart POST and a server-side spool before the
   import even starts, where a path import reads the file in place. */
export const UPLOAD_ADVISORY_BYTES = 1 << 30; // 1 GB

/* The ONE place a queue item's shape is built. transport is {file: File} or
   {path: string}; routing (plugin format by name first, then extension) and
   the per-kind defaults live here so the entry points can't drift — a
   default that differs between a dropped file and a path-picked one is the
   kind of bug nothing surfaces until the imports disagree. `fmt` overrides
   name routing for the Plugins panel's explicit per-format picker, and
   `kind` for a file recognised by its content (a key=value log, which
   queueFiles and queuePaths ask about before they get here). A multi-line
   log is recognised by its content too, but below a plugin's claim: pass
   its `kind` and leave `fmt` out. */
export let queueSeq = 0;
/* A multi-line log's settings, all of them worked out from the file. */
const MULTILINE_AUTO = { start_format: null, start_pattern: null, start_custom: false, year: null, date_order: null };

export function queueItem(transport, name, fmt = pluginFormatFor(name), kind = importKindFor(name)) {
  // qid: which item the Import dialog has chosen, kept across a reorder,
  // a removal and the dialog reopening.
  const qid = ++queueSeq;
  if (fmt) {
    return { ...transport, qid, name, kind: 'plugin', format_id: fmt.id,
             options: defaultPluginOptions(fmt), configured: false };
  }
  transport = { ...transport, qid };
  return kind === 'json' ? { ...transport, name, kind, flatten_mode: 'none', flatten_depth: 1, configured: false }
    : kind === 'sqlite' || kind === 'xlsx' ? { ...transport, name, kind, tables: null, configured: false }
    // A .plaso is one file → one timeline table with nothing to configure.
    : kind === 'plaso' ? { ...transport, name, kind, configured: true }
    // So is a wtmp, btmp or utmp: its record layout is read off its bytes.
    : kind === 'utmp' ? { ...transport, name, kind, configured: true }
    // And a body file: its eleven fields are fixed, its times always UTC.
    : kind === 'bodyfile' ? { ...transport, name, kind, configured: true }
    // A secure log's columns are fixed too; the year of its first line,
    // which a traditional stamp doesn't carry, is worked out unless set.
    : kind === 'secure' ? { ...transport, name, kind, year: null, configured: true }
    // So are a multi-line log's. What starts an entry is looked up from the
    // file unless one kind of timestamp is picked, and so are the year and
    // the date order, for timestamps that need them.
    : kind === 'multiline' ? { ...transport, name, kind, ...MULTILINE_AUTO, configured: true }
    // An IIS log names its own columns; the preview can still pick another
    // of the three formats (log_format, null = the name's) and set types.
    : kind === 'iis' ? { ...transport, name, kind, log_format: null, column_types: null, configured: false }
    // A key=value log names its own columns too, one per key; the preview
    // can set their types, by name as an IIS log's.
    : kind === 'kv' ? { ...transport, name, kind, column_types: null, configured: false }
    // An archive expands on import, then you pick files from its contents.
    : kind === 'archive' ? { ...transport, name, kind, configured: true }
    // Raw text (a log with an extension nothing else claims) is the delimited
    // shape with no header — one line per row, nothing to configure; the
    // preview can still switch it to csv.
    : { ...transport, name, kind, delimiter: null, has_header: kind !== 'text', column_types: null, configured: false };
}

/* The server's looks_binary, on the client: a NUL in the first 8 KB, a
   UTF-16 BOM exempt. Checked BEFORE a raw-text upload, so an .exe or an
   .evtx picked by mistake is refused here rather than copied up in full
   and refused on arrival. Unreadable here means "let the server say". */
const BINARY_PROBE_BYTES = 8192;
const PROBE_BYTES = Math.max(BINARY_PROBE_BYTES, KV_PROBE_BYTES);
/* How much of a gzipped file is read to get PROBE_BYTES out of it: text
   compresses several times over, so this is plenty, and it is one slice
   of a local file either way. */
const GZIP_PROBE_BYTES = 256 * 1024;
const GZIP_MAGIC = [0x1f, 0x8b];

/* A gzip stream's first decompressed bytes, or null where this browser
   has no DecompressionStream (native in Chromium and Firefox — nothing
   to install, nothing to build, so the airgap rule is kept). What came
   before a break in a damaged stream is kept: the probes want the start
   of the file, not a verdict on the whole of it. */
async function inflateHead(bytes, n) {
  if (typeof DecompressionStream !== 'function') return null;
  const out = new Uint8Array(n);
  let len = 0;
  const reader = new Blob([bytes]).stream()
    .pipeThrough(new DecompressionStream('gzip')).getReader();
  try {
    while (len < n) {
      const { value, done } = await reader.read();   // eslint-disable-line no-await-in-loop
      if (done) break;
      const take = Math.min(value.length, n - len);
      out.set(value.subarray(0, take), len);
      len += take;
    }
  } catch { /* damaged or cut short: keep what came before the break */ }
  reader.cancel().catch(() => {});
  return out.subarray(0, len);
}

/* What the content probes below are asked about: a file's first bytes and
   the size they belong to — from INSIDE a gzipped file, since its own
   bytes say nothing about the file it holds (a FortiGate log compressed
   for mailing is still a FortiGate log, and compressed bytes are full of
   NULs, which is "binary" to headLooksBinary). The size comes from gzip's
   own trailer, the last four bytes of the file: login records are a whole
   number of fixed-size records, which is how their layout is read.
   {head: null} means "unreadable here — let the server say". */
async function fileProbe(f) {
  try {
    const want = Math.max(PROBE_BYTES, GZIP_PROBE_BYTES);
    const raw = new Uint8Array(await f.slice(0, want).arrayBuffer());
    if (raw[0] !== GZIP_MAGIC[0] || raw[1] !== GZIP_MAGIC[1]) {
      return { head: raw.subarray(0, PROBE_BYTES), size: f.size };
    }
    const head = await inflateHead(raw, PROBE_BYTES);
    if (!head || !head.length) return { head: null, size: f.size };
    const trailer = new Uint8Array(await f.slice(Math.max(0, f.size - 4)).arrayBuffer());
    const stored = trailer.length === 4
      ? new DataView(trailer.buffer, trailer.byteOffset, 4).getUint32(0, true) : 0;
    return { head, size: stored || head.length };
  } catch { return { head: null, size: f.size }; }
}
const utf16Bom = (head) => head.length >= 2 && ((head[0] === 0xFF && head[1] === 0xFE) || (head[0] === 0xFE && head[1] === 0xFF));
function headLooksBinary(head) {
  if (!head || utf16Bom(head)) return false;
  return head.subarray(0, BINARY_PROBE_BYTES).includes(0);
}
/* A file's first bytes as text, for looksLikeKvLog and looksLikeBodyfile: UTF-16 by its BOM,
   else UTF-8 (a Windows-1252 byte the decoder can't read is not in the
   ASCII the first line is recognised by). */
function headText(head) {
  if (!head) return '';
  const bytes = head.subarray(0, KV_PROBE_BYTES);
  const enc = utf16Bom(bytes) ? (bytes[0] === 0xFF ? 'utf-16le' : 'utf-16be') : 'utf-8';
  return new TextDecoder(enc).decode(bytes);
}

/* Which of these uploads is a multi-line log: a log whose entries run over
   several lines, told by the timestamps its lines start with. The server
   is asked, with the start of each file (multiline.PROBE_BYTES of it),
   because the layouts it knows are a catalog, and the analyst's saved
   ones are in it: a twin of that here would be the part that drifts. An
   ask that fails leaves the files as their names say. */
const MULTILINE_PROBE_BYTES = 256 * 1024;
const HEADS_PER_ASK = 32;   // under server.py's RECOGNISE_HEADS_CAP
async function askMultiline(files) {
  const out = [];
  for (let i = 0; i < files.length; i += HEADS_PER_ASK) {
    const some = files.slice(i, i + HEADS_PER_ASK);
    const fd = new FormData();
    for (const f of some) fd.append('files', new File([f.slice(0, MULTILINE_PROBE_BYTES)], f.name));
    try {
      const r = await api('/api/ingest/recognise/heads', { method: 'POST', body: fd });   // eslint-disable-line no-await-in-loop
      out.push(...r.kinds.map((k) => k === 'multiline'));
    } catch { out.push(...some.map(() => false)); }
  }
  return out;
}

export async function queueFiles(files) {
  let bigNamed = null, bigCount = 0;
  const skipped = [];
  const items = [];
  for (const f of [...files]) {
    // A name nothing claims could be a key=value log or a body file, which
    // only its first line says (looks_like_kv_log and looks_like_bodyfile
    // server-side read the same bytes).
    let probe = kvCandidate(f.name) ? await fileProbe(f) : null;
    const head = probe && probe.head;
    const first = head ? headText(head) : '';
    let item = head && looksLikeKvLog(first) ? queueItem({ file: f }, f.name, null, 'kv')
      : head && looksLikeBodyfile(first) ? queueItem({ file: f }, f.name, null, 'bodyfile')
      : queueItem({ file: f }, f.name);
    if (item.kind === 'text') {
      probe = probe || await fileProbe(f);
      if (headLooksBinary(probe.head)) {
        // A binary no name claims may be login records under another name
        // (wtmp copied out as evidence.bin): only its bytes say so.
        if (!looksLikeUtmp(probe.head, probe.size)) { skipped.push(f.name); continue; }
        item = queueItem({ file: f }, f.name, null, 'utmp');
      }
    }
    if (f.size >= UPLOAD_ADVISORY_BYTES) { bigCount++; bigNamed = bigNamed || f; }
    items.push(item);
  }
  // What would be read as plain text, or is a .txt: the last question.
  const plain = items.filter((it) => it.kind === 'text' || (it.kind === 'csv' && kvCandidate(it.name)));
  const multi = plain.length ? await askMultiline(plain.map((it) => it.file)) : [];
  plain.forEach((it, i) => {
    if (multi[i]) items[items.indexOf(it)] = queueItem({ file: it.file }, it.name, null, 'multiline');
  });
  S.importQueue.push(...items);
  if (skipped.length) {
    const names = skipped.slice(0, 3).join(', ') + (skipped.length > 3 ? ', …' : '');
    toast(`Skipped ${skipped.length} binary file${skipped.length === 1 ? '' : 's'} (not text): ${names}`, 6000);
  }
  if (bigCount) {
    // Advisory, never a gate — the upload still works, it's just the slow
    // way to move a file the server can already reach.
    const what = bigCount === 1 ? `${bigNamed.name} is ${fmtBytes(bigNamed.size)}`
      : `${bigCount} of these files are over ${fmtBytes(UPLOAD_ADVISORY_BYTES)}`;
    toast(`${what} — "Add from this machine…" imports by path with no upload copy, which is much faster.`, 9000);
  }
}

/* How many files one /api/ingest/recognise request names. It refuses more than
   BROWSE_LIST_CAP (2,000) at once, all a folder listing can pick, and a
   pasted list of paths can name more than that. */
const RECOGNIZE_BATCH = 1000;

/* Queue files already on the server's disk, by absolute path — where "Add
   from this machine…" and a pasted list of paths both end up, and the fast
   transport: a path item imports in place (jobs/path) with no upload leg at
   all. Same routing rules as queueFiles (plugin format by name first, then
   extension), same queue, same configure/preview steps — the transport is
   the only difference, carried as {path} instead of {file}. */
export async function queuePaths(entries) {
  // No extension gate any more: a name nothing else claims queues as raw
  // text (importKindFor). A binary file is refused by the importer itself,
  // as a job error — the server has the bytes, the browser doesn't. Which
  // is also why the server is asked which of those are key=value logs or
  // body files (only the first line says) or login records under another
  // name (only the records do). Asked for the lot, and only when one could be;
  // a failed ask leaves them as their names say.
  const ask = entries.filter((e) => kvCandidate(e.name));
  const byContent = new Map();
  for (let at = 0; at < ask.length; at += RECOGNIZE_BATCH) {
    const some = ask.slice(at, at + RECOGNIZE_BATCH);
    try {
      const r = await post('/api/ingest/recognise', { paths: some.map((e) => e.path) });
      // 'archive' is in the list for one case only: a .gz that holds a
      // tar under a name that doesn't say so (bundle.gz). Many files, so
      // it queues as an archive and expands, like any tarball.
      some.forEach((e, i) => { if (['kv', 'bodyfile', 'utmp', 'multiline', 'archive'].includes(r.kinds[i])) byContent.set(e, r.kinds[i]); });
    } catch { /* read as their names say */ }
  }
  for (const e of entries) {
    const transport = { path: e.path, size: e.size };
    const kind = byContent.get(e);
    // Only a multi-line log leaves a plugin its claim (queueItem).
    S.importQueue.push(!kind ? queueItem(transport, e.name)
      : queueItem(transport, e.name, kind === 'multiline' ? undefined : null, kind));
  }
}

/* Queue files against one plugin format explicitly — bypasses filename
   routing entirely, for the Plugins modal's per-format picker (the only
   picker that can reach a file the format matches by pattern rather than
   extension, since accept attributes can't express "$MFT"). */
export function queueFilesForFormat(fmt, files) {
  for (const f of files) {
    S.importQueue.push(queueItem({ file: f }, f.name, fmt));
  }
}

/* The one way to bring files into a case, in the two panes of the
   Tables manager and Import a folder: the queued files down the left,
   what each holds and how it will be read on the right, and the ways to
   add more along the foot beside the one import. Any number of files of
   any kind queue together (kind picked per file by importKindFor, or a
   plugin's format by name), because from the analyst's side it is one
   workflow whichever parser ends up reading a given file.

   A file's settings are set in its pane and kept as they change — there
   is no "Use these settings" step, so moving to the next file never loses
   the last one's. The preview under them answers for what is set now:
   the first rows split as they will be, or a SQLite file's tables. The
   frame is .side-panes', a fixed height; only the preview box scrolls,
   so going from a two-column CSV to a forty-table SQLite file moves
   nothing on screen. It used to be a column of rows, one per file, with a
   button on each that swapped the whole dialog out for that file's
   preview and back. */
export const IMPORT_QUEUE_GROUPS = ['Queued'];

/* Which queued file the dialog shows, by qid — kept across its reopening
   (a drop while it is open, the server-disk picker coming back). */
export let importSel = null;

export const UNIT_KINDS = ['sqlite', 'xlsx'];
export const needsChoice = (item) => UNIT_KINDS.includes(item.kind) && !item.configured;
export const itemSize = (item) => (item.file ? item.file.size : item.size);

/* A JSON, SQLite or Excel upload's preview sends the whole file up to read
   it (a JSON document can't be cut short, and sqlite3 wants a real file);
   past this a pane asks before doing that, rather than starting a large
   copy because a row in the list was clicked. A path item previews in
   place, at any size. */
export const AUTO_PREVIEW_UPLOAD_BYTES = 32 << 20;

/* A delimited, text or IIS preview reads a bounded head of the file
   (server.py's PREVIEW_SAMPLE_BYTES, 512 KB), so only a head is sent:
   more than the server reads, so what it sees is the same. */
export const PREVIEW_HEAD_BYTES = 1 << 20;
export const headOf = (file) => (file.size > PREVIEW_HEAD_BYTES
  ? new File([file.slice(0, PREVIEW_HEAD_BYTES)], file.name) : file);

/* A queued file's preview, by the transport it arrived by — a path item
   previews in place, an upload sends the file (or its head) — and by
   kind, which picks the upload route. Never a guess about the disk. */
export function fetchPreview(item, fields) {
  if (item.path) return post('/api/ingest/preview/path', { path: item.path, ...fields });
  const url = { json: '/api/ingest/json/preview', sqlite: '/api/ingest/sqlite/preview',
                xlsx: '/api/ingest/xlsx/preview' }[fields.kind] || '/api/ingest/preview';
  const fd = new FormData();
  fd.append('file', url === '/api/ingest/preview' ? headOf(item.file) : item.file);
  // Login records: only the head goes up, so the server is told the size
  // (a whole number of records, or a torn tail).
  if (fields.kind === 'utmp') fd.append('size', String(item.file.size));
  // A secure log: nor does a head carry the file's date, which the year of
  // its first line is worked out from (a path preview reads it off the disk).
  if (fields.kind === 'secure' || fields.kind === 'multiline') fd.append('modified', String(item.file.lastModified / 1000));
  for (const [k, v] of Object.entries(fields)) if (v != null) fd.append(k, String(v));
  return api(url, { method: 'POST', body: fd });
}

export const DELIMITERS = [['auto', 'Auto-detect', null], ['comma', 'Comma', ','], ['tab', 'Tab', '\t'],
                    ['semicolon', 'Semicolon', ';'], ['pipe', 'Pipe', '|'], ['space', 'Space', ' ']];
/* Any other text to split on, typed beside the presets: one character
   follows the presets' rules (quotes group a field), more than one splits
   each line as written (store._LiteralRows). For a log no reader claims,
   whose fields are set off by " | ", " - " or "::". */
export const CUSTOM_DELIMITER = ['custom', 'Custom', 'Split on characters you type, such as “ | ” or “::”'];
/* Which button is pressed: Custom once it was chosen, even while what is
   typed matches a preset (typing "," must not jump to Comma under the
   caret), and for a delimiter no preset has. */
export const delimKey = (item) => {
  if (item.delim_mode === 'custom') return 'custom';
  const preset = DELIMITERS.find((x) => x[2] === (item.delimiter ?? null));
  return preset ? preset[0] : 'custom';
};
export const delimName = (d) => (DELIMITERS.find((x) => x[2] === d) || ['', JSON.stringify(d)])[1];
/* A delimiter as the pane and the queue show it: a space as ␣ and a tab
   as ⇥, since " | " and "|" read the same otherwise. */
export const showDelim = (d) => String(d).replace(/ /g, '\u2423').replace(/\t/g, '\u21e5');
/* The delimiter in the queue's hint and the preview's foot line. */
export const delimHint = (item) => (!item.delimiter ? 'auto-detect'
  : delimKey(item) === 'custom' ? `custom ${showDelim(item.delimiter)}` : delimName(item.delimiter).toLowerCase());

/* What the side list says under a file's name: how it will be read, as
   the section lists say what is set in a section. */
export function queueHint(item) {
  // A gzipped single file says so after how it will be read: the reader
  // is the inner file's, and that it arrives compressed is the other
  // thing the analyst wants confirmed at a glance.
  const inner = gzipInner(item.name);
  return inner && item.kind !== 'archive' ? `${queueReadingHint(item)} · gzip` : queueReadingHint(item);
}

export function queueReadingHint(item) {
  const units = (n, noun) => `${n} ${noun}${n === 1 ? '' : 's'}`;
  switch (item.kind) {
    case 'plugin': return (pluginFormatById(item.format_id)?.label || item.format_id) + (item.configured ? ' · options set' : '');
    case 'text': return 'Text · one line per row';
    case 'iis': return `IIS log · ${IIS_FORMAT_LABELS[item.log_format || iisLogFormat(importRoutingName(item.name))] || 'W3C'}`;
    case 'kv': return 'Key=value log · a column per key';
    case 'json': return 'JSON · ' + (item.flatten_mode === 'full' ? 'flattened'
      : item.flatten_mode === 'depth' ? `flattened ${item.flatten_depth} deep` : 'nested kept as JSON');
    case 'sqlite': return 'SQLite · ' + (item.configured ? units(item.tables.length, 'table') : 'pick tables');
    case 'xlsx': return 'Excel · ' + (item.configured ? units(item.tables.length, 'sheet') : 'pick sheets');
    case 'plaso': return 'Plaso · one timeline table';
    case 'utmp': return `Login records · ${utmpFileKind(importRoutingName(item.name)) || 'wtmp/btmp/utmp'}`;
    case 'bodyfile': return 'Body file · a row per file';
    case 'multiline': return 'Multi-line log · ' + (item.start_custom && item.start_pattern ? `entries start ${item.start_pattern}` : 'a row per entry');
    case 'secure': return 'Secure log · ' + (item.year ? `first line in ${item.year}` : 'a row per line');
    case 'archive': return 'Archive · expands on import';
    default: return 'Delimited · ' + delimHint(item) + (item.has_header === false ? ' · no header' : '');
  }
}

/* Which table folder an import files its tables in: the sidebar's folders
   by path, under "No folder (top level)", and "New folder…", which makes a
   folder at the top level (as the sidebar's 🗀+ does) and chooses it. Made
   there and then, not when the import starts, so it is in the sidebar as
   soon as it is named and a second window sees the same folder.

   One control for both import windows; `get`/`set` say where the choice
   lives — S.importFolderId for the Import window's queue, which outlives
   the dialog the way the queue does, and Import a folder's own state.
   `suggest` is the name the new-folder prompt starts from (the scanned
   folder's, there). A folder deleted while it was chosen falls back to
   the top level on the next paint. */
export const NEW_TABLE_FOLDER = 'new';

export function tableFolderPicker(get, set, { suggest = () => '' } = {}) {
  const pick = el('select', 'import-into-pick');
  pick.setAttribute('aria-label', 'Table folder');
  const shown = () => (get() == null ? '' : String(get()));
  function paint() {
    if (get() != null && !S.folders.some((f) => f.id === get())) set(null);
    const opt = (value, label) => {
      const o = el('option', null, label);
      o.value = value;
      pick.append(o);
    };
    pick.replaceChildren();
    opt('', 'No folder (top level)');
    for (const f of foldersFlattened()) opt(String(f.id), f.pathLabel);
    opt(NEW_TABLE_FOLDER, 'New folder…');
    pick.value = shown();
    pick.title = pick.selectedOptions[0]?.textContent || '';
  }
  pick.onchange = async () => {
    if (pick.value !== NEW_TABLE_FOLDER) {
      set(pick.value ? Number(pick.value) : null);
      pick.title = pick.selectedOptions[0]?.textContent || '';
      return;
    }
    pick.value = shown();   // until there is a folder to show
    const name = await promptDialog('New folder name:', suggest() || '', { okLabel: 'Create' });
    if (!name || !name.trim()) return;
    try {
      const f = await post('/api/folders', { name: name.trim(), parent_id: null });
      S.folders = await api('/api/folders');
      renderSidebar();
      set(f.id);
    } catch (e) {
      toast('Could not create folder: ' + e.message, 6000);
    }
    paint();
  };
  paint();
  return { pick, paint };
}

/* Whether the chosen table folder is still there, asked of the server
   just before an import starts: deleted in the sidebar, or in another
   window, since the dialog opened, every file in the queue would be
   refused one by one with the queue already gone. S.folders is brought up
   to date on the way, so a repaint drops it. */
export async function tableFolderStillThere(id) {
  if (id == null) return true;
  try { S.folders = await api('/api/folders'); } catch { return true; }  // the import's own answer will say
  return S.folders.some((f) => f.id === id);
}

export function openImportModal() {
  modal('Import', (b) => {
    b.dataset.kind = 'import';
    const queue = () => S.importQueue;
    const byKey = (key) => queue().find((i) => String(i.qid) === key) || null;
    if (!byKey(importSel)) {
      const first = queue().find(needsChoice) || queue()[0];
      importSel = first ? String(first.qid) : null;
    }

    const side = sideRail({
      entries: () => queue().map((item) => ({
        key: String(item.qid), label: item.name, group: 'Queued', item,
        title: item.path || item.name, hint: queueHint(item), warn: needsChoice(item),
      })),
      groups: IMPORT_QUEUE_GROUPS,
      selected: () => importSel,
      onPick: (entry) => { if (importSel !== entry.key) { importSel = entry.key; side.sync(); showItem(); } },
      label: 'Queued files',
      notes: { Queued: 'Nothing queued yet. Drop files on the window, or add them with the buttons below.' },
      action: {
        glyph: '✕', title: 'Take this file out of the queue',
        label: (entry) => `Take ${entry.label} out of the queue`,
        run: (entry) => removeItem(entry.item),
      },
    });
    side.search.placeholder = 'Filter queued files…';

    // Where the tables go, under the files they come from: one choice for
    // the whole queue, so it sits with the queue rather than in a file's
    // pane.
    const into = el('div', 'import-into');
    const folderPick = tableFolderPicker(() => S.importFolderId, (id) => { S.importFolderId = id; });
    folderPick.pick.id = 'importFolderPick';
    const intoLabel = el('label', 'import-into-label', 'Table folder');
    intoLabel.htmlFor = folderPick.pick.id;
    into.title = 'The folder in the sidebar the imported tables go in';
    into.append(intoLabel, folderPick.pick);
    side.rail.append(into);

    const pane = el('div', 'side-pane import-pane');
    const panes = el('div', 'side-panes import-queue');
    panes.append(side.rail, pane);
    b.append(panes);

    // A setting changed in the pane: the side list's line for the file
    // and the import button say so.
    const changed = () => { side.paint(); syncImport(); };

    function removeItem(item) {
      const i = queue().indexOf(item);
      if (i < 0) return;
      queue().splice(i, 1);
      if (importSel === String(item.qid)) {
        const next = queue()[Math.min(i, queue().length - 1)];
        importSel = next ? String(next.qid) : null;
        showItem();
      }
      side.paint();
      syncImport();
    }

    function showItem() {
      pane.replaceChildren();
      const item = byKey(importSel);
      if (!item) buildEmptyQueuePane(pane);
      else buildQueueItemPane(pane, item, changed);
    }

    /* ---------------------------------------------- the foot */
    // The ways in first, the import last and on the far side. Path before
    // upload, deliberately: browser and server are the same machine here,
    // so "Add from this machine…" reads the file in place (no upload copy,
    // no spool), which is the transport you want for anything large; the
    // browser picker stays for convenience and for the odd tunneled or
    // remote client where it's the only one that works.
    const foot = el('div', 'table-menu-foot table-menu-strip import-foot');
    const pathBtn = el('button', 'btn ghost', 'Add from this machine…');
    pathBtn.title = 'Browse the server\'s own disk and import in place — no upload copy, fastest for big files';
    pathBtn.onclick = () => {
      openFolderBrowser(S.lastBrowsePath || undefined, async (sel) => {
        S.lastBrowsePath = sel.dir;
        const before = queue().length;
        await queuePaths(sel.files);
        if (queue()[before]) importSel = String(queue()[before].qid);
        openImportModal();
      }, () => openImportModal(), { mode: 'files', title: 'Add files from this machine' });
    };
    const listBtn = el('button', 'btn ghost', 'Paste a list of paths…');
    listBtn.title = 'Add many files at once by their full paths, one per line — read in place, no upload copy';
    listBtn.onclick = () => openPathListModal();
    const addLabel = el('label', 'btn ghost', 'Upload from browser…');
    addLabel.title = 'A regular browser file picker — the file is copied up to the server before importing';
    const addInput = el('input');
    addInput.type = 'file';
    // No `accept`: every file is importable now (raw text is the
    // catch-all), and the other two entry points — a drop, the server-disk
    // picker — never filtered by extension. An accept list here would make
    // the browser picker the one place a .log.1 could not be chosen.
    addInput.multiple = true;
    addInput.hidden = true;
    addInput.onchange = async () => {
      const files = [...addInput.files];
      addInput.value = '';
      const before = queue().length;
      await queueFiles(files);
      if (queue()[before]) importSel = String(queue()[before].qid);
      side.paint();
      showItem();
      syncImport();
    };
    addLabel.append(addInput);
    const folderBtn = el('button', 'btn ghost', 'Import a whole folder…');
    folderBtn.title = 'Scan a directory (e.g. KAPE output) against extension + glob patterns';
    folderBtn.onclick = () => openDirectoryImportModal({ folderId: S.importFolderId });
    const importAll = el('button', 'btn primary table-menu-close');
    function syncImport() {
      const n = queue().length;
      importAll.textContent = n ? `Import ${n} file${n === 1 ? '' : 's'}` : 'Import';
      importAll.disabled = !n;
      const waiting = queue().filter(needsChoice).length;
      importAll.title = waiting ? `${waiting} file${waiting === 1 ? '' : 's'} still need${waiting === 1 ? 's' : ''} tables or sheets picked` : '';
    }
    importAll.onclick = oneAtATime(importAll, async () => {
      if (!queue().length) return;
      const unpicked = queue().find(needsChoice);
      if (unpicked) {
        // Take the analyst to it: the pane is where the choice is made.
        importSel = String(unpicked.qid);
        side.paint();
        showItem();
        toast(`Pick which ${unpicked.kind === 'xlsx' ? 'sheets' : 'tables'} to import from ${unpicked.name} first`, 4500);
        return;
      }
      const folderId = S.importFolderId;
      if (!(await tableFolderStillThere(folderId))) {
        folderPick.paint();
        toast('That table folder has been deleted. Choose another, or none.', 6000);
        return;
      }
      const items = queue().slice();
      S.importQueue = [];
      // Like the queue, the choice is for this import: the next files
      // dropped in start at the top level again, rather than following
      // these into a folder nobody chose for them.
      S.importFolderId = null;
      importSel = null;
      $('modal').hidden = true;
      if (folderId != null) revealFolder(folderId);
      importQueued(items, folderId);
    });
    foot.append(pathBtn, listBtn, addLabel, folderBtn, importAll);
    b.append(foot);

    side.paint();
    showItem();
    syncImport();
  }, { wide: 'x', tall: true, focus: (b) => b.querySelector('.side-rail-item[aria-selected="true"]') || b.querySelector('.side-search') });
}

/* Files by their paths, one per line: between picking them one at a time
   and taking a whole folder, for a list that already exists somewhere (a
   report, a spreadsheet, File Explorer's Copy as path) and names files
   spread over many folders. It ends in the Import window's queue, the way
   "Add from this machine…" does, so each file is still routed, previewed
   and set up there.

   The server says what each line names as the list is edited
   (/api/ingest/paths/check, winnow/pathlist.py), and a line it can't add
   is listed first, with why: a file missing from a triage has to be seen
   before the import, not worked out after it. Those lines are what is
   left in the box once the rest are added, ready to be fixed. */
export function openPathListModal() {
  modal('Paste a list of paths', (b) => {
    let found = null;     // the last answer: {files, problems, repeated}
    let failed = null;    // why there isn't one
    let pending = false;  // the list has changed since that answer
    let seq = 0;          // guards a slow answer from overwriting a newer one

    const area = el('textarea', 'path-list-text');
    area.setAttribute('aria-label', 'Paths, one per line');
    area.spellcheck = false;
    area.wrap = 'off';    // a path per line; one broken across two reads as two
    area.placeholder = 'One full path per line, e.g.\nC:\\Triage\\WS01\\Security.csv\n"D:\\IIS logs\\u_ex260314.log"\n/mnt/evidence/auth.log';
    area.value = S.pathListText;
    area.oninput = () => { S.pathListText = area.value; scheduleCheck(); };

    const title = el('div', 'side-preview-title', 'What the list names');
    const box = el('div', 'side-preview import-preview');
    const rows = el('div', 'side-preview-rows');
    const verdict = el('div', 'side-preview-foot');
    box.append(rows, verdict);
    const frame = el('div', 'path-list');
    frame.append(area, title, box);
    b.append(frame);

    const foot = el('div', 'table-menu-foot table-menu-strip');
    const cancel = el('button', 'btn ghost table-menu-close', 'Cancel');
    cancel.onclick = () => openImportModal();
    const add = el('button', 'btn primary', 'Add files');
    foot.append(cancel, add);
    b.append(foot);

    // A file already waiting in the queue isn't added a second time.
    const queued = new Set(S.importQueue.map((i) => i.path));
    const toAdd = () => (found ? found.files.filter((f) => !queued.has(f.path)) : []);

    async function check() {
      const mine = ++seq;
      let res = null;
      let why = null;
      if (area.value.trim()) {
        try { res = await post('/api/ingest/paths/check', { text: area.value }); } catch (e) { why = e.message; }
        if (mine !== seq) return;   // the list has changed since
      }
      found = res;
      failed = why;
      pending = false;
      paint();
    }
    const debouncedCheck = debounce(check, 250);
    // Dimmed at once rather than after the debounce, as the folder scan's
    // preview is: the answer on screen is for the list as it was.
    function scheduleCheck() {
      seq++;
      pending = true;
      paintState();
      debouncedCheck();
    }

    function paintState() {
      box.classList.toggle('stale', pending);
      box.setAttribute('aria-busy', String(pending));
      const n = toAdd().length;
      add.disabled = pending || !n;
      add.textContent = n ? `Add ${plural(n, 'file')}` : 'Add files';
    }

    function paint() {
      const list = el('div', 'import-files');
      const line = (path, note, cls) => {
        const row = el('div', 'import-file excluded' + (cls ? ' ' + cls : ''));
        const name = el('span', 'import-file-path', path);
        name.title = path;
        row.append(name, el('span', 'import-file-note', note));
        list.append(row);
      };
      const { files = [], problems = [], repeated = 0 } = found || {};
      for (const p of problems) line(p.text, `line ${p.line.toLocaleString()} · ${p.reason}`, 'bad');
      for (const f of files) line(f.path, queued.has(f.path) ? 'already in the queue' : fmtBytes(f.size));
      rows.replaceChildren(list);
      rows.scrollTop = 0;
      const said = [];
      if (found) {
        said.push(`${plural(files.length, 'file')} found`);
        if (problems.length) said.push(`${plural(problems.length, 'line')} can’t be added`);
        if (repeated) said.push(`${plural(repeated, 'repeat')} left out`);
      }
      const text = failed || said.join(' · ') || 'Quotes around a path are fine, so File Explorer’s Copy as path pastes as it is.';
      const say = el('div', 'fb-help' + (failed || problems.length ? ' bad' : ''), text);
      say.title = text;
      verdict.replaceChildren(say);
      paintState();
    }

    add.onclick = oneAtATime(add, async () => {
      const files = toAdd();
      if (!files.length) return;
      const { problems } = found;
      const before = S.importQueue.length;
      // The start of every file no name claims is read to see what it is,
      // which for thousands of big logs is a wait long enough to need
      // saying, and to close the dialog in.
      add.textContent = 'Adding…';
      area.readOnly = true;
      cancel.disabled = true;
      await queuePaths(files);
      if (S.importQueue[before]) importSel = String(S.importQueue[before].qid);
      S.pathListText = problems.map((p) => p.text).join('\n');
      const here = frame.isConnected && !$('modal').hidden;
      const said = [];
      if (!here) said.push(`${plural(files.length, 'file')} added to the Import window.`);
      if (problems.length) said.push(`${plural(problems.length, 'path')} could not be added. Paste a list of paths… still has ${problems.length === 1 ? 'it' : 'them'}.`);
      if (said.length) toast(said.join(' '), 6000);
      if (here) openImportModal();
    });

    paint();
    if (S.pathListText.trim()) { pending = true; paintState(); check(); }
  }, { wide: 'x', tall: true, focus: (b) => b.querySelector('.path-list-text') });
}

/* Nothing queued: the pane says what the dialog takes and how to give it
   some, where a file's settings would be. */
export function buildEmptyQueuePane(pane) {
  const box = el('div', 'import-empty');
  box.append(
    el('div', 'import-empty-title', 'Drop files here'),
    el('p', 'fb-help', 'or anywhere on the window — or add them with the buttons below. “Add from this machine…” reads a file where it is, which is the fast way for anything large, and “Paste a list of paths…” does the same for as many as you can list.'),
    el('p', 'fb-help', 'CSV and other delimited text, JSON and JSON Lines, SQLite, Excel, Plaso, IIS logs, key=value logs such as FortiGate’s, Linux wtmp and btmp login records, Linux secure logs and auth.log, TSK body files, and zip or tar archives each import their own way. A log whose entries run over several lines, such as an error log with its stack traces, imports one entry per row; any other text file imports one line per row.'),
    el('p', 'fb-help', 'A single file compressed with gzip — events.json.gz, auth.log.1.gz — is read as the file inside it, by the same reader it would have had uncompressed.'));
  pane.append(box);
}

/* What a queued file can be read as, by what it was queued as. A file
   named like an IIS log can be read as delimited text too, for the log
   that was renamed or isn't what its name says; anything text-shaped can
   be read one line per row, the way out for a file that some reader
   claims and gets wrong. Delimited and other text can be read as
   key=value pairs, for a key=value log whose first line didn't say so
   (only Fortinet's is recognised), and one that did can be read the other
   two ways. Delimited and other text can be read as a body file too, for
   an fls listing whose first line didn't say so, and a body file can be
   read the other two ways (its own pipes, or a line a row). Login records
   can be read one line per row, for a file named wtmp that turns out to
   be text (`last` output saved under the name). Delimited and other text
   can be read as a secure log, for messages or a copy saved under another
   name, and a secure log or auth.log a plugin claims can be read by the
   built-in reader instead. Delimited and other text, and any text file a
   plugin claims, can be read as a multi-line log, for one whose first
   entry with more than one line is a long way in. A gzipped single file adds one more: Archive,
   for a tarball under a name that doesn't say so (collection.gz).
   Kinds with no other reading (SQLite, Excel, Plaso, archives) have no
   switch. */
export function readAsOptions(item) {
  const base = item.queuedAs || item;
  // A gzipped single file can also be read as an archive, for the one
  // thing its name can't tell anyone apart from: a tarball called
  // collection.gz rather than collection.tar.gz. The server says so by
  // itself for a file read in place (/api/ingest/recognise); for an
  // upload this switch is the way out.
  const archive = gzipInner(item.name)
    ? [['archive', 'Archive', 'Expand it on import and choose from the files it holds']] : [];
  const delimited = ['csv', 'Delimited', 'Split into columns on a delimiter'];
  const lines = ['text', 'One line per row', 'Every line becomes one row in one column, nothing split'];
  const kv = ['kv', 'Key=value', 'A column per key, each line’s values under its own keys (FortiGate and other Fortinet logs)'];
  const body = ['bodyfile', 'Body file', 'A row per file from an fls -m or mactime body file, its four times in UTC'];
  const secure = ['secure', 'Secure log', 'Linux /var/log/secure or auth.log: the syslog header split into columns, and the sshd, sudo, su and PAM events read out'];
  const multi = ['multiline', 'Multi-line log', 'A row per entry: a line that starts with a timestamp, and the lines below it that don’t, such as an exception and its stack trace'];
  switch (base.kind) {
    case 'csv': case 'text': return [delimited, lines, multi, kv, body, secure, ...archive];
    case 'multiline': return [multi, delimited, lines, ...archive];
    case 'kv': return [kv, delimited, lines, ...archive];
    case 'bodyfile': return [body, delimited, lines, ...archive];
    case 'secure': return [secure, delimited, lines, ...archive];
    case 'json': return [['json', 'JSON', 'One row per record, its keys as columns'], lines, ...archive];
    case 'iis': return [['iis', 'IIS log', 'Columns named by the log itself'], delimited, lines, ...archive];
    case 'utmp': return [['utmp', 'Login records', 'Linux wtmp, btmp or utmp: a row per record'], lines, ...archive];
    // A plugin-claimed upload only, as the queue row's "As text" was; and
    // a secure log or auth.log, by either transport, can be read by the
    // built-in reader its name would have had without the plugin.
    case 'plugin': {
      const plugin = ['plugin', pluginFormatById(base.format_id)?.label || base.format_id, 'Read by the plugin that claims this file'];
      const own = secureLogNamed(importRoutingName(item.name)) ? [secure]
        : importKindFor(item.name) === 'text' ? [multi] : [];
      if (item.path) return own.length || archive.length ? [plugin, ...own, ...archive] : null;
      return [plugin, ...own, lines, ...archive];
    }
    default: return null;
  }
}

/* Read a queued file as another kind: the Read as switch. What it was
   queued as is kept (queuedAs) so the switch keeps offering its way back,
   and a plugin's format and options come back with it. Each kind starts
   from its own defaults, as a freshly queued file of that kind would. */
export function switchKind(item, to) {
  if (item.kind === to) return;
  if (!item.queuedAs) item.queuedAs = { kind: item.kind, format_id: item.format_id, options: item.options };
  const reset = { delimiter: null, delim_mode: null, custom_text: null, has_header: true, column_types: null,
                  log_format: null, format_id: null, options: null, ...MULTILINE_AUTO };
  if (to === 'text') Object.assign(item, reset, { kind: 'text', has_header: false, configured: true });
  else if (to === 'csv') Object.assign(item, reset, { kind: 'csv', configured: true });
  else if (to === 'iis') Object.assign(item, reset, { kind: 'iis', configured: false });
  else if (to === 'kv') Object.assign(item, reset, { kind: 'kv', configured: false });
  else if (to === 'utmp') Object.assign(item, reset, { kind: 'utmp', configured: true });
  else if (to === 'bodyfile') Object.assign(item, reset, { kind: 'bodyfile', configured: true });
  else if (to === 'secure') Object.assign(item, reset, { kind: 'secure', configured: true });
  else if (to === 'multiline') Object.assign(item, reset, { kind: 'multiline', configured: true });
  else if (to === 'json') Object.assign(item, reset, { kind: 'json', flatten_mode: 'none', flatten_depth: 1, configured: false });
  // A gzipped file that turns out to be a tarball: it expands on import
  // and Import a folder opens on what it held, with nothing to set here.
  else if (to === 'archive') Object.assign(item, reset, { kind: 'archive', configured: true });
  else if (to === 'plugin') {
    Object.assign(item, reset, { kind: 'plugin', format_id: item.queuedAs.format_id, options: item.queuedAs.options, configured: false });
  }
}

export function buildQueueItemPane(pane, item, changed) {
  // The name, then the folder it is in, cut short from its start: the
  // end of a path is the part that tells two triage folders apart.
  const cut = item.path ? Math.max(item.path.lastIndexOf('/'), item.path.lastIndexOf('\\')) : -1;
  const where = el('span', 'import-file-where');
  where.append(el('span', 'import-file-name', item.name));
  if (cut > 0) where.append(el('span', 'import-file-dir', '\u200E' + item.path.slice(0, cut) + '\u200E'));
  where.title = item.path || item.name;
  const size = itemSize(item);
  // A gzipped single file: the size shown is the file on disk, so say the
  // compression too — it is why a 40 MB file makes a 600 MB table, and
  // why there is a step before the rows start arriving.
  const gz = gzipInner(item.name) && item.kind !== 'archive' ? 'gzip · ' : '';
  const how = el('span', 'import-file-how',
    (size != null ? fmtBytes(size) + ' · ' : '') + gz + (item.path ? 'read in place' : 'uploaded when it imports'));
  const fileRow = paneRow('File', where, how);
  fileRow.classList.add('import-folder-row');
  pane.append(fileRow);

  // The pane again from the top, for a change of reader.
  const rebuild = () => {
    pane.replaceChildren();
    buildQueueItemPane(pane, item, changed);
  };
  const opts = readAsOptions(item);
  if (opts) {
    const seg = tableMenuSeg(opts, () => item.kind, (key) => {
      if (key === item.kind) return;
      switchKind(item, key);
      changed();
      rebuild();
    }, 'import-readas');
    pane.append(paneRow('Read as', seg.seg));
  }

  const settings = el('div', 'side-settings import-settings');
  const previewHead = el('div', 'side-preview-title', 'Preview');
  const preview = el('div', 'side-preview import-preview');
  const rows = el('div', 'side-preview-rows');
  const foot = el('div', 'side-preview-foot');
  preview.append(rows, foot);
  pane.append(settings, previewHead, preview);
  const footLine = (text, bad) => {
    const line = el('div', 'fb-help' + (bad ? ' bad' : ''), text);
    line.title = text;
    foot.replaceChildren(line);
  };
  const note = (text) => settings.append(el('p', 'fb-help import-note', text));
  const ctx = { item, pane, settings, previewHead, preview, rows, foot, footLine, note, changed, rebuild };

  // Said once, above whatever the inner file's own settings are: the
  // preview below is of what is inside the .gz, which is what imports.
  if (gzipInner(item.name) && item.kind !== 'archive') {
    note(`Compressed with gzip. It is decompressed when it imports and read as ${gzipInner(item.name)}, `
         + 'with the settings below; the table says it came from this file.');
  }
  if (item.kind === 'csv') buildDelimitedSettings(ctx);
  else if (item.kind === 'text') buildLinesSettings(ctx);
  else if (item.kind === 'json') buildJsonSettings(ctx);
  else if (item.kind === 'iis') buildIisSettings(ctx);
  else if (item.kind === 'kv') buildKvSettings(ctx);
  else if (item.kind === 'utmp') buildUtmpSettings(ctx);
  else if (item.kind === 'bodyfile') buildBodyfileSettings(ctx);
  else if (item.kind === 'secure') buildSecureSettings(ctx);
  else if (item.kind === 'multiline') buildMultilineSettings(ctx);
  else if (UNIT_KINDS.includes(item.kind)) buildUnitSettings(ctx);
  else if (item.kind === 'plugin') buildPluginSettings(ctx);
  else buildFixedSettings(ctx);
}

/* Fetch a preview for what is set now; the last answer stays on screen,
   dimmed, while the next is on its way (the derive preview's rule), and
   an answer that arrives after a newer question is dropped. `requested`:
   a whole-file preview already asked for once, so not asked about again. */
export function previewRunner(ctx, fetcher, render, { wholeFile = false, requested = false } = {}) {
  let seq = 0;
  const run = async () => {
    const mine = ++seq;
    ctx.preview.classList.add('stale');
    ctx.preview.setAttribute('aria-busy', 'true');
    if (!ctx.rows.childElementCount) ctx.footLine('Loading preview…');
    let res;
    try { res = await fetcher(); } catch (e) {
      if (mine !== seq || !ctx.preview.isConnected) return;
      ctx.preview.classList.remove('stale');
      ctx.preview.setAttribute('aria-busy', 'false');
      ctx.rows.replaceChildren();
      ctx.footLine('Preview failed: ' + e.message, true);
      return;
    }
    if (mine !== seq || !ctx.preview.isConnected) return;
    ctx.preview.classList.remove('stale');
    ctx.preview.setAttribute('aria-busy', 'false');
    render(res);
  };
  const size = itemSize(ctx.item);
  if (wholeFile && !requested && !ctx.item.path && size > AUTO_PREVIEW_UPLOAD_BYTES) {
    // Asked, not started: reading it means sending it up.
    const go = el('button', 'btn ghost', `Load preview (uploads ${fmtBytes(size)})`);
    go.onclick = () => { go.remove(); run(); };
    ctx.rows.append(go);
    ctx.footLine('A browser-picked file is sent to the server to be read.');
    return () => { if (!go.isConnected) run(); };
  }
  run();
  return run;
}

export function previewTable(columns, sampleRows, headExtra) {
  const t = el('table', 'preview-tbl');
  const hr = el('tr');
  columns.forEach((c, i) => {
    const th = el('th');
    th.append(el('div', 'preview-colname', c));
    const extra = headExtra && headExtra(i);
    if (extra) th.append(extra);
    hr.append(th);
  });
  t.append(hr);
  for (const row of sampleRows.slice(0, 50)) {
    const tr = el('tr');
    for (const v of row) tr.append(el('td', null, v));
    t.append(tr);
  }
  return t;
}

export const encodingNote = (res) => (res.encoding === 'cp1252' ? ' · not UTF-8, read as Windows-1252' : '');

export function buildDelimitedSettings(ctx) {
  const { item, settings } = ctx;
  let detected = null;   // what the last preview split on, to start Custom from
  const delim = tableMenuSeg(DELIMITERS.map(([k, l]) => [k, l]).concat([CUSTOM_DELIMITER]), () => delimKey(item), (key) => {
    if (key === 'custom') {
      // Custom starts from what the file is split on now — the detected
      // pipe becomes " | " with two keystrokes — and comes back with what
      // was typed in it before.
      if (item.custom_text == null) item.custom_text = item.delimiter ?? detected ?? '';
      item.delim_mode = 'custom';
      item.delimiter = item.custom_text || null;
    } else {
      item.delim_mode = null;
      item.delimiter = (DELIMITERS.find((x) => x[0] === key) || DELIMITERS[0])[2];
    }
    item.column_types = null;
    item.configured = true;
    delim.paint();
    syncCustom(key === 'custom');
    ctx.changed();
    reload();
  }, 'import-delims');
  const custom = el('input', 'import-delim-custom');
  custom.type = 'text';
  custom.spellcheck = false;
  custom.autocomplete = 'off';
  custom.placeholder = 'Type it, e.g.  |  or ::';
  custom.setAttribute('aria-label', 'Custom delimiter');
  custom.title = 'One character splits as the presets do, and quotes group a field. Longer text splits each line '
    + 'exactly where it appears: quotes are ordinary characters, and a line with more fields than the first '
    + 'keeps the rest in its last column.';
  const reloadSoon = debounce(() => reload(), 250);
  custom.oninput = () => {
    item.custom_text = custom.value;
    item.delimiter = custom.value || null;
    item.column_types = null;
    item.configured = true;
    ctx.changed();
    reloadSoon();
  };
  // Hidden rather than taken out, so the row keeps its height and the
  // preview under it doesn't move when Custom is chosen.
  function syncCustom(focus) {
    const on = delimKey(item) === 'custom';
    custom.style.visibility = on ? 'visible' : 'hidden';
    if (on && custom.value !== (item.custom_text ?? item.delimiter ?? '')) custom.value = item.custom_text ?? item.delimiter ?? '';
    if (on && focus) custom.focus();
  }
  syncCustom(false);
  const headerLabel = el('label', 'import-check');
  const headerCb = el('input');
  headerCb.type = 'checkbox';
  headerCb.checked = item.has_header !== false;
  headerCb.onchange = () => { item.has_header = headerCb.checked; item.column_types = null; item.configured = true; ctx.changed(); reload(); };
  headerLabel.append(headerCb, document.createTextNode(' First row is headers'));
  settings.append(paneRow('Delimiter', delim.seg, custom), paneRow('Header', headerLabel));
  ctx.previewHead.append(el('span', 'import-preview-aside', 'Set a column’s type in its heading'));

  const reload = previewRunner(ctx, () => fetchPreview(item, { kind: 'csv', delimiter: item.delimiter || null, has_header: item.has_header !== false }), (res) => {
    detected = res.delimiter;
    // Only the types the analyst picks are sent (null: the import decides).
    // Sending the preview's reading of its first rows for every column
    // overrode the import's own, which reads 500 rows and looks further
    // into the file for a column those leave empty (store._type_past_sample).
    if (!item.column_types || item.column_types.length !== res.columns.length) item.column_types = null;
    const picked = item.column_types ? item.column_types.slice() : res.columns.map(() => null);
    ctx.rows.replaceChildren(previewTable(res.columns, res.sample_rows, (i) => typeSelect(picked[i] || res.inferred_types[i], (ty) => {
      picked[i] = ty;
      item.column_types = picked.slice();
      item.configured = true;
      ctx.changed();
    })));
    const n = res.sample_rows.length;
    const how = !item.delimiter ? `${delimName(res.delimiter)}-delimited (detected)`
      : delimKey(item) !== 'custom' ? `${delimName(res.delimiter)}-delimited`
      : `Split on ${showDelim(res.delimiter)}${res.delimiter.length > 1 ? ' as written, quotes not special' : ''}`;
    ctx.footLine(`${how} · ${res.columns.length} columns · first ${n} row${n === 1 ? '' : 's'}${encodingNote(res)}`);
  });
}

export function buildLinesSettings(ctx) {
  const { item } = ctx;
  ctx.note('Every line becomes one row, in a single column. Nothing is split, and there is no header row.');
  // The way to columns for a log no reader claims: Delimited, on Custom,
  // with the box to type in focused. No header, since a log rarely has
  // one; the Header box is right there for one that does.
  const split = el('button', 'btn ghost import-split', 'Split each line on a delimiter…');
  split.type = 'button';
  split.title = 'Read this file as Delimited, split on characters you type';
  split.onclick = () => {
    switchKind(item, 'csv');
    Object.assign(item, { delim_mode: 'custom', custom_text: '', delimiter: null, has_header: false });
    ctx.changed();
    ctx.rebuild();
    ctx.pane.querySelector('.import-delim-custom')?.focus();
  };
  ctx.settings.append(paneRow('Columns', split));
  previewRunner(ctx, () => fetchPreview(item, { kind: 'text', has_header: false }), (res) => {
    ctx.rows.replaceChildren(previewTable(res.columns, res.sample_rows));
    const n = res.sample_rows.length;
    ctx.footLine(`One line per row · first ${n} line${n === 1 ? '' : 's'}${encodingNote(res)}`);
  });
}

/* An IIS log in one of its three formats: the name picks one, and the
   others are here for the log that was renamed or isn't what its name
   says. Types are kept by column NAME ({column: type}, not the delimited
   list): the preview reads the start of a W3C log, and a #Fields: line
   further in can put columns ahead of the ones it saw (store.ingest_iis). */
export const IIS_FORMATS = [
  ['w3c', 'W3C extended', 'Columns named by the log’s own #Fields: lines'],
  ['ncsa', 'NCSA common', 'The fixed NCSA common log layout'],
  ['native', 'IIS native', 'IIS’s own fixed, comma-separated layout, in the server’s local time'],
];

export function buildIisSettings(ctx) {
  const { item, settings } = ctx;
  const named = iisLogFormat(item.name) || 'w3c';
  const format = () => item.log_format || named;
  const seg = tableMenuSeg(IIS_FORMATS, format, (key) => {
    if (key === format()) return;
    item.log_format = key;
    item.column_types = null;
    item.configured = true;
    seg.paint();
    ctx.changed();
    reload();
  }, 'import-iis-format');
  settings.append(paneRow('Format', seg.seg));
  ctx.note(`The name says ${IIS_FORMAT_LABELS[named]}. A Timestamp (UTC) column is added, and a line that isn’t in the format is kept whole.`);
  ctx.previewHead.append(el('span', 'import-preview-aside', 'Set a column’s type in its heading'));

  const reload = previewRunner(ctx, () => fetchPreview(item, { kind: 'iis', log_format: format() }), (res) => {
    // Only the columns the analyst sets, as the delimited preview sends them.
    const picked = { ...(item.column_types && !Array.isArray(item.column_types) ? item.column_types : {}) };
    ctx.rows.replaceChildren(previewTable(res.columns, res.sample_rows, (i) => typeSelect(picked[res.columns[i]] || res.inferred_types[i], (ty) => {
      picked[res.columns[i]] = ty;
      item.column_types = { ...picked };
      item.configured = true;
      ctx.changed();
    })));
    const n = res.sample_rows.length;
    ctx.footLine(`IIS log, ${IIS_FORMAT_LABELS[format()]} · ${res.columns.length} columns · first ${n} row${n === 1 ? '' : 's'}`
      // Only W3C's columns can grow: NCSA's and native's are fixed.
      + (format() === 'w3c' && !res.complete ? ' · a #Fields: line further in can add columns' : '')
      + encodingNote(res));
  });
}

/* A key=value log: nothing to choose but the column types, which are kept
   by name as an IIS log's are — a key first seen further into the file
   adds a column ahead of Line prefix and Unparsed text (store.ingest_kv). */
export function buildKvSettings(ctx) {
  const { item } = ctx;
  ctx.note('Each key becomes a column, in the order keys first appear; a value’s quotes come off. date and time are joined into a Timestamp column: UTC when every line carries a tz offset, the device’s own clock when not. Text before the first pair is kept in Line prefix, and anything else that isn’t a pair in Unparsed text.');
  ctx.previewHead.append(el('span', 'import-preview-aside', 'Set a column’s type in its heading'));
  previewRunner(ctx, () => fetchPreview(item, { kind: 'kv' }), (res) => {
    // Only the columns the analyst sets, as the delimited preview sends them.
    const picked = { ...(item.column_types && !Array.isArray(item.column_types) ? item.column_types : {}) };
    ctx.rows.replaceChildren(previewTable(res.columns, res.sample_rows, (i) => typeSelect(picked[res.columns[i]] || res.inferred_types[i], (ty) => {
      picked[res.columns[i]] = ty;
      item.column_types = { ...picked };
      item.configured = true;
      ctx.changed();
    })));
    const n = res.sample_rows.length;
    ctx.footLine(`Key=value log · ${res.columns.length} columns · first ${n} row${n === 1 ? '' : 's'}`
      + (res.complete ? '' : ' · a key further in can add columns')
      + encodingNote(res));
  });
}

/* Linux login records: nothing to choose — the layout is read off the
   file's bytes — so the pane says what the table will be and previews its
   first records, with the layout it found. */
export function buildUtmpSettings(ctx) {
  const { item } = ctx;
  const which = utmpFileKind(item.name);
  const what = {
    wtmp: 'A wtmp file records logins, logouts, boots and shutdowns. ',
    btmp: 'A btmp file records failed logins, each as a LOGIN_PROCESS under the user name that was tried, which is sometimes a password typed at the wrong prompt. ',
    utmp: 'A utmp file records who was logged in when it was copied. ',
  }[which];
  ctx.note((what || '')
    + 'Each record becomes a row: its time in UTC, type (USER_PROCESS, DEAD_PROCESS, BOOT_TIME…), user, terminal, host and IP address, PID and exit status. The record layout, 384 or 400 bytes in either byte order, is read off the file.');
  previewRunner(ctx, () => fetchPreview(item, { kind: 'utmp' }), (res) => {
    ctx.rows.replaceChildren(previewTable(res.columns, res.sample_rows, (i) => el('div', 'count', res.inferred_types[i])));
    const n = res.sample_rows.length;
    const total = res.record_count != null ? ` · ${res.record_count.toLocaleString()} record${res.record_count === 1 ? '' : 's'}` : '';
    const torn = res.torn_bytes ? ` · the last ${res.torn_bytes.toLocaleString()} bytes are not a whole record and will be left out` : '';
    ctx.footLine(`Login records · ${res.layout_label}${total} · first ${n}${torn}`, !!res.torn_bytes);
  });
}

/* A body file: nothing to choose, since its eleven fields are fixed and
   its times are seconds since 1970 in UTC, so the pane says what the
   table will be and previews its first rows with their types. */
export function buildBodyfileSettings(ctx) {
  const { item } = ctx;
  ctx.note('A body file lists a file system one entry to a line: The Sleuth Kit’s fls -m writes one, UAC collects one as bodyfile.txt, and mactime reads one to make a timeline. Each line becomes a row, under the body file’s own headers (MD5, name, inode, mode_as_string, UID, GID, size, atime, mtime, ctime, crtime), or under the names in the file’s header line when it starts with one. The four times are converted from epoch seconds to UTC, and a time the file system didn’t record (0) is left empty. Any line that isn’t a body file line is kept whole in Unparsed line.');
  previewRunner(ctx, () => fetchPreview(item, { kind: 'bodyfile' }), (res) => {
    ctx.rows.replaceChildren(previewTable(res.columns, res.sample_rows, (i) => el('div', 'count', res.inferred_types[i])));
    const n = res.sample_rows.length;
    const odd = res.unparsed_lines
      ? ` · ${res.unparsed_lines.toLocaleString()} line${res.unparsed_lines === 1 ? ' isn’t a body file line' : 's aren’t body file lines'} and will be kept in Unparsed line`
      : '';
    ctx.footLine(`Body file · first ${n} row${n === 1 ? '' : 's'}${odd}` + encodingNote(res), !!res.unparsed_lines);
  });
}

/* A secure log or auth.log: the columns are fixed, so the one thing to
   choose is the year of the first line, which a traditional syslog stamp
   (Nov 19 10:43:56) doesn't carry. Left blank, the import works it out
   from the file's modified date (secureread.first_year), and the preview
   says which year that came to; from the head of the file alone, so for
   a longer file the import may settle on another, and the foot says so. */
export function buildSecureSettings(ctx) {
  const { item, settings } = ctx;
  ctx.note('A Linux authentication log: /var/log/secure on Red Hat, CentOS, Rocky and Fedora, /var/log/auth.log on Debian and Ubuntu. Each line becomes a row. The syslog header is split into Timestamp, Host, Process and PID, and what sshd, sudo, su, PAM and the account tools report is read out into Event, User, Source IP, Source port, Auth method, Target user, TTY and Command. Message keeps the rest of the line as logged, and Timestamp (as logged) the stamp as written.');
  const yearInput = el('input', 'import-depth import-year');
  yearInput.type = 'number';
  yearInput.min = '1970';
  yearInput.max = '2100';
  yearInput.placeholder = 'auto';
  yearInput.value = item.year ? String(item.year) : '';
  yearInput.setAttribute('aria-label', 'Year of the first line');
  const yearHint = el('span', 'import-file-how import-year-hint', 'of the first line');
  settings.append(paneRow('Year', yearInput, yearHint));
  yearInput.oninput = debounce(() => {
    const y = parseInt(yearInput.value, 10);
    const ok = y >= 1970 && y <= 2100;
    if ((ok ? y : null) === item.year) return;
    item.year = ok ? y : null;
    ctx.changed();
    reload();
  }, 300);
  const reload = previewRunner(ctx, () => fetchPreview(item, { kind: 'secure', year: item.year }), (res) => {
    ctx.rows.replaceChildren(previewTable(res.columns, res.sample_rows, (i) => el('div', 'count', res.inferred_types[i])));
    yearHint.textContent = res.year_from === 'set' ? 'of the first line, as set'
      : res.year_from === 'modified'
        ? `of the first line · blank: ${res.syslog_year}, from the file’s modified date`
          + (res.modified ? ` (${new Date(res.modified * 1000).toISOString().slice(0, 10)})` : '')
        : 'not needed: these stamps carry their year';
    const n = res.sample_rows.length;
    const odd = res.unparsed_lines
      ? ` · ${res.unparsed_lines.toLocaleString()} line${res.unparsed_lines === 1 ? ' isn’t a syslog line' : 's aren’t syslog lines'} and will be kept whole in Message`
      : '';
    const guess = res.year_from === 'modified' && !res.complete ? ' · the year is worked out again from the whole file' : '';
    ctx.footLine(`Secure log · first ${n} row${n === 1 ? '' : 's'}${odd}${guess}` + encodingNote(res), !!res.unparsed_lines);
  });
}

/* A multi-line log: the columns are fixed, and what starts an entry is
   looked up from the file (multiline.Starts: every layout Winnow knows,
   and the analyst's saved ones), so there is nothing that has to be set.
   What can be: holding the file to one of the timestamps found in it, for
   a log whose own text starts a line with another; a pattern for a layout
   nobody listed; and, only for timestamps that leave them open, the year
   and which way round a numeric date is. Those two rows come and go with
   the preview's answer. */
export const DATE_ORDERS = [['auto', 'Auto', 'Worked out from the file’s own dates'],
  ['mdy', 'Month first', '05/16/2024'], ['dmy', 'Day first', '16/05/2024'], ['ymd', 'Year first', '24/05/16']];

export function buildMultilineSettings(ctx) {
  const { item, settings } = ctx;
  ctx.note('A log whose entries run over several lines, such as an application’s error log with its stack traces. A line that starts with a timestamp starts a new row, and every other line belongs to the row above it: it is kept in Details as logged, so an exception stays with the error it came from. Message is the first line without its timestamp, and Timestamp (as logged) the timestamp as written.');

  const pick = el('select', 'import-starts');
  pick.setAttribute('aria-label', 'Entries start with');
  const pattern = el('input', 'import-delim-custom import-start-pattern');
  pattern.type = 'text';
  pattern.spellcheck = false;
  pattern.autocomplete = 'off';
  pattern.placeholder = 'dd/MM/yyyy HH:mm:ss';
  pattern.setAttribute('aria-label', 'Custom timestamp pattern');
  pattern.title = 'The timestamp each entry starts with, in the same letters as a saved timestamp format: '
    + 'yyyy MM dd for the date, HH mm ss for the time, fff for a fraction, tt for AM or PM. '
    + 'A bracket or quote in front of it doesn’t need writing.';
  pattern.value = item.start_custom ? item.start_pattern || '' : '';
  const save = el('button', 'btn ghost import-split', 'Save as a format…');
  save.type = 'button';
  save.title = 'Keep this pattern for every case on this machine: a log that starts its entries with it is then recognized by itself';
  settings.append(paneRow('Entries start with', pick, pattern, save));

  let found = [];    // what the last preview that looked for any timestamp found
  let saved = [];
  // The select's value: '' any, 'f:' a layout, 'p:' a saved pattern, or custom.
  const chosen = () => (item.start_custom ? 'custom' : item.start_format ? 'f:' + item.start_format
    : item.start_pattern ? 'p:' + item.start_pattern : '');
  function paintPick() {
    pick.replaceChildren(new Option('Any timestamp', ''));
    const group = (label, options) => {
      if (!options.length) return;
      const g = el('optgroup');
      g.label = label;
      g.append(...options);
      pick.append(g);
    };
    // One layout in the whole file: holding it to that changes nothing.
    const only = found.filter((f) => !f.pattern && (found.length > 1 || f.id === item.start_format));
    group('Only the ones like', only.map((f) => new Option(f.example, 'f:' + f.id)));
    const yours = saved.map((f) => new Option(`${f.name} — ${f.pattern}`, 'p:' + f.pattern));
    if (item.start_pattern && !item.start_custom && !saved.some((f) => f.pattern === item.start_pattern)) {
      yours.push(new Option(item.start_pattern, 'p:' + item.start_pattern));
    }
    group('Your formats', [...yours, new Option('Custom pattern…', 'custom')]);
    pick.value = chosen();
    const custom = item.start_custom;
    pattern.style.visibility = custom ? 'visible' : 'hidden';
    save.style.visibility = custom && item.start_pattern && !saved.some((f) => f.pattern === item.start_pattern) ? 'visible' : 'hidden';
  }
  pick.onchange = () => {
    const v = pick.value;
    item.start_custom = v === 'custom';
    item.start_format = v.startsWith('f:') ? v.slice(2) : null;
    item.start_pattern = v.startsWith('p:') ? v.slice(2) : v === 'custom' ? pattern.value.trim() || null : null;
    paintPick();
    if (item.start_custom) pattern.focus();
    ctx.changed();
    reload();
  };
  const reloadSoon = debounce(() => reload(), 300);
  pattern.oninput = () => {
    item.start_pattern = pattern.value.trim() || null;
    paintPick();
    ctx.changed();
    reloadSoon();
  };
  save.onclick = async () => {
    const name = await promptDialog('Name this format. It joins the Format list for every case on this machine, and a log '
      + 'whose entries start with it is recognized as a multi-line log.', item.start_pattern, { okLabel: 'Save format' });
    if (name == null || !name.trim()) return;
    try {
      await post('/api/timestamp_formats', { name: name.trim(), pattern: item.start_pattern });
      saved = await savedTimestampFormats();
    } catch (e) { toast('Could not save the format: ' + e.message, 6000); return; }
    toast(`Saved the format “${name.trim()}”`);
    paintPick();
  };

  const yearInput = el('input', 'import-depth import-year');
  yearInput.type = 'number';
  yearInput.min = '1970';
  yearInput.max = '2100';
  yearInput.placeholder = 'auto';
  yearInput.value = item.year ? String(item.year) : '';
  yearInput.setAttribute('aria-label', 'Year of the first entry');
  const yearHint = el('span', 'import-file-how import-year-hint');
  const yearRow = paneRow('Year', yearInput, yearHint);
  yearInput.oninput = debounce(() => {
    const y = parseInt(yearInput.value, 10);
    const ok = y >= 1970 && y <= 2100;
    if ((ok ? y : null) === item.year) return;
    item.year = ok ? y : null;
    ctx.changed();
    reload();
  }, 300);
  const order = tableMenuSeg(DATE_ORDERS, () => item.date_order || 'auto', (key) => {
    item.date_order = key === 'auto' ? null : key;
    order.paint();
    ctx.changed();
    reload();
  }, 'import-date-order');
  const orderHint = el('span', 'import-file-how import-year-hint');
  const orderRow = paneRow('Dates', order.seg, orderHint);
  yearRow.hidden = orderRow.hidden = true;
  settings.append(yearRow, orderRow);
  paintPick();
  savedTimestampFormats().then((f) => { saved = f; if (pick.isConnected) paintPick(); }).catch(() => {});

  const count = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : many}`;
  const reload = previewRunner(ctx, () => fetchPreview(item, {
    kind: 'multiline', start_format: item.start_format, start_pattern: item.start_pattern,
    year: item.year, date_order: item.date_order,
  }), (res) => {
    if (!item.start_format && !item.start_pattern) { found = res.formats; paintPick(); }
    // Clipped, with the whole cell in its tooltip: one long message would
    // push Details, which is what there is to check here, out of sight.
    const table = previewTable(res.columns, res.sample_rows, (i) => el('div', 'count', res.inferred_types[i]));
    table.classList.add('clipped');
    for (const td of table.querySelectorAll('td')) if (td.textContent.length > 40) td.title = td.textContent.slice(0, 2000);
    ctx.rows.replaceChildren(table);
    yearRow.hidden = res.syslog_year == null;
    yearHint.textContent = res.year_from === 'set' ? 'of the first entry, as set'
      : `of the first entry · blank: ${res.syslog_year}, from the file’s modified date`
        + (res.modified ? ` (${new Date(res.modified * 1000).toISOString().slice(0, 10)})` : '');
    orderRow.hidden = res.date_order == null;
    const name = (DATE_ORDERS.find((d) => d[0] === res.date_order) || ['', ''])[1].toLowerCase();
    orderHint.textContent = res.date_order_from === 'set' ? ''
      : res.date_order_from === 'dates' ? `${name}, going by the file’s dates`
        : res.date_order_from === 'modified' ? `${name}, going by the file’s modified date`
          : `${name}, assumed: no date here says which`;
    const parts = [`Multi-line log · ${count(res.entries, 'entry', 'entries')} in ${res.complete ? 'the file' : 'the start of the file'}`,
                   `starting like ${res.formats.slice(0, 3).map((f) => f.example).join(' and ')}`];
    if (res.clock) parts.push('no date in them, so Timestamp stays empty');
    if (res.zones.length) parts.push(`times as logged, in ${res.zones.slice(0, 3).join(', ')}`);
    if (res.unparsed_lines) parts.push(`${count(res.unparsed_lines, 'line', 'lines')} before the first, kept in a row with no Timestamp`);
    ctx.footLine(parts.join(' · ') + encodingNote(res), res.clock);
  });
}

/* The type picker in a preview column's heading. */
export function typeSelect(value, onPick) {
  const sel = el('select');
  for (const ty of ['text', 'number', 'datetime']) {
    const o = document.createElement('option');
    o.value = ty; o.textContent = ty;
    sel.append(o);
  }
  sel.value = value;
  sel.onchange = () => onPick(sel.value);
  return sel;
}

export function buildJsonSettings(ctx) {
  const { item, settings } = ctx;
  const depthInput = el('input', 'import-depth');
  depthInput.type = 'number';
  depthInput.min = '1';
  depthInput.value = String(item.flatten_depth || 1);
  depthInput.setAttribute('aria-label', 'Levels to flatten');
  const mode = tableMenuSeg([
    ['none', 'Keep as JSON', 'A nested object stays as its JSON text in one column'],
    ['full', 'Flatten', 'Every nested object becomes dotted columns (user.name)'],
    ['depth', 'Flatten to depth', 'Flatten only this many levels; deeper objects stay as JSON'],
  ], () => item.flatten_mode || 'none', (key) => {
    item.flatten_mode = key;
    item.configured = true;
    mode.paint();
    depthInput.hidden = key !== 'depth';
    ctx.changed();
    reload();
  }, 'import-flatten');
  depthInput.hidden = (item.flatten_mode || 'none') !== 'depth';
  depthInput.oninput = debounce(() => {
    item.flatten_depth = Math.max(1, parseInt(depthInput.value, 10) || 1);
    item.configured = true;
    ctx.changed();
    reload();
  }, 300);
  settings.append(paneRow('Nested objects', mode.seg, depthInput));
  ctx.note('An array always stays as its JSON text in one column, at any depth, since its length varies record to record.');

  const reload = previewRunner(ctx, () => fetchPreview(item, { kind: 'json', flatten_mode: item.flatten_mode || 'none', flatten_depth: item.flatten_depth || 1 }), (res) => {
    ctx.rows.replaceChildren(previewTable(res.columns, res.sample_rows, (i) => el('div', 'count', res.inferred_types[i])));
    const clashes = res.key_collisions || 0;
    ctx.footLine(`${res.record_count.toLocaleString()} record${res.record_count === 1 ? '' : 's'} · ${res.columns.length} columns · first ${res.sample_rows.length}`
      + (clashes ? ` · ${clashes.toLocaleString()} with two values for one key, the later kept as <key>_1` : '')
      + encodingNote(res));
  }, { wholeFile: true });
}

/* A SQLite file's tables or a workbook's sheets, ticked to import; the
   preview box is the list. Chromium-epoch columns in a table get a chip
   each, on to convert (microseconds since 1601 — Chrome's own
   convention) to a readable datetime as it imports. */
export function buildUnitSettings(ctx) {
  const { item } = ctx;
  const sheets = item.kind === 'xlsx';
  const unit = sheets ? 'sheet' : 'table';
  ctx.note(sheets
    ? 'Each sheet you tick becomes a table of its own. Date-formatted cells become readable timestamps.'
    : 'Each table you tick becomes a table of its own. Chrome-style timestamp columns are converted to readable dates; untick a chip to keep the number.');
  ctx.previewHead.firstChild.textContent = sheets ? 'Sheets' : 'Tables';
  const pick = el('div', 'vp-seg');
  const all = el('button', 'btn ghost', 'All');
  const none = el('button', 'btn ghost', 'None');
  pick.append(all, none);
  ctx.previewHead.append(pick);

  let units = null;
  const chosen = new Set((item.tables || []).map((t) => t.table));
  const convert = new Map();
  function commit() {
    item.tables = units.filter((t) => chosen.has(t.name)).map((t) => ({ table: t.name, timestamp_columns: [...convert.get(t.name)] }));
    item.configured = item.tables.length > 0;
    ctx.changed();
    sum();
  }
  function sum() {
    const picked = units.filter((t) => chosen.has(t.name));
    const rowsPicked = picked.reduce((n, t) => n + (t.row_count || 0), 0);
    ctx.footLine(picked.length
      ? `${picked.length} of ${units.length} ${unit}s ticked · ${rowsPicked.toLocaleString()} rows`
      : `Tick the ${unit}s to import · ${units.length} in this file`);
  }
  function paint() {
    const list = el('div', 'import-units');
    if (!units.length) list.append(el('p', 'fb-help', sheets ? 'No data sheets in this workbook.' : 'No tables in this file.'));
    for (const t of units) {
      const row = el('div', 'import-unit' + (t.error ? ' error' : ''));
      const lab = el('label', 'import-unit-pick');
      const cb = el('input');
      cb.type = 'checkbox';
      cb.checked = chosen.has(t.name);
      cb.disabled = !!t.error;
      cb.onchange = () => { if (cb.checked) chosen.add(t.name); else chosen.delete(t.name); commit(); };
      lab.append(cb, el('span', 'import-unit-name', t.name));
      row.append(lab, el('span', 'import-unit-count', t.error ? `can’t be read: ${t.error}` : `${t.row_count.toLocaleString()} rows`));
      if (t.likely_timestamp_columns.length) {
        const chips = el('div', 'import-unit-chips');
        for (const col of t.likely_timestamp_columns) {
          const chip = el('button', 'btn ghost', col);
          chip.setAttribute('aria-pressed', String(convert.get(t.name).has(col)));
          chip.title = 'Convert this Chrome-epoch column to a readable datetime as it imports';
          chip.onclick = () => {
            const set = convert.get(t.name);
            if (set.has(col)) set.delete(col); else set.add(col);
            chip.setAttribute('aria-pressed', String(set.has(col)));
            if (chosen.has(t.name)) commit();
          };
          chips.append(chip);
        }
        row.append(chips);
      }
      list.append(row);
    }
    ctx.rows.replaceChildren(list);
    sum();
  }
  all.onclick = () => { if (!units) return; for (const t of units) if (!t.error) chosen.add(t.name); commit(); paint(); };
  none.onclick = () => { if (!units) return; chosen.clear(); commit(); paint(); };
  previewRunner(ctx, () => unitListing(item), (res) => {
    units = res.tables;
    for (const t of units) {
      // Back on a file already picked: its choices; fresh: every detected
      // timestamp column converts.
      const prior = (item.tables || []).find((x) => x.table === t.name);
      convert.set(t.name, prior ? new Set(prior.timestamp_columns || []) : new Set(t.likely_timestamp_columns));
    }
    paint();
  }, { wholeFile: true, requested: !!item.listing });
}

/* A SQLite file's tables or a workbook's sheets, read once per queued file
   and kept on it (item.listing, the request's promise), so the pane shows
   it again without asking — and past 32 MB without the Load preview
   button, once that has been pressed. The pane is built afresh each time
   the file is chosen, and each build used to ask afresh too: an upload
   went up whole again, the server read the workbook again, and an answer
   still on its way when another file was chosen was thrown away. A large
   workbook chosen twice was two full reads on the server and a list that
   never arrived. Nothing listed can change while the file is queued (these
   kinds have no Read as); a failed read isn't kept, so choosing the file
   again tries again. */
export function unitListing(item) {
  if (!item.listing) {
    const listing = fetchPreview(item, { kind: item.kind });
    item.listing = listing;
    listing.catch(() => { if (item.listing === listing) item.listing = null; });
  }
  return item.listing;
}

export function buildPluginSettings(ctx) {
  const { item, settings } = ctx;
  const fmt = pluginFormatById(item.format_id);
  if (!fmt) { ctx.note('The plugin that claimed this file is no longer loaded.'); return; }
  if (fmt.description) ctx.note(fmt.description);
  item.options = { ...defaultPluginOptions(fmt), ...(item.options || {}) };
  const set = (name, v) => { item.options[name] = v; item.configured = true; ctx.changed(); };
  for (const o of fmt.options || []) {
    if (o.type === 'bool') {
      const lab = el('label', 'import-check');
      const cb = el('input');
      cb.type = 'checkbox';
      cb.checked = !!item.options[o.name];
      cb.onchange = () => set(o.name, cb.checked);
      lab.append(cb, document.createTextNode(' ' + (o.label || o.name)));
      settings.append(paneRow('', lab));
    } else if (o.type === 'choice') {
      const sel = el('select');
      for (const c of o.choices || []) {
        const opt = document.createElement('option');
        opt.value = c; opt.textContent = c;
        sel.append(opt);
      }
      sel.value = item.options[o.name] ?? o.default ?? '';
      sel.onchange = () => set(o.name, sel.value);
      settings.append(paneRow(o.label || o.name, sel));
    } else {
      const inp = el('input');
      inp.type = 'text';
      inp.value = item.options[o.name] ?? '';
      inp.oninput = () => set(o.name, inp.value);
      settings.append(paneRow(o.label || o.name, inp));
    }
  }
  if (!(fmt.options || []).length) ctx.note('This format has no options.');
  ctx.rows.append(el('p', 'fb-help', 'The plugin reads the file when it imports; there is no preview before then.'));
  ctx.footLine(`Read by ${fmt.label}`);
}

/* Kinds with nothing to set: what they become, said where the settings
   would be. */
export function buildFixedSettings(ctx) {
  const { item } = ctx;
  if (item.kind === 'plaso') {
    ctx.note('A Plaso storage file imports as one timeline table: a fixed set of columns, plus an Attributes column holding each event’s other fields as JSON.');
    ctx.rows.append(el('p', 'fb-help', 'Plaso files are read in full when they import; there is no preview before then.'));
    ctx.footLine('One timeline table');
  } else if (item.kind === 'archive') {
    ctx.note('Expands on import, nested archives included. Import a folder then opens on what it held, so you choose the files from there.');
    ctx.rows.append(el('p', 'fb-help', 'The archive is opened when it imports; its files are listed then.'));
    ctx.footLine('Expands on import');
  }
}

/* Every queued file, in order, through the transport it arrived by.
   Deliberately not awaited by the dialog: uploads run sequentially (one
   disk, one spool at a time) behind this detached chain while the analyst
   keeps working; each upload resolves into a background ingest job the
   corner panel is already tracking. */
export async function importQueued(queue, folderId = null) {
  // Plugin ingests are synchronous routes that create no background
  // job, so nothing announces the finished source — the jobs poll
  // only refreshes on a job transition. Counted here, refreshed after
  // the loop; the directory-import loop does the same, for the same
  // reason.
  let pluginOk = 0;
  const expanded = [];   // archive expansion reports, handed to directory import below
  for (const item of queue) {
    if (item.kind === 'archive') {
      toast(`Expanding ${item.name}…`, 60000);
      try {
        const rep = item.path
          ? await post('/api/ingest/archive/expand', { path: item.path })
          : await (() => {
            const fd = new FormData();
            fd.append('file', item.file);
            return uploadWithProgress('/api/ingest/archive/upload', fd, item.name);
          })();
        expanded.push({ name: item.name, ...rep });
        // Skipped members (damaged, unwritable, refused as unsafe) and
        // renamed ones (two wanted one name) are things the analyst
        // needs to know before trusting the tree; the first of each is
        // named, the full list is in the log.
        const skipped = rep.skipped || [];
        const renamed = rep.renamed || [];
        toast(`Expanded ${item.name}: ${rep.files.toLocaleString()} file${rep.files === 1 ? '' : 's'}`
          + (rep.archives > 1 ? ` from ${rep.archives} nested archives` : '')
          + (renamed.length ? ` · ${renamed.length} renamed, the name was taken (${renamed[0].path} → ${renamed[0].as})` : '')
          + (skipped.length ? ` · ${skipped.length} skipped (${skipped[0].path}: ${skipped[0].reason})` : '')
          + (rep.truncated ? ' (stopped at a safety cap — partial)' : ''),
        skipped.length || renamed.length ? 12000 : 6000);
      } catch (e) {
        if (!e.cancelled) toast(`Could not expand ${item.name}: ` + e.message, 8000);
      }
      continue;
    }
    // Two transports, chosen by how the item arrived — a path item
    // (the "Add from this machine…" picker, directory import) reads
    // in place with no upload leg; a browser-picked File uploads.
    // Never a guess: the old content-fingerprint resolver that tried
    // to recover a picked file's path is deliberately gone.
    if (item.path) {
      try {
        if (item.kind === 'plugin') {
          // 60s, not the default: this awaits the whole parse (see
          // the directory-import loop's identical choice).
          toast(`Importing ${item.name}…`, 60000);
          await post('/api/ingest/plugin/path', {
            path: item.path, name: item.name, format_id: item.format_id,
            options: item.options || {}, folder_id: folderId,
          });
          pluginOk++;
        } else {
          await post('/api/ingest/jobs/path', {
            path: item.path, name: item.name, kind: item.kind,
            delimiter: item.delimiter || null,
            has_header: item.has_header !== false,
            column_types: item.column_types || null,
            log_format: item.log_format || null,
            year: item.year || null,
            start_format: item.start_format || null,
            start_pattern: item.start_pattern || null,
            date_order: item.date_order || null,
            flatten_mode: item.flatten_mode || 'none',
            flatten_depth: item.flatten_depth || 0,
            tables: item.tables || null,
            folder_id: folderId,
          });
          startJobsPoll();
        }
      } catch (e) {
        toast(`Import failed for ${item.name}: ` + e.message, 6000);
      }
      continue;
    }
    const fd = new FormData();
    fd.append('file', item.file);
    if (folderId != null) fd.append('folder_id', String(folderId));
    // The spool keeps the picked file's date rather than the upload's (the
    // year of a log whose stamps have none is worked out from it, as for a
    // file read in place).
    fd.append('modified', String(item.file.lastModified / 1000));
    if (item.kind === 'plugin') {
      // jobs/upload's start_ingest_job knows csv/json/sqlite only —
      // plugin uploads have their own route, which parses via the
      // registered format and ingests synchronously (no job).
      fd.append('format_id', item.format_id);
      fd.append('options', JSON.stringify(item.options || {}));
      try {
        await uploadWithProgress('/api/ingest/plugin/upload', fd, item.name);
        pluginOk++;
      } catch (e) {
        if (!e.cancelled) toast(`Upload failed for ${item.name}: ` + failureReason(e.message, e.status === DISK_FULL_STATUS), 6000);
      }
      continue;
    }
    fd.append('kind', item.kind);
    if (item.kind === 'json') {
      fd.append('flatten_mode', item.flatten_mode || 'none');
      fd.append('flatten_depth', String(item.flatten_depth || 1));
    } else if (item.kind === 'sqlite' || item.kind === 'xlsx') {
      fd.append('tables', JSON.stringify(item.tables));
    } else {
      if (item.delimiter) fd.append('delimiter', item.delimiter);
      if (item.log_format) fd.append('log_format', item.log_format);
      for (const k of ['year', 'start_format', 'start_pattern', 'date_order']) if (item[k]) fd.append(k, String(item[k]));
      fd.append('has_header', item.has_header ? 'true' : 'false');
      if (item.column_types) fd.append('column_types', JSON.stringify(item.column_types));
    }
    try {
      await uploadWithProgress('/api/ingest/jobs/upload', fd, item.name);
    } catch (e) {
      if (!e.cancelled) toast(`Upload failed for ${item.name}: ` + failureReason(e.message, e.status === DISK_FULL_STATUS), 6000);
    }
  }
  // Same reason as the directory-import loop's identical line: a
  // sync plugin ingest creates no job for the poll to notice.
  if (pluginOk) await loadSources();
  // The analyst just opened these types with Winnow — the moment
  // the one-time Open With offer is actually justified.
  maybeOfferAssociation(queue.map((i) => i.name));
  // Expanded archives hand off to directory import — the flow that
  // already owns extension gates, include/exclude and the sidebar
  // folder mirror. One modal, rooted at the first expansion; other
  // roots are announced for a follow-up pass.
  if (expanded.length) {
    for (const r of expanded.slice(1)) toast(`Also expanded to ${r.root} — import it via Case → Import → folder`, 10000);
    openDirectoryImportModal({ root: expanded[0].root, folderId });
  }
}

/* Drag a file (or several) from the OS straight onto the window to import
   it — an alternative to "Choose files…"/"Choose a SQLite file…", not a
   replacement; both still work. Wired once, globally, at the bottom of
   this file (see wireFileDrop()'s call site) — active whenever a case is
   open ($('app') visible), regardless of which tab/modal is currently
   showing, same as "Import files…" always being reachable from the
   Case menu.

   dataTransfer.types.includes('Files') is the gate on every one of these
   listeners — an OS file drag carries a 'Files' type; an in-page drag
   (tab-strip/sidebar reordering via wireDragReorder, column-header
   reordering) only ever carries 'text/plain'. Without that check this
   would show the "drop to import" overlay while dragging a tab, and
   dragleave/drop firing on every internal drag gesture would fight with
   wireDragReorder's own handlers on the same events.

   dragenter/dragleave are tracked with a depth counter rather than a
   boolean — both fire on every element boundary a drag crosses, not just
   the window's, so a naive "show on enter, hide on leave" flickers (or
   hides too early) as the pointer passes over any child element. */
export function wireFileDrop() {
  let depth = 0;
  const isFileDrag = (e) => dragHas(e, 'Files');

  window.addEventListener('dragenter', (e) => {
    if (!isFileDrag(e)) return;
    depth++;
    if ($('app').hidden) return; // no case open — nothing to import into
    $('dropOverlay').hidden = false;
  });
  window.addEventListener('dragover', (e) => {
    if (!isFileDrag(e)) return;
    e.preventDefault(); // required for drop to be allowed here at all
  });
  window.addEventListener('dragleave', (e) => {
    if (!isFileDrag(e)) return;
    depth = Math.max(0, depth - 1);
    if (depth === 0) $('dropOverlay').hidden = true;
  });
  window.addEventListener('drop', (e) => {
    if (!isFileDrag(e)) return;
    e.preventDefault(); // stop the browser from navigating to the dropped file
    depth = 0;
    $('dropOverlay').hidden = true;
    if ($('app').hidden) { toast('Open or create a case first'); return; }
    handleDroppedFiles([...e.dataTransfer.files]);
  });
}

/* Windows refuses a drag from File Explorer into a window running as
   administrator before the page sees any event at all, so nothing above
   can tell the analyst why the drop won't land: they just get a no-entry
   cursor. The server can tell (winnow/elevation.py), so the window says so
   as it loads, and keeps saying so until it's dismissed. "May", because a
   browser that was already open runs the window with its own rights. */
export async function maybeWarnElevated() {
  let res;
  try { res = await api('/api/elevation'); } catch { return; }
  if (!res.drops_blocked) return;
  const box = $('elevNotice');
  const ok = el('button', 'btn ghost', 'Got it');
  ok.onclick = () => { box.hidden = true; };
  box.replaceChildren(el('span', 'elev-msg',
    'Winnow is running as administrator, so Windows may refuse files dragged onto this '
    + 'window from File Explorer. To drag files in, close Winnow and start it from a normal '
    + 'window, not an administrator one. Case ▾ → Import… works either way.'), ok);
  box.hidden = false;
}

/* A single dropped file recognized as SQLite opens the table-picker flow
   (it can't just queue-and-import like CSV/JSON — which table(s) to pull
   out is a real choice the analyst has to make, same as picking one by
   hand already requires). Anything else recognized (by extension — a raw
   drop has no equivalent of a file-picker's `accept` doing this filtering
   natively, so it happens here) queues into the same CSV/JSON import
   modal "Choose files…" already uses. Unrecognized files are dropped
   silently from the queue but named in a toast — better than a mysterious
   partial import with no explanation. */
/* Every filename is importable now — a name nothing else claims imports
   one line per row — so the only refusal left is the binary check in
   queueFiles (and the importer's own, at ingest). */
export async function handleDroppedFiles(files) {
  if (!files.length) return;
  await queueFiles(files);
  openImportModal();
}

export const patternLines = (text) => text.split('\n').map((l) => l.trim()).filter(Boolean);

export async function loadImportProfiles() {
  try { S.importProfiles = await api('/api/import_profiles'); } catch { S.importProfiles = []; }
}

/* What the Import a folder dialog's side list offers: no profile at all
   (patterns built here and not saved), then the saved profiles by name.
   Pins are menuPins(IMPORT_PINS), keyed by profile id. */
export const IMPORT_PINS = 'import';
export const CUSTOM_IMPORT = 'custom';
export const IMPORT_GROUPS = ['Ad hoc', 'Profiles'];

export const defaultImportExtensions = () =>
  RECOGNIZED_IMPORT_EXTENSIONS.concat(PLASO_IMPORT_EXTENSIONS, [IIS_IMPORT_TYPE, UTMP_IMPORT_TYPE, BODYFILE_IMPORT_TYPE, SECURE_IMPORT_TYPE], pluginExtensions());

/* How a folder-import file type reads on its chip and in a profile's
   search hint: the ones that aren't extensions get words. */
export const importTypeLabel = (x) => (x === '*' ? 'other text files' : x === IIS_IMPORT_TYPE ? 'IIS logs'
  : x === UTMP_IMPORT_TYPE ? 'wtmp/btmp/utmp' : x === BODYFILE_IMPORT_TYPE ? 'body files'
  : x === SECURE_IMPORT_TYPE ? 'secure logs' : x);

export function importProfileEntries(profiles) {
  const entries = [{
    key: CUSTOM_IMPORT, label: 'Custom (not saved)', group: 'Ad hoc',
    title: 'Every file type Winnow reads and no patterns, to build your own here',
  }];
  const byName = [...profiles].sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }));
  for (const p of byName) {
    const inc = p.include_patterns || [];
    const exc = p.exclude_patterns || [];
    const title = [inc.length ? `Includes ${inc.join(', ')}` : 'Every file its types let in',
                   exc.length ? `excludes ${exc.join(', ')}` : ''].filter(Boolean).join('; ');
    entries.push({ key: String(p.id), label: p.name, group: 'Profiles', profile: p, title });
  }
  return entries;
}

/* Does the search box's text find this entry? By its name, or — for a
   profile — by one of its patterns or file types, which the hit then
   names: "amcache" finds a KAPE profile through the pattern that leaves
   out Amcache's unassociated entries, the way "filetime" finds Parse a
   timestamp in the derive dialog. */
export function matchesImportSearch(entry, query) {
  if (sideRailMatch(entry, query)) return {};
  const p = entry.profile;
  if (!p) return null;
  const terms = String(query || '').toLowerCase().split(/\s+/).filter(Boolean);
  for (const [verb, list] of [['includes', p.include_patterns], ['excludes', p.exclude_patterns], ['reads', p.extensions]]) {
    for (const x of list || []) {
      const shown = importTypeLabel(x);
      const text = `${entry.label} ${entry.group} ${shown}`.toLowerCase();
      if (terms.every((t) => text.includes(t))) return { hint: `${verb} ${shown}` };
    }
  }
  return null;
}

/* A label and its controls on one line, the derive dialog's row — a div
   rather than labeledRow's <label>, because a label passes its clicks to
   the first control inside it, and here that would be Browse… or the
   .csv chip. */
function paneRow(label, ...controls) {
  const row = el('div', 'derived-row');
  row.append(el('span', 'derived-row-label', label), ...controls);
  return row;
}

/* How many files a folder import queues in one request: enough that
   thousands take a few requests, few enough that the first are importing,
   and in the corner panel, while the rest are still being sent. */
const QUEUE_CHUNK = 500;

/* Point at a folder — a KAPE triage output or any other bulk-collection
   directory — and import every file inside that matches an extension plus
   include/exclude glob pattern set, instead of picking files one at a time
   the way openImportModal's queue does. Patterns can be built ad hoc or
   loaded from (and saved back to) a named workspace/import_profiles.json
   profile, so a profile built once for "KAPE" keeps working on every future
   triage without re-typing its exclusions.

   The derive dialog's shape (sideRail, the .side-* rules): the profiles
   down the left, searchable, with pinned ones on top; on the right, the
   folder, the settings a profile holds, and a preview of what the scan
   found; the buttons under both. The frame is a fixed height and so is
   every part of the right pane but the preview's file list, which takes
   what is left and scrolls — so picking a profile, a rescan finding three
   files or three thousand, or a profile's buttons coming and going moves
   nothing. It used to be a centred column sized to the scan: the card
   grew with the list until the buttons left the screen, and re-centred
   on every rescan.

   Async at the top level (unlike every other open* modal function here,
   which stay synchronous and do async work via inner handlers) because
   S.importProfiles — unlike S.savedFilters/S.tags/etc. — has no earlier,
   source-open-triggered load point to piggyback on; this is the one place
   that ever needs it, so it's simplest to just await a fresh copy before
   building the side list at all, rather than rendering once with a
   possibly-stale/empty list and re-rendering again once a background fetch
   resolves.

   `state` carries a folder-browse round trip the same way openNewCaseModal
   does: openFolderBrowser swaps the modal's content out entirely, so the
   only way to keep whatever was already typed is to snapshot it into plain
   values and re-invoke this function with them as the new starting state. */
export async function openDirectoryImportModal(state = {}) {
  await loadImportProfiles();

  const st = {
    root: state.root || null,
    profileId: state.profileId || null,
    recursive: state.recursive ?? true,
    extensions: state.extensions || defaultImportExtensions(),
    includeText: state.includeText || '',
    excludeText: state.excludeText || '',
    // How "other text files" (the * type) are read: one line per row while
    // this is blank, else split on it, as the Import window's Custom.
    textDelimiter: state.textDelimiter || '',
    textHeader: state.textHeader ?? false,
    // The table folder the tables are filed in (null: the top level); a
    // subfolder's files go in folders beneath it that mirror the tree.
    folderId: state.folderId ?? null,
  };
  // Deleted from another window since the state was taken: the list has
  // no row for it, so start from Custom with what was set.
  if (st.profileId && !S.importProfiles.some((p) => p.id === st.profileId)) st.profileId = null;
  let scanResult = null; // {root, matched, excluded, truncated}
  let scanError = null;
  let checked = new Set(); // indices into scanResult.matched
  let showing = 'matched'; // which of the scan's two lists the preview shows
  let scanSeq = 0; // guards a slow scan response from overwriting a newer one
  let pending = false; // a scan has been asked for and its answer isn't in

  modal('Import a folder', (b) => {
    const profileOf = (id) => S.importProfiles.find((p) => p.id === id) || null;

    /* ---------------------------------------------- the side list */
    const side = sideRail({
      entries: () => importProfileEntries(S.importProfiles),
      groups: IMPORT_GROUPS,
      selected: () => (st.profileId ? String(st.profileId) : CUSTOM_IMPORT),
      onPick: (entry) => pickProfile(entry.profile || null),
      match: matchesImportSearch,
      pinsKey: IMPORT_PINS,
      label: 'Profiles',
      notes: { Profiles: 'None saved yet. Save as profile… keeps the file types and patterns for every case on this machine.' },
    });

    // Custom starts from every file type and no patterns, as it always
    // has; a profile brings its own.
    function pickProfile(p) {
      if ((p ? p.id : null) === st.profileId) return;
      st.profileId = p ? p.id : null;
      st.recursive = p ? (p.recursive ?? true) : true;
      st.extensions = (p && p.extensions) || defaultImportExtensions();
      st.includeText = p ? (p.include_patterns || []).join('\n') : '';
      st.excludeText = p ? (p.exclude_patterns || []).join('\n') : '';
      st.textDelimiter = (p && p.text_delimiter) || '';
      st.textHeader = !!(p && p.text_has_header);
      side.sync();
      syncSettings();
      syncProfileButtons();
      scheduleScan();
    }

    /* ---------------------------------------------- the right pane */
    const folderPath = el('span', 'import-folder-path');
    const browseBtn = el('button', 'btn ghost', 'Browse…');
    browseBtn.onclick = () => {
      openFolderBrowser(st.root || undefined, (path) => {
        openDirectoryImportModal({ ...st, root: path });
      }, () => openDirectoryImportModal(st));
    };
    const folderRow = paneRow('Folder', folderPath, browseBtn);
    folderRow.classList.add('import-folder-row');

    // Where the tables go: the folder on disk above, the folder in the
    // sidebar here. A new one is offered under the scanned folder's name —
    // a host's triage output, usually, which is what the analyst files by.
    const intoPick = tableFolderPicker(() => st.folderId, (id) => { st.folderId = id; }, {
      suggest: () => (st.root || '').split(/[\\/]/).filter(Boolean).pop() || '',
    });
    const intoRow = paneRow('Table folder', intoPick.pick);
    intoRow.classList.add('import-into-row');
    intoRow.title = 'The folder in the sidebar the tables go in. Files in subfolders go in folders beneath it that mirror the tree.';

    const recLabel = el('label', 'import-subfolders');
    const recCb = el('input');
    recCb.type = 'checkbox';
    recCb.onchange = () => { st.recursive = recCb.checked; scheduleScan(); };
    recLabel.append(recCb, document.createTextNode(' Include subfolders'));

    // '*' is the raw-text catch-all: any other file that isn't binary,
    // one line per row. Off by default — a triage tree is full of text
    // nobody wants as a table — and remembered by profiles like an
    // extension (it rides in the same list).
    const extRow = el('div', 'import-types');
    for (const ext of defaultImportExtensions().concat(['*'])) {
      const chip = el('button', 'btn ghost', importTypeLabel(ext));
      chip.dataset.ext = ext;
      if (ext === '*') chip.title = 'Any other file that is not binary, imported as raw text — one line per row, or one entry per row for a log whose entries run over several lines';
      if (ext === IIS_IMPORT_TYPE) chip.title = 'IIS web server logs, recognised by name: u_ex…, ex…, nc…, in….log';
      if (ext === UTMP_IMPORT_TYPE) chip.title = 'Linux login records, recognized by name: wtmp, btmp, utmp and their rotations (wtmp.1, btmp-20240501)';
      if (ext === SECURE_IMPORT_TYPE) chip.title = 'Linux authentication logs, recognized by name: secure, auth.log and their rotations (secure-20240505, auth.log.1). A plugin that claims them, such as esxi_logs, keeps them';
      if (ext === BODYFILE_IMPORT_TYPE) chip.title = 'TSK / mactime body files, recognized by name: bodyfile, bodyfile.txt, *.body (one in a .txt under another name is recognized by its first line)';
      chip.onclick = () => {
        st.extensions = st.extensions.includes(ext)
          ? st.extensions.filter((e) => e !== ext)
          : [...st.extensions, ext];
        chip.setAttribute('aria-pressed', String(st.extensions.includes(ext)));
        syncTextSplit();
        scheduleScan();
      };
      extRow.append(chip);
    }

    // How the * type's files are read: one line per row, or split on
    // what's typed here. Nothing to scan again — it changes how a match
    // imports, not which files match.
    const textDelim = el('input', 'import-delim-custom');
    textDelim.type = 'text';
    textDelim.spellcheck = false;
    textDelim.autocomplete = 'off';
    textDelim.placeholder = 'Blank: one line per row';
    textDelim.setAttribute('aria-label', 'Split other text files on');
    textDelim.title = 'Split each line of the other text files on this, as the Import window’s Custom delimiter does. '
      + 'One character follows CSV rules; longer text splits each line exactly where it appears.';
    textDelim.oninput = () => { st.textDelimiter = textDelim.value; syncTextSplit(); };
    const textHeadLabel = el('label', 'import-check');
    const textHeadCb = el('input');
    textHeadCb.type = 'checkbox';
    textHeadCb.onchange = () => { st.textHeader = textHeadCb.checked; };
    textHeadLabel.append(textHeadCb, document.createTextNode(' First row is headers'));
    const textSplitRow = paneRow('Split other text on', textDelim, textHeadLabel);
    textSplitRow.classList.add('import-text-split');
    // Only the * type's files are read this way, so it's off while that
    // type is; the header box waits for a delimiter.
    function syncTextSplit() {
      const on = st.extensions.includes('*');
      textDelim.disabled = !on;
      textSplitRow.classList.toggle('off', !on);
      textSplitRow.title = on ? '' : 'Turn on other text files to set how they are split';
      textHeadCb.disabled = !on || !st.textDelimiter;
    }

    const patternBox = (caption, placeholder, onText) => {
      const col = el('label', 'import-pattern');
      const area = el('textarea');
      area.rows = 3;
      area.spellcheck = false;
      area.wrap = 'off'; // a glob per line; one broken across two reads as two
      area.placeholder = placeholder;
      area.oninput = () => { onText(area.value); scheduleScan(); };
      col.append(el('span', 'import-pattern-caption', caption), area);
      return [col, area];
    };
    const [includeCol, includeArea] = patternBox('Include (blank = every file the types let in)',
      'One glob per line,\ne.g. *EvtxECmd*', (v) => { st.includeText = v; });
    const [excludeCol, excludeArea] = patternBox('Exclude',
      'One glob per line,\ne.g. *_Amcache_Unassociated*', (v) => { st.excludeText = v; });
    const patterns = el('div', 'import-patterns');
    patterns.append(includeCol, excludeCol);

    const settingsBox = el('div', 'side-settings');
    const typesRow = paneRow('File types', extRow);
    const patternRow = paneRow('Patterns', patterns);
    // Labels on the first line of what they label, which is two lines.
    typesRow.classList.add('import-top');
    patternRow.classList.add('import-top');
    settingsBox.append(typesRow, recLabel, textSplitRow, patternRow);

    // What a profile holds, put on screen — after a pick, and once to start.
    function syncSettings() {
      recCb.checked = st.recursive;
      for (const chip of extRow.children) chip.setAttribute('aria-pressed', String(st.extensions.includes(chip.dataset.ext)));
      includeArea.value = st.includeText;
      excludeArea.value = st.excludeText;
      textDelim.value = st.textDelimiter;
      textHeadCb.checked = st.textHeader;
      syncTextSplit();
    }

    /* The preview: the scan's two lists, one at a time, chosen beside the
       word Preview the way the derive dialog chooses its sample, and a
       verdict line under them that stays put. */
    const previewBox = el('div', 'side-preview import-preview');
    const previewRows = el('div', 'side-preview-rows');
    const previewFoot = el('div', 'side-preview-foot');
    previewBox.append(previewRows, previewFoot);
    const previewHead = el('div', 'side-preview-title', 'Preview');
    const listSeg = el('div', 'vp-seg import-lists');
    const listBtns = {};
    for (const [key, title] of [
      ['matched', 'The files the scan matched; untick any you want left out'],
      ['excluded', 'The files the scan passed over, and why'],
    ]) {
      const btn = el('button', 'btn ghost');
      btn.dataset.list = key;
      btn.title = title;
      btn.onclick = () => { if (showing !== key) { showing = key; renderResults(); } };
      listBtns[key] = btn;
      listSeg.append(btn);
    }
    previewHead.append(listSeg);

    const pane = el('div', 'side-pane');
    pane.append(folderRow, intoRow, settingsBox, previewHead, previewBox);
    const panes = el('div', 'side-panes');
    panes.append(side.rail, pane);
    b.append(panes);

    const actions = el('div', 'row-actions');
    const importBtn = el('button', 'btn primary', 'Import checked (0)');
    importBtn.disabled = true;

    /* While a new scan is on its way, the last answer stays on screen,
       dimmed — the derive preview's rule, for the same reason: a list
       that empties to "Scanning…" and refills on every keystroke in a
       pattern is a flicker. aria-busy says the rows are the old answer's. */
    function previewBusy(on) {
      previewBox.classList.toggle('stale', on);
      previewBox.setAttribute('aria-busy', String(on));
      syncCount();
    }

    async function runScan() {
      const seq = ++scanSeq;
      if (!st.root) { pending = false; scanResult = null; scanError = null; checked = new Set(); renderResults(); return; }
      pending = true;
      previewBusy(true);
      if (!scanResult && !scanError) renderResults(); // the first scan says so; later ones dim the last
      let r;
      try {
        r = await post('/api/ingest/dir/scan', {
          root: st.root, recursive: st.recursive, extensions: st.extensions,
          include_patterns: patternLines(st.includeText), exclude_patterns: patternLines(st.excludeText),
          // Lets extension-less plugin targets ($MFT, $J) past the scan's
          // extension gate — see scan_import_directory.
          filename_patterns: pluginFilenamePatterns(),
        });
      } catch (e) {
        if (seq !== scanSeq) return; // a newer scan already started; don't clobber it with a stale error
        pending = false;
        scanResult = null;
        scanError = e.message;
        checked = new Set();
        renderResults();
        return;
      }
      if (seq !== scanSeq) return; // a newer scan resolved first
      pending = false;
      scanResult = r;
      scanError = null;
      // Pre-check everything except what's already in the case — the
      // common case is "import the new stuff", and already_imported exists
      // precisely so a second pass over the same folder doesn't default to
      // silently re-importing (and duplicating tabs for) everything.
      checked = new Set();
      r.matched.forEach((m, i) => { if (!m.already_imported) checked.add(i); });
      renderResults();
    }
    // Dimmed at once rather than after the debounce, so a keystroke
    // never leaves an answer on screen looking current.
    const scheduleScan = () => {
      if (st.root) { pending = true; previewBusy(true); }
      debouncedScan();
    };
    const debouncedScan = debounce(runScan, 300);

    const foot = (text, bad) => {
      const line = el('div', 'fb-help' + (bad ? ' bad' : ''), text);
      line.title = text;
      return line;
    };

    function renderResults() {
      const r = scanResult;
      listBtns.matched.textContent = r ? `Will import (${r.matched.length})` : 'Will import';
      listBtns.excluded.textContent = r ? `Excluded (${r.excluded.length})` : 'Excluded';
      for (const [key, btn] of Object.entries(listBtns)) btn.setAttribute('aria-pressed', String(key === showing));
      const rows = el('div', 'import-files');
      previewRows.replaceChildren(rows);
      previewFoot.replaceChildren();
      previewRows.scrollTop = 0;
      previewBusy(pending);
      if (!st.root) {
        previewFoot.append(foot('Choose a folder to see what it would import.'));
        return;
      }
      if (scanError) {
        previewFoot.append(foot('Scan failed: ' + scanError, true));
        return;
      }
      if (!r) { previewFoot.append(foot('Scanning…')); return; }
      if (showing === 'matched') {
        if (!r.matched.length) rows.append(el('div', 'fb-help', 'No files match.'));
        r.matched.forEach((m, i) => {
          const row = el('label', 'import-file');
          const cb = el('input');
          cb.type = 'checkbox';
          cb.checked = checked.has(i);
          cb.onchange = () => { cb.checked ? checked.add(i) : checked.delete(i); syncCount(); };
          const name = el('span', 'import-file-path', m.rel_path);
          name.title = m.rel_path;
          row.append(cb, name);
          if (m.already_imported) row.append(el('span', 'import-file-note', 'already in case'));
          rows.append(row);
        });
      } else {
        if (!r.excluded.length) rows.append(el('div', 'fb-help', 'Nothing was passed over.'));
        for (const e of r.excluded) {
          const row = el('div', 'import-file excluded');
          const name = el('span', 'import-file-path', e.rel_path);
          name.title = e.rel_path;
          const why = el('span', 'import-file-note', e.reason);
          why.title = e.reason;
          row.append(name, why);
          rows.append(row);
        }
      }
      const total = r.matched.length + r.excluded.length;
      previewFoot.append(foot(total
        ? `${r.matched.length.toLocaleString()} of ${total.toLocaleString()} file${total === 1 ? '' : 's'} ${r.matched.length === 1 ? 'matches' : 'match'}.`
        : 'There are no files in this folder.'));
      const already = r.matched.filter((m) => m.already_imported).length;
      const more = [];
      if (already) more.push(`${already.toLocaleString()} already in the case ${already === 1 ? 'starts' : 'start'} unticked.`);
      if (r.truncated) more.push(`The scan stopped at the first ${total.toLocaleString()} files: narrow the folder or patterns to see the rest.`);
      if (more.length) previewFoot.append(foot(more.join(' ')));
      previewBusy(pending);
    }

    // A tick changes the count, not the list. Nothing imports while the
    // list on screen is the last answer, dimmed: what it would import is
    // about to change.
    function syncCount() {
      importBtn.disabled = checked.size === 0 || pending;
      importBtn.textContent = `Import checked (${checked.size})`;
    }

    function syncFolder() {
      folderPath.textContent = st.root || 'No folder chosen';
      folderPath.title = st.root || '';
      folderPath.classList.toggle('unset', !st.root);
    }

    /* ---------------------------------------------- the profile's buttons */
    // On the bottom row, left of the import: the profile is the last thing
    // done with a set of choices, the import the first.
    const saveBtn = el('button', 'btn ghost');
    const deleteBtn = el('button', 'btn ghost', 'Delete profile');
    // Delete is in the row only while a profile is chosen — taken out,
    // not hidden, so the row reads the same to a test as on screen.
    function syncProfileButtons() {
      saveBtn.textContent = st.profileId ? 'Update profile' : 'Save as profile…';
      if (!st.profileId) deleteBtn.remove();
      else if (!deleteBtn.isConnected) saveBtn.after(deleteBtn);
    }
    saveBtn.onclick = async () => {
      let name = profileOf(st.profileId)?.name;
      if (!name) {
        name = await promptDialog('Name this profile:', 'KAPE');
        if (!name || !name.trim()) return;
      }
      let rec;
      try {
        rec = await post('/api/import_profiles', {
          id: st.profileId, name: name.trim(), extensions: st.extensions,
          include_patterns: patternLines(st.includeText), exclude_patterns: patternLines(st.excludeText),
          recursive: st.recursive, text_delimiter: st.textDelimiter || null, text_has_header: st.textHeader,
        });
      } catch (e) { toast('Could not save profile: ' + e.message, 4000); return; }
      toast(`Saved profile "${rec.name}"`);
      await loadImportProfiles();
      st.profileId = rec.id;
      side.paint();
      syncProfileButtons();
    };
    deleteBtn.onclick = async () => {
      const id = st.profileId;
      const name = profileOf(id)?.name || 'this profile';
      if (!(await confirmDialog(`Delete the "${name}" profile?`, { danger: true, okLabel: 'Delete' }))) return;
      try {
        await api(`/api/import_profiles/${id}`, { method: 'DELETE' });
      } catch (e) { toast(`Could not delete the "${name}" profile: ${e.message}`, 6000); return; }
      await loadImportProfiles();
      side.pins.remove(String(id));
      // What it held stays on screen, as Custom, to tweak or save again.
      st.profileId = null;
      side.paint();
      syncProfileButtons();
    };

    const cancelBtn = el('button', 'btn ghost', 'Cancel');
    cancelBtn.onclick = () => { $('modal').hidden = true; };
    importBtn.onclick = oneAtATime(importBtn, async () => {
      const toImport = scanResult.matched.filter((_, i) => checked.has(i));
      if (!toImport.length) return;
      const folder_id = st.folderId;
      if (!(await tableFolderStillThere(folder_id))) {
        intoPick.paint();
        toast('That table folder has been deleted. Choose another, or none.', 6000);
        return;
      }
      // The files are already on the server's disk, so there's no upload
      // phase: they are queued as background jobs, many to a request (the
      // semaphore in Store caps how many ingest at once), and the corner
      // panel takes over from there.
      let ok = 0;
      const failed = [];
      let pluginOk = 0;
      // Reproduce the on-disk tree in the sidebar: the file's basename is
      // the table name, and its nested directory (posix, "" at the scan
      // root) becomes the folder the server files it under. This replaces
      // the old behaviour of stuffing the whole rel_path into the name.
      const placed = (m) => {
        const slash = m.rel_path.lastIndexOf('/');
        return { path: m.path, name: m.rel_path.slice(slash + 1), folder_path: slash === -1 ? '' : m.rel_path.slice(0, slash) };
      };
      // A plugin-claimed file parses server-side through the plugin's own
      // endpoint — synchronous, since the jobs pipeline only knows the
      // built-in kinds. A scan-matched extension no loaded plugin claims
      // falls through to the delimited parser, the pre-plugin behavior.
      const forPlugin = [];
      const files = [];
      for (const m of toImport) {
        const fmt = m.kind === 'plugin' ? pluginFormatFor(m.path) : null;
        if (fmt) forPlugin.push([m, fmt]);
        // An other-text file with a delimiter set: delimited, split on
        // it, whatever its lines look like. A .txt is not one of those.
        else if (st.textDelimiter && (m.kind === 'text' || (m.kind === 'multiline' && importKindFor(placed(m).name) === 'text'))) {
          files.push({ ...placed(m), kind: 'csv', delimiter: st.textDelimiter, has_header: st.textHeader });
        } else {
          files.push({ ...placed(m), kind: ['json', 'plaso', 'text', 'iis', 'kv', 'utmp', 'bodyfile', 'secure', 'multiline'].includes(m.kind) ? m.kind : 'csv' });
        }
      }
      const relPath = new Map(toImport.map((m) => [m.path, m.rel_path]));
      for (let i = 0; i < files.length; i += QUEUE_CHUNK) {
        const chunk = files.slice(i, i + QUEUE_CHUNK);
        try {
          const r = await post('/api/ingest/jobs/paths', { files: chunk, folder_id });
          ok += r.queued.length;
          failed.push(...r.failed.map((f) => [relPath.get(f.path), f.error]));
        } catch (e) {
          failed.push(...chunk.map((f) => [relPath.get(f.path), e.message]));
        }
        startJobsPoll();
      }
      for (const [m, fmt] of forPlugin) {
        try {
          toast(`Importing ${m.rel_path}…`, 60000);
          await post('/api/ingest/plugin/path', { ...placed(m), folder_id, format_id: fmt.id, options: defaultPluginOptions(fmt) });
          ok++;
          pluginOk++;
        } catch (e) { failed.push([m.rel_path, e.message]); }
      }
      if (folder_id != null) revealFolder(folder_id);
      if (pluginOk) await loadSources(); // sync plugin imports don't announce themselves through a job
      startJobsPoll();
      $('modal').hidden = true;
      toast(`Queued ${ok.toLocaleString()} import${ok === 1 ? '' : 's'}`
        + (failed.length ? ` — ${failed.length.toLocaleString()} failed to queue (${failed[0][0]}: ${failed[0][1]})` : '')
        + ' — progress in the corner panel', failed.length ? 8000 : 4000);
    });
    importBtn.style.marginLeft = 'auto';
    actions.append(saveBtn, deleteBtn, importBtn, cancelBtn);
    b.append(actions);

    syncFolder();
    syncSettings();
    syncProfileButtons();
    side.paint();
    renderResults();
    if (st.root) runScan();
  }, { wide: true, tall: true, focus: '.side-search' });
}

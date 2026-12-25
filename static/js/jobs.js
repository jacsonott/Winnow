/* Background ingest jobs and the cancellable-op token: the jobs panel, upload
progress, and armOpCancel.

   Split out of the former single static/app.js — see CLAUDE.md. */
import { $, api, caseHeaders, caseRefused, el, newestOnly, pageCaseToken, post, toast } from './core.js';
import { markDashboardStale } from './dashboard.js';
import { clientLog } from './errlog.js';
import { offerTimestampColumns, refreshAfterDerive } from './derived.js';
import { updateSearchHint } from './filters.js';
import { scanWatchlistForSources, watchlistScanRunning } from './watchlist.js';
import { loadSources } from './sources.js';
import { S } from './state.js';
import { refreshSourcesQuietly } from './tables.js';
import { announceChange } from './popout.js';

/* ---------------------------------------------------------- import jobs */

/* Imports run as background jobs server-side (Store.start_ingest_job) and
   the transfer phase runs as an XHR here, so the analyst keeps working —
   in this tab — while both happen. This panel (bottom-right corner) is the
   one place every phase of that reports: upload transfer (XHR progress
   events), the ingest itself (polled from /api/ingest/jobs — bytes for
   CSV, records/rows otherwise), and the background search-index builds
   (S.sources[].fts_building), which used to be completely invisible: a
   killed server took an index build down silently and nothing anywhere
   said so. Polling resumes on boot, so reloading the tab mid-import shows
   the running job again instead of losing sight of it. */
export const activeUploads = new Map();

 // clientId -> {name, loaded, total, xhr}
export let uploadSeq = 0;

export let ingestJobs = [];

export let jobsPollTimer = null;

export const seenJobStatus = new Map();

 // job_id -> last status, for transition toasts
export const dismissedJobs = new Set();

export const ftsWatch = new Set();

/* Settings → Imports → "Open new tables when an import finishes". One
   navigation per BATCH: the first table to finish opens, and nothing
   else moves the analyst until the queue has gone idle — a folder import
   is dozens of files, and being dragged to each one is the bug that made
   "never navigate" the rule in the first place. Reset when the poll finds
   nothing running (and on a case switch). */
let batchNavigated = false;

/* What the poll has landed but not yet acted on. A folder of small logs
   finishes hundreds of files in the time one toast is on screen, and each
   landing used to cost the server four more requests (is there a watchlist,
   scan this table, does a column look like a timestamp, what are the
   tables now) while it still had the rest to import: 1,000 files took
   longer to announce than to read. So while more files wait in line, what
   landed is held here and dealt with together: see settleImports.

   jobs          finished imports not announced yet
   scan          tables not scanned against the watchlist yet
   heldSince     when the oldest of either was held
   offer         tables not looked at for a timestamp column yet
   offered       the column layouts this batch has asked about already
   indexed       tables whose search index is ready, not announced yet
   sourcesStale  the tables on screen are behind the server's */
const landed = { jobs: [], scan: [], heldSince: 0, offer: [], offered: new Set(), indexed: [], sourcesStale: false };

/* The highest finished_no seen: the next poll asks only for what has
   finished since (Store.list_ingest_jobs). */
let lastFinishedNo = 0;

/* Numbers the polls (pollJobs), as two can be out at once. */
export const askJobs = newestOnly();

/* Counts case switches, so that an answer to a poll sent before one is
   not taken for the new case's. */
let jobsEpoch = 0;

function resetLanded() {
  Object.assign(landed, { jobs: [], scan: [], heldSince: 0, offer: [], indexed: [], sourcesStale: false });
  landed.offered.clear();
}

/* Job ids and source ids both restart at 1 in a new case (`_ingest_job_seq`
   is per Store; `sources.id` is a plain INTEGER PRIMARY KEY). Everything
   above is keyed by one of them, so carrying it across a case switch makes
   case B's first import inherit case A's "already dismissed" and never
   show a progress row. Called from home.js openCase. */
export function resetJobState() {
  seenJobStatus.clear();
  dismissedJobs.clear();
  ftsWatch.clear();
  ftsAsked.clear();
  batchNavigated = false;
  jobsEpoch += 1;
  lastFinishedNo = 0;
  ingestJobs = [];
  overdue.length = 0;
  resetLanded();
  // A search left running in the background belongs to the Store the
  // server just closed (its job was cancelled with it); its poller stops
  // once its record is gone from here. Its notice row is one of the
  // notices cleared below.
  S.pendingViews.clear();
  // A plugin's rows were about the previous case too — and the poll that
  // would redraw the panel stops when nothing is running, so the DOM has
  // to be cleared here, not left for the next tick.
  for (const n of pluginNotices.values()) clearNoticeTimer(n);
  pluginNotices.clear();
  renderJobsPanel();
}

      // source ids seen building, for the "ready" toast

export function uploadWithProgress(url, fd, name) {
  const id = ++uploadSeq;
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', url);
    xhr.setRequestHeader('X-Timeline-Lite-Client', '1');
    // An import is the biggest write there is: it names its case like
    // every api() call does (core.js's case token), so one asked for in
    // case A never lands in a case another window opened since.
    const sentCase = pageCaseToken();
    for (const [k, v] of Object.entries(caseHeaders())) xhr.setRequestHeader(k, v);
    xhr.upload.onprogress = (e) => {
      const u = activeUploads.get(id);
      if (u && e.lengthComputable) { u.loaded = e.loaded; u.total = e.total; renderJobsPanel(); }
    };
    xhr.onload = () => {
      activeUploads.delete(id);
      let body = null;
      try { body = JSON.parse(xhr.responseText); } catch {}
      if (xhr.status >= 200 && xhr.status < 300) { startJobsPoll(); resolve(body); }
      else {
        const detail = body && body.detail;
        const err = new Error((typeof detail === 'string' ? detail : detail && detail.message) || xhr.statusText);
        err.status = xhr.status;
        err.detail = detail;
        // Not the quiet CASE_LEFT_MESSAGE every other request left behind
        // by a case switch gets: this one is a file the analyst asked to
        // have in a case, and it is in none. They need to hear that.
        if (caseRefused(err, sentCase) && err.aborted) {
          err.message = 'this window opened another case before it finished uploading, so it was not imported';
        }
        failedUploadRow(name, err);
        reject(err);
      }
    };
    xhr.onerror = () => {
      activeUploads.delete(id);
      const err = new Error('Upload failed — is the server still up?');
      failedUploadRow(name, err);
      reject(err);
    };
    xhr.onabort = () => {
      activeUploads.delete(id);
      renderJobsPanel();
      const e = new Error('Upload cancelled');
      e.cancelled = true;
      reject(e);
    };
    activeUploads.set(id, { name, loaded: 0, total: 0, xhr });
    renderJobsPanel();
    xhr.send(fd);
  });
}


/* HTTP 507: the server ran out of disk space (server.py's full-disk
   handlers). Its message is one line: the drive and what was kept. */
export const DISK_FULL_STATUS = 507;

/* What a failure's toast says after "Import failed for x: ", for an
   import or upload whose row stays in the panel. A full disk is said in
   four words there: the row beside it has the drive and what was kept,
   and the same line twice was more than anyone reads in a corner. */
export function failureReason(message, diskFull) {
  return diskFull ? 'out of disk space' : message;
}

/* A failed upload stays in the panel as an error row until dismissed, the
   way a failed import job's row does. It used to leave only a toast, gone
   in six seconds — and when the temp folder filled while the file was
   still arriving, that toast said "There was an error parsing the body".
   An analyst who looked away saw the upload row vanish and no table
   arrive: an import that had failed silently. Not for a cancel, which is
   the analyst's own doing and says so where they did it. */
function failedUploadRow(name, err) {
  const diskFull = err.status === DISK_FULL_STATUS;
  createNotice('upload', { title: name, detail: err.message }).fail({
    phase: diskFull ? 'out of space' : 'upload failed',
  });
}

/* A short list of operations still running, for the shutdown guard — empty
   when the server is idle. Reads the same live state the corner panel does
   plus the search-all job and the cancellable-op token. */
export function inFlightWork() {
  const bits = [];
  const imports = ingestJobs.filter((j) => j.status === 'running' || j.status === 'queued').length
    + activeUploads.size;
  if (imports) bits.push(`${imports} import${imports === 1 ? '' : 's'} in progress`);
  if (S.searchAll && S.searchAll.running) bits.push('a Search-all sweep');
  if (watchlistScanRunning()) bits.push('a watchlist scan');
  const searching = [...S.pendingViews.values()].filter((p) => p.status === 'running').length;
  if (searching) bits.push(`${searching} search${searching === 1 ? '' : 'es'} running in the background`);
  const indexing = (S.sources || []).filter((s) => s.fts_building).length;
  if (indexing) bits.push(`${indexing} index build${indexing === 1 ? '' : 's'}`);
  if (opCancelCurrent) bits.push('a running query');
  return bits;
}

export function startJobsPoll() {
  // A poll backing off after failures may not ask again for 15s; whoever
  // calls this just started work, so ask now.
  if (jobsPollTimer && pollFailures) { clearTimeout(jobsPollTimer); jobsPollTimer = null; }
  if (!jobsPollTimer) pollJobs();
}

/* A search on a table with no trigram index is what starts the build —
   server-side, from inside build_view (Store._ensure_fts_building) — and
   nothing tells the client: the view's payload says nothing about the
   index, and the poll below only runs while it has something to watch,
   so on an idle case there is no poll to notice a new fts_building.
   rebuildView calls this once a build with a search in it lands on a
   table whose record says no index. Refetch the sources; recompute the
   open table's hint (a small table's index is ready before the search
   that started it lands, so the hint may have nothing to say); then let
   the poll take over — it watches the build (the indexing row, the hint
   while it runs, the toast when it is ready) and stops when it lands.
   `ftsAsked`: a table that answered "no index, no build" is not asked
   again — a runtime whose SQLite predates the trigram pushdown never
   builds one (store.py TRIGRAM_LIKE_MIN_SQLITE), and asking after every
   search there is three lock-taking requests for an answer that doesn't
   change. Source ids restart per case; resetJobState clears it. */
const ftsAsked = new Set();

export async function followFtsBuild(sourceId) {
  if (ftsAsked.has(sourceId)) return;
  if ((S.sources || []).some((s) => s.id === sourceId && s.fts_skipped)) return;   // no build to follow
  try { await refreshSourcesQuietly(); } catch { return; }
  const src = (S.sources || []).find((s) => s.id === sourceId);
  if (src && !src.has_fts && !src.fts_building) ftsAsked.add(sourceId);
  if (sourceId === S.sourceId) updateSearchHint();
  startJobsPoll();
}

/* Jobs that finished before this page existed are history, not news.
   "Before this page existed" used to be approximated as "before this
   client ever saw a job" (seenJobStatus empty), which misfired on a
   fresh page: the very first import, failing instantly (an empty file),
   was already done by the first poll and got dismissed with NO toast —
   the analyst's failed import just silently didn't appear. The page's
   own load time is the real boundary. */
const PAGE_START = Date.now() / 1000;

/* Failed polls in a row, for the back-off at the bottom of pollJobs. */
let pollFailures = 0;
const POLL_MS = 900;
const POLL_BACKOFF_MAX_MS = 15000;

/* How long a batch may hold what landed (`landed`) before it is announced
   and scanned with files still waiting: an hour-long import reports as it
   goes, and a reload mid-way loses little. */
const HOLD_MS = 30000;

/* How much of the time refreshing the table list may take while a batch
   runs: after one that took 0.3 s, the next waits 3. It is the server's
   whole table list and every sidebar row, so with a thousand tables in the
   case, once per poll left the import a fraction of the machine. */
const REFRESH_SHARE = 0.1;
const REFRESH_MAX_WAIT_MS = 10000;
let refreshedAt = 0;
let refreshCost = 0;

async function refreshTimed(refresh) {
  const t = performance.now();
  try { await refresh(); } catch { /* the next one catches up */ }
  refreshedAt = performance.now();
  refreshCost = refreshedAt - t;
}

/* Imports that finished, in one toast: by name when it was one file, by
   count when they came in together. */
function importedToast(jobs) {
  const one = jobs.length === 1 ? jobs[0] : null;
  const results = jobs.flatMap((j) => j.result || []);
  const sum = (key) => results.reduce((a, r) => a + (r[key] || 0), 0);
  const total = sum('row_count');
  const ragged = sum('ragged_rows');
  const badRecs = sum('bad_records');
  const suspect = sum('suspect_quote_rows');
  const clashes = sum('key_collisions');
  // Bytes that were not UTF-8, read as Windows-1252 (Excel on Windows
  // saves CSV that way): the whole file, or a few stray bytes in it.
  const cp1252 = results.filter((r) => r.encoding === 'cp1252').length;
  const recoded = sum('cp1252_bytes');
  // SQLite TEXT that wasn't UTF-8: imported with U+FFFD in place of
  // the bytes, and said so rather than shown as if it were the text.
  const undecodable = sum('undecodable_values');
  // Login records: a tail too short for a whole record (a write cut
  // off by a crash) is left out, never padded into a row.
  const torn = sum('torn_bytes');
  // Body files: a line that isn't one is kept whole in Unparsed line;
  // a secure log keeps a line with no syslog header whole in Message.
  const unparsed = sum('unparsed_lines');
  const unparsedWhere = !one ? 'not in their file’s format, kept whole'
    : one.kind === 'secure' ? 'not a syslog line, kept whole in Message'
      : one.kind === 'multiline' ? 'above the first timestamp, kept in the first row'
        : 'not a body file line, kept in Unparsed line';
  // A secure log's stamps carry no year: say which one the first line
  // got from the file's date, since it is an inference.
  const guessed = results.filter((r) => r.year_from === 'modified');
  // A multi-line log's 03/04/2024, with nothing in the file to say
  // which is the day; and entries too long for one row.
  const assumed = results.filter((r) => r.date_order_from === 'assumed');
  const continued = sum('continued_rows');
  const warn = ragged || badRecs || suspect || clashes || cp1252 || recoded || undecodable || torn || unparsed || assumed.length || continued;
  toast((one ? `${one.name}: ${total.toLocaleString()} rows imported`
    : `${jobs.length.toLocaleString()} files imported: ${total.toLocaleString()} rows`)
    + (ragged ? ` · ${ragged.toLocaleString()} ragged rows padded/trimmed` : '')
    + (badRecs ? ` · ${badRecs.toLocaleString()} unreadable record${badRecs === 1 ? '' : 's'} skipped` : '')
    + (undecodable ? ` · ${undecodable.toLocaleString()} text value${undecodable === 1 ? ' was' : 's were'} not valid UTF-8 (shown with \ufffd)` : '')
    + (torn ? ` · the last ${torn.toLocaleString()} byte${torn === 1 ? ' was' : 's were'} not a whole login record and ${torn === 1 ? 'was' : 'were'} left out` : '')
    + (unparsed ? ` · ${unparsed.toLocaleString()} line${unparsed === 1 ? ' was' : 's were'} ${unparsedWhere}` : '')
    + (guessed.length ? (one ? ` · no year in its stamps, so the first line was dated ${guessed[0].syslog_year} from the file’s modified date`
      : ` · ${guessed.length.toLocaleString()} with no year in their stamps, dated from each file’s modified date`) : '')
    + (assumed.length ? (one ? ` · its dates were read ${{ mdy: 'month first', dmy: 'day first', ymd: 'year first' }[assumed[0].date_order]}, which nothing confirms`
      : ` · ${assumed.length.toLocaleString()} with dates that could be day first or month first — the log says how each was read`) : '')
    + (continued ? ` · entries over 64 KB go on in ${continued.toLocaleString()} more row${continued === 1 ? '' : 's'}` : '')
    // Many-newline fields are the signature of an unbalanced quote
    // swallowing the lines after it — a warning, not a verdict.
    + (suspect ? ` · ${suspect.toLocaleString()} row${suspect === 1 ? '' : 's'} with very long multi-line fields — check for a stray quote if the row count looks low` : '')
    // JSON: a key named twice, or a literal "a.b" beside a nested a.b.
    // Both values are in the table; the analyst needs to know the
    // suffixed column exists to go and look at it.
    + (clashes ? ` · ${clashes.toLocaleString()} record${clashes === 1 ? '' : 's'} with two values for one key — the later kept as <key>_1` : '')
    + (cp1252 ? ` · ${one ? '' : `${cp1252.toLocaleString()} `}not UTF-8 — read as Windows-1252` : '')
    + (recoded ? ` · ${recoded.toLocaleString()} byte${recoded === 1 ? '' : 's'} not valid UTF-8, read as Windows-1252` : ''),
  warn ? 8000 : 3500);
}

/* Announce what landed and scan it against the case's IOC watchlist
   (auto-tagging matches; fire-and-forget, the watchlist tab and the rail
   reflect it). At once for a file that lands on its own. When several
   land together with more waiting behind them, once for all of them:
   when the last has started, or after HOLD_MS. */
function settleImports(moreWaiting) {
  if (!landed.jobs.length && !landed.scan.length) return;
  if (!landed.heldSince) landed.heldSince = Date.now();
  if (moreWaiting && (landed.jobs.length > 1 || landed.scan.length > 1) && Date.now() - landed.heldSince < HOLD_MS) return;
  if (landed.jobs.length) importedToast(landed.jobs);
  if (landed.scan.length) scanWatchlistForSources(landed.scan);
  Object.assign(landed, { jobs: [], scan: [], heldSince: 0 });
}

/* Ask whether the new tables have a column that looks like a timestamp
   nothing converted (offerTimestampColumns): one table for each column
   layout in the batch. A folder of logs is one layout a thousand times
   over, and the offer is a toast, so only the last ever showed. */
function offerForLanded(batchActive) {
  const later = [];
  for (const sid of landed.offer) {
    const src = (S.sources || []).find((s) => s.id === sid);
    // Not in the list yet: refreshing it is throttled while a batch runs.
    if (!src) { if (batchActive) later.push(sid); continue; }
    const layout = JSON.stringify(src.columns.map((c) => c.name));
    if (landed.offered.has(layout)) continue;
    landed.offered.add(layout);
    offerTimestampColumns(sid);
  }
  landed.offer = later;
}

/* Finished rows leave the panel by themselves after a while, failures
   excepted. Not while a big batch is running: its finished files are one
   row there, which counts them (renderJobsPanel), and a count that also
   went down would say nothing. Those leave once the batch is over. */
const overdue = [];
function letGoSoon(jobIds) {
  if (!jobIds.length) return;
  setTimeout(() => {
    if (ingestJobs.filter(clearableJob).length > MAX_FINISHED_ROWS && importsInFlight()) { overdue.push(...jobIds); return; }
    for (const id of jobIds) dismissedJobs.add(id);
    renderJobsPanel();
  }, NOTICE_LINGER_MS);
}

function importsInFlight() {
  return activeUploads.size > 0 || ingestJobs.some((j) => j.status === 'running' || j.status === 'queued');
}

export async function pollJobs() {
  jobsPollTimer = null;
  const firstPoll = seenJobStatus.size === 0;
  const finishedNow = [];
  let pollFailed = false;
  try {
    const epoch = jobsEpoch;
    const isNews = askJobs();
    const d = await api('/api/ingest/jobs' + (lastFinishedNo ? `?after=${lastFinishedNo}` : ''));
    // Asked of the case this window has since left: its job ids and
    // finish numbers mean nothing in the one it is in now.
    if (epoch !== jobsEpoch) { startJobsPoll(); return; }
    // Two polls can be out at once (startJobsPoll), and this one was asked
    // first and answered last. Taken as news it un-queued a file the other
    // had seen, and the polling stopped with that file still importing.
    if (!isNews()) return;
    const active = d.jobs.some((j) => j.status === 'running' || j.status === 'queued');
    for (const j of d.jobs) {
      const done = j.status === 'done' || j.status === 'error' || j.status === 'cancelled';
      const prev = seenJobStatus.get(j.job_id);
      /* `prev === undefined` is the fast-job case, and it is not rare:
         deriving one column over a table this app considers small finishes
         well inside a poll interval, so the first time this client ever
         sees that job it is already done. Requiring a status *transition*
         meant those jobs never reached the loop below — no completion
         toast, and (the visible symptom) no auto-dismiss timer, so the
         panel row sat there reading DONE until the analyst clicked ✕.
         Jobs that were already finished before this client polled at all
         are still history rather than news; that's what firstPoll is. */
      const history = done && firstPoll && (j.started_at || 0) < PAGE_START;
      if (done && !history && prev !== j.status) finishedNow.push(j);
      // Jobs that were already finished before this page loaded (the
      // server keeps recent ones) are history, not news — don't toast
      // them and don't fill the panel with them on load. A job STARTED
      // after the page loaded is this page's own work however fast it
      // finished.
      if (history) dismissedJobs.add(j.job_id);
      // Except that a batch still running may have been holding them for
      // its watchlist scan when the page was reloaded. A second scan of a
      // table finds the same hits.
      if (history && active && j.status === 'done' && j.kind !== 'derive') landed.scan.push(...(j.source_ids || []));
      seenJobStatus.set(j.job_id, j.status);
      if (j.finished_no > lastFinishedNo) lastFinishedNo = j.finished_no;
    }
    // Each poll brings the jobs under way and the ones that finished since
    // the last; the finished rows still on screen are kept from before.
    const news = new Set(d.jobs.map((j) => j.job_id));
    ingestJobs = [...d.jobs, ...ingestJobs.filter((j) => clearableJob(j) && !news.has(j.job_id))]
      .sort((a, b) => b.job_id - a.job_id);
    pollFailures = 0;
  } catch (e) {
    /* A failed poll knows nothing new, so it changes nothing: the panel
       keeps what the last good one said. It used to empty ingestJobs —
       the progress row vanished, nothing read as running, the reschedule
       below stopped the poll for good, and a finished import never
       announced itself or reached the tab strip until a reload. Logged
       once per run of failures, where "it stopped updating" can be
       traced. */
    pollFailed = true;
    pollFailures += 1;
    if (pollFailures === 1) clientLog('warn', 'Job poll failed: ' + (e && e.message ? e.message : String(e)));
  }

  const failedNow = [];
  for (const j of finishedNow) {
    if (j.kind === 'derive') {
      // A derive job's "rows" are its columns' values, not an import — and
      // a flatten builds several columns in the one job, so the failure
      // count has to be summed across them rather than read off the first.
      const cols = j.result || [];
      const res = cols[0] || {};
      if (j.status === 'done') {
        const failed = cols.reduce((a, c) => a + (c.parse_failures || 0), 0);
        const what = cols.length > 1 ? `${cols.length} columns` : `"${j.name}"`;
        toast(`${what}: ${(res.rows || 0).toLocaleString()} rows read`
          + (failed ? ` · ${failed.toLocaleString()} value${failed === 1 ? '' : 's'} not found` : ''), failed ? 6000 : 3000);
      } else if (j.status === 'error') {
        toast(`Could not derive "${j.name}": ${j.error}`, 8000);
      }
      letGoSoon([j.job_id]);
    } else if (j.status === 'done') {
      landed.jobs.push(j);
      landed.scan.push(...(j.source_ids || []));
      landed.offer.push(...(j.source_ids || []));
    } else if (j.status === 'error') {
      failedNow.push(j);
    }
  }
  settleImports(ingestJobs.some((j) => j.status === 'queued'));
  letGoSoon(finishedNow.filter((j) => j.kind !== 'derive' && j.status !== 'error').map((j) => j.job_id));
  const cancelledNow = finishedNow.filter((j) => j.kind !== 'derive' && j.status === 'cancelled');
  if (cancelledNow.length === 1) toast(`Import of ${cancelledNow[0].name} cancelled`, 3000);
  else if (cancelledNow.length) toast(`${cancelledNow.length.toLocaleString()} imports cancelled`, 3000);
  if (failedNow.length === 1) {
    toast(`Import failed for ${failedNow[0].name}: ${failureReason(failedNow[0].error, failedNow[0].error_kind === 'disk_full')}`, 8000);
  } else if (failedNow.length) {
    const full = failedNow.every((j) => j.error_kind === 'disk_full');
    toast(`Import failed for ${failedNow.length.toLocaleString()} files${full ? ': out of disk space' : ' — each has a row in the corner panel'}`, 8000);
  }
  if (!$('app').hidden) {
    const importing = importsInFlight();
    // Imports only: a derive job's source_ids is the table it added a
    // column TO, and re-opening that would drop the cursor, the picks and
    // whatever page the analyst was on for a table they already have open.
    const arrived = finishedNow.filter((j) => j.status === 'done' && j.kind !== 'derive' && (j.source_ids || []).length)
      .sort((a, b) => a.job_id - b.job_id);   // the server lists newest first; "first" means lowest id
    const due = !importing || performance.now() - refreshedAt >= Math.min(refreshCost / REFRESH_SHARE, REFRESH_MAX_WAIT_MS);
    if (finishedNow.some((j) => j.status === 'done'
        // A derive that failed or was cancelled has changed the table too:
        // its column was removed, put back as it was, or marked failed
        // with its values cleared (Store._fail_derive_backfill).
        || j.kind === 'derive'
        // And an import that failed part way has changed the list too: a
        // multi-table one keeps the tables it finished, a bad line keeps
        // the rows before it, and a full disk takes away the table it was
        // writing. None of it showed until something else refreshed the
        // list, long after the message had gone.
        || j.status === 'error')) landed.sourcesStale = true;
    if (arrived.length && S.appearance && S.appearance.openNewTables && !batchNavigated) {
      batchNavigated = true;
      landed.sourcesStale = false;
      await refreshTimed(() => loadSources(arrived[0].source_ids[0]));
      announceChange(['sources']);
    } else if (landed.sourcesStale && (due || finishedNow.some((j) => j.kind === 'derive'))) {
      // navigate:false — a finished import refreshes the tab strip, the
      // sidebar and the dashboards, but never takes the analyst somewhere
      // they didn't ask to go (see loadSources). The setting above is the
      // one exception, and it spends itself on the batch's first table.
      landed.sourcesStale = false;
      await refreshTimed(() => loadSources(undefined, { navigate: false }));
      // Pop-outs keep a source list of their own and run no jobs poll:
      // they hear about the new tables from here (popout.js).
      announceChange(['sources']);
    } else if (ftsWatch.size && due) {
      // Keep the index-build rows honest without loadSources()'s tab
      // re-select side effects (same reasoning as the Tables modal poll).
      await refreshTimed(refreshSourcesQuietly);
    }
    offerForLanded(importing);
    // That refresh leaves a live grid alone on purpose, so the table a
    // derive ran on is brought up to date separately: its header still
    // says "(building…)" and its cached rows predate the values.
    const derives = finishedNow.filter((j) => j.kind === 'derive');
    if (derives.length) { try { await refreshAfterDerive(derives); } catch {} }
    // Rows just arrived, so every number on an open dashboard was worked
    // out before them. The board is only told when it LOADS otherwise,
    // which for an analyst who opened it to watch the import land is never.
    if (arrived.length) markDashboardStale();
  }
  for (const src of S.sources || []) {
    if (src.fts_building) {
      if (ftsWatch.has(src.id)) continue;
      ftsWatch.add(src.id);
      // The open table's search hint names the build while it runs
      // (updateSearchHint) — it is only ever computed on demand, so the
      // start and the end of the build are the two moments to recompute it.
      if (src.id === S.sourceId) updateSearchHint();
    } else if (ftsWatch.has(src.id)) {
      ftsWatch.delete(src.id);
      if (src.has_fts) landed.indexed.push(src.name);
      if (src.id === S.sourceId) updateSearchHint();
    }
  }
  // One that is ready by itself is named; several at once wait for the
  // rest of the builds and are counted.
  if (landed.indexed.length === 1 || (landed.indexed.length && !ftsWatch.size)) {
    toast(landed.indexed.length === 1 ? `Search index ready for ${landed.indexed[0]}`
      : `Search indexes ready for ${landed.indexed.length.toLocaleString()} tables`, 3000);
    landed.indexed = [];
  }
  renderJobsPanel();
  const batchActive = importsInFlight();
  // The batch is over once nothing is uploading or importing; the next
  // import may open its first table. An FTS build still being watched
  // keeps the poll alive but is not part of the batch.
  if (!batchActive) {
    batchNavigated = false;
    landed.offered.clear();
    letGoSoon(overdue.splice(0));
  }
  if (pollFailed) {
    /* Not knowing is not "nothing is running": whoever started this poll
       had a reason, and the failed poll cannot say it is over. Try again,
       backing off so a server that has gone away is asked every 15s
       rather than every 900ms. On the case list there is no case to ask
       about, and the next import starts its own poll. */
    if (!$('app').hidden) pollAgainIn(Math.min(POLL_MS * 2 ** pollFailures, POLL_BACKOFF_MAX_MS));
    return;
  }
  // With nothing left to watch, a poll already due is left alone: a file
  // queued since this one asked may be counting on it (startJobsPoll).
  if (batchActive || ftsWatch.size > 0) pollAgainIn(POLL_MS);
}

/* Two polls can be under way at once (startJobsPoll during a slow refresh);
   from here they go on as one. */
function pollAgainIn(ms) {
  clearTimeout(jobsPollTimer);
  jobsPollTimer = setTimeout(pollJobs, ms);
}

/* `phase` is the badge text; `cls` is its class when the two differ (a
   plugin notice can say "thinking" while still being styled as running —
   free text never becomes a class name). `actions` is a row of buttons
   under the detail line. */
export function jobPanelRow({ label, phase, cls, pct, detail, indeterminate, done, onCancel, onDismiss, actions }) {
  const row = el('div', 'job-row');
  const head = el('div', 'job-head');
  head.append(el('span', 'job-name', label), el('span', 'job-phase ' + (cls || phase), phase));
  if (onCancel) {
    const x = el('button', 'job-x', '✕');
    x.title = 'Cancel';
    x.onclick = onCancel;
    head.append(x);
  }
  if (onDismiss) {
    const x = el('button', 'job-x', '✕');
    x.title = 'Dismiss';
    x.onclick = onDismiss;
    head.append(x);
  }
  row.append(head);
  if (!done) {
    const bar = el('div', 'job-bar' + (indeterminate ? ' indeterminate' : ''));
    const fill = el('div', 'job-bar-fill');
    if (!indeterminate) fill.style.width = `${Math.round(Math.min(1, pct || 0) * 100)}%`;
    bar.append(fill);
    row.append(bar);
  }
  if (detail) row.append(el('div', 'job-detail', detail));
  if (actions && actions.length) {
    const acts = el('div', 'job-actions');
    for (const a of actions) {
      const b = el('button', 'job-action', a.label);
      b.onclick = a.onClick;
      acts.append(b);
    }
    row.append(acts);
  }
  return row;
}

/* What a finished job's panel row says it did. An import's results carry
   `row_count` per source; a derive's carry `rows` (the length of the pass)
   and `parse_failures` per column, which is how a finished column build
   came to report "0 rows" — the sum was over a key its results never had. */
export function jobDoneDetail(j) {
  if (j.kind === 'derive') {
    const failed = (j.result || []).reduce((a, c) => a + (c.parse_failures || 0), 0);
    const rows = `${(j.rows_done || 0).toLocaleString()} rows`;
    return failed ? `${rows} · ${failed.toLocaleString()} not found` : rows;
  }
  return `${(j.result || []).reduce((a, r) => a + (r.row_count || 0), 0).toLocaleString()} rows`;
}

/* The badge on a running job's row. A derive rides the import machinery
   (Store.start_ingest_job, kind 'derive') for its progress, cancel and
   this panel, but it fills in a column of a table already in the case:
   it imports nothing. Every running row used to say IMPORTING, so adding
   a derived column to a table read as a second copy of the table coming
   in (#528). The phase is also the badge's class, so these two words
   are the only ones a running job's badge can carry. */
export function runningJobPhase(j) {
  // A gzipped file is decompressed before anything is parsed, which on a
  // multi-GB .gz is minutes with no rows yet: the bar is the compressed
  // bytes read, and the phase says so rather than showing "importing"
  // over a row count that hasn't moved (Store.start_ingest_job).
  if (j.decompressing) return 'decompressing';
  return j.kind === 'derive' ? 'deriving' : 'importing';
}

/* The queued summary's line, for the same reason: column builds and
   imports share the two slots (Store.MAX_CONCURRENT_INGESTS), so a
   column added while two big imports run waits here with them. */
export function queuedJobsDetail(queued) {
  const derives = queued.filter((j) => j.kind === 'derive').length;
  if (!derives) return 'waiting to import';
  return derives === queued.length ? 'waiting to derive' : 'waiting to import or derive';
}

/* The most finished files the panel gives a row each, and the most tables
   being indexed. */
const MAX_FINISHED_ROWS = 20;

function jobsDoneDetail(jobs) {
  const imports = jobs.filter((j) => j.kind !== 'derive');
  return `${imports.reduce((a, j) => a + (j.rows_done || 0), 0).toLocaleString()} rows`;
}

export function renderJobsPanel() {
  const panel = $('jobsPanel');
  if (!panel) return;
  panel.replaceChildren();
  let count = 0;
  /* The Clear all header goes first so it is the top of the scroller and
     can stick there — twenty finished rows overflow the panel's 50vh, and
     a button that scrolled away with them would be exactly as much work
     as the ✕s it replaces. It is never the only thing in the panel:
     anything it can clear is a row below it, so `count` still decides
     whether the panel shows at all. */
  if (clearableCount()) panel.append(clearAllRow());
  for (const [, u] of activeUploads) {
    panel.append(jobPanelRow({
      label: u.name, phase: 'uploading',
      pct: u.total ? u.loaded / u.total : 0,
      detail: u.total ? `${(u.loaded / 1048576).toFixed(1)} / ${(u.total / 1048576).toFixed(1)} MB` : '',
      onCancel: () => u.xhr.abort(),
    }));
    count++;
  }
  // Directory imports queue dozens of files at once. Show the ones
  // actually importing right now, roll the rest into one "N queued" row so
  // the in-progress files aren't buried below a long waiting list, and keep
  // finished/errored rows (they auto-dismiss). Running first, then the
  // queued summary, then the completed — so what's happening stays on top.
  //
  // The finished list is `clearableJob` itself, not a second copy of its
  // rule. The header above counts the rows Clear all will take; these are
  // those rows. Two spellings of one rule drift, and the drift is silent —
  // the count would describe a different set than the button removes, which
  // is the exact miscount clearAllRow says the clearable count exists to
  // avoid.
  const active = ingestJobs.filter((j) => !dismissedJobs.has(j.job_id) && j.status === 'running');
  const queued = ingestJobs.filter((j) => !dismissedJobs.has(j.job_id) && j.status === 'queued');
  const finished = ingestJobs.filter(clearableJob);
  for (const j of active) {
    const label = j.tables_total > 1
      ? `${j.name} — ${Math.min(j.tables_done + 1, j.tables_total)}/${j.tables_total}${j.current_table ? `: ${j.current_table}` : ''}`
      : j.name;
    panel.append(jobPanelRow({
      label, phase: runningJobPhase(j),
      pct: j.units_total ? j.units_done / j.units_total : 0,
      indeterminate: !j.units_total,
      detail: j.rows_done ? `${j.rows_done.toLocaleString()} rows` : '',
      onCancel: () => post(`/api/ingest/jobs/${j.job_id}/cancel`, {}).then(startJobsPoll).catch(() => {}),
    }));
    count++;
  }
  if (queued.length) {
    panel.append(jobPanelRow({
      label: `${queued.length.toLocaleString()} queued`, phase: 'queued', indeterminate: false,
      detail: queuedJobsDetail(queued),
      // Cancel the whole waiting batch at once — the common "I didn't mean
      // to import that many" recovery.
      onCancel: () => post('/api/ingest/jobs/cancel', { job_ids: queued.map((j) => j.job_id) })
        .then(startJobsPoll).catch(() => {}),
    }));
    count++;
  }
  // Past MAX_FINISHED_ROWS the ones with nothing to act on are counted in
  // a row instead: a folder of small logs finishes thirty files a second.
  // A failure keeps its row, as it says why, up to the same number.
  const rolled = finished.length > MAX_FINISHED_ROWS;
  const own = rolled ? finished.filter((j) => j.status === 'error').slice(0, MAX_FINISHED_ROWS) : finished;
  const dismiss = (jobs) => () => { for (const j of jobs) dismissedJobs.add(j.job_id); renderJobsPanel(); };
  if (rolled) {
    const failed = finished.filter((j) => j.status === 'error').slice(MAX_FINISHED_ROWS);
    for (const [jobs, status, what, detail] of [
      [finished.filter((j) => j.status === 'done'), 'done', 'finished', jobsDoneDetail],
      [finished.filter((j) => j.status === 'cancelled'), 'cancelled', 'cancelled', () => ''],
      [failed, 'error', 'more failed', () => 'Case ▾ → Log… has the reason for each'],
    ]) {
      if (!jobs.length) continue;
      panel.append(jobPanelRow({
        label: `${jobs.length.toLocaleString()} ${what}`, done: true, phase: status, detail: detail(jobs), onDismiss: dismiss(jobs),
      }));
      count++;
    }
  }
  for (const j of own) {
    panel.append(jobPanelRow({
      label: j.name, done: true,
      // The badge says why when the disk filled: "error" over a message
      // that starts "Out of disk space" buries the one thing to act on.
      phase: j.error_kind === 'disk_full' ? 'out of space' : j.status, cls: j.status,
      detail: j.status === 'done' ? jobDoneDetail(j) : (j.error || ''),
      onDismiss: dismiss([j]),
    }));
    count++;
  }
  for (const n of pluginNotices.values()) {
    panel.append(noticeRow(n));
    count++;
  }
  const indexing = (S.sources || []).filter((s) => s.fts_building);
  for (const label of indexing.length > MAX_FINISHED_ROWS ? [`${indexing.length.toLocaleString()} tables`] : indexing.map((s) => s.name)) {
    panel.append(jobPanelRow({ label, phase: 'indexing', indeterminate: true }));
    count++;
  }
  panel.hidden = count === 0;
}

/* --------------------------------------------------------- plugin notices */

/* Rows a plugin puts in this panel through winnow.notify() — the same
   card an upload or import gets, so a plugin's background work reports
   in the one place the analyst already looks. Purely client-side: the
   plugin's mounted JS owns the row through a handle and drives it with
   update/done/fail/close. The handle goes inert (every call a no-op) once
   the row is closed, the owning mount is torn down (a reloaded plugin's
   click handlers are dead code), or the case switches — so a fetch that
   resolves late can never resurrect a row.

   `status` (running/done/error) is set by which handle method ran and is
   what the badge's colour follows; `phase` is optional free text the
   badge shows instead of the status word. A done row lingers
   NOTICE_LINGER_MS like a finished import unless it carries buttons or
   asked to be sticky — then it waits for the ✕, or for a button click,
   which also closes it. Error rows always wait.

   The third argument to createNotice is the app's own, not part of the
   plugin contract (plugins.js's `notify` passes `opts` through and
   nothing else): `onDismiss` runs after the ✕ has closed the row, for a
   row that stands for something the ✕ must act on rather than merely
   hide — a search running in the background is cancelled by it, and a
   finished one's result discarded, since a dismissed row would leave
   that search polling with nothing on screen to apply or drop it from. */
export const NOTICE_LINGER_MS = 8000;
export const pluginNotices = new Map();   // notice id -> record
let noticeSeq = 0;

function clearNoticeTimer(n) {
  if (n.timer) { clearTimeout(n.timer); n.timer = null; }
}

function applyNoticeOpts(n, o) {
  if (!o || typeof o !== 'object') return;
  if (o.title !== undefined) n.title = String(o.title);
  if (o.detail !== undefined) n.detail = o.detail == null ? '' : String(o.detail);
  if (o.phase !== undefined) n.phase = o.phase == null ? null : String(o.phase);
  // progress: a number clamps to 0..1 (a bar), null is an indeterminate
  // bar, undefined leaves it alone; `progress: false` removes the bar.
  if (o.progress !== undefined) n.progress = o.progress === null ? null : (o.progress === false ? undefined : Math.max(0, Math.min(1, Number(o.progress) || 0)));
  if (o.sticky !== undefined) n.sticky = !!o.sticky;
  if (o.actions !== undefined) {
    n.actions = (Array.isArray(o.actions) ? o.actions : [])
      .filter((a) => a && a.label)
      .map((a) => ({ label: String(a.label), onClick: typeof a.onClick === 'function' ? a.onClick : null }));
  }
}

export function closeNotice(id) {
  const n = pluginNotices.get(id);
  if (!n) return;
  clearNoticeTimer(n);
  pluginNotices.delete(id);
  renderJobsPanel();
}

/* Mount teardown (plugins.js disposePluginMount) — the owner key is the
   mount's, so a tab and a panel of the same plugin close only their own. */
export function closeNoticesOwnedBy(owner) {
  let any = false;
  for (const [id, n] of [...pluginNotices]) {
    if (n.owner === owner) { clearNoticeTimer(n); pluginNotices.delete(id); any = true; }
  }
  if (any) renderJobsPanel();
}

function noticeRow(n) {
  const row = jobPanelRow({
    label: n.title,
    phase: n.phase || n.status,
    cls: n.status,
    // The bar exists only while running with a progress value; a finished
    // row is text like a finished import's.
    done: n.status !== 'running' || n.progress === undefined,
    pct: n.progress || 0,
    indeterminate: n.progress === null,
    detail: n.detail,
    onDismiss: () => {
      closeNotice(n.id);
      if (n.onDismiss) { try { n.onDismiss(); } catch (e) { console.error(e); } }
    },
    actions: n.actions.map((a) => ({
      label: a.label,
      onClick: () => {
        closeNotice(n.id);
        if (a.onClick) { try { a.onClick(); } catch (e) { console.error(e); } }
      },
    })),
  });
  row.classList.add('job-notice');   // a plugin's row, for tests and styling alike
  return row;
}

/* A progress update rebuilds the panel like anything else — but a plugin
   reporting per-item progress calls update() in a tight loop, so those
   are coalesced to one repaint per frame. Create, done, fail and close
   stay synchronous: a caller (and a test) can look for the row at once. */
let noticeRaf = 0;
function renderJobsPanelSoon() {
  if (noticeRaf) return;
  noticeRaf = requestAnimationFrame(() => { noticeRaf = 0; renderJobsPanel(); });
}

export function createNotice(owner, opts = {}, { onDismiss = null, holdsResult = false } = {}) {
  const id = ++noticeSeq;
  const n = { id, owner, status: 'running', title: '', detail: '', phase: null, progress: undefined, actions: [], sticky: false, timer: null,
              onDismiss: typeof onDismiss === 'function' ? onDismiss : null,
              /* `holdsResult`: this row is not reporting, it is ASKING —
                 something is held for it somewhere and the row is the only
                 way to say yes or no. Clear all leaves those alone; see
                 clearFinishedNotices. Today the detached search is the only
                 one (view.js), holding a built view server-side until Apply
                 or Discard. In the third argument beside onDismiss, not in
                 opts, because that argument is the app's own — a plugin's
                 notify() passes opts through and nothing else, and a plugin
                 has no server-side result to hold. */
              holdsResult: !!holdsResult };
  applyNoticeOpts(n, opts);
  if (!n.title) n.title = String(owner).replace(/^[a-z]+:/, '');
  pluginNotices.set(id, n);
  renderJobsPanel();
  const live = () => pluginNotices.get(id) === n;
  const settle = (status, o) => {
    if (!live()) return handle;
    clearNoticeTimer(n);
    applyNoticeOpts(n, o);
    n.status = status;
    n.progress = undefined;
    if (status === 'done' && !n.sticky && !n.actions.length) n.timer = setTimeout(() => closeNotice(id), NOTICE_LINGER_MS);
    renderJobsPanel();
    return handle;
  };
  const handle = {
    get open() { return live(); },
    update(o = {}) {
      if (!live()) return handle;
      clearNoticeTimer(n);
      applyNoticeOpts(n, o);
      n.status = 'running';
      renderJobsPanelSoon();
      return handle;
    },
    done: (o = {}) => settle('done', o),
    fail: (o = {}) => settle('error', o),
    close() { closeNotice(id); },
  };
  return handle;
}

/* ------------------------------------------------------ clearing the panel */

/* Importing a folder queues one job per file, and every one of them leaves
   a finished row behind. Past MAX_FINISHED_ROWS (20) the ones that landed
   are counted in one row, so the pile tops out there rather than at one per
   file — but twenty ✕ clicks after every folder is still twenty, and the
   errors are the ones that stay: a done row auto-dismisses after 8s and a
   failed one never does, so a folder holding a dozen files Winnow cannot
   read leaves a dozen rows waiting to be clicked away one at a time.

   It clears the rows the panel is only TELLING you about: finished
   imports, whether they landed, failed or were cancelled, and finished
   plugin notices. Two kinds are left alone.

   Anything still running or queued, because clearing notifications is not
   cancelling work. Those rows wear a ✕ that means Cancel — jobPanelRow
   gives onCancel and onDismiss the same glyph — and a Clear all that
   quietly killed a half-finished folder import would be a far worse bug
   than the one it fixes.

   And any FINISHED row that says it is holding something — `holdsResult`
   on createNotice. A search that ran in the background holds its rows
   server-side until Apply or Discard (view.js followPendingView), and
   "clear my notifications" is not an answer to that question, which is
   the same reason that row's own ✕ is a Discard rather than a plain
   dismiss. An error row is never asking, so it goes.

   `holdsResult` is a declaration and not an inference, because the
   obvious inference is wrong. "Finished and still carrying buttons" was
   tried first and it kept the wrong rows: the watchlist's hits alert
   (watchlist.js announceHits) is `done` + `sticky` + an Open watchlist
   button, and the bundled Claude plugin ends the same way — both are
   shortcuts to a tab, not questions, and neither holds anything. Worse,
   a folder import is what PRODUCES the watchlist alert (every landed
   import runs scanWatchlistForSources) and sticky-with-buttons also
   skips the linger timer, so the one row the feature exists to sweep up
   was the one row it refused to clear, while telling the analyst it was
   waiting for an answer. */
export function awaitingAnswer() {
  return [...pluginNotices.values()].filter((n) => n.status === 'done' && n.holdsResult);
}

/* Declarations, not const arrows: renderJobsPanel calls both
   clearableCount and clearableJob from 200 lines above this, and a const
   would leave these in the temporal dead zone for anything that painted
   the panel before the module finished evaluating. Nothing does today —
   every top-level side effect is main.js's, per CLAUDE.md — and this way
   nothing can. */
function clearableJob(j) {
  return !dismissedJobs.has(j.job_id) && j.status !== 'running' && j.status !== 'queued';
}

function clearableNotice(n) {
  return n.status !== 'running' && !(n.status === 'done' && n.holdsResult);
}

export function clearableCount() {
  return ingestJobs.filter(clearableJob).length
    + [...pluginNotices.values()].filter(clearableNotice).length;
}

export function clearFinishedNotices() {
  let cleared = 0;
  for (const j of ingestJobs) if (clearableJob(j)) { dismissedJobs.add(j.job_id); cleared++; }
  for (const [id, n] of [...pluginNotices]) {
    if (!clearableNotice(n)) continue;
    /* Deleted rather than closed, for two reasons.

       The repaint: once at the end instead of once per row, the same
       reason closeNoticesOwnedBy does it by hand.

       And onDismiss deliberately does NOT run. It means "the ✕ must act
       on this rather than merely hide it", which is only ever true of a
       row standing for something live — and those are exactly the rows
       kept above this line, for being `running` or `holdsResult`. What
       reaches here stands for nothing, so there is nothing to act on, and
       firing the handler anyway would aim PAST the row: the detached
       search's onDismiss calls off that table's background search, so
       running it for a search that failed ten minutes ago is a click
       about work that table finished with long ago. view.js scopes that
       call to its own record now, so it would no-op rather than kill the
       table's live search — this rule does not lean on that, since a
       handler belonging to a row that stands for nothing has nothing to
       do in the first place. Clearing a stale receipt is not consent to
       kill live work. */
    clearNoticeTimer(n);
    pluginNotices.delete(id);
    cleared++;
  }
  if (cleared) renderJobsPanel();
  return cleared;
}

/* The panel's own header. Built only when there is something for it to
   clear: a panel showing one running import has nothing for this button
   to do, and a control that is usually a no-op is one people learn to
   ignore.

   The count is the CLEARABLE count, not the row count — the running
   import and the queued summary above it are not what the button acts
   on, and a header reading "11 finished" over a panel that only loses
   eight rows would be the button explaining itself wrongly.

   It does change as jobs land, inside #jobsPanel's aria-live region.
   That is not a new cost: renderJobsPanel replaceChildren()s the whole
   panel on every 900ms poll while a batch runs, so the region already
   re-announces everything it holds. Worth knowing before anything here
   is made quieter — the fix is at the panel level, not this line. */
function clearAllRow() {
  const row = el('div', 'jobs-clear');
  row.append(el('span', 'jobs-clear-count', `${clearableCount()} finished`));
  const btn = el('button', 'jobs-clear-btn', 'Clear all');
  btn.title = 'Dismiss the finished rows. Anything still running, and anything waiting on an answer, stays.';
  btn.onclick = () => {
    clearFinishedNotices();
    // Said only when something was left behind, since the panel emptying
    // reports the ordinary case by itself. A row that survived a button
    // labelled "Clear all" needs explaining; one that vanished does not.
    const waiting = awaitingAnswer().length;
    if (waiting) {
      toast(`Kept ${waiting} notification${waiting === 1 ? '' : 's'} `
        + `${waiting === 1 ? 'that is' : 'that are'} waiting for an answer`, 4000);
    }
  };
  row.append(btn);
  return row;
}

/* ----------------------------------------------------- cancellable ops */

/* One-shot client-generated handle for a cancellable server operation
   (view/timeline build, group summary — Store.cancel_op). The chip under
   the busy bar only appears once the op has been in flight ~1.2s: a fast
   rebuild finishing under that never flashes a cancel button at all. */
export const opToken = () => `op_${Math.random().toString(36).slice(2)}${Date.now().toString(36)}`;

export let opCancelCurrent = null;

export function armOpCancel(token, delay = 1200) {
  const btn = $('busyCancel');
  const show = () => {
    opCancelCurrent = token;
    btn.onclick = () => {
      btn.disabled = true;
      post('/api/cancel_op', { token }).catch(() => {}).finally(() => { btn.disabled = false; });
    };
    btn.disabled = false;
    btn.hidden = false;
  };
  // No delay means claim it NOW, not on the next turn of the event loop:
  // the only caller that asks for one is a build taking the chip over
  // from the build it just superseded (view.js), and that build's disarm
  // runs on the rejection its abort caused — a microtask, ahead of any
  // timer — so a zero timer here would still let the chip blink off.
  const timer = delay ? setTimeout(show, delay) : (show(), 0);
  return () => {
    clearTimeout(timer);
    if (opCancelCurrent === token) {
      $('busyCancel').hidden = true;
      opCancelCurrent = null;
    }
  };
}

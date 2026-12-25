/* The home screen: the case registry, opening/creating cases, and boot().

   Split out of the former single static/app.js — see CLAUDE.md. */
import { applyBundle, listBundles, summaryOf } from './bundles.js';
import { PAGE_ID, awaitRestart, closePresence } from './connection.js';
import { $, api, dragHas, el, post, setBusy, setCaseToken, switchCase, toast } from './core.js';
import { pad2 } from './tsformat.js';
import { loadPlugins, openImportModal, queueFiles } from './importer.js';
import { inFlightWork, startJobsPoll } from './jobs.js';
import { dropPendingTabState, resetPluginTabMounts } from './plugins.js';
import { resetDerivedSuggestions } from './derived.js';
import { hideDetailPane } from './detail.js';
import { resetHistogram } from './histogram.js';
import { resetJobState } from './jobs.js';
import { resetNotes } from './notes.js';
import { resetWatchlist } from './watchlist.js';
import { resetDashboard } from './dashboard.js';
import { loadAppSettings, loadCaseSettings, loadHeaderNicknames, loadSavedFilters } from './savedfilters.js';
import { updateSearchAllButton } from './search.js';
import { clearViewStateStash, applyPageTabsSize, loadCollapsedFolders, loadSources } from './sources.js';
import { clearTabHistory } from './tabhistory.js';
import { resetSqlPane, showGridTab } from './sql.js';
import { openSettings, syncAppearanceFromServer, variablePromptFields } from './settings.js';
import { drawWordmark } from './splash.js';
import { S } from './state.js';
import { fmtBytes, keepingFocus } from './tables.js';
import { loadCaseTags } from './tags.js';
import { tableMenuStat, updateTimeRangeButton } from './timeframe.js';
import { loadTimelineTemplates, renderTimelineTimeRange } from './timeline.js';
import { flushTimelineNote, resetTimelinePane } from './timelinepane.js';
import { flushLayoutSave } from './columns.js';
import { comboBox, confirmDialog, contextMenu, dropdownMenu, modal, oneAtATime, promptDialog, sectionPanes, sideRail } from './ui.js';
import { writeClipboardText } from './grouping.js';
import { enterPopout, inPopout, ownPopoutCount, popoutWithoutCase } from './popout.js';

/* -------------------------------------------------------------- home screen */

// Winnow's own case-file extension — mirrors store.CASE_SUFFIX. Only the
// default filename a new case is proposed under; an analyst who types a
// path keeps whatever they typed, and existing ".db" cases open unchanged.
const CASE_EXT = '.db-winnow';

/* Home manages "Cases" (one case.db each — recent, grouped, renamed,
   annotated). Distinct from the existing Session feature (the Session
   button above), which snapshots tags/notes/layout *within* one already-open
   case — that feature is untouched. Opening a Case from here is what
   actually swaps the server's STORE; navigating back to Home via #btnHome
   just changes what the client is looking at. */

export function showApp() {
  $('home').hidden = true;
  $('app').hidden = false;
  applyPageTabsSize(); // first moment the bar has a real width to clamp against
}

/* The off switch — the server otherwise only ever stops when someone finds
   the terminal it was started in. Confirmed because it's outward-facing in
   the one way this app has (every tab pointed at this server dies), then a
   static farewell replaces the page: there is deliberately no "restart"
   affordance, because there's no server left to serve one.

   The server stops at once, open windows or not (server.py
   _end_presence_streams), so the other windows on it are named here,
   where the analyst can still say Keep running — and each of them is told
   it was shut down when it happens (connection.js). */
export async function shutdownWinnow() {
  // Warn if work is still running — committed data is safe, but an
  // in-flight import/sweep/build/query would be interrupted.
  const busy = inFlightWork();
  let warn = busy.length
    ? `\n\n\u26a0 Still running: ${busy.join(', ')}. Shutting down now interrupts ${busy.length === 1 ? 'it' : 'them'} — `
      + 'anything already committed is saved, but unfinished work is not.'
    : '';
  const others = await otherWindows();
  if (others > 0) {
    warn += `\n\n\u26a0 ${others} other Winnow window${others === 1 ? ' is' : 's are'} open on this server `
      + 'and will stop working too.';
  }
  const thisPage = others === null
    ? 'This page (and any other tab using this server) will stop working'
    : 'This page will stop working';
  const go = await confirmDialog(
    'Shut down the Winnow server?' + warn
    + '\n\nEverything already committed is saved in the case file on disk — tags, notes and finished '
    + `imports are never lost. ${thisPage} until you start Winnow again.`,
    { okLabel: busy.length ? 'Shut down anyway' : 'Shut down', cancelLabel: 'Keep running', danger: true });
  if (!go) return;
  try { await post('/api/shutdown', {}); } catch { /* the server may drop before the response lands */ }
  closePresence();
  const note = el('div', 'shutdown-note');
  note.append(
    el('div', 'shutdown-note-title', 'Winnow is off'),
    el('div', null, 'The server has shut down. You can close this tab — start Winnow again with "python server.py".'),
  );
  document.body.replaceChildren(note);
}

/* Stop the server and start it again, so an update that just landed is
   what runs (Settings → Updates). Unlike Shut down nothing is left
   stopped: the server hands its port to the new process and reopens the
   same case, and every window — this one, its pop-outs, any other —
   reloads by itself when the new one answers (awaitRestart). So other
   windows need no warning here; work still running does, since a restart
   interrupts it exactly as Shut down would. Resolves false if the analyst
   kept it running; throws the server's refusal (a version that won't
   start, a Winnow started some other way) for the caller to show. */
export async function restartWinnow() {
  const busy = inFlightWork();
  if (busy.length) {
    const go = await confirmDialog(
      `Restart Winnow now?\n\n\u26a0 Still running: ${busy.join(', ')}. Restarting now interrupts `
      + `${busy.length === 1 ? 'it' : 'them'} — anything already committed is saved, but unfinished `
      + 'work is not.',
      { okLabel: 'Restart anyway', cancelLabel: 'Not now', danger: true });
    if (!go) return false;
  }
  const { boot } = await post('/api/restart', {});
  awaitRestart(boot);
  return true;
}

/* Windows other than this one with a presence stream open, or null when
   the server can't say — the confirm then keeps its general wording. This
   window's own pop-outs (popout.js) are left out: they are part of it, not
   somebody else's work that would stop. */
export async function otherWindows() {
  try {
    const { others } = await api(`/api/presence/others?page=${PAGE_ID}`);
    return Math.max(0, others - ownPopoutCount());
  } catch { return null; }
}

/* Counts the trips to the home screen, so that an open still finishing
   can tell the analyst went Home after it started (openCaseNow). */
let homeVisits = 0;

export function showHome() { homeVisits += 1; $('app').hidden = true; $('home').hidden = false; setBrandLabel(null); }

// The brand button doubles as "which case is this" once one's open — falls
// back to the app name on the home screen / before any case has loaded.
export function setBrandLabel(name) {
  $('brandLabel').textContent = name || 'Winnow';
}

/* Text for the "already open elsewhere" prompt. Deliberately says what the
   consequence is rather than just "in use" — the analyst clicking this is
   deciding whether their colleague's afternoon survives, and "case is
   locked" doesn't give them anything to decide with. */
export function describeCaseHolder(holder) {
  const who = holder.user || 'an unknown user';
  const where = holder.host || 'an unknown host';
  let when = '';
  if (holder.started_at) when = `, open since ${holder.started_at.replace('T', ' ')}`;
  if (holder.evidence === 'unreadable') {
    return 'A lock file sits next to this case but can\u2019t be read, so Winnow can\u2019t tell '
      + 'whether another server has it open.';
  }
  const age = holder.heartbeat_age_sec;
  const seen = (age === null || age === undefined) ? '' : ` (last seen ${Math.round(age)}s ago)`;
  return `This case is already open in another Winnow \u2014 ${who} on ${where}${when}${seen}.\n\n`
    + 'Opening it here too means neither server sees the other\u2019s tags, notes or imports until '
    + 'it reloads, and a long write in one (an import, or Compact case) will start failing the '
    + 'other. If the case file is on a network share, SQLite\u2019s locking does not work there '
    + 'at all and the file can be corrupted.';
}

/* One case switch at a time from this page. A double-click on a case card
   is two clicks, and each used to start its own open: two POSTs racing on
   the server (which serialises them now — see _CASE_SWITCH in server.py),
   then two state resets and two loadSources interleaving here. So opens
   run one after another, never side by side.

   A call for the case already opening — the double-click — gets that
   open's promise. A call for ANOTHER case used to get it too, and so was
   dropped: an analyst who went Home while a case was still painting its
   first table (seconds, on a big one) and picked a different case saw the
   click do nothing at all. It waits now, the newest such call replacing
   any older one, and runs as soon as the open in flight is done; that
   open sees it waiting and skips the rest of its own load, which the
   next open would only reset. So the case clicked last is the one that
   ends up open. */
let caseOpening = null;   // the open in flight: { path, opts, reasked, done }
const SUPERSEDED = 'superseded';   // what an open that stopped short for caseNext resolves
let caseNext = null;      // { path, opts }: another case asked for meanwhile

/* The busy bar is up while a case waits its turn, so the click that
   queued it visibly did something — the home screen has nothing else
   to show for it until its open starts. */
function setCaseNext(next) {
  if (!!next !== !!caseNext) setBusy(!!next);
  caseNext = next;
}

export function openCase(path, opts = {}) {
  if (caseOpening) {
    if (path === caseOpening.path) {
      // The double-click, or a change of mind back to this case: nothing
      // queued is wanted any more, and this case is wanted on screen even
      // if the analyst went Home since it started.
      setCaseNext(null);
      caseOpening.reasked = true;
    } else {
      setCaseNext({ path, opts });
    }
    return caseOpening.done;
  }
  const open = { path, opts, reasked: false, done: null };
  caseOpening = open;
  open.done = (async () => {
    try {
      for (;;) {
        let outcome;
        try {
          outcome = await openCaseNow(open.path, open.opts, open);
        } catch (e) {
          if (!caseNext) throw e;
        }
        if (caseNext) {
          Object.assign(open, caseNext, { reasked: false });
          setCaseNext(null);
        } else if (outcome !== SUPERSEDED) {
          return;
        }
        // Otherwise it stopped short for a case that was then un-asked-for
        // by a click back on this one (so `reasked`, and it shows): run it
        // again, which for the case the server already has open is the
        // client half alone.
      }
    } finally {
      caseOpening = null;
      setCaseNext(null);
    }
  })();
  return open.done;
}

/* `run` is openCase's record of this open, when it came through there.
   Resolves SUPERSEDED when it stopped short for a case asked for since. */
export async function openCaseNow(path, opts = {}, run = null) {
  const superseded = () => run !== null && caseNext !== null;
  const homeVisitsAtStart = homeVisits;
  // A note save still inside its 500 ms debounce fires after the server
  // has swapped stores, and /api/note writes into whichever store is
  // current — the previous case's {source_id, rid} landing on an unrelated
  // row of this one. saveNote drops a write with no rid, so the binding
  // is blanked before the POST rather than after it. Only here: a page or
  // table switch within a case leaves the binding alone, since the row it
  // names is still in the case (see hideDetailPane in detail.js).
  const note = $('noteInput');
  const boundRid = note.dataset.rid;
  note.dataset.rid = '';
  // A plugin tab's debounced state save is the same hazard with the same
  // fix: whatever it was about to write describes THIS case, and the POST
  // below hands the server another one. Dropped before the swap, not after.
  dropPendingTabState();
  // The Timeline's note box is the same hazard again, but saved rather than
  // dropped: the server still has the case it was typed in, for one more
  // request. resetTimelinePane, once the switch lands, forgets its row.
  await flushTimelineNote();
  // And a table's layout change still inside saveLayout's 400 ms wait.
  await flushLayoutSave();
  let res;
  try {
    // switchCase: from here, a request this page made about the case it is
    // leaving is refused by the server and dropped here without a word.
    res = await switchCase(() => post('/api/case/open', { path, force: !!opts.force }));
  } catch (e) {
    note.dataset.rid = boundRid;   // nothing was opened: same case, same row
    if (e.status === 409 && e.detail && e.detail.error === 'case_in_use') {
      const go = await confirmDialog(describeCaseHolder(e.detail.holder), {
        okLabel: 'Open anyway', cancelLabel: 'Don\u2019t open', danger: true,
      });
      if (!go) return;
      // Straight to the worker: this IS the in-flight open, still holding
      // the guard above, so going through openCase would get itself back.
      return openCaseNow(path, { force: true }, run);
    }
    toast('Could not open case: ' + e.message, 6000);
    return;
  }
  // Source ids are small and sequential per-case, so this case's "source 1"
  // may well collide with the id of a cached view_id from whatever case was
  // open before — that view_id belongs to a Store instance the server just
  // closed and can't possibly still exist. Drop the cache rather than let
  // openSource() try it, get a 409, and rebuild anyway.
  S.viewCache.clear();
  clearViewStateStash(); // per-tab filters describe the previous case's tables
  // Job ids and source ids restart at 1 in a new case, so anything keyed by
  // one of them would attach to the wrong thing here.
  resetJobState();
  resetDerivedSuggestions();
  S.diffMarks = null;    // a comparison's rids belong to the previous case's tables too
  // A repaint a watchlist scan left owed was owed to the PREVIOUS case's
  // grid — its rows are gone with the Store that held them, and this
  // case's table paints itself on the way in (loadSources below). Carried
  // over, the first return to the grid here would pay a debt nobody owes:
  // a second pass over the new rows, rail and regroup included. The
  // showGridTab call further down consumes it, but only from a page tab;
  // a case opened with the grid already showing never goes through it.
  S.gridRepaintPending = false;
  S.tabOrder = [];
  // Another case's tab history points at ids that mean nothing here.
  clearTabHistory();
  // Folder ids too: this case's collapsed folders are its own, and so is
  // the folder the Import window was about to file into.
  S.collapsedFolders = loadCollapsedFolders();
  S.importFolderId = null;
  // Unlike a tab switch within the *same* case (where the timeframe filter
  // deliberately survives — see clearAllFilters()/applyPreset()), a
  // different case is a different investigation; a timeframe pinned in
  // the last one has no reason to silently carry over into this one.
  S.timeRange = { enabled: false, column: null, start: '', end: '' };
  updateTimeRangeButton();
  // Same reasoning for the timeline: its view_id belongs to the Store
  // instance that just closed, and its switched-off tag ids belong to the
  // previous case's tag_defs — neither means anything here.
  S.timeline = { view: null, pages: new Map(), pending: new Set(), reqId: S.timeline.reqId + 1,
                 tagsOff: new Set(), raw: new Set(), sel: null,
                 sourcesOff: new Set(), timeRange: { enabled: false, start: '', end: '' },
                 overview: null, context: null, unfold: [] };
  renderTimelineTimeRange();
  resetTimelinePane();
  // sql_tabs is a per-case table, so the previous case's tabs (and the
  // results and runs keyed by their ids) don't describe this one.
  resetSqlPane();
  // A Search-all job belongs to the Store instance the server just closed;
  // its results reference source ids from the previous case.
  S.searchAll = null;
  updateSearchAllButton();
  // A mounted plugin tab's UI was built from the previous case's data —
  // tear the mounts down so the next activation rebuilds against this one.
  resetPluginTabMounts();
  resetNotes();   // another case's narrative isn't this one's
  resetWatchlist();
  resetDashboard();
  // The histogram strip's chart is the previous case's rows; it waits for
  // this case's first view (or says there is no table) instead.
  resetHistogram();
  // Everything above is the previous case's state let go of, which has to
  // happen whatever comes next. Everything below loads this one, and when
  // another case has been asked for meanwhile, its open is about to reset
  // all of it again: stop here, and never put this case on screen.
  if (superseded()) return SUPERSEDED;
  // The effective plugin set is per-case (case_settings overrides beat the
  // machine default), and the server reloaded its registry when this case
  // opened — refetch so tabs/formats/panel reflect THIS case's plugins.
  await loadPlugins();
  if (superseded()) return SUPERSEDED;
  // The pane shows a row of the previous case's table; the grid it
  // belongs to is about to be rebuilt against this one. Before showApp,
  // so it is never on screen for a frame beside the new case.
  hideDetailPane();
  // repaint:false — S.view/S.sourceId are still the previous case's here
  // (loadSources says why S.sourceId survives a switch); loadSources below
  // opens and paints this case's table. A render() against the old view id
  // would hit the new Store, 409 as expired, and rebuild the old filters
  // against whichever of this case's sources shares the number.
  if (S.activeTab !== 'grid') showGridTab({ repaint: false });
  // Not when the analyst has gone Home since this open started: it took
  // them straight back off the home screen, mid-way through picking
  // another case, and their click landed on whatever the app had there.
  // The case still loads, out of sight, and shows when it is asked for
  // again (below, or a fresh openCase, which finds it already open).
  const reveal = () => { setBrandLabel(res.name); showApp(); };
  const leftForHome = () => homeVisits !== homeVisitsAtStart && !(run && run.reasked);
  if (!leftForHome()) reveal();
  // A quick-look (temp) case — e.g. one made by dropping files on the home
  // screen — surfaces its banner so it can be saved or discarded, the same
  // as one opened at boot (only boot painted this before).
  paintTempBanner(!!res.temp);
  // ts_format lives in the case file, so it's per-case state like sql_tabs
  // — reload it rather than carrying the last case's setting over.
  await loadCaseSettings();
  // Tag definitions are per case too (see loadCaseTags), and an empty case
  // never opens a table to reload them on the way in.
  await loadCaseTags();
  if (superseded()) return SUPERSEDED;
  await loadSources();
  // Went Home, then clicked this same case again while it was loading.
  if ($('app').hidden && run && run.reasked && !caseNext) reveal();
  return undefined;
}

export function slugify(name) {
  return (name || 'case').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/(^-|-$)/g, '') || 'case';
}

export function fieldInput(value) {
  const inp = el('input');
  inp.value = value || '';
  inp.style.cssText = 'flex:1;background:var(--ink);color:var(--text);border:1px solid var(--line-2);padding:5px 8px;font:inherit';
  return inp;
}

/* The case Group box: free text, with the groups already in use offered
   in a list drawn in the skin (comboBox — it was a <datalist>, whose list
   the browser draws white on every skin). Returns the wrapper to place
   where the box would go. */
export function groupCombo(input) {
  input.classList.add('case-group-input');
  return comboBox(input, () => S.cases.map((c) => c.group).filter(Boolean).sort((a, b) => a.localeCompare(b)),
    { label: 'Groups' });
}

/* Browses the server machine's filesystem, one directory level at a time
   — the only way to hand back a real absolute path, since a browser's own
   folder picker (webkitdirectory / showDirectoryPicker) deliberately never
   exposes one. Assumes server and browser are the same machine, true for
   how this tool is actually run (see CLAUDE.md). onSelect gets the chosen
   directory's absolute path; nothing here touches file contents. */
/* One browser, two modes. mode 'folder' (default): pick a directory —
   the new-case Browse… and directory import. mode 'files': pick one or
   more files; onSelect gets {dir, files: [{path, name, size}]} — the
   import modal's "Add from this machine…", i.e. the no-upload transport.
   Both modes take a typed path too (the box at the top): analysts who
   know where the evidence sits shouldn't have to click down to it.

   In the side-list frame: places down the left (home, the cases folder,
   the open case's folder, the last folder used, and any the analyst has
   pinned — an evidence share is usually the same folder all week), the
   folder on the right as a list with the Tables manager's column heads,
   which are also the sort.

   A case group's folders are pinned on top for every case in the group,
   with no ✕: the group pinned them, not the analyst. `group` names them
   — {name, folders: [path, …]} — or null for none; left out, it is the
   open case's group, and the browser opens in its first folder when no
   start path is given. */
export function openFolderBrowser(startPath, onSelect, onCancel, { mode = 'folder', group, title } = {}) {
  const filesMode = mode === 'files';
  let listing = null;
  const picked = new Map(); // path -> {path, name, size}, insertion-ordered
  const places = { home: null, caseDir: null, group: group === undefined ? null : group };
  modal(title || (filesMode ? 'Add files from this machine' : 'Choose a folder'), (b) => {
    const SORT_KEY = 'winnow.browse.sort';
    let sort = { by: 'name', dir: 'asc' };
    try { sort = { ...sort, ...JSON.parse(localStorage.getItem(SORT_KEY) || '{}') }; } catch { /* default */ }
    let query = '';
    const leaf = (p) => (p || '').replace(/[\\/]+$/, '').split(/[\\/]/).pop() || p;

    /* ---------------------------------------------- the side list */
    const entries = () => {
      const out = [];
      const seen = new Set();
      const add = (path, label, group, title, extra) => {
        if (!path || seen.has(path)) return;
        seen.add(path);
        // Marks around the path keep its leading / where it belongs in the
        // rtl line that shows the path's end (.browse-panes .side-rail-hint).
        out.push({ key: path, label, group, hint: `\u200e${path}\u200e`, title: title || path, ...extra });
      };
      // First, so a group folder that is also one of the places below is
      // listed once, as the group's.
      if (places.group) {
        const g = places.group.name;
        // By the folder's own name, as pins are: with two or more, the
        // group's name on each would not say which is which.
        for (const path of places.group.folders || []) {
          add(path, leaf(path), 'Places', `${g}’s folder — pinned for every case in ${g}\n${path}`,
            { fixed: 'group', fixedTitle: `Pinned for every case in ${g}` });
        }
      }
      add(places.home, 'Home', 'Places');
      add(S.casesDir || S.defaultCasesDir, 'Cases folder', 'Places', 'Where new case files go (Settings → Cases)');
      add(places.caseDir, 'This case’s folder', 'Places');
      add(S.lastBrowsePath, 'Last used', 'Places');
      // A pinned folder comes off its group into Pinned; it needs an entry
      // to come off, whether or not it is one of the places above.
      for (const p of rail.pins.ids) add(p, leaf(p), 'Places');
      if (listing) add(listing.path, leaf(listing.path), 'This folder');
      return out;
    };
    const rail = sideRail({
      entries, groups: ['Places', 'This folder'], selected: () => (listing ? listing.path : null),
      onPick: (entry) => load(entry.key), pinsKey: 'browse', label: 'Places',
      notes: {},
    });
    rail.search.placeholder = 'Filter places…';

    /* ---------------------------------------------- the folder */
    const pane = el('div', 'side-pane list-pane browse-pane');
    const top = el('div', 'browse-top');
    const up = el('button', 'btn ghost browse-up', '↑');
    up.type = 'button';
    up.title = 'Up a level';
    up.setAttribute('aria-label', 'Up a level');
    up.onclick = () => { if (listing && listing.parent) load(listing.parent); };
    const pathInput = fieldInput('');
    pathInput.classList.add('browse-path');
    pathInput.placeholder = filesMode ? 'Type a folder or file path, or browse below' : 'Type a folder path, or browse below';
    pathInput.setAttribute('aria-label', 'Path');
    pathInput.onkeydown = (e) => {
      if (e.key !== 'Enter') return;
      e.preventDefault();
      const typed = pathInput.value.trim();
      if (typed) load(typed);
    };
    top.append(up, pathInput);
    pane.append(top);

    const tools = el('div', 'tm-cols-top');
    const filterBox = el('input', 'side-search');
    filterBox.type = 'search';
    filterBox.placeholder = filesMode ? 'Filter this folder…' : 'Filter these folders…';
    filterBox.autocomplete = 'off';
    filterBox.setAttribute('aria-label', 'Filter this folder');
    filterBox.oninput = () => { query = filterBox.value.trim().toLowerCase(); if (listing) paint(); };
    filterBox.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && filterBox.value) { e.preventDefault(); e.stopPropagation(); filterBox.value = ''; query = ''; paint(); }
    });
    const count = el('span', 'tm-cols-count');
    tools.append(filterBox, count);
    pane.append(tools);

    const box = el('div', 'side-preview tm-cols-box tables-box browse-box' + (filesMode ? '' : ' folders-only'));
    const head = el('div', 'tables-head browse-head');
    const all = el('input');
    all.type = 'checkbox';
    all.title = 'Pick every file shown';
    all.setAttribute('aria-label', 'Pick every file shown');
    all.hidden = !filesMode;
    // A sort change re-asks the server: the listing is capped at 2000
    // entries, and the cap has to be taken in the order being shown.
    const sortBtn = (key, label, cls) => {
      const s = el('button', 'tables-sort ' + cls, label);
      s.type = 'button';
      s.dataset.sort = key;
      s.disabled = !filesMode;
      s.onclick = () => {
        sort = sort.by === key ? { by: key, dir: sort.dir === 'asc' ? 'desc' : 'asc' } : { by: key, dir: key === 'name' ? 'asc' : 'desc' };
        try { localStorage.setItem(SORT_KEY, JSON.stringify(sort)); } catch { /* private mode */ }
        if (listing) load(listing.path);
      };
      return s;
    };
    head.append(all, sortBtn('name', 'Name', 'tables-name-h'), sortBtn('mtime', 'Modified', 'browse-mtime-h'),
      sortBtn('size', 'Size', 'tables-num'));
    const scroller = el('div', 'side-preview-rows');
    const list = el('div', 'tables-list browse-list');
    scroller.append(list);
    const status = el('div', 'side-preview-foot');
    box.append(head, scroller, status);
    pane.append(box);

    const panes = el('div', 'side-panes list-panes browse-panes');
    panes.append(rail.rail, pane);
    b.append(panes);

    /* ---------------------------------------------- the foot */
    const foot = el('div', 'table-menu-foot table-menu-strip');
    const useBtn = el('button', 'btn primary', filesMode ? 'Add selected' : 'Use this folder');
    const paintUse = () => {
      if (!filesMode) {
        useBtn.textContent = listing ? `Use ${leaf(listing.path)}` : 'Use this folder';
        return;
      }
      useBtn.disabled = !picked.size;
      useBtn.textContent = picked.size ? `Add ${picked.size} file${picked.size === 1 ? '' : 's'}` : 'Add selected';
    };
    useBtn.onclick = () => {
      if (filesMode) { onSelect({ dir: listing.path, files: [...picked.values()] }); return; }
      // The path box is editable: typed-but-not-Entered text is the
      // analyst's most recent statement of intent, so it wins over the
      // last listing rather than being silently discarded. The caller
      // validates the path the moment it uses it.
      const typed = pathInput.value.trim();
      onSelect(typed && listing && typed !== listing.path ? typed : (listing ? listing.path : typed));
    };
    const cancel = el('button', 'btn ghost table-menu-close', 'Cancel');
    cancel.onclick = () => { if (onCancel) onCancel(); else $('modal').hidden = true; };
    if (!filesMode) {
      // Filing a case somewhere that doesn't exist yet shouldn't mean
      // leaving Winnow to make the folder and coming back.
      const mk = el('button', 'btn ghost', 'New folder…');
      mk.onclick = async () => {
        const parent = (listing && listing.path) || pathInput.value.trim();
        if (!parent) { toast('Browse to where the folder should go first'); return; }
        const name = await promptDialog(`New folder inside:\n${parent}`, '');
        if (name === null || !name.trim()) return;
        let res;
        try {
          res = await post('/api/browse_dir/new', { parent, name: name.trim() });
        } catch (e) {
          toast(e.message, 5000);
          return;
        }
        toast(`Created ${res.name}`);
        load(res.path);   // step into it — it's where they're going
      };
      foot.append(mk);
    }
    foot.append(cancel, useBtn);
    b.append(foot);

    /* Loads are async and can overtake each other — the walk-up on open
       fires a chain of them, and an analyst typing a path while that is
       still resolving would have their navigation overwritten by an older
       answer arriving late. Same stale-response guard as the derived
       preview: only the newest load may paint. */
    let loadSeq = 0;

    async function load(path, { fallback = false } = {}) {
      const seq = ++loadSeq;
      let res;
      try {
        res = await api(`/api/browse_dir?path=${encodeURIComponent(path || '')}`
          + (filesMode ? `&files=true&sort=${sort.by}&dir=${sort.dir}` : ''));
      } catch (e) {
        // The configured cases folder often doesn't exist yet — which is
        // exactly when someone reaches for "New folder". Opening onto an
        // error with nothing listed leaves them nowhere to create it FROM,
        // so the first load walks up to the nearest folder that does
        // exist. Only on open: a typed path that's wrong should say so
        // rather than silently landing somewhere else.
        if (seq !== loadSeq) return;   // superseded while we waited
        if (fallback) {
          // A path with no separator is the RELATIVE default ('cases',
          // resolved against the server's cwd) — stripping a segment
          // leaves it unchanged, so that case falls back to the server's
          // own default listing instead of looping.
          const upPath = /[\\/]/.test(path || '') ? path.replace(/[\\/][^\\/]*$/, '') : '';
          if (upPath !== path) { load(upPath, { fallback: upPath !== '' }); return; }
        }
        toast(filesMode ? 'No folder or file at that path: ' + e.message
          : 'Could not list that folder: ' + e.message, 4000);
        return;
      }
      // A typed path that names a FILE comes back as {picked} — the server
      // resolved it with os.path, which is what makes a pasted Windows path
      // or a file past the listing cap work. It's a complete answer.
      if (seq !== loadSeq) return;   // a newer navigation won
      if (res.picked) {
        onSelect({ dir: res.path, files: [{ path: res.path + '/' + res.picked.name, name: res.picked.name, size: res.picked.size }] });
        return;
      }
      if (!path) places.home = res.path;
      listing = res;
      pathInput.value = listing.path;
      pathInput.scrollLeft = pathInput.scrollWidth;   // the end of a long path is the part that says where
      up.disabled = !listing.parent;
      // A filter is about the folder it was typed over.
      query = '';
      filterBox.value = '';
      rail.paint();
      paint();
      scroller.scrollTop = 0;
    }

    // The server already returns the files in the picker's order (the
    // sort= param) — only the filter is applied here, so a keystroke is a
    // repaint and not a round trip.
    const shownFiles = () => (listing.files || []).filter((f) => !query || f.name.toLowerCase().includes(query));
    const fmtDay = (epoch) => {
      const d = new Date(epoch * 1000);
      return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
    };

    all.onchange = () => {
      for (const f of shownFiles()) {
        const path = listing.path + '/' + f.name;
        if (all.checked) picked.set(path, { path, name: f.name, size: f.size }); else picked.delete(path);
      }
      paint();
    };

    function paint() {
      if (!listing) return;   // a control poked before the first listing landed
      for (const s of head.querySelectorAll('.tables-sort')) {
        const on = filesMode && s.dataset.sort === sort.by;
        s.setAttribute('aria-pressed', String(on));
        s.dataset.dir = on ? sort.dir : '';
      }
      // Built off-DOM: up to 2×BROWSE_LIST_CAP rows appended one at a time
      // into a live scroll container re-layouts on every append.
      const frag = document.createDocumentFragment();
      const dirs = listing.dirs.filter((d) => !query || d.toLowerCase().includes(query));
      for (const d of dirs) {
        const r = el('div', 'tables-row browse-row-dir');
        r.dataset.id = d;
        const name = el('button', 'tables-name browse-dir', d + '/');
        name.type = 'button';
        name.dataset.role = 'name';
        name.title = 'Open this folder';
        name.onclick = () => load(listing.path + '/' + d);
        const cell = el('span', 'tables-name-cell');
        cell.append(name);
        r.append(el('span', 'browse-glyph', '▸'), cell, el('span', 'browse-mtime'), el('span', 'tables-num', ''));
        r.ondblclick = () => load(listing.path + '/' + d);
        frag.append(r);
      }
      const files = filesMode ? shownFiles() : [];
      for (const f of files) {
        const path = listing.path + '/' + f.name;
        const r = el('label', 'tables-row browse-row-file' + (picked.has(path) ? ' open' : ''));
        r.dataset.id = f.name;
        const cb = el('input');
        cb.type = 'checkbox';
        cb.dataset.role = 'pick';
        cb.checked = picked.has(path);
        cb.onchange = () => {
          if (cb.checked) picked.set(path, { path, name: f.name, size: f.size });
          else picked.delete(path);
          r.classList.toggle('open', cb.checked);
          paintStatus();
        };
        const cell = el('span', 'tables-name-cell');
        cell.append(el('span', 'tables-name static', f.name));
        r.append(cb, cell, el('span', 'browse-mtime', f.mtime ? fmtDay(f.mtime) : ''),
          el('span', 'tables-num some tables-rows', fmtBytes(f.size)));
        frag.append(r);
      }
      if (!dirs.length && !files.length) {
        const any = listing.dirs.length || (filesMode && (listing.files || []).length);
        frag.append(el('p', 'fb-help tables-empty', any ? `Nothing here matches “${filterBox.value.trim()}”.`
          : filesMode ? 'Nothing here.' : 'No subfolders here.'));
      }
      keepingFocus(list, () => list.replaceChildren(frag));
      const nFiles = (listing.files || []).length;
      count.textContent = [plural(listing.dirs.length, 'folder'), filesMode && plural(nFiles, 'file')].filter(Boolean).join(' · ');
      const shownAll = files.length && files.every((f) => picked.has(listing.path + '/' + f.name));
      all.checked = !!shownAll;
      all.indeterminate = !shownAll && files.some((f) => picked.has(listing.path + '/' + f.name));
      paintStatus();
    }

    function paintStatus() {
      // The number comes from the response, so the message can't lie when
      // the server's cap changes.
      const bytes = [...picked.values()].reduce((n, f) => n + (f.size || 0), 0);
      const elsewhere = listing ? [...picked.keys()].filter((p) => !p.startsWith(listing.path + '/')).length : 0;
      const line = !filesMode
        ? 'Click a folder to go into it. The button below picks the folder you are in.'
        : listing && listing.truncated
          ? `Showing the first ${listing.limit.toLocaleString()} entries — type a full path to reach anything past them.`
          : picked.size ? `${plural(picked.size, 'file')} picked · ${fmtBytes(bytes)}` + (elsewhere ? ` · ${elsewhere} in other folders` : '')
            : 'Tick the files to add. They are read where they are, with no upload copy.';
      status.replaceChildren(el('p', 'fb-help', line));
      paintUse();
    }

    // Where home and the open case's folder are, for the side list. Home is
    // the server's default listing; asked for once, quietly.
    const askHome = () => api('/api/browse_dir?path=').then((r) => { places.home = r.path; rail.paint(); }).catch(() => {});
    if (startPath) askHome();
    const current = api('/api/case/current').then((c) => {
      const p = c && c.path;
      if (p) places.caseDir = p.replace(/[\\/][^\\/]*$/, '');
      if (group === undefined && c && c.group && (c.group_folders || []).length) {
        places.group = { name: c.group, folders: c.group_folders };
      }
      rail.paint();
    }).catch(() => {});
    rail.paint();
    // With nowhere to start, the group's first folder is where this
    // case's files usually are — asked first, then listed.
    if (startPath) load(startPath, { fallback: true });
    else {
      current.then(() => {
        const there = places.group && (places.group.folders || [])[0];
        if (there) askHome();
        load(there || startPath, { fallback: true });
      });
    }
    paintUse();
  }, { wide: true, tall: true, focus: '.browse-path' });
}

/* + New case, and the quick look's Save as a case, on the side-list frame
   the other dialogs moved to. The profiles are down the side — None, the
   shipped ones, then this machine's own, each with what it carries under
   its name — and the case is on the right: its name, group and file on
   top, then the chosen profile's description and the values it asks for.
   Kept to the fields: what a profile carries is the line under its name,
   and what is missing is said when Create is pressed, not before.

   `state` carries everything back across a "Browse..." round trip —
   opening the folder browser swaps this modal's content out entirely
   (modal() replaces #modal's content in place rather than stacking), so
   there's no surviving DOM to read values back out of afterward; the only
   way to preserve what the analyst already typed is to snapshot it into
   plain values and re-invoke this function with them as the new initial
   state, the pattern Import a folder's Browse… uses too.

   `state.saveQuickLook` makes this the quick look's "Save as a case…"
   (tempSaveAs): the same fields, but the open quick look's file moves to
   the path rather than a new case being made there. */
export async function openNewCaseModal(state = {}) {
  const saving = state.saveQuickLook || null;
  // Read before the dialog draws, so the side list is whole on its first
  // frame. A failed read still leaves None, which makes a case like any
  // other.
  const [bundles] = await Promise.all([listBundles().catch(() => []), loadCaseGroups()]);
  const byId = new Map(bundles.map((bd) => [String(bd.id), bd]));
  // What was typed into a profile's values, by variable name: switching
  // to another profile and back, or to one asking for the same
  // `engagement`, keeps it rather than starting over.
  const typed = new Map(Object.entries(state.vars || {}));
  modal(saving ? 'Save as a case' : 'New case', (b) => {
    // The case itself, drawn once and moved into whichever profile's pane
    // is showing, so choosing another profile never loses what was typed.
    const caseBox = el('div', 'nc-case');
    const nameInput = ncInput(state.name || '', 'e.g. ACME intrusion', 'nc-name');
    const groupInput = ncInput(state.group || '', 'Optional');
    // Where the file goes: the cases folder (saving a quick look, the
    // folder it already sits in), unless the group has folders of its
    // own, when it is the group's first. The group's wins until the
    // analyst browses somewhere else ('browse') or types a path; leaving
    // the group puts the base back.
    const baseDir = state.baseDir || state.chosenDir || S.casesDir || S.defaultCasesDir || 'cases';
    let chosenDir = state.chosenDir || baseDir;
    let dirFrom = state.dirFrom || 'base';   // 'base' | 'group' | 'browse'
    const pathInput = ncInput(state.path || joinPath(chosenDir, slugify(state.name || '') + CASE_EXT), '', 'mono nc-path');
    let pathTouched = state.pathTouched || false;
    const browseBtn = el('button', 'btn ghost', 'Browse…');
    browseBtn.type = 'button';
    browseBtn.onclick = () => {
      for (const [k, inp] of varInputs) typed.set(k, inp.value);
      const snapshot = {
        name: nameInput.value, group: groupInput.value, path: pathInput.value,
        chosenDir, dirFrom, baseDir, pathTouched, saveQuickLook: state.saveQuickLook,
        profile: frame.current(), vars: Object.fromEntries(typed),
      };
      const g = groupInput.value.trim();
      const folders = groupFoldersOf(g).map((f) => f.path);
      openFolderBrowser(
        chosenDir,
        (dir) => openNewCaseModal({
          ...snapshot, chosenDir: dir, dirFrom: folders.some((p) => sameDir(dir, p)) ? 'group' : 'browse',
          pathTouched: false, path: joinPath(dir, slugify(snapshot.name) + CASE_EXT),
        }),
        () => openNewCaseModal(snapshot),
        { group: folders.length ? { name: g, folders } : null },
      );
    };
    const pathBox = el('div', 'dlg-input');
    pathBox.append(pathInput, browseBtn);
    const pair = el('div', 'dlg-pair');
    pair.append(captioned('Name', nameInput),
      captioned('Group', groupCombo(groupInput)));
    // What the group does with the file, said under its path.
    const groupNote = el('p', 'fb-help nc-group-note');
    groupNote.setAttribute('aria-live', 'polite');
    caseBox.append(pair, captioned('Case file path', pathBox, groupNote));

    const fitPath = () => {
      if (!pathTouched) pathInput.value = joinPath(chosenDir, slugify(nameInput.value) + CASE_EXT);
    };
    function followGroup() {
      if (dirFrom !== 'browse') {
        const first = groupFoldersOf(groupInput.value)[0];
        chosenDir = first ? first.path : baseDir;
        dirFrom = first ? 'group' : 'base';
        fitPath();
      }
      paintGroupNote();
    }
    const useFolder = (path, label) => {
      const use = el('button', 'btn ghost mb-small nc-use-group', label);
      use.type = 'button';
      use.title = path;
      use.onclick = () => {
        dirFrom = 'group';
        chosenDir = path;
        pathTouched = false;
        fitPath();
        paintGroupNote();
      };
      return use;
    };
    function paintGroupNote() {
      const g = groupInput.value.trim();
      const folders = groupFoldersOf(g);
      groupNote.replaceChildren();
      groupNote.hidden = !g;
      if (!g) return;
      const dir = dirOf(pathInput.value.trim());
      const here = folders.find((f) => sameDir(dir, f.path));
      const names = folderLabels(folders.map((f) => f.path));
      const labels = new Map(folders.map((f, i) => [f, names[i]]));
      if (here) {
        const by = here.from_case ? `, set by its first case, ${here.from_case.name}` : '';
        const others = folders.filter((f) => f !== here);
        if (!others.length) {
          groupNote.append(`${g}’s folder${by}.`);
          return;
        }
        groupNote.append(`One of ${g}’s ${folders.length} folders${by}. `
          + (others.length === 1 ? 'Its other folder:' : 'Its other folders:'));
        for (const f of others) groupNote.append(useFolder(f.path, labels.get(f)));
        return;
      }
      if (folders.length) {
        if (folders.length === 1) {
          groupNote.append(`Not in ${g}’s folder, ${folders[0].path}. `, useFolder(folders[0].path, `Use ${g}’s folder`));
        } else {
          groupNote.append(`Not in any of ${g}’s ${folders.length} folders. Use:`);
          for (const f of folders) groupNote.append(useFolder(f.path, labels.get(f)));
        }
        // Somewhere new for this group: one click makes it one of its
        // folders, pinned for every case in it from then on.
        const add = el('button', 'btn ghost mb-small nc-add-group-folder', `Add this folder to ${g}`);
        add.type = 'button';
        add.title = `${dir}: pinned when importing into any case in ${g}`;
        add.onclick = async () => {
          try {
            S.caseGroups = await post('/api/case_groups/folders', { group: g, add: dir });
          } catch (e) {
            toast('Could not add the folder: ' + e.message, 6000);
            return;
          }
          dirFrom = 'group';
          paintGroupNote();
        };
        groupNote.append(add);
        return;
      }
      groupNote.append(`${g} ${groupListed(g) ? 'has no folder yet' : 'is a new group'}, so this folder becomes its folder: `
        + `new cases in ${g} start here, and importing into them has it pinned.`);
    }
    groupInput.addEventListener('input', followGroup);

    const varInputs = new Map();     // variable name -> input, for the chosen profile
    const chosen = () => byId.get(frame.current()) || null;    // null is None
    const missingVars = () => ((chosen() || {}).variables || [])
      .filter((d) => d.required && !(varInputs.get(d.name)?.value || '').trim());

    // The chosen profile under the case: what it is for, in its own words,
    // and the values it asks for — the same fields the values prompt draws
    // (variablePromptFields). None has neither.
    function profilePart(bd) {
      const part = el('div', 'nc-profile');
      varInputs.clear();
      if (bd && bd.description) {
        const about = el('p', 'nc-about', bd.description);
        about.title = bd.description;   // clamped to two lines
        part.append(about);
      }
      const defs = (bd && bd.variables) || [];
      if (defs.length) {
        const { fields, inputs } = variablePromptFields(defs);
        for (const [vname, inp] of inputs) {
          if (typed.has(vname)) inp.value = typed.get(vname);
          inp.oninput = () => { typed.set(vname, inp.value); inp.classList.remove('invalid'); };
          varInputs.set(vname, inp);
        }
        const grid = el('div', 'nc-vars-fields');
        grid.append(...fields);
        part.append(grid);
      }
      part.hidden = !part.childElementCount;
      return part;
    }

    // A section per profile, keyed by its id. (The record is a
    // plugin_bundles row; the word the analyst reads is "profile".)
    const sections = [{ id: 'none', group: 'Profile', title: 'None',
      hint: () => (saving ? 'Plugins as they are now' : 'This machine’s plugins') }];
    // Shipped first, as the profile manager lists them, so each group's
    // heading is drawn once.
    for (const bd of [...bundles.filter((x) => x.shipped), ...bundles.filter((x) => !x.shipped)]) {
      sections.push({ id: String(bd.id), group: bd.shipped ? 'Profile' : 'Your profiles', title: bd.name,
        hint: () => summaryOf(bd) });
    }
    for (const s of sections) {
      s.build = (pane) => pane.append(caseBox, profilePart(byId.get(s.id) || null));
    }
    const frame = sectionPanes({ sections, label: 'Profiles', cls: 'list-panes nc-panes', paneCls: 'list-pane nc-pane' });
    b.append(frame.panes);

    const foot = el('div', 'table-menu-foot table-menu-strip');
    const cancel = el('button', 'btn ghost table-menu-close', 'Cancel');
    cancel.onclick = () => {
      $('modal').hidden = true;
      if (saving && saving.onCancel) saving.onCancel();
    };
    const go = el('button', 'btn primary nc-go', saving ? 'Save case' : 'Create case');
    foot.append(cancel, go);
    b.append(foot);

    nameInput.oninput = fitPath;
    pathInput.oninput = () => { pathTouched = true; paintGroupNote(); };
    followGroup();
    // Enter in a box makes the case, as the main button would. Not in
    // Group: Enter there picks one of the groups it offers.
    b.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' || e.isComposing || !e.target.matches('.nc-name, .nc-path, .case-var-prompt')) return;
      e.preventDefault();
      go.click();
    });

    go.onclick = oneAtATime(go, async () => {
      const name = nameInput.value.trim();
      if (!name) { toast('Name the case first'); nameInput.focus(); return; }
      const path = pathInput.value.trim();
      if (!path) { toast('Give the case file a path'); pathInput.focus(); return; }
      const bd = chosen();
      const missing = missingVars();
      if (missing.length) {
        toast(`“${bd.name}” needs: ${missing.map((d) => d.label || d.name).join(', ')}`, 5000);
        for (const d of missing) varInputs.get(d.name).classList.add('invalid');
        varInputs.get(missing[0].name).focus();
        return;
      }
      if (saving) {
        let res;
        try {
          // The file moves, so the case's token does too (switchCase).
          res = await switchCase(() => post('/api/case/save_as', { path, name, group: groupInput.value.trim() }));
        } catch (e) {
          toast('Could not save the case: ' + e.message, 6000);
          return;
        }
        $('modal').hidden = true;
        paintTempBanner(false);
        setBrandLabel(res.name);
        toast(`Saved — "${res.name}" is on the home screen now`, 6000);
      } else {
        try {
          await post('/api/cases', { path, name, group: groupInput.value.trim(), notes: '' });
        } catch (e) {
          toast('Could not create case: ' + e.message, 6000);
          return;
        }
        $('modal').hidden = true;
        await openCase(path); // shared with the home screen's "open" flow — same brand-label/view-cache handling
      }
      if (bd) {
        try {
          // Values typed above land first, so applying the profile (which
          // seeds definitions without overwriting values) finds them filled.
          for (const [vname, inp] of varInputs) {
            if (inp.value.trim()) await post('/api/case/variables', { name: vname, value: inp.value.trim() });
          }
          await applyBundle(bd);
        } catch (e) {
          toast(`Case ${saving ? 'saved' : 'created'}, but the profile failed to apply: ` + e.message, 6000);
        }
      }
      if (saving && saving.onSaved) await saving.onSaved();
    });

    frame.show(byId.has(String(state.profile)) ? String(state.profile) : 'none');
  }, { wide: true, tall: true, focus: (b) => (state.name ? null : b.querySelector('.nc-name')) });
}

/* A box in the dialogs' field shape (.confirm-input, which .dlg-field
   sizes), rather than fieldInput's inline style. */
function ncInput(value, placeholder, cls = '') {
  const inp = el('input', 'confirm-input' + (cls ? ' ' + cls : ''));
  inp.type = 'text';
  inp.autocomplete = 'off';
  inp.value = value;
  if (placeholder) inp.placeholder = placeholder;
  return inp;
}

/* A caption above its box (.dlg-field), tied to the box's input by
   for/id so a click on the words lands in it. `box` is the input, or a
   .dlg-input holding it and its button. */
let captionSeq = 0;
function captioned(caption, box, ...after) {
  const f = el('div', 'dlg-field');
  const input = box.matches('input') ? box : box.querySelector('input');
  if (!input.id) input.id = `ncField${++captionSeq}`;
  const l = el('label', null, caption);
  l.htmlFor = input.id;
  f.append(l, box, ...after);
  return f;
}

/* First run of this Winnow instance (no cases_dir configured, no cases
   yet): ask where case files should live instead of silently defaulting
   to cases/ beside server.py. Asked once — either answer configures the
   instance. */
export async function maybeOfferStorageDir() {
  let prefs;
  try {
    prefs = await api('/api/prefs');
  } catch { return; }
  S.casesDir = prefs.cases_dir || null;
  // The server's own answer, absolute: cases/ beside server.py. What the
  // dialog names is exactly what "Use the default" stores, and what a new
  // case is filed under while nothing has been chosen.
  S.defaultCasesDir = prefs.default_cases_dir || null;
  if (!prefs.first_run) return;
  const pick = await confirmDialog(
    'First run — where should Winnow keep its case files? '
    + `The default is a "cases" folder next to the server: ${prefs.default_cases_dir}. `
    + 'You can pick any folder on this machine instead.',
    { okLabel: 'Choose a folder…', cancelLabel: 'Use the default' });
  if (pick) {
    openFolderBrowser(undefined, async (dir) => {
      try {
        const res = await post('/api/prefs', { cases_dir: dir });
        S.casesDir = res.cases_dir;
        toast(`Case files will be created in ${res.cases_dir}`, 6000);
      } catch (e) {
        toast('Could not set the folder: ' + e.message, 6000);
      }
      $('modal').hidden = true;
    }, () => { $('modal').hidden = true; });
  } else {
    // "Use the default" is still an answer — record it so we never nag.
    try {
      const res = await post('/api/prefs', { cases_dir: prefs.default_cases_dir });
      S.casesDir = res.cases_dir;
    } catch { /* next launch asks again — fine */ }
  }
}

/* Join a directory and a file name with the separator the directory
   itself uses. Paths here come from the server (the folder browser, the
   cases-dir preference) in the OS's own shape, so on Windows the directory
   carries backslashes — and a path shown as C:\\Cases/acme.db-winnow reads
   as broken to the analyst even though the OS would accept it. */
export function joinPath(dir, name) {
  const d = String(dir || '').replace(/[\\/]+$/, '');
  const sep = d.includes('\\') && !d.includes('/') ? '\\' : '/';
  return d ? `${d}${sep}${name}` : name;
}

export function openExistingCasePrompt(state = {}) {
  modal('Open existing case file', (b) => {
    const pathInput = fieldInput(state.path || '');
    pathInput.placeholder = 'Path to a .db-winnow case file';
    pathInput.style.fontFamily = 'var(--mono)';
    // Browse… is the same server-disk picker the new-case dialog and
    // "Add from this machine…" use, in file mode — typing a full path is
    // fine when you know it, but a case file on an evidence share usually
    // gets found, not remembered.
    const browseBtn = el('button', 'btn ghost', 'Browse…');
    browseBtn.onclick = () => {
      const snapshot = { path: pathInput.value };
      openFolderBrowser(S.lastBrowsePath || S.casesDir || undefined, (sel) => {
        const f = (sel.files || [])[0];
        openExistingCasePrompt({ path: f ? f.path : snapshot.path });
      }, () => openExistingCasePrompt(snapshot), { mode: 'files' });
    };
    const row = el('div', 'row-actions');
    row.append(pathInput, browseBtn);
    b.append(el('label', 'field-label', 'Case file'), row);
    b.append(el('p', 'fb-help', 'Registers the case on this machine\u2019s list and opens it.'));

    const actions = el('div', 'row-actions');
    const openBtn = el('button', 'btn primary', 'Open');
    openBtn.onclick = oneAtATime(openBtn, async () => {
      const trimmed = pathInput.value.trim();
      if (!trimmed) { toast('Enter or browse to a case file'); return; }
      const name = trimmed.split(/[\\/]/).pop().replace(/\.db-winnow$|\.db$/i, '');
      try {
        // must_exist: a path with nothing at it is refused, not created —
        // creating a case is + New case's job.
        await post('/api/cases', { path: trimmed, name, group: '', notes: '', must_exist: true });
      } catch (e) {
        toast('Could not open case: ' + e.message, 6000);
        return;
      }
      $('modal').hidden = true;
      await openCase(trimmed);
    });
    const cancel = el('button', 'btn ghost', 'Cancel');
    cancel.onclick = () => { $('modal').hidden = true; };
    actions.append(openBtn, cancel);
    b.append(actions);
    pathInput.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); openBtn.click(); } };
    setTimeout(() => pathInput.focus(), 0);
  });
}

export function openEditCaseModal(c) {
  modal('Edit case', (b) => {
    const nameInput = fieldInput(c.name);
    const nameRow = el('div', 'row-actions');
    nameRow.append(nameInput);
    b.append(el('label', 'field-label', 'Name'), nameRow);

    const groupInput = fieldInput(c.group || '');
    const groupRow = el('div', 'row-actions');
    groupRow.append(groupCombo(groupInput));
    b.append(el('label', 'field-label', 'Group'), groupRow);

    const notesArea = el('textarea');
    notesArea.rows = 4;
    notesArea.value = c.notes || '';
    notesArea.placeholder = 'Notes about this case…';
    notesArea.style.width = '100%';
    b.append(el('label', 'field-label', 'Notes'), notesArea);

    b.append(el('div', 'note-status', c.path));

    const actions = el('div', 'row-actions');
    const save = el('button', 'btn primary', 'Save');
    save.onclick = async () => {
      try {
        await api(`/api/cases/${c.id}`, {
          method: 'PUT', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: nameInput.value.trim() || c.name, group: groupInput.value.trim(), notes: notesArea.value }),
        });
      } catch (e) {
        toast('Could not save: ' + e.message, 6000);
        return;
      }
      $('modal').hidden = true;
      refreshCases();
    };
    const cancel = el('button', 'btn ghost', 'Cancel');
    cancel.onclick = () => { $('modal').hidden = true; };
    actions.append(save, cancel);
    b.append(actions);
  });
}

export async function removeCaseFromList(c) {
  if (!(await confirmDialog(`Remove "${c.name}" from this list? The case file itself is left untouched on disk.`, { danger: true, okLabel: 'Remove' }))) return;
  // `path` says which case this list meant — see deleteCaseFile.
  try {
    await api(`/api/cases/${c.id}?path=${encodeURIComponent(c.path)}`, { method: 'DELETE' });
  } catch (e) {
    toast('Could not remove: ' + e.message, 6000);
  }
  refreshCases();
}

export async function deleteCaseFile(c) {
  // Coming back to this list leaves the case open on the server, so the
  // case just left is usually the one being deleted here, and the server
  // closes it first. Said, along with the other windows that would lose
  // it — the way Shut down names them.
  let closing = '';
  if (c.open) {
    closing = '\n\nWinnow still has this case open (the case list doesn\u2019t close it), so it is closed first.';
    const others = await otherWindows();
    if (others > 0) {
      closing += `\n\n\u26a0 ${others} other Winnow window${others === 1 ? ' is' : 's are'} open on this server. `
        + 'Any showing this case will stop working.';
    }
  }
  if (!(await confirmDialog(
    `Permanently delete the case file for "${c.name}"?\n\n${c.path}\n\nThis cannot be undone — all tags, notes and imported data in it will be lost.${closing}`,
    { danger: true, okLabel: 'Delete permanently' },
  ))) return;
  // The path as well as the id: this list can be older than the registry
  // (another window forgot this case and registered a new one), and the
  // server refuses rather than delete whichever file the id names now.
  // switchCase: deleting the open case closes it, and the answer's
  // case_token (none) is what this page carries from here on.
  try {
    await switchCase(() => api(`/api/cases/${c.id}?delete_file=true&path=${encodeURIComponent(c.path)}`,
                                { method: 'DELETE' }));
  } catch (e) {
    toast('Could not delete: ' + e.message, 6000);
    // Not always a no-op: a path that is not a case file is still taken
    // off the list (the message says so), so the list is re-read either way.
    refreshCases();
    return;
  }
  refreshCases();
}

/* Home-screen drag-and-drop import. Dropping files on a case row imports
   into THAT case; dropping on the home screen but not on any case makes a
   fresh quick-look (temp) case. Both open the target and hand the files to
   the normal import modal — so the analyst still configures/reviews before
   ingest, exactly like an in-app drop. */
const isFileDrag = (e) => dragHas(e, 'Files');

async function importDroppedFiles(files, casePath) {
  try {
    const path = casePath || (await post('/api/case/quicklook/new', {})).path;
    await openCase(path);        // switches to the app and opens the case
    await queueFiles(files);     // the dialog lists what is queued when it opens
    openImportModal();
  } catch (e) { toast('Could not start the import: ' + e.message, 6000); }
}

/* Quick look at files…: the drop-on-the-home-screen gesture as a button,
   since nothing on screen said that gesture existed. A quick look with an
   empty queue, so the import dialog's own Add buttons pick the files. */
export async function startQuickLook() {
  let path;
  try { path = (await post('/api/case/quicklook/new', {})).path; }
  catch (e) { toast('Could not start a quick look: ' + e.message, 6000); return; }
  await openCase(path);
  openImportModal();
}

export const HOME_STALE_MS = 30 * 24 * 60 * 60 * 1000;   // 30 days

export function isStaleCase(c) {
  // Never-opened cases (just created, or from before last_opened existed)
  // aren't "stale" — they need attention, not hiding.
  if (!c.last_opened) return false;
  const t = Date.parse(c.last_opened);
  return !Number.isNaN(t) && (Date.now() - t) > HOME_STALE_MS;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const dayStart = (t) => { const d = new Date(t); return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime(); };

/* When a case was last opened, the way an analyst says it: "37 min ago",
   "yesterday", "3 days ago", then the date. The registry keeps local
   wall-clock time without a zone (workspace._now), which Date.parse reads
   as local too, so the two agree. Days are counted between calendar days,
   not in 24-hour steps: a case opened at 23:50 was opened "yesterday" at
   00:10. `now` is a parameter for the tests. */
export function openedAgo(iso, now = Date.now()) {
  if (!iso) return 'never';
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return '';
  const ms = Math.max(0, now - t);
  if (ms < 60e3) return 'just now';
  const days = Math.round((dayStart(now) - dayStart(t)) / 86400e3);
  if (days === 0) return ms < 3600e3 ? `${Math.floor(ms / 60e3)} min ago` : `${Math.floor(ms / 3600e3)} h ago`;
  if (days === 1) return 'yesterday';
  if (days < 7) return `${days} days ago`;
  if (days < 28) { const w = Math.round(days / 7); return `${w} week${w === 1 ? '' : 's'} ago`; }
  const d = new Date(t);
  if (d.getFullYear() === new Date(now).getFullYear()) return `${MONTHS[d.getMonth()]} ${d.getDate()}`;
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

const plural = (n, one, many = `${one}s`) => `${(n || 0).toLocaleString()} ${n === 1 ? one : many}`;
const latestOpened = (cases) => cases.map((c) => c.last_opened).filter(Boolean).sort().pop() || null;

/* A case's ⋯ menu, and its right-click menu: the four buttons every row
   used to carry, plus the path the row no longer shows. Open and Delete
   are greyed out for a case whose file is gone; Edit and Remove from list
   are how that one gets fixed or forgotten. */
export function caseMenuItems(c) {
  const gone = c.exists === false;
  return [
    { label: 'Open', onclick: () => openCase(c.path), disabled: gone },
    { label: 'Edit name, group and notes…', onclick: () => openEditCaseModal(c) },
    { label: 'Copy case file path', title: c.path,
      onclick: () => writeClipboardText(Promise.resolve(c.path), 'Copied the case file’s path') },
    '-',
    { label: 'Remove from list…', title: 'Forget this case on this machine — the file is left on disk',
      onclick: () => removeCaseFromList(c) },
    { label: 'Delete case file…', title: gone ? 'The file is already gone' : 'Permanently delete the case file from disk',
      onclick: () => deleteCaseFile(c), disabled: gone },
  ];
}

/* One case in the list: its name with its group and notes beside it, the
   Tables manager's number columns (a dim dash for none, tagged rows in the
   accent), when it was last opened, and the ⋯. The whole row opens the
   case, as the old card did; the name is a button so the keyboard can
   reach it, and its click is the row's. The path is in the name's
   tooltip and the ⋯ menu: shown in the row it was most of the line, and
   pushed the counts and the "opened" time out of sight. */
export function renderCaseRow(c, { showGroup = true } = {}) {
  const gone = c.exists === false;
  const r = el('div', 'home-row' + (gone ? ' missing' : ''));
  r.dataset.id = String(c.id);
  const cell = el('span', 'home-name-cell');
  const name = el('button', 'home-name', (gone ? '⚠ ' : '') + c.name);
  name.type = 'button';
  name.title = gone ? `${c.path}\nThe case file isn’t at this path any more` : `${c.path}\nClick to open`;
  name.disabled = gone;
  cell.append(name);
  if (showGroup && c.group) cell.append(el('span', 'home-group-chip', c.group));
  if (gone) cell.append(el('span', 'home-sub warn', 'file not found'));
  else if (c.error) cell.append(el('span', 'home-sub warn', c.error));
  else if (c.notes) {
    const notes = el('span', 'home-sub', c.notes);
    notes.title = c.notes;
    cell.append(notes);
  }
  r.append(cell);
  const num = (n, cls) => el('span', 'tables-num ' + cls + (n ? ' some' : ''), gone || c.error ? '' : (n ? n.toLocaleString() : '—'));
  r.append(num(c.source_count, 'home-tables'), num(c.row_count, 'tables-rows'), num(c.tagged_row_count, 'tables-tagged'));
  const opened = el('span', 'home-opened' + (c.last_opened ? '' : ' never'), openedAgo(c.last_opened));
  if (c.last_opened) opened.title = c.last_opened.replace('T', ' ');
  r.append(opened);
  const more = el('button', 'btn ghost row-more tables-more', '⋯');
  more.type = 'button';
  more.title = 'Open, edit, copy the path, remove';
  more.setAttribute('aria-label', `Actions for ${c.name}`);
  more.setAttribute('aria-haspopup', 'menu');
  more.onclick = () => dropdownMenu(more, caseMenuItems(c));
  r.append(more);
  if (!gone) {
    r.onclick = (e) => { if (!more.contains(e.target)) openCase(c.path); };
    r.addEventListener('dragover', (e) => {
      if (!isFileDrag(e)) return;
      e.preventDefault(); e.stopPropagation();
      r.classList.add('home-case-drop');
    });
    r.addEventListener('dragleave', () => r.classList.remove('home-case-drop'));
    r.addEventListener('drop', (e) => {
      if (!isFileDrag(e)) return;
      e.preventDefault(); e.stopPropagation();   // don't let the home-area handler also fire
      r.classList.remove('home-case-drop');
      const files = [...e.dataTransfer.files];
      if (files.length) importDroppedFiles(files, c.path);
    });
  }
  r.addEventListener('contextmenu', (e) => { e.preventDefault(); contextMenu(e, caseMenuItems(c)); });
  return r;
}

/* The side list: Recent and All cases, then one entry per group, newest
   work first, and the cases in none. Rebuilt on every renderHome, so a
   group that was renamed away is simply not there next time. */
export function homeSections(cases) {
  const recent = cases.filter((c) => !isStaleCase(c));
  const missing = cases.filter((c) => c.exists === false).length;
  const groups = new Map();
  for (const c of cases) if (c.group) (groups.get(c.group) || groups.set(c.group, []).get(c.group)).push(c);
  const loose = cases.filter((c) => !c.group);
  const byLatest = [...groups].sort((a, b) => (latestOpened(b[1]) || '').localeCompare(latestOpened(a[1]) || '')
    || a[0].localeCompare(b[0]));
  return [
    { id: 'recent', group: 'Cases', title: 'Recent', cases: recent,
      hint: () => (recent.length ? `${recent.length.toLocaleString()} opened in the last 30 days` : 'None in the last 30 days') },
    { id: 'all', group: 'Cases', title: 'All cases', cases, byGroup: true,
      hint: () => cases.length.toLocaleString() + (missing ? ` · ${plural(missing, 'file')} missing` : '') },
    ...byLatest.map(([g, cs]) => ({
      id: 'group:' + g, group: 'Groups', title: g, cases: cs, labelCls: 'mono',
      hint: () => plural(cs.length, 'case') + (latestOpened(cs) ? ` · ${openedAgo(latestOpened(cs))}` : ''),
    })),
    ...(loose.length && groups.size ? [{ id: 'nogroup', group: 'Groups', title: 'No group', cases: loose, hint: () => plural(loose.length, 'case') }] : []),
  ];
}

export function sortCases(list, by) {
  if (by === 'name') return list.slice().sort((a, b) => a.name.localeCompare(b.name));
  // Most recently opened first; a case that's never been opened (no
  // last_opened) sorts after every case that has been.
  if (by === 'opened') return list.slice().sort((a, b) => (b.last_opened || '').localeCompare(a.last_opened || '') || a.name.localeCompare(b.name));
  return list.slice().sort((a, b) => ((b[by] || 0) - (a[by] || 0)) || a.name.localeCompare(b.name));
}

const caseMatches = (q) => (c) => !q || `${c.name}\n${c.group || ''}\n${c.notes || ''}`.toLowerCase().includes(q);

function caseGroupHead(label, cases, { code }) {
  const h = el('div', 'tables-group home-group' + (code ? ' code' : ''));
  h.append(el('span', 'tables-group-name', label));
  const rows = cases.reduce((n, c) => n + (c.row_count || 0), 0);
  const latest = latestOpened(cases);
  h.append(el('span', 'tables-group-meta',
    `${plural(cases.length, 'case')} · ${rows.toLocaleString()} rows` + (latest ? ` · opened ${openedAgo(latest)}` : '')));
  const folders = code ? groupFoldersOf(label) : [];
  if (folders.length) h.title = `${label}’s folder${folders.length > 1 ? 's' : ''}:\n${folders.map((f) => f.path).join('\n')}`;
  return h;
}

/* A group's own list opens with its folders: where + New case files the
   group's cases, and the folders pinned in the folder browser when
   importing into any of them. The first is where new cases start; it
   came from the group's first case, which is named beside it. More are
   added here, any one can be made the first, and any can be removed —
   nothing on disk changes, the group just stops using it. With none
   left, the next case filed in the group gives it one again. */
export function groupFolderStrip(group) {
  const strip = el('div', 'home-group-folder');
  strip.dataset.group = group;
  const folders = groupFoldersOf(group);
  const change = async (body, what) => {
    try {
      S.caseGroups = await post('/api/case_groups/folders', { group, ...body });
    } catch (e) {
      toast(`Could not ${what}: ${e.message}`, 6000);
      return false;
    }
    renderHome();
    return true;
  };

  const head = el('div', 'hgf-head');
  head.append(el('span', 'hgf-label', folders.length > 1 ? 'Group folders' : 'Group folder'));
  if (!folders.length) head.append(el('span', 'hgf-path hgf-none', `None — the next case filed in ${group} sets it`));
  const add = el('button', 'btn ghost mb-small hgf-add', 'Add folder…');
  add.type = 'button';
  add.title = `Another folder for ${group}, pinned when importing into any case in it`;
  add.onclick = () => openFolderBrowser((folders[0] && folders[0].path) || S.casesDir || S.defaultCasesDir || undefined,
    async (dir) => {
      if (!(await change({ add: dir }, 'add the folder'))) return;
      $('modal').hidden = true;
      toast(`Added ${dir} to ${group}`);
    }, () => { $('modal').hidden = true; }, { group: null, title: `Add a folder to ${group}` });
  head.append(add);
  strip.append(head);

  const many = folders.length > 1;
  folders.forEach((f, i) => {
    const row = el('div', 'hgf-row');
    row.dataset.path = f.path;
    // Shown from its end (rtl, as the folder browser's places are); the
    // marks keep the leading / at the front.
    const path = el('span', 'hgf-path mono', `\u200e${f.path}\u200e`);
    path.title = f.path;
    row.append(path, el('span', 'hgf-how', f.from_case ? `set by its first case, ${f.from_case.name}` : ''));
    if (many && i === 0) {
      const first = el('span', 'hgf-first', 'New cases start here');
      first.title = `+ New case files a case in ${group} here`;
      row.append(first);
    } else if (many) {
      const mk = el('button', 'btn ghost mb-small hgf-make-first', 'Start new cases here');
      mk.type = 'button';
      mk.title = `+ New case files a case in ${group} here from now on`;
      mk.onclick = () => change({ make_first: f.path }, 'move the folder');
      row.append(mk);
    }
    const rm = el('button', 'btn ghost mb-small hgf-remove', 'Remove');
    rm.type = 'button';
    rm.title = `${group} stops using this folder. Nothing on disk changes.`;
    rm.onclick = () => change({ remove: f.path }, 'remove the folder');
    row.append(rm);
    strip.append(row);
  });
  return strip;
}

/* A section's pane: the Tables manager's Every table, for cases. A filter
   over names, groups and notes on top; then the box that takes the room
   that is left and is the one thing that scrolls, with sortable column
   heads; then a line on what a row does. All cases lists each group under
   its own heading; the others are one list, where a row carries its group
   as a chip (a group's own section leaves it off: every row would say the
   same thing). */
function buildCasesPane(section, sections, frame) {
  return (pane) => {
    const top = el('div', 'tm-cols-top');
    const search = el('input', 'side-search home-filter');
    search.type = 'search';
    search.placeholder = 'Filter cases, groups and notes…';
    search.setAttribute('aria-label', 'Filter cases');
    search.value = S.homeSearch;
    const count = el('span', 'tm-cols-count');
    top.append(search, count);

    const box = el('div', 'side-preview tm-cols-box tables-box home-box');
    const head = el('div', 'tables-head home-list-head');
    const sortBtn = (key, label, cls, title) => {
      const b = el('button', 'tables-sort ' + cls, label);
      b.type = 'button';
      b.dataset.sort = key;
      b.title = title;
      b.onclick = () => { S.homeSort = key; paint(); };
      return b;
    };
    head.append(sortBtn('name', 'Case', 'tables-name-h', 'Sort by name'),
      sortBtn('source_count', 'Tables', 'tables-num', 'Most tables first'),
      sortBtn('row_count', 'Rows', 'tables-num', 'Most rows first'),
      sortBtn('tagged_row_count', 'Tagged', 'tables-num', 'Most tagged rows first'),
      sortBtn('opened', 'Opened', 'home-opened-h', 'Most recently opened first'), el('span'));
    const scroller = el('div', 'side-preview-rows');
    const list = el('div', 'tables-list home-list');
    scroller.append(list);
    const foot = el('div', 'side-preview-foot');
    foot.append(el('p', 'fb-help', 'Click a case to open it. Drop files on a case to import them into it, or anywhere else for a quick look.'));
    box.append(head, scroller, foot);
    if (section.id.startsWith('group:')) pane.append(groupFolderStrip(section.title));
    pane.append(top, box);

    function paint() {
      const q = S.homeSearch.trim().toLowerCase();
      const shown = section.cases.filter(caseMatches(q));
      count.textContent = q ? `${shown.length} of ${plural(section.cases.length, 'case')}` : plural(section.cases.length, 'case');
      for (const b of head.querySelectorAll('.tables-sort')) b.setAttribute('aria-pressed', String(b.dataset.sort === S.homeSort));
      const nodes = [];
      if (section.byGroup) {
        for (const s of sections) {
          if (!s.id.startsWith('group:') && s.id !== 'nogroup') continue;
          const mine = sortCases(s.cases.filter(caseMatches(q)), S.homeSort);
          if (!mine.length) continue;
          nodes.push(caseGroupHead(s.title, mine, { code: s.id !== 'nogroup' }));
          nodes.push(...mine.map((c) => renderCaseRow(c, { showGroup: false })));
        }
        // No groups at all: one plain list, no heading over it.
        if (!nodes.length) nodes.push(...sortCases(shown, S.homeSort).map((c) => renderCaseRow(c)));
      } else {
        nodes.push(...sortCases(shown, S.homeSort).map((c) => renderCaseRow(c, { showGroup: !section.id.startsWith('group:') })));
      }
      // A filter only looks inside the section it was typed in; when the
      // case it was typed for is in another one (an older case, from
      // Recent), say where, rather than "no match" over a case that exists.
      const elsewhere = q && section.id !== 'all' ? S.cases.filter(caseMatches(q)).length - shown.length : 0;
      if (!shown.length) {
        nodes.push(el('p', 'fb-help tables-empty', q ? `No case here matches “${S.homeSearch.trim()}”.`
          : section.id === 'recent' ? 'No case has been opened in the last 30 days — All cases has the rest.' : 'No cases here.'));
      }
      if (elsewhere > 0) {
        const more = el('button', 'btn ghost mb-small home-elsewhere', `${plural(elsewhere, 'more match', 'more matches')} in All cases`);
        more.type = 'button';
        more.onclick = () => { S.homeSection = 'all'; frame.show('all', { focus: false }); };
        nodes.push(more);
      }
      list.replaceChildren(...nodes);
    }
    search.oninput = () => { S.homeSearch = search.value; paint(); };
    search.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && search.value) { e.preventDefault(); e.stopPropagation(); search.value = ''; S.homeSearch = ''; paint(); }
      else if (e.key === 'ArrowDown') { const first = list.querySelector('.home-name:not(:disabled)'); if (first) { e.preventDefault(); first.focus(); } }
    });
    // Up/Down walk the case names, and Up from the first goes back to the
    // filter — the keyboard's way down a list it can't otherwise tab
    // through quickly. Enter on a name is its click, which opens the case.
    list.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
      const names = [...list.querySelectorAll('.home-name:not(:disabled)')];
      const at = names.indexOf(document.activeElement);
      if (at < 0) return;
      e.preventDefault();
      if (e.key === 'ArrowDown') { if (at < names.length - 1) names[at + 1].focus(); }
      else if (at > 0) names[at - 1].focus();
      else search.focus();
    });
    paint();
    return { update: paint };
  };
}

/* The home screen: the wordmark, then one card in the Tables manager's
   frame — the case list's sections down a side list, the chosen section
   on the right, and along the foot the ways a case starts, with + New
   case as the main action. Settings and Shut down sit by the wordmark:
   they are about this Winnow, not about any case. The card takes the
   window's height and the list inside it scrolls, so the page itself
   never does (until the window is too short for the card's floor). */
export function renderHome() {
  const home = $('home');
  home.replaceChildren();
  const inner = el('div', 'home-inner');

  const head = el('div', 'home-head');
  // The wordmark, not the word: the same dot field the launch animation
  // settles into, in the accent colour. Redrawn on open rather than cached
  // because the accent follows the skin, and a stale canvas would be the
  // one element that ignored a theme change.
  const brand = el('div', 'home-brand');
  const mark = el('canvas', 'home-brand-mark');
  brand.append(mark);
  head.append(brand);
  drawWordmark(mark, {
    color: getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() || '#cfa057',
  });
  head.append(el('div', 'home-head-spacer'));
  // Settings is reachable from here, not only from inside a case. Theme,
  // keybindings, default tags for new cases and the update check are all
  // things you might want to change BEFORE opening anything — and the gear
  // that used to be the only way in lives on the app bar, which the home
  // screen doesn't have.
  const setBtn = el('button', 'btn ghost', '⚙ Settings');
  setBtn.title = 'Appearance, keyboard shortcuts, default tags, plugins, updates';
  setBtn.onclick = openSettings;
  const offBtn = el('button', 'btn ghost', '⏻ Shut down');
  offBtn.title = 'Stop the Winnow server — cases stay saved on disk';
  offBtn.onclick = shutdownWinnow;
  head.append(setBtn, offBtn);
  inner.append(head);

  const card = el('div', 'home-card');
  inner.append(card);
  home.append(inner);

  if (!S.cases.length) {
    const empty = el('div', 'home-empty');
    empty.append(el('div', 'home-empty-title', 'No cases yet'),
      el('p', 'fb-help', '+ New case starts one. Open existing case file… adds one someone gave you. '
        + 'Files dropped here open in a quick look, which is kept only if you save it.'));
    card.append(empty);
  } else {
    const sections = homeSections(S.cases);
    const frame = sectionPanes({ sections, label: 'Case list sections', cls: 'home-panes', paneCls: 'home-pane' });
    for (const s of sections) s.build = buildCasesPane(s, sections, frame);
    card.append(frame.panes);
    // The section an analyst was on comes back with the list (a refresh
    // after Remove from list, or coming back from a case). Recent with
    // nothing in it opens on All cases instead of on an empty pane.
    let start = sections.find((s) => s.id === S.homeSection) || sections[0];
    if (start.id === 'recent' && !start.cases.length) start = sections[1];
    frame.show(start.id);
    frame.panes.querySelector('.side-rail-list').addEventListener('click', () => { S.homeSection = frame.current(); });
    frame.panes.querySelector('.side-rail-list').addEventListener('keydown', () => { S.homeSection = frame.current(); });
  }

  const foot = el('div', 'home-foot');
  const openBtn = el('button', 'btn ghost', 'Open existing case file…');
  openBtn.onclick = () => openExistingCasePrompt();
  const quick = el('button', 'btn ghost', 'Quick look at files…');
  quick.title = 'A scratch case that isn’t listed or kept until you save it — import, look, then keep it or discard it';
  quick.onclick = startQuickLook;
  const newBtn = el('button', 'btn primary', '+ New case');
  newBtn.onclick = () => openNewCaseModal();
  foot.append(openBtn, quick, el('span', 'home-foot-spacer'), newBtn);
  card.append(foot);
}

export async function refreshCases() {
  const [cases] = await Promise.all([api('/api/cases').catch(() => []), loadCaseGroups()]);
  S.cases = cases;
  renderHome();
}

/* Each case group's folders. A failed read leaves what was there: no
   folder is a working answer everywhere. */
export async function loadCaseGroups() {
  try { S.caseGroups = await api('/api/case_groups'); } catch { /* keep the last answer */ }
  return S.caseGroups;
}

/* A group's folders, first one first: [{path, added_at, from_case}], or
   [] for none (and for a group no case is in yet). */
export function groupFoldersOf(name) {
  const g = (name || '').trim();
  const rec = g && S.caseGroups.groups && S.caseGroups.groups[g];
  return (rec && rec.folders) || [];
}

// Whether a case is in the group already, folders or not.
const groupListed = (name) => !!(S.caseGroups.groups && S.caseGroups.groups[(name || '').trim()]);

/* Short names for a group's folders, for buttons: each folder's own name,
   or its last two parts where two of them share one. */
function folderLabels(paths) {
  const parts = (p) => String(p).replace(/[\\/]+$/, '').split(/[\\/]/);
  const leaf = (p) => parts(p).slice(-1)[0] || p;
  const seen = new Map();
  for (const p of paths) seen.set(leaf(p), (seen.get(leaf(p)) || 0) + 1);
  return paths.map((p) => (seen.get(leaf(p)) > 1 ? parts(p).slice(-2).join('/') : leaf(p)));
}

const sameDir = (a, b) => {
  const norm = (p) => String(p || '').replace(/[\\/]+$/, '').replace(/\\/g, '/');
  return !!a && !!b && norm(a) === norm(b);
};
const dirOf = (p) => String(p || '').replace(/[\\/][^\\/]*$/, '');

/* The quick-look banner and its three exits. Save promotes the temp case
   to a real one (the file moves out of quicklook/ and lands on the home
   screen); Add copies every table into a case picked from the registry
   via copy_sources_to; Discard deletes the temp case outright. */
export function paintTempBanner(on) {
  S.tempCase = !!on;   // the one flag the home-navigation guard reads
  $('tempBanner').hidden = !on;
}

/* The three ways out of a quick look, shared by the banner's buttons and
   the leave-guard dialog (openQuickLookExitDialog). Discard returns
   whether it actually happened, so the guard knows if navigation may
   proceed; Save and Add open dialogs of their own and say so through
   their callbacks instead. */

/* Save is + New case's own dialog (openNewCaseModal), so a quick look is
   filed with the same name, group, path and profile as any other case. It
   used to ask for a name only and always land in the cases folder. The
   folder offered is the one the quick look already sits in (the parent of
   quicklook/), so saving there is a rename; variables the quick look
   already holds fill in the profile's fields. `onSaved` runs once the
   case is saved (and any profile applied); `onCancel` on Cancel. */
export async function tempSaveAs({ onSaved, onCancel } = {}) {
  const [cur, vars] = await Promise.all([
    api('/api/case/current').catch(() => null),
    api('/api/case/variables').catch(() => []),
  ]);
  const parentOf = (p) => (p || '').replace(/[\\/][^\\/]*$/, '');
  openNewCaseModal({
    chosenDir: parentOf(parentOf(cur && cur.path)) || undefined,
    vars: Object.fromEntries(vars.filter((v) => v.value).map((v) => [v.name, v.value])),
    saveQuickLook: { onSaved, onCancel },
  });
}

/* Copy the quick look's tables into a saved case, in the home screen's
   frame: the case list's sections down the side (Recent, All cases, the
   groups), the cases on the right with the home screen's columns, and
   what is being copied over them as figures. A click picks a case — it
   used to be a "Copy into this case" button on every row, each path in
   full beside it — and the copy is the one main button on the foot,
   naming where it goes. */
export function tempCopyModal({ thenDiscard = false } = {}) {
  (async () => {
    let cases;
    // The registry marks a case whose file is gone `exists: false` — there
    // is no `missing` key, so filtering on one offered every case, and
    // picking a vanished one only failed after the copy was asked for.
    try { cases = (await api('/api/cases')).filter((c) => c.exists !== false); }
    catch (e) { toast(e.message, 5000); return; }
    if (!cases.length) { toast('No saved cases yet — use "Save as a case…" instead', 6000); return; }
    const tables = S.sources.filter((s) => s.id > 0 && !s.error);
    let chosen = null;
    let query = '';
    modal('Add these tables to a case', (b) => {
      const sections = homeSections(cases);
      const frame = sectionPanes({ sections: sections.map((s) => ({ ...s, build: buildPickPane(s) })),
        label: 'Case list sections', cls: 'list-panes copyto-panes', paneCls: 'list-pane copyto-pane' });

      function buildPickPane(section) {
        return (pane) => {
          const summary = el('div', 'mb-summary');
          const stats = el('div', 'mb-stats');
          const sum = (k) => tables.reduce((n, s) => n + (s[k] || 0), 0);
          stats.append(tableMenuStat(tables.length, tables.length === 1 ? 'table' : 'tables'), tableMenuStat(sum('row_count'), 'rows'),
            tableMenuStat(sum('tagged_row_count'), 'tagged'), tableMenuStat(sum('note_count'), 'notes'));
          summary.append(stats);
          const notes = el('ul', 'mb-notes');
          notes.append(el('li', 'mb-note', 'Every table here is copied into the case you pick, its tags and notes with it. '
            + (thenDiscard ? 'The quick look is discarded once the copy lands.' : 'The quick look stays as it is.')));
          const top = el('div', 'tm-cols-top');
          const search = el('input', 'side-search');
          search.type = 'search';
          search.placeholder = 'Filter cases, groups and notes…';
          search.setAttribute('aria-label', 'Filter cases');
          search.value = query;
          const count = el('span', 'tm-cols-count');
          top.append(search, count);
          const box = el('div', 'side-preview tm-cols-box tables-box home-box');
          const head = el('div', 'tables-head home-list-head');
          head.append(el('span', 'tables-name-h', 'Case'), el('span', 'tables-num', 'Tables'), el('span', 'tables-num', 'Rows'),
            el('span', 'tables-num', 'Tagged'), el('span', 'home-opened-h', 'Opened'), el('span'));
          const scroller = el('div', 'side-preview-rows');
          const list = el('div', 'tables-list home-list');
          list.setAttribute('role', 'listbox');
          list.setAttribute('aria-label', 'Cases');
          scroller.append(list);
          const foot = el('div', 'side-preview-foot');
          box.append(head, scroller, foot);
          pane.append(summary, notes, top, box);

          const row = (c, showGroup) => {
            const r = el('div', 'home-row copyto-row' + (chosen === c ? ' picked' : ''));
            r.dataset.id = String(c.id);
            r.setAttribute('role', 'option');
            r.setAttribute('aria-selected', String(chosen === c));
            const cell = el('span', 'home-name-cell');
            const name = el('button', 'home-name', c.name);
            name.type = 'button';
            name.dataset.role = 'name';
            name.title = c.path;
            cell.append(name);
            if (showGroup && c.group) cell.append(el('span', 'home-group-chip', c.group));
            if (c.notes) cell.append(el('span', 'home-sub', c.notes));
            const num = (n, cls) => el('span', 'tables-num ' + cls + (n ? ' some' : ''), n ? n.toLocaleString() : '—');
            const opened = el('span', 'home-opened' + (c.last_opened ? '' : ' never'), openedAgo(c.last_opened));
            r.append(cell, num(c.source_count, 'home-tables'), num(c.row_count, 'tables-rows'), num(c.tagged_row_count, 'tables-tagged'),
              opened, el('span', 'copyto-tick', chosen === c ? '✓' : ''));
            r.onclick = () => { chosen = c; paint(); syncCopy(); };
            r.ondblclick = () => { chosen = c; syncCopy(); copy.click(); };
            return r;
          };

          function paint() {
            const q = query.trim().toLowerCase();
            const shown = sortCases(section.cases.filter(caseMatches(q)), 'opened');
            count.textContent = q ? `${shown.length} of ${plural(section.cases.length, 'case')}` : plural(section.cases.length, 'case');
            const nodes = [];
            if (section.byGroup) {
              for (const s of sections) {
                if (!s.id.startsWith('group:') && s.id !== 'nogroup') continue;
                const mine = sortCases(s.cases.filter(caseMatches(q)), 'opened');
                if (!mine.length) continue;
                nodes.push(caseGroupHead(s.title, mine, { code: s.id !== 'nogroup' }), ...mine.map((c) => row(c, false)));
              }
              if (!nodes.length) nodes.push(...shown.map((c) => row(c, true)));
            } else nodes.push(...shown.map((c) => row(c, !section.id.startsWith('group:'))));
            if (!shown.length) nodes.push(el('p', 'fb-help tables-empty', q ? `No case here matches “${query.trim()}”.` : 'No cases here.'));
            keepingFocus(list, () => list.replaceChildren(...nodes));
            foot.replaceChildren(el('p', 'fb-help', chosen ? `Into ${chosen.path}` : 'Click the case to copy into.'));
          }
          search.oninput = () => { query = search.value; paint(); };
          search.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && search.value) { e.preventDefault(); e.stopPropagation(); search.value = ''; query = ''; paint(); }
          });
          paint();
          return { update: paint };
        };
      }
      b.append(frame.panes);

      const foot = el('div', 'table-menu-foot table-menu-strip');
      const cancel = el('button', 'btn ghost table-menu-close', 'Cancel');
      cancel.onclick = () => { $('modal').hidden = true; };
      const copy = el('button', 'btn primary');
      const syncCopy = () => {
        copy.disabled = !chosen || !tables.length;
        copy.textContent = chosen ? `Copy ${plural(tables.length, 'table')} into ${chosen.name}` : `Copy ${plural(tables.length, 'table')}`;
      };
      copy.onclick = oneAtATime(copy, async () => {
        if (!chosen) return;
        if (!tables.length) { toast('Nothing here to copy yet'); return; }
        setBusy(true);
        let res;
        try { res = await post('/api/case/copy_sources', { target_path: chosen.path, source_ids: tables.map((s) => s.id) }); }
        catch (e) { toast(e.message, 8000); return; }
        finally { setBusy(false); }
        $('modal').hidden = true;
        toast(`Copied ${res.copied.length} table${res.copied.length === 1 ? '' : 's'} into "${chosen.name}"`, 8000);
        if (thenDiscard) await tempDiscard({ confirm: false });
      });
      foot.append(cancel, copy);
      b.append(foot);
      syncCopy();
      frame.show(sections[0].cases.length ? sections[0].id : 'all');
    }, { wide: 'x', tall: true, focus: (b) => b.querySelector('.copyto-pane .side-search') });
  })();
}

export async function tempDiscard({ confirm = true } = {}) {
  if (confirm && !(await confirmDialog(
    'Discard this quick look?\n\nIts tables, tags and notes are deleted. '
    + 'Anything you copied into a real case stays there.',
    { danger: true, okLabel: 'Discard' }))) return false;
  try { await switchCase(() => post('/api/case/discard', {})); }
  catch (e) { toast(e.message, 6000); return false; }
  paintTempBanner(false);
  showHome();
  await refreshCases();
  return true;
}

/* A quick look is deliberately OFF the case registry, so the home screen
   has no way back to it — navigating there mid-quick-look stranded the
   case (reported). The brand button now asks for one of the three real
   exits first; "Stay" is always available. */
export function openQuickLookExitDialog() {
  modal("This quick look isn't saved", (b) => {
    b.append(el('p', null,
      'Quick looks never appear in the case list, so there is no way back to this one '
      + 'from the home screen. Choose what happens to it first:'));
    const acts = el('div', 'row-actions');
    const save = el('button', 'btn primary', 'Save as a case…');
    // The save dialog replaces this one; Cancel there comes back here.
    save.onclick = () => tempSaveAs({
      onSaved: async () => { showHome(); await refreshCases(); },
      onCancel: openQuickLookExitDialog,
    });
    const copy = el('button', 'btn ghost', 'Add to an existing case…');
    copy.onclick = () => tempCopyModal({ thenDiscard: true });
    const discard = el('button', 'btn ghost danger', 'Discard');
    discard.onclick = () => tempDiscard();
    const stay = el('button', 'btn ghost', 'Stay here');
    stay.onclick = () => { $('modal').hidden = true; };
    acts.append(save, copy, discard, stay);
    b.append(acts);
  });
}

function wireTempBanner() {
  $('tempSaveBtn').onclick = () => tempSaveAs();
  $('tempCopyBtn').onclick = () => tempCopyModal();
  $('tempDiscardBtn').onclick = () => tempDiscard();
}

export async function boot() {
  await Promise.all([loadSavedFilters(), loadHeaderNicknames(), loadTimelineTemplates(),
                     loadPlugins(), loadAppSettings()]);
  // The machine's saved look wins over this origin's cache (a quick-look
  // window on a free port is a different origin — see saveAppearance).
  syncAppearanceFromServer();
  const cur = await api('/api/case/current').catch(() => ({ open: false }));
  setCaseToken(cur.case_token);   // what every request from here on says it is about
  S.collapsedFolders = loadCollapsedFolders();
  if (cur.open) {
    setBrandLabel(cur.temp ? 'Quick look' : cur.name);
    paintTempBanner(!!cur.temp);
    showApp();
    await loadCaseSettings();
    await loadCaseTags();   // same reason as openCase: an empty case opens no table
    // A pop-out shows one page and opens no table; the main window runs the
    // jobs poll for both (popout.js).
    if (inPopout()) { await enterPopout(cur); return; }
    await loadSources();
    startJobsPoll(); // an import (or index build) from before a reload shows back up
  } else if (inPopout()) {
    popoutWithoutCase();
  } else {
    showHome();
    await refreshCases();
  }
}

/* DOM wiring for this module, called once by main.js. Handlers can't
   fire during load, so the order these run in doesn't matter — the
   startup steps that DO depend on order live in main.js instead. */
export function wireHome() {
wireTempBanner();
$('btnHome').onclick = () => {
  if (S.tempCase) { openQuickLookExitDialog(); return; }
  showHome(); refreshCases();
};
// Drop files anywhere on the home screen that ISN'T a case row → a fresh
// quick-look case. Case rows stopPropagation on their own drop (above), so
// this only fires for the "no particular case" gesture.
const home = $('home');
home.addEventListener('dragover', (e) => {
  if (!isFileDrag(e)) return;
  e.preventDefault();
  home.classList.add('home-drop');
});
home.addEventListener('dragleave', (e) => { if (e.target === home) home.classList.remove('home-drop'); });
home.addEventListener('drop', (e) => {
  if (!isFileDrag(e)) return;
  e.preventDefault(); e.stopPropagation();
  home.classList.remove('home-drop');
  const files = [...e.dataTransfer.files];
  if (files.length) importDroppedFiles(files, null);   // null → new quick-look case
});
}

/* S — the one mutable store the whole app reads — plus the row-selection
helpers that are the only sanctioned way to touch S.selection/S.selectAll.

   Split out of the former single static/app.js — see CLAUDE.md. */
import { nameMap } from './core.js';
import { rowAt } from './grid.js';
import { groupCoordAt } from './grouping.js';

/* A filter tree's root must be a group for every consumer here — the
   builder renders root.children, currentSpec gates on children.length —
   but payloads from elsewhere (seeded defaults, imports) can legally be a
   bare condition. Wrap those; leave groups and raw-SQL roots alone. Every
   boundary that accepts a tree from outside runs it through this, which is
   what keeps the three consumers from disagreeing about whether a filter
   is active (the bug where a ★ filter showed as applied but filtered
   nothing).  */
export function normalizeTree(tree) {
  if (tree && tree.type === 'cond') return { type: 'group', op: 'AND', children: [tree] };
  return tree || { type: 'group', op: 'AND', children: [] };
}

export const S = {
  sources: [],
  sourceId: null,
  columns: [],          // [{name, type}] plus, for analyst-added derived columns, {derived, derived_from, derived_op, derived_status, derived_id, parse_failures}
  appSettings: {},      // system-wide prefs (workspace/app_settings.json) — currently default_ts_format
  caseSettings: {},     // this case's own overrides (case_settings table) — currently ts_format
  layout: nameMap(),    // name -> {w, hidden, pinned, tsFormat, durFormat, valuePicker} — keyed by column name, so always a nameMap (core.js)
  order: [],            // column names in display order
  valueFilterMode: 'auto', // 'auto' (on under VALUE_FILTER_AUTO_MAX rows) | 'on' | 'off' — this table's value-picker default, per-column overrides live in S.layout
  hideEmptyRows: false, // the table menu's "Hide empty rows" — a per-table view preference, saved in the layout like valueFilterMode
  hideDuplicateRows: false, // "Hide duplicate rows" — one row per set matching in every visible column; per table, in the layout like hideEmptyRows
  filters: nameMap(),   // name -> raw filter text — a nameMap too, for the same reason
  filterOpen: [],       // column names whose filter box is revealed under the filter bar — transient, per table, never persisted
  sort: [],             // [{column, dir}]
  search: '',
  searchMode: 'contains', // 'contains' | 'regex' | 'advanced'
  searchTerms: [],        // advanced mode: [{term, connector: 'AND'|'OR', exclude: bool}]
  advCollapsed: null,     // advanced bar: null = auto (collapse past a handful of terms), true/false = pinned by the ▸/▴ controls
  filterTree: { type: 'group', op: 'AND', children: [] }, // guided filter builder
  tagFilter: [],        // tag ids, or ['__any__'] / ['__none__']
  view: null,           // {view_id, row_count}
  jumpTs: { value: '', column: null }, // "jump to timestamp" target — deliberately NOT reset by openSource, so the same moment is reachable in every table
  lastGroupBy: null,     // {cols, sort, dir} — what toggleGrouping restores
  pages: new Map(),      // page index -> rows; capped, see MAX_CACHED_PAGES/trimPageCache
  pending: new Map(),    // page index -> in-flight fetch promise, so concurrent callers share one request
  pageGen: 0,            // bumped by clearPageCache() so an in-flight fetch issued before it can't repopulate stale rows
  tags: [],
  tagCounts: {},          // tag id -> tagged rows *in the current view* — what the ribbon shows
  tagCountsAll: {},       // tag id -> tagged rows in the whole table, for the "of N" half of the tooltip
  cursor: -1,           // position in view
  /* Row selection is a flag plus a Set, never a materialized list of every
     selected position — see the sel* helpers below for the full contract.
     selectAll=false: `selection` holds the selected positions.
     selectAll=true:  every position in the view is selected EXCEPT the ones
                      in `selection`. */
  selectAll: false,
  selection: new Set(),
  anchor: -1,
  selHidden: 0,          // picked rows that the current view no longer shows (filtered/sorted out) — see view.js remap
  selUndo: [],           // snapshots of {selectAll, selection, viewId} before each selection gesture, for the chip's Undo
  selVersion: 0,         // bumped by every sel* mutation — memo key for selRanges()
  rowsByPos: new Map(),
  reqId: 0,
  viewCache: new Map(), // source_id -> { key, view_id, row_count, elapsed_ms }
  cellAnchor: null,      // {pos, col} — the FIXED corner: drag start, or the cell a
                         //   Shift+Arrow run extends from. col indexes visibleCols()
  cellFocus: null,       // {pos, col, name} — the ACTIVE cell: the moving corner, where
                         //   the next arrow steps from, and the one drawn with a ring.
                         //   `name` is the column, carried because `col` is an index into
                         //   a list that hiding or reordering a column rewrites — see
                         //   renderHead, which puts the cell back by name or not at all
  cellRange: null,       // {r0, c0, r1, c1} normalized — separate from row S.selection
  cellRangeExplicit: false, // did the analyst ASK for this rectangle (a click, a drag,
                         //   a Shift+Arrow) or is it just where the cell cursor is
                         //   standing after a plain arrow? Only copy cares — see
                         //   handleCopyShortcut
  importQueue: [],       // [{file, kind: 'csv'|'json', configured, ...kind-specific settings}] — Import modal's file queue
  importFolderId: null,  // the table folder the Import window files the queue in (null: the top level) — reset by each import
  pathListText: '',      // Paste a list of paths: what is typed there and not added yet, kept while the dialog is closed
  groupByCols: [],         // ordered column names — [] for normal flat mode, nested grouping otherwise
  groupSort: 'count',      // 'count' | 'value' — how each level's groups are ordered
  groupSortDir: 'desc',    // 'asc' | 'desc' — direction within groupSort
  groups: [],              // flat array reflecting the currently-visible tree — see the group-by section below
  groupPrefix: [],         // prefix sums: virtual position where each group's header row starts
  groupTotalRows: 0,
  groupPages: new Map(),   // `${viewId}:${pageIndex}` -> rows array, for expanded leaf groups' data
  groupPending: new Map(),  // same key -> the in-flight fetch promise, so concurrent callers share one request
  groupPageGen: 0,         // bumped by clearGroupPageCache so an in-flight fetch can't repopulate stale rows
  savedFilters: [],        // cross-case cyclable filters, loaded from workspace/filters.json
  headerNicknames: [],     // [{id, col_names, nickname}] — friendly names for a header set
  timeRange: { enabled: false, column: null, start: '', end: '' }, // survives filter/preset/tab changes on purpose — see toggleTimeRange; tab changes only while timeframeAcrossTables is on
  timelineTemplates: [], // [{id, col_names, type_label, timestamp_column, body_columns}] — workspace/timeline_templates.json
  importProfiles: [],    // [{id, name, extensions, include_patterns, exclude_patterns, recursive}] — workspace/import_profiles.json
  plugins: [],           // loaded plugin records from GET /api/plugins — name/version/error, for the Plugins modal
  pluginFormats: [],     // plugin-registered ingest formats (extensions/patterns/options) — routes files to plugin parsers
  pluginTabs: [],        // plugin-registered pinned tabs [{id, plugin, plugin_fs, label, entry, gen}] — see showPluginTab
  // A session comparison pivoted into the grid: which rows differ and how,
  // so each carries a mark saying which session its tag came from.
  // {sourceId, left, right, rows: {rid: {tags: {left, right} | null, note: {left, right} | null}},
  //  what, n, prevTree}  — what/n caption the banner, prevTree is what Done lands on.
  // Cleared by Done, Clear filters, opening another case, removing the table.
  diffMarks: null,
  pluginDashboards: [],  // boards plugins offer (register_dashboard) — listed under Dashboards ▸ Library, added by ＋
  pluginRowActions: [],  // plugin-registered row-menu entries [{id, local_id, plugin, plugin_fs, label, description, max_rows}]
  pluginPanels: [],      // plugin-registered toolbar panels [{id, plugin, plugin_fs, label, entry, description, gen}] — see plugins.js
  pluginPagePanels: [],   // register_page_panel — the SQL/Notes side-column panels, same shape plus `page`
  pluginDirs: [],        // where the server loads plugins from — shown in the Plugins modal so "drop it where?" has an answer
  lastBrowsePath: null,  // last dir the "Add from this machine…" picker was in — session-only convenience, not persisted
  pluginsCaseOpen: false, // whether /api/plugins was answered with a case open — gates the per-case scope options in the plugins manager
  pluginApiVersion: null, // PLUGIN_API_VERSION this build provides — the manager shows it beside the version a plugin asks for
  sidebarFilter: '',      // substring filter typed into the sidebar's own search box
  dashboards: [],         // [{id, name, pos, widget_count}] named dashboards, from the case file (see dashboard.js)
  dashboardId: null,      // which named dashboard is currently showing
  folders: [],            // sidebar folder tree [{id, name, parent_id, pos}], from the case file (see sources.js)
  collapsedFolders: new Set(), // folder ids collapsed in the sidebar — a per-browser view pref (localStorage)
  timeline: {
    view: null, pages: new Map(), pending: new Set(), reqId: 0,
    tagsOff: new Set(), // tag ids the analyst switched OFF the timeline; every other tag is on (timelineTagIds), including one created after the case opened
    raw: new Set(),  // "<source_id>:<rid>" for rows showing the raw source row instead of their summary — see fillTimelineBody
    sel: null,       // the selected line {pos, source_id, rid, ts}, kept across rebuilds — see keepTimelinePlace
    sourcesOff: new Set(), // table ids switched OFF in the overview's Tables view, as tagsOff is for tags
    timeRange: { enabled: false, start: '', end: '' }, // the Timeline's own timeframe filter, both ends inclusive, start/end as 'YYYY-MM-DD HH:MM:SS' or '' — see openTimelineTimeRangeModal
    overview: null,  // the overview strip's bars for the current view — see loadTimelineOverview
    unfold: [],      // [[source_id, rid]]: the first rows of the folded runs opened to a line per row — see toggleTimelineFold
    context: null,   // {minutes, around, start, end}: the untagged rows around a finding that are on the Timeline too, or null — see setTimelineContext
  },
  savedFilterCursor: -1,   // index into filtersForCurrentSource(), for [ and ] cycling
  cases: [],               // home screen's case registry, from workspace/cases.json
  caseGroups: { groups: {} }, // each case group's folders, first one first: {name: {folders: [{path, added_at, from_case}]}} — GET /api/case_groups, see loadCaseGroups
  homeSearch: '',          // home screen's filter over case names, groups and notes, persisted across re-renders
  homeSection: 'recent',   // the home screen's side-list section: 'recent' | 'all' | 'group:<name>' | 'nogroup'
  homeSort: 'opened',      // the home screen's sort column: 'opened' | 'name' | 'source_count' | 'row_count' | 'tagged_row_count'
  activeTab: 'grid',       // 'grid' or a page tab's key ('sql' | 'timeline' | 'plugin:<id>') — which of #grid/#sqlview/#timelineview/.pluginview is up
  gridRepaintPending: false, // a background job (the watchlist scan's auto-tags) dropped the row caches while the grid was off screen (a page tab, or the home screen) — showGridTab consumes it on the way back and pays it (render, rail, regroup-by-tag) unless the caller is painting for itself
  tabOrder: [],            // source/merge ids, drag-reordered — ids not listed here sort after, in loadSources() order
  tempCase: false,         // the open case is a quick look — gates the home-navigation guard
  tabHistory: [],          // recently visited page tabs, mouse back/forward — see tabhistory.js
  tabHistoryPos: -1,
  pageTabPrefs: null,      // {order, closed, width} for the page-tab strip, from localStorage — set below, see loadPageTabPrefs
  dashboardLibrary: [],    // machine-wide saved boards [{id, name, widget_count}] — workspace/dashboards.json
  watchlistNewHits: 0,     // hits landed since the analyst last looked at the Watchlist tab — the tab pill
  caseVariables: [],       // the open case's variables [{name, value, description, required}] — Case settings → Variables
  sqlTabs: [],             // [{id, name, sql, pos}] from the case file's sql_tabs table (see showSqlTab)
  sqlTabId: null,          // which sql tab the editor/result pane is currently showing
  sqlResults: new Map(),   // sql tab id -> last {id, columns, rows (first page), total, elapsed_ms, stopped} | {error}, in memory only — the rows live on the server (sqlresults.py)
  sqlRuns: new Map(),      // sql tab id -> the op token of the run it is waiting on; a result whose token is not here any more is dropped (see runSql)
  searchAll: null,         // in-flight/finished Search-all job — see searchAllState(); survives closing the modal
  pendingViews: new Map(), // source_id -> a search-box build left to finish in the background — see view.js detach/applyPendingView
};

/* ------------------------------------------------------- row selection */

/* Nothing outside this block touches S.selection/S.selectAll directly.
   "Select all" on a 1.2M-row view used to mean literally
   `for (p = 0; p < row_count; p++) S.selection.add(p)` — a multi-million
   entry Set allocated to express "everything", which then had to be
   materialized again as an array by every consumer. Inverting the Set when
   the flag is on makes the common cases O(1) and, more importantly, makes
   "the whole view is selected" something the tagging path can *recognise*
   and hand to the server as one bulk operation rather than a list of rids
   it only has page-cached a few hundred of (see applyTag). */

/* How many addressable row positions the grid has right now — the view's
   rows in flat mode, the flattened group tree's rows (data rows *and* group
   headers) in grouped mode. Every bound on the shared position space goes
   through this rather than reaching for S.view.row_count, which is only
   half the answer once a grouping is on. */
/* Case settings → "Dashboard creator mode". Off by default: the "Add to
   dashboard" entries only appear in the header, row and Filters ▾ menus
   when the case has opted in, so the menus stay short for everyone who
   reads boards and never authors one. Stored as "1" (case_settings values
   are TEXT); absent is off. */
export const dashboardCreatorMode = () => !!(S.caseSettings && S.caseSettings.dashboard_creator === '1');

export const gridRowCount = () => (S.groupByCols.length ? S.groupTotalRows : S.view ? S.view.row_count : 0);

export const selViewRows = () => gridRowCount();

export function selCount() {
  return S.selectAll ? Math.max(0, selViewRows() - S.selection.size) : S.selection.size;
}

export const selHas = (pos) => (S.selectAll ? !S.selection.has(pos) : S.selection.has(pos));

export const selAdd = (pos) => { S.selectAll ? S.selection.delete(pos) : S.selection.add(pos); S.selVersion++; };

export const selRemove = (pos) => { S.selectAll ? S.selection.add(pos) : S.selection.delete(pos); S.selVersion++; };

export const selToggle = (pos) => { selHas(pos) ? selRemove(pos) : selAdd(pos); };

/* Replace the selection wholesale. The one door for it, so the version
   bump happens every time. */
export function selReplace(selectAll, selection) {
  S.selectAll = selectAll;
  S.selection = selection;
  S.selVersion++;
}

export function selClear() { selReplace(false, new Set()); }

export function selSetAll() { selReplace(true, new Set()); }

/* Every selection GESTURE snapshots first, so the chip's Undo (and a
   stray Escape) can be taken back. Bounded; the newest wins. Stamped with
   the view: positions from another view or table mean other rows, so an
   entry from a rebuilt or switched-away view is discarded, never applied. */
export function selSnapshot() {
  S.selUndo.push({ selectAll: S.selectAll, selection: new Set(S.selection), viewId: S.view ? S.view.view_id : null });
  if (S.selUndo.length > 30) S.selUndo.shift();
}
function pruneSelUndo() {
  const vid = S.view ? S.view.view_id : null;
  S.selUndo = S.selUndo.filter((s) => s.viewId === vid);
}
export function selUndoAvailable() { pruneSelUndo(); return S.selUndo.length > 0; }
export function selUndoLast() {
  pruneSelUndo();
  const s = S.selUndo.pop();
  if (!s) return false;
  selReplace(s.selectAll, s.selection);
  return true;
}

/* Add (on) or remove (!on) every real row between two positions, keeping
   whatever else is picked — the additive half of a Shift+click or a drag.
   selSetRange below is the replacing form the keyboard's own extend uses. */
export function selRangeApply(from, to, on = true) {
  const lo = Math.min(from, to), hi = Math.max(from, to);
  for (let p = lo; p <= hi; p++) {
    if (S.groupByCols.length && !groupCoordAt(p)) continue;
    on ? selAdd(p) : selRemove(p);
  }
}

/* The rows a cell range spans, as positions — group headings excluded,
   since a heading is not a row anything can tag or copy. The ONE answer
   to "which rows does the range mean" for the tag key, the row menu, the
   toolbar and copy, which used to compute it three ways. */
export function cellRangeRows() {
  if (!S.cellRange) return [];
  const out = [];
  for (let p = S.cellRange.r0; p <= S.cellRange.r1; p++) {
    if (S.groupByCols.length && !groupCoordAt(p)) continue;
    out.push(p);
  }
  return out;
}

/* How MANY rows the range spans, without building the list. The toolbar
   asks this on every paint, and Ctrl+Shift+Down makes the answer the
   whole view — materialising 200,000 positions per scroll frame to read
   `.length` off them is the difference between a smooth grid and a
   janky one. Ungrouped, the count is arithmetic; grouped, the headings
   have to be walked, and grouped views are bounded by what is expanded. */
export function cellRangeRowCount() {
  if (!S.cellRange) return 0;
  if (!S.groupByCols.length) return S.cellRange.r1 - S.cellRange.r0 + 1;
  return cellRangeRows().length;
}

/* Does every real row the range spans already carry a pick? Space over a
   multi-row rectangle needs ONE answer for the whole block — take the
   lot, or let the lot go — rather than flipping each row on its own,
   which on a half-picked range only swaps which half is picked.

   Asking is cheaper than answering: the first unpicked row settles it,
   so the ordinary case (a fresh rectangle over rows nobody has picked)
   stops at r0. Only an already-picked range walks to the end, and this
   runs on a keypress, never on a paint — which is why it may loop where
   cellRangeRowCount above may not.

   `any` is the all-headings guard: a range holding no real rows is not
   "all picked", it is nothing to pick, and the caller has to tell those
   apart. selHas rather than S.selection.has, so an inverted select-all
   selection answers for the rows it MEANS, not the rows it stores. */
export function cellRangeAllSelected() {
  if (!S.cellRange) return false;
  let any = false;
  for (let p = S.cellRange.r0; p <= S.cellRange.r1; p++) {
    if (S.groupByCols.length && !groupCoordAt(p)) continue;
    if (!selHas(p)) return false;
    any = true;
  }
  return any;
}

/* The three cell fields go together, always: a rectangle with no corners
   is unpaintable and an active cell with no rectangle is a highlight
   nothing can copy. Eleven places drop the cell selection — a rebuild, a
   table switch, Escape, Ctrl+A, the gutter, the select-all box, a group
   toggle, renderHead — and before this was one call they were eleven
   chances to clear two of the three. */
export function clearCellSelection() {
  S.cellRange = null;
  S.cellAnchor = null;
  S.cellFocus = null;
  S.cellRangeExplicit = false;
}

/* Contiguous runs among the picked rows — the chip's "N ranges". Memoised
   on selVersion: render() runs per scroll frame and this sorts the Set. */
let rangesMemo = { version: -1, ranges: 0 };
export function selRanges() {
  if (S.selectAll) return 1;
  if (rangesMemo.version === S.selVersion) return rangesMemo.ranges;
  const ps = [...S.selection].sort((a, b) => a - b);
  let n = 0;
  for (let i = 0; i < ps.length; i++) if (i === 0 || ps[i] !== ps[i - 1] + 1) n++;
  rangesMemo = { version: S.selVersion, ranges: n };
  return n;
}

export function selSetRange(from, to) {
  selReplace(false, new Set());
  const lo = Math.min(from, to), hi = Math.max(from, to);
  // Grouped mode's position space interleaves group-header rows with data
  // rows, and a header isn't a row anything can tag or copy. groupCoordAt
  // answers that from the tree alone (no page fetch), so a range drag over
  // three groups selects their rows and none of their headings — and
  // selCount() stays a count of real rows.
  for (let p = lo; p <= hi; p++) {
    if (S.groupByCols.length && !groupCoordAt(p)) continue;
    S.selection.add(p);
  }
  S.selVersion++;
}

/* The lowest selected position, without materializing the rest. */
export function selFirst() {
  if (!S.selectAll) return S.selection.size ? Math.min(...S.selection) : -1;
  for (let p = 0; p < selViewRows(); p++) if (!S.selection.has(p)) return p;
  return -1;
}

/* Materializes ascending. Only for paths that genuinely need every position
   (copy, and tagging an explicit subset), and those check selCount() first —
   the cheap answer to "how many" — rather than building this to measure it. */
export function selPositions() {
  if (!S.selectAll) return [...S.selection].sort((a, b) => a - b);
  const out = [];
  for (let p = 0, n = selViewRows(); p < n; p++) if (!S.selection.has(p)) out.push(p);
  return out;
}

/* Rewrites every selected position through `fn`, dropping the ones it maps
   to null. The one mutation that isn't add/remove/clear: grouped mode's
   positions are indices into a tree whose shape changes under expand and
   collapse, and the selection has to move with it (see
   shiftGroupPositions). Lives here so the "nothing outside this block
   touches S.selection" rule keeps holding. */
export function selRemap(fn) {
  const moved = new Set();
  for (const pos of S.selection) {
    const to = fn(pos);
    if (to !== null && to !== undefined) moved.add(to);
  }
  S.selection = moved;
}

/* Positions explicitly unchecked out of a select-all. Empty unless selectAll. */
export const selExcludedPositions = () => (S.selectAll ? [...S.selection] : []);

/* Those same rows as [source_id, rid] pairs, for the bulk tag endpoint —
   or null if any of them isn't in the page cache. They're rows the analyst
   unchecked on screen, so they're cached by construction, but silently
   dropping one would tag a row that was explicitly deselected; the caller
   fetches and retries rather than guessing. */
export function selExcludedPairs() {
  const pairs = [];
  for (const pos of S.selection) {
    const r = rowAt(pos);
    if (!r) return null;
    pairs.push([r.source_id ?? S.sourceId, r.rid]);
  }
  return pairs;
}

export function cellInRange(pos, ci) {
  if (!S.cellRange) return false;
  const { r0, r1, c0, c1 } = S.cellRange;
  return pos >= r0 && pos <= r1 && ci >= c0 && ci <= c1;
}

export const specKey = (spec) => JSON.stringify(spec);

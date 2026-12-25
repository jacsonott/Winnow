/* Sources and merges, the two tab strips, and the sidebar list of every table
in the case.

   Split out of the former single static/app.js — see CLAUDE.md. */
import { recordTabVisit } from './tabhistory.js';
import { findDefaultLayout, flushLayoutSave, placeUnorderedColumns, renderHead, saveLayout } from './columns.js';
import { syncColumnDock } from './columndock.js';
import { $, ROW_H, api, caseUrl, el, nameMap, newestOnly, pageCaseToken, post, toast } from './core.js';
import { derivedOps, renameColumnIn } from './derived.js';
import { hideDetailPane, syncRowOpenHint } from './detail.js';
import { currentSpec, renderAdvancedChips, setSearchMode, updateSearchHint } from './filters.js';
import { clearFilterHistory, dropFilterHistory, filterHistoryStates, syncFilterBaseline } from './filterundo.js';
import { clearPageCache, headH, rScroll, render, rowAt, syncSpacer } from './grid.js';
import { closeAllGroupViews, drawRail, dropGrouping, regroupAll, renderGroupStrip, setGrouping } from './grouping.js';
import { refreshHistogram } from './histogram.js';
import { shutdownWinnow } from './home.js';
import { openImportModal } from './importer.js';
import { keyLabel } from './keymap.js';
import { openMergeBuilder } from './merge.js';
import { showPluginTab } from './plugins.js';
import { checkPresets } from './savedfilters.js';
import { syncSearchExpansion } from './search.js';
import { openSessionManager } from './session.js';
import { showGridTab, showSqlTab, showTimelineTab } from './sql.js';
import { showNotesTab } from './notes.js';
import { startJobsPoll } from './jobs.js';
import { paintWatchlistBadge, refreshWatchlistBadge, showWatchlistTab, watchlistBadge } from './watchlist.js';
import { dashDrag, loadDashboards, renderDashboardsInto, showDashboard } from './dashboard.js';
import { openCaseSettings } from './settings.js';
import { openLog } from './errlog.js';
import { S, clearCellSelection, selClear, selCount, selFirst, specKey } from './state.js';
import { askTableList, compactCaseFile, countCell, keepingFocus, mergesUsing, openTablesManager, plural, removeRefusal, removeSource } from './tables.js';
import { loadTags, refreshTagCounts, renderTagRibbon } from './tags.js';
import { openTableMenu, tableMenuSeg, tableMenuStat, timeframeAcrossTables, updateFiltersButton, updateTimeRangeButton } from './timeframe.js';
import { confirmDialog, contextMenu, dropdownMenu, modal, promptDialog, sectionPanes } from './ui.js';
import { dropPendingSelection, pendingViewStatsText, rebuildView, supersedeBuild, syncNoRows, writeStatsLine } from './view.js';
import { inPopout, isPoppedOut, openPageTabMenu, popOut, sendToMain, showPopout } from './popout.js';

/* --------------------------------------------------------------- sources */

/* S.sources holds EVERY source/merge in the case (the merge builder, tag
   filter, etc. all need the full set) — the tab strip only renders the
   subset that's "open" (s.is_open), so a case with a dozen imported tables
   doesn't turn into a dozen permanent tabs. Closing a tab (below) just
   toggles that flag; the source/merge and its tags/notes are untouched.
   Errored merges are always shown regardless of is_open — they need
   attention (fix or remove), not a place to hide. */

/* The name a source shows everywhere: the analyst's nickname when one is
   set, else the imported file's name. s.name itself is never rewritten —
   it's the record of what was imported (session hash warnings, the Tables
   manager's identity column), where a nickname is presentation. Merges
   have no nickname field (their name is already analyst-chosen), so this
   falls through to name for them. */
export function sourceLabel(s) { return (s && (s.nickname || s.name)) || ''; }

/* The name the SQL pane's connection knows a source by — the same question
   as sourceLabel, asked of SQLite instead of a person. A merge has no
   src_N of its own (invariant #9), only the merge_<id> TEMP VIEW
   Store._pane_connection creates for it, and negative ids are how a merge
   is spelled everywhere else in the client. Three places were computing
   this inline; a fourth disagreeing about merges would emit `src_-3`,
   which is a syntax error rather than a wrong answer. */
export function paneTable(s) { return s.is_merge || s.id < 0 ? `merge_${-s.id}` : `src_${s.id}`; }

/* The glyph that prefixes a source's label wherever it is listed (tab
   strip, sidebar, Tables manager): ⛓ for a merge, ⊂ for a subset table
   saved out of another table's view or selection (sources.origin —
   see subset.js), nothing for an imported file. */
export function sourceGlyph(s) {
  if (!s) return '';
  if (s.is_merge) return '⛓ ';
  if (s.origin === 'subset') return '⊂ ';
  return '';
}

/* "Subset of <parent>" from origin_meta — the parent's name as it was
   when the subset was made, so it still reads right after the parent is
   removed. Ids are reused by SQLite, so the live table under
   parent_source_id only counts as the parent while its name still
   matches. `withCount` adds "(N of M rows)"; the Tables manager leaves it
   off because the row count follows on the same line. */
export function subsetParentLabel(s, { withCount = false } = {}) {
  const m = (s && s.origin_meta) || {};
  const parent = m.parent_name || 'another table';
  const live = S.sources.some((x) => x.id === m.parent_source_id && x.name === m.parent_name);
  const of = withCount && m.parent_row_count != null
    ? ` (${((s && s.row_count) || 0).toLocaleString()} of ${Number(m.parent_row_count).toLocaleString()} rows)` : '';
  return `Subset of ${parent}${of}${live ? '' : ' — parent since removed'}`;
}

/* The hover line for a subset: where it came from, its size against the
   parent's, and the rule an analyst might otherwise assume the other way
   — its tags and notes are its own (none were copied from the parent,
   none write back to it). */
export function subsetDescription(s) {
  return `${subsetParentLabel(s, { withCount: true })} · tags and notes on it are its own — none write back`;
}

/* The hover title for a nicknamed source — keeps the real file name one
   hover away wherever the nickname replaced it. */
/* The hover text for a table, wherever its name appears (tab strip,
   sidebar, Tables manager).

   It used to name the source file ONLY when a nickname was set, on the
   reasoning that the label already showed the file name otherwise — which
   left the common case (no nickname) with a tooltip that said nothing
   about the table at all. What an analyst actually wants on hover is
   which file on disk this is: names collide constantly across a triage
   set (four hosts' worth of `Amcache_UnassociatedFileEntries.csv`), and
   the label can't show a path without becoming unreadable. So: the
   nickname relationship when there is one, then the full path, then the
   import date. */
export function sourceTitle(s, suffix) {
  const parts = [];
  if (s) {
    if (s.is_merge) parts.push(`Merge of ${(s.members || []).length || 'several'} tables`);
    else if (s.nickname) parts.push(`${s.nickname} — from ${s.name}`);
    else parts.push(s.name);
    // A derived table has no file on disk; say where it came from instead.
    if (s.origin === 'subset') parts.push(subsetDescription(s));
    else if (s.origin === 'sql') parts.push('Saved from a SQL pane query');
    // An imported file's origin_meta, when it has one, says how its bytes
    // were read — evidence that was not UTF-8 should say so where it is.
    else if (!s.origin && s.origin_meta && s.origin_meta.encoding === 'cp1252') parts.push('Not UTF-8 — read as Windows-1252');
    else if (!s.origin && s.origin_meta && s.origin_meta.cp1252_bytes) {
      parts.push(`${Number(s.origin_meta.cp1252_bytes).toLocaleString()} bytes not valid UTF-8 — read as Windows-1252`);
    } else if (!s.origin && s.origin_meta && s.origin_meta.record_layout) {
      // Login records: which of the four layouts the bytes were read as.
      parts.push(`Login records — ${s.origin_meta.record_layout}`
        + (s.origin_meta.torn_bytes ? `; the last ${Number(s.origin_meta.torn_bytes).toLocaleString()} bytes were not a whole record and were left out` : ''));
    }
    if (s.path) parts.push(s.path);
    if (s.imported_at) parts.push(`Imported ${s.imported_at.replace('T', ' ')}`);
  }
  if (suffix) parts.push(suffix);
  return parts.join('\n');
}

/* Prompt-and-save for a source's nickname (a merge's name — merges have no
   separate file name to fall back to). Returns true when a change was
   saved, so callers know to re-render whatever list they came from. */
export async function editSourceNickname(s) {
  const msg = s.is_merge
    ? 'Rename this merge:'
    : `Nickname for "${s.name}" — shown in place of the file name everywhere. Leave empty to go back to the file name.`;
  const cur = s.is_merge ? s.name : (s.nickname || '');
  const v = await promptDialog(msg, cur, { okLabel: 'Save' });
  if (v === null) return false;
  try {
    await post(`/api/source/${s.id}/nickname`, { nickname: v });
  } catch (e) {
    toast('Could not save that: ' + e.message, 4000);
    return false;
  }
  await loadSources();
  // A Row as JSON column that names its table is recomputed under the new
  // name (Store._recompute_table_labels); the poll brings it into the grid.
  startJobsPoll();
  return true;
}

/* Open tabs sorted per S.tabOrder (drag-reordered by the user) — ids not
   yet in tabOrder (a newly opened table) sort after the ones that are, in
   whatever order loadSources()'s API responses returned them. */
export function openTabsSorted() {
  const openTabs = S.sources.filter((s) => s.error || s.is_open);
  return openTabs.slice().sort((a, b) => {
    const ia = S.tabOrder.indexOf(a.id), ib = S.tabOrder.indexOf(b.id);
    if (ia === -1 && ib === -1) return 0;
    if (ia === -1) return 1;
    if (ib === -1) return -1;
    return ia - ib;
  });
}

/* Shared by the tab strip's own ✕ and the tab-jump dropdown's close
   action — hides the tab (stays in the case, reopen from Tables or the
   dropdown's Closed section), doesn't delete anything. */
export async function closeTab(s) {
  // Every caller is a click handler that awaits this and nothing else, so
  // a refusal has to be reported here — it was an unhandled rejection, and
  // the tab simply stayed. The stash is only dropped once the tab is gone.
  try { await post(`/api/source/${s.id}/open`, { open: false }); }
  catch (e) { toast(`Could not close ${sourceLabel(s)}: ${e.message}`, 6000); return; }
  dropViewStateFor(s.id);
  if (S.sourceId === s.id) { flushLayoutSave(); S.sourceId = null; }
  await loadSources();
}

/* Close every open tab in one call — the tables stay in the case (and the
   folder tree); only their tabs go. The sidebar's Open-section header
   offers this once more than one tab is open. */
export async function closeAllTabs() {
  try {
    await post('/api/tabs/close_all', {});
    clearViewStateStash();
    flushLayoutSave();
    S.sourceId = null;
    await loadSources();
  } catch (e) { toast('Could not close tabs: ' + e.message, 6000); }
}

/* Above this many tabs at once, "open all" asks first: a directory
   import can put 30+ tables in a case, and a tab strip that long is a
   thing to choose, not to discover. */
export const OPEN_ALL_CONFIRM_AT = 12;

/* The tables "open all" would open: everything in the case that isn't
   already open and isn't broken. Merges included — a merge is a table in
   this tree like any other. */
export function tablesToOpen() {
  return S.sources.filter((s) => !s.is_open && !s.error);
}

/* The tables "open all with tags" would open. Merges excluded, the same
   rule the Tables manager's "Open all tagged" has always applied: a
   merge's tagged_row_count is its members' summed, so opening it as well
   shows the same tagged rows twice, under two tabs. */
export function taggedTablesToOpen() {
  return S.sources.filter((s) => !s.is_open && !s.error && !s.is_merge && s.tagged_row_count > 0);
}

/* Opens these tables' tabs in one round trip and refreshes the strip,
   landing on the first of them. Shared by the sidebar's two buttons and
   the Tables manager, so "which tables" is decided once per button and
   "how they are opened" exactly once. */
export async function openTables(srcs, { navigate = true } = {}) {
  if (!srcs.length) return 0;
  let opened;
  try {
    ({ opened } = await post('/api/tabs/open', { source_ids: srcs.map((s) => s.id) }));
  } catch (e) { toast('Could not open those tables: ' + e.message, 6000); return 0; }
  await loadSources(navigate ? srcs[0].id : undefined, { navigate });
  return opened;
}

/* Moves an open tab earlier/later in S.tabOrder — the same state
   wireDragReorder's drop handler mutates, just via the Open section's ▲/▼
   instead of a drag. No-ops at either end rather than wrapping. */
export function moveTab(id, dir) {
  const ids = openTabsSorted().map((s) => s.id);
  const idx = ids.indexOf(id);
  const swapIdx = idx + dir;
  if (swapIdx < 0 || swapIdx >= ids.length) return;
  [ids[idx], ids[swapIdx]] = [ids[swapIdx], ids[idx]];
  S.tabOrder = ids;
  renderTabs();
}

/* Native HTML5 drag-and-drop, same technique as wireColumnDrag above —
   draggedTabId tracked in a closure var since dataTransfer.getData isn't
   readable during dragover in most browsers. Reordering only touches
   S.tabOrder + a re-render, no server round trip.

   Used by the horizontal tab strip (wireTabDrag) and the SQL pane's
   sub-tab strip (which passes its own currentIds/onReorder to reorder
   S.sqlTabs and persist to the case file). The sidebar's own table rows
   drag differently now — dragging one files it into a folder rather than
   reordering the strip (see wireTableDrag) — so they don't go through
   here. draggedTabId staying shared across surfaces is harmless: a
   cross-surface drop can't resolve an id the target's own currentIds()
   doesn't contain, so it no-ops. */
export let draggedTabId = null;

export function wireDragReorder(node, id, {
  containerSelector, rowSelector, horizontal,
  currentIds = () => openTabsSorted().map((s) => s.id),
  onReorder = (ids) => { S.tabOrder = ids; renderTabs(); },
}) {
  node.draggable = true;
  node.addEventListener('dragstart', (e) => {
    draggedTabId = id;
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', String(id));
    node.classList.add('dragging');
  });
  node.addEventListener('dragend', () => {
    draggedTabId = null;
    document.querySelectorAll(`${containerSelector} ${rowSelector}.dragging, ${containerSelector} ${rowSelector}.drop-before, ${containerSelector} ${rowSelector}.drop-after`)
      .forEach((n) => n.classList.remove('dragging', 'drop-before', 'drop-after'));
  });
  node.addEventListener('dragover', (e) => {
    if (draggedTabId == null || draggedTabId === id) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    const r = node.getBoundingClientRect();
    const before = horizontal ? e.clientX < r.left + node.offsetWidth / 2 : e.clientY < r.top + node.offsetHeight / 2;
    node.classList.toggle('drop-before', before);
    node.classList.toggle('drop-after', !before);
  });
  node.addEventListener('dragleave', () => node.classList.remove('drop-before', 'drop-after'));
  node.addEventListener('drop', (e) => {
    e.preventDefault();
    const dragged = draggedTabId;
    const before = node.classList.contains('drop-before');
    node.classList.remove('drop-before', 'drop-after');
    if (dragged == null || dragged === id) return;
    const ids = currentIds();
    const from = ids.indexOf(dragged);
    if (from === -1) return; // dropped from a different reorderable surface
    ids.splice(from, 1);
    let idx = ids.indexOf(id);
    if (!before) idx += 1;
    ids.splice(idx, 0, dragged);
    onReorder(ids);
  });
}

export function wireTabDrag(t, id) {
  wireDragReorder(t, id, { containerSelector: '#sourceTabs', rowSelector: '.tab', horizontal: true });
}

/* What a right-click on a table offers — on its tab, and on its rows in
   the sidebar. It used to open the whole Table dialog (openTableMenu: every
   column, the value dropdowns, layout defaults), a full-height modal for
   what was most often a close or a rename; that dialog is one entry here
   now, Columns…, and still `C` on its own. Each entry is the same call,
   under the same label, as the place that already did it: the Table
   dialog's (Close this tab, the nickname, the merge builder) and the
   Tables manager's (Remove…, with its confirm and its refusal).

   Items are built from S.sources on every paint rather than from the
   record the row was drawn with — a background loadSources() can land
   while the menu is up. Nothing here opens the table first: a nickname,
   a merge or a removal doesn't need it on screen, and Columns… is
   openTableMenu, which opens it itself. */
export const TABLE_MENU_HINT = 'Right-click to close, rename, merge or remove — or for its columns';

export function tableMenuItems(id) {
  const s = S.sources.find((x) => x.id === id);
  if (!s) return [];
  const merge = !!s.is_merge;
  const items = [];
  // Only on an open table, like the Table dialog's own Close this tab: a
  // closed one has no tab to close.
  if (s.is_open) {
    items.push({
      label: 'Close this tab',
      title: 'Stays in the case — reopen it from the sidebar',
      onclick: () => closeTab(s),
    });
    items.push('-');
  }
  items.push({
    label: merge ? 'Rename this merge…' : 'Nickname this table…',
    title: merge ? 'Rename this merge' : 'A display name shown in place of the file name — clear it to go back',
    onclick: () => editSourceNickname(s),
  });
  // The keycap only on the table that's showing: `C` opens the dialog for
  // that one, so beside any other table it would promise the wrong thing.
  const key = s.id === S.sourceId && S.activeTab === 'grid' ? ((S.keymap || {}).openTableMenu || [])[0] : null;
  items.push({
    label: 'Columns…',
    title: 'The table menu: show, hide, pin and reorder columns, save or copy a layout, value filter dropdowns',
    hint: key ? keyLabel(key) : '',
    onclick: () => openTableMenu(s.id),
  });
  items.push({
    label: merge ? 'Edit merge…' : 'Merge with other tables…',
    title: merge
      ? 'Add or remove tables, or change which columns this merge keeps. Its layout stays.'
      : 'One table across this and others, matched by column name',
    onclick: () => openMergeBuilder(merge ? { edit: s } : { preselect: [s.id] }),
  });
  items.push('-');
  // Greyed out, with the merge named on the item itself, rather than
  // left to the refusal dialog: the menu can say it before the click.
  const usedBy = mergesUsing(s);
  items.push({
    label: 'Remove…',
    disabled: usedBy.length > 0,
    desc: usedBy.length ? `Merged into ${usedBy.map((m) => `"${sourceLabel(m)}"`).join(', ')}` : undefined,
    title: usedBy.length ? removeRefusal(s)
      : merge ? 'Delete this merge — the tables under it are untouched'
      : 'Delete this table from the case, with its tags and notes',
    onclick: () => removeSource(s),
  });
  return items;
}

/* The right-click itself, for a tab and both kinds of sidebar row. The
   ContextMenu key and Shift+F10 fire this same event on the focused node,
   but at a point the browser picks — Chromium the node's centre, with
   button -1; others have used 0,0 — so a keyboard opening anchors the menu
   under the node, the way a dropdown sits under its button. */
export function openTableContextMenu(e, id) {
  e.preventDefault();
  const r = e.currentTarget.getBoundingClientRect();
  const onNode = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
  const at = e.button === -1 || !onNode ? { clientX: r.left, clientY: r.bottom } : e;
  contextMenu(at, () => tableMenuItems(id));
}

export function renderTabs() {
  const openTabs = openTabsSorted();
  const tabs = $('sourceTabs');
  tabs.replaceChildren();
  for (const s of openTabs) {
    const t = el('button', 'tab' + (s.is_merge ? ' tab-merge' : '') + (s.origin === 'subset' ? ' tab-subset' : ''));
    t.dataset.id = String(s.id);
    // Same condition syncTabSelection applies, for the same reason: a
    // background loadSources() (an import finishing, say) can land while a
    // page tab is showing, and S.sourceId still names a table then.
    t.setAttribute('aria-selected', String(S.activeTab === 'grid' && s.id === S.sourceId));
    if (s.error) {
      t.append(el('span', null, `⚠ ${s.name}`));
      t.title = s.error;
    } else {
      t.append(el('span', null, sourceGlyph(s) + sourceLabel(s)), el('span', 'count', s.row_count.toLocaleString()));
    }
    const x = el('span', 'x', '✕');
    x.title = 'Close tab — stays in this case, reopen it from Tables';
    x.onclick = async (e) => { e.stopPropagation(); await closeTab(s); };
    t.append(x);
    if (!s.error) {
      t.onclick = () => openSource(s.id);
      // The same short menu from the tab and both sidebar rows
      // (tableMenuItems); the Table dialog is its Columns…, and `C`.
      t.oncontextmenu = (e) => openTableContextMenu(e, s.id);
      t.title = sourceTitle(s, TABLE_MENU_HINT);
    }
    wireTabDrag(t, s.id);
    tabs.append(t);
  }
  renderSidebar(); // every caller here (loadSources, the tab drag-drop handler) means S.sources or S.tabOrder just changed
  requestAnimationFrame(syncTabOverflow);
  return openTabs;
}

/* Which edges of each tab strip have tabs scrolled past them, as a
   data-overflow attribute the stylesheet fades. Geometry only exists
   after layout, so callers that just repainted a strip go through
   requestAnimationFrame. */
export function syncTabOverflow() {
  for (const id of ['sourceTabs', 'pageTabs']) {
    const strip = $(id);
    if (!strip) continue;
    const left = strip.scrollLeft > 1;
    const right = strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 1;
    const v = [left && 'left', right && 'right'].filter(Boolean).join(' ');
    if (v) strip.dataset.overflow = v; else delete strip.dataset.overflow;
  }
}

/* -------------------------------------------------------------- page tabs */

/* The tabs that aren't tables — SQL, Timeline, and whatever pinned tabs
   plugins registered (plugin_api.register_tab). They have their own strip
   (#pageTabs) beside the table strip, and are reordered by the same
   gestures tabs are: drag along the strip, or drag/▲/▼ in the sidebar.
   Two things differ from S.tabOrder's table tabs, both following from what
   a page tab *is*:

   - It's identified by a string key ('sql' | 'timeline' | 'plugin:<id>'),
     not a numeric source id. That's also what keeps the shared
     wireDragReorder honest between the two strips with one draggedTabId
     between them: a table tab dropped on the page strip resolves to no
     index in that strip's currentIds() and no-ops, and vice versa.
   - Order (and the strip's width) persist in localStorage
     'winnow.pagetabs', next to winnow.sidebar/winnow.detail, instead of
     dying with the case the way S.tabOrder does. "SQL" means the same
     thing in every case, so nothing about switching cases should move it
     back — and a plugin tab belongs to this machine's plugins folder, not
     to any one case file either.

   S.activeTab holds the active page tab's key verbatim ('grid' while a
   table is showing), which is what lets syncTabSelection paint the strip
   from one comparison rather than a branch per tab. */

export const PAGE_TABS_KEY = 'winnow.pagetabs';

export const PAGE_TABS_MIN = 60;

    // a strip narrower than one tab is still usable — it scrolls
export const SOURCE_TABS_MIN = 140;

 // ...but not at the cost of an unreadable table strip

export function loadPageTabPrefs() {
  let p = {};
  try { p = JSON.parse(localStorage.getItem(PAGE_TABS_KEY) || '{}'); } catch { /* fall through to defaults */ }
  // Validated rather than spread-with-defaults (the winnow.detail idiom):
  // these two feed indexOf() and a CSS length, and a corrupt value from an
  // older/hand-edited profile should read as "no preference", not throw.
  return {
    order: Array.isArray(p.order) ? p.order.filter((k) => typeof k === 'string') : [],
    closed: Array.isArray(p.closed) ? p.closed.filter((k) => typeof k === 'string') : [],
    width: typeof p.width === 'number' && p.width > 0 ? p.width : null,
  };
}

export function savePageTabPrefs() { localStorage.setItem(PAGE_TABS_KEY, JSON.stringify(S.pageTabPrefs)); }

/* Every page tab that exists right now, in declaration order. Rebuilt per
   call because S.pluginTabs changes under it — toggling a plugin in
   Settings adds or removes one with no reload. */
export function pageTabs() {
  return [
    { key: 'sql', label: 'SQL', title: 'Read-only SQL against the case file', node: () => $('tabSql'), show: showSqlTab },
    { key: 'timeline', label: 'Timeline', title: 'Unified timeline of every tagged row across the case', node: () => $('tabTimeline'), show: showTimelineTab },
    { key: 'notes', label: 'Notes', title: 'Case narrative — a Markdown scratchpad saved in the case file', node: () => $('tabNotes'), show: showNotesTab },
    { key: 'watchlist', label: 'Watchlist', title: 'IOC watchlist — indicators scanned across every table', node: () => $('tabWatchlist'), show: showWatchlistTab },
    ...S.pluginTabs.map((t) => ({
      key: 'plugin:' + t.id,
      label: t.label,
      title: t.description || `${t.label} — from the ${t.plugin} plugin`,
      plugin: t,
      show: () => showPluginTab(t.id),
    })),
    // Pinned dashboards ride the page strip too (drag a board from the
    // sidebar's Dashboards section onto Pages, or its pin action). The
    // pin lives in the case file, so it travels with the board.
    ...(S.dashboards || []).filter((d) => d.pinned).map((d) => ({
      key: 'dashboard:' + d.id,
      label: d.name,
      title: `${d.name} — dashboard`,
      dashboard: d,
      show: () => showDashboard(d.id),
    })),
  ];
}

/* Same rule openTabsSorted() applies to tables: keys the user has ordered
   first, anything else after in declaration order — so a plugin installed
   after the order was saved lands at the end rather than nowhere. */
export function pageTabsSorted() {
  const order = S.pageTabPrefs.order;
  return pageTabs().sort((a, b) => {
    const ia = order.indexOf(a.key), ib = order.indexOf(b.key);
    if (ia === -1 && ib === -1) return 0;
    if (ia === -1) return 1;
    if (ib === -1) return -1;
    return ia - ib;
  });
}

export function setPageTabOrder(keys) {
  S.pageTabPrefs.order = keys;
  savePageTabPrefs();
  renderPageTabs(); // which re-renders the sidebar's Pages section in turn
}

/* Menu-driven equivalent of the drag, for the sidebar's ▲/▼ — no-ops at
   either end rather than wrapping, exactly like moveTab. */
export function movePageTab(key, dir) {
  const keys = pageTabsSorted().map((t) => t.key);
  const idx = keys.indexOf(key);
  const swapIdx = idx + dir;
  if (idx === -1 || swapIdx < 0 || swapIdx >= keys.length) return;
  [keys[idx], keys[swapIdx]] = [keys[swapIdx], keys[idx]];
  setPageTabOrder(keys);
}

/* Page tabs close like table tabs do — the page keeps existing (its key
   stays in pageTabs(), its row stays in the sidebar's Pages section, which
   is the reopen path), it just leaves the strip. Persisted alongside the
   order because it's the same kind of preference: "SQL means the same
   thing in every case" applies to not-wanting-it too. */
export function pageTabClosed(key) { return S.pageTabPrefs.closed.includes(key); }

export function closePageTab(key) {
  if (key.startsWith('dashboard:')) {
    // A pinned board's "close" is an unpin — the board itself stays in
    // the case under the sidebar's Dashboards section.
    const id = Number(key.slice('dashboard:'.length));
    post(`/api/dashboards/${id}`, { pinned: false })
      .then(() => loadDashboards())
      .then(() => { if (S.activeTab === 'dashboard' && S.dashboardId === id) showGridTab(); renderPageTabs(); })
      .catch((e) => toast('Could not unpin: ' + e.message, 5000));
    return;
  }
  if (!pageTabClosed(key)) {
    S.pageTabPrefs.closed.push(key);
    savePageTabPrefs();
  }
  // Closing the page you're on lands you back on the grid (its empty state
  // if no table is open) — same place closing the last table tab leaves you.
  if (S.activeTab === key) showGridTab();
  renderPageTabs();
}

export function reopenPageTab(key) {
  const i = S.pageTabPrefs.closed.indexOf(key);
  if (i === -1) return;
  S.pageTabPrefs.closed.splice(i, 1);
  savePageTabPrefs();
  renderPageTabs();
}

/* Alt + 1…0 addresses both strips as one row of keys: 1 is the table tab
   you were last in, and 2…0 are the page tabs in strip order — so the
   digits follow a drag-reorder instead of being nailed to SQL/Timeline.
   Slot 1 re-shows the grid rather than re-opening the source: clicking a
   table's own tab runs openSource(), which resets its filters/sort/search,
   and "take me back to the table I was in" means back to it as you left
   it. Slots past the last page tab are silently ignored — the row is worth
   having whether or not a plugin filled it out. */
export function activateTabSlot(digit) {
  if (digit === '1') {
    const open = openTabsSorted().filter((s) => !s.error);
    // S.sourceId *is* the most recently selected table (openSource is the
    // only thing that sets it, and it survives a trip through the page
    // tabs) — unless it names one that has since been closed.
    const target = open.find((s) => s.id === S.sourceId) || open[0];
    if (!target) return;
    if (target.id === S.sourceId) { if (S.activeTab !== 'grid') showGridTab(); }
    else openSource(target.id);
    // The grid is the one tab that doesn't focus anything on arrival (a
    // click on its tab moves focus for free; a keystroke doesn't), so the
    // SQL editor would still be holding it and the next j/k would type
    // into a query.
    $('body').focus();
    return;
  }
  const t = pageTabsSorted().filter((x) => !pageTabClosed(x.key))[(digit === '0' ? 10 : Number(digit)) - 2]; // 2→first VISIBLE page tab … 0→ninth
  if (t) t.show();
}

/* SQL and Timeline are markup in index.html — a dozen places reach them by
   id — so they're *moved* into position here rather than rebuilt; plugin
   tabs are built. Either way a node is wired for dragging exactly once:
   the two reused ones would otherwise collect another listener set on
   every render, and a drop would then apply the same reorder N times. */
export function renderPageTabs() {
  const strip = $('pageTabs');
  const nodes = [];
  // Appearance → "Pages as a dropdown": the strip collapses to one button
  // (the way Filters ▾ does) — the individual tab nodes stay in the DOM,
  // hidden, because the four static ones are found by id every render.
  const pagesAsMenu = !!(S.appearance && S.appearance.pagesMenu);
  for (const t of pageTabsSorted()) {
    const btn = t.plugin ? el('button', 'tab tab-sql tab-plugin', t.label)
      : t.dashboard ? el('button', 'tab tab-sql tab-dashboard', t.label)
        : t.node();
    if (t.plugin || t.dashboard) {
      if (t.plugin) btn.dataset.tabId = t.plugin.id;
      btn.title = t.title;
      btn.onclick = t.show;
    }
    btn.dataset.pageKey = t.key;
    // Its own window, or not (popout.js). Set on every render, the static
    // four included, so a page brought back loses the mark here too.
    btn.classList.toggle('tab-popped', isPoppedOut(t.key));
    btn.oncontextmenu = (e) => openPageTabMenu(e, t.key);
    // Closed tabs stay IN the strip's DOM, hidden — the four static nodes
    // (#tabSql & co.) are found by id on every render, and a skipped node
    // would leave the document with replaceChildren and never come back.
    // Closing and reopening page tabs lives in the sidebar's Pages section
    // (✕ / ＋ per row) — the strip stays clean of per-tab chrome.
    btn.hidden = pageTabClosed(t.key) || pagesAsMenu;
    if (!btn.dataset.dragWired) {
      wireDragReorder(btn, t.key, {
        containerSelector: '#pageTabs',
        rowSelector: '.tab',
        horizontal: true,
        currentIds: () => pageTabsSorted().map((x) => x.key),
        onReorder: setPageTabOrder,
      });
      btn.dataset.dragWired = '1';
    }
    nodes.push(btn);
  }
  if (pagesAsMenu) {
    const open = pageTabsSorted().filter((t) => !pageTabClosed(t.key));
    const current = open.find((t) => t.key === currentPageKey());
    const btn = el('button', 'tab tab-sql pages-menu-btn');
    btn.id = 'pagesMenuBtn';
    btn.append(el('span', 'pages-menu-label', current ? current.label : 'Pages'), el('span', 'caret', '\u25be'));
    // Kept aside because paintWatchlistBadge appends "— N new hits" to it
    // and would otherwise append to its own last answer on every repaint.
    btn.dataset.baseTitle = 'Pages — SQL, Timeline, Notes, Watchlist and plugin tabs';
    btn.title = btn.dataset.baseTitle;
    btn.setAttribute('aria-haspopup', 'true');
    // Built per click, not per render, so the counts are the ones the
    // analyst is looking at rather than the ones the strip last painted.
    // A page's badge goes on that page's ROW — the button itself is
    // labelled with whichever page is up and owns none of these numbers.
    // Each row keeps its tab's right-click (Open in its own window, Close
    // this tab — popout.js) and its ⧉ mark: with the tabs collapsed, this
    // list is the only place a page is named.
    btn.onclick = () => dropdownMenu(btn, open.map((t) => {
      const badge = t.key === 'watchlist' ? watchlistBadge() : null;
      const out = isPoppedOut(t.key);
      return {
        label: t.label, checked: t.key === currentPageKey(), onclick: t.show,
        badge: badge ? badge.text : null, title: badge ? badge.title : t.title,
        note: out ? '\u29C9' : null,
        oncontextmenu: (e) => openPageTabMenu(e, t.key),
      };
    }));
    // The button stands in for whichever page is up, so its right-click is
    // that page's tab's. With no page up there is no one tab it means: it
    // opens the list, whose rows have the menu.
    btn.oncontextmenu = (e) => {
      const cur = open.find((t) => t.key === currentPageKey());
      if (cur) { openPageTabMenu(e, cur.key); return; }
      e.preventDefault();
      btn.onclick();
    };
    nodes.push(btn);
  }
  strip.replaceChildren(...nodes);
  syncTabSelection();
  paintWatchlistBadge();
  requestAnimationFrame(syncTabOverflow);
}

/* One place paints "which tab is current". S.activeTab is either a page
   tab's key or 'grid', in which case S.sourceId names the table tab that
   owns the highlight — which is also why no source tab may look selected
   while a page tab is up: S.sourceId is never cleared on the way to
   SQL/Timeline (there's no single "a source is open" flag to unset), it
   just stops being what's on screen. The sidebar re-render lives here for
   the same reason renderTabs() ends with one — every caller has, by
   definition, just changed what's active. */
/* The page tab key of what's showing. A showing board sets activeTab to
   the plain 'dashboard' (dashboard.js owns that) — its pinned tab, keyed
   'dashboard:<id>', matches on the id. */
function currentPageKey() {
  return S.activeTab === 'dashboard' && S.dashboardId != null ? 'dashboard:' + S.dashboardId : S.activeTab;
}

export function syncTabSelection() {
  const key = currentPageKey();
  document.querySelectorAll('#pageTabs .tab').forEach((t) =>
    t.setAttribute('aria-selected', String(t.dataset.pageKey === key)));
  const pm = $('pagesMenuBtn');
  if (pm) {
    // The collapsed button stands in for whichever page is up.
    const cur = pageTabsSorted().find((t) => t.key === key);
    pm.setAttribute('aria-selected', String(!!cur));
    // By class, not firstChild: the new-hit dot is a sibling that comes
    // and goes, and writing the label into it would blank the marker.
    pm.querySelector('.pages-menu-label').textContent = cur ? cur.label : 'Pages';
    // The button just changed width with its label; the strip is sized to
    // its content, so it has to be told to re-fit.
    applyPageTabsSize();
  }
  document.querySelectorAll('#sourceTabs .tab').forEach((t) =>
    t.setAttribute('aria-selected', String(S.activeTab === 'grid' && Number(t.dataset.id) === S.sourceId)));
  renderSidebar();
}

/* ------------------------------------------------- page/table strip split */

/* What's stored is the width the analyst dragged to; what's applied is
   that width clamped to what the bar can currently give it. Nothing writes
   the clamped value back, so opening the same case in a narrower window
   (or with the sidebar out) squeezes the strip without amnesia — widen the
   window again and the chosen width comes back. */

/* The widest the page strip may be given `total` px to share with the
   table strip. Below the point where both minimums fit, neither gets its
   floor and the space is halved instead — starving the table strip to
   nothing to honour a 60px page strip is the worse of the two failures,
   and both strips scroll, so half of a cramped bar is still usable. */
export function pageTabsMaxWidth(total) {
  return Math.max(0, total < PAGE_TABS_MIN + SOURCE_TABS_MIN ? total / 2 : total - SOURCE_TABS_MIN);
}

export function clampPageTabsWidth(px) {
  // The two strips share one pool of space, so the pool is just their
  // current widths added together — true whichever of them is flexing.
  const total = $('sourceTabs').getBoundingClientRect().width + $('pageTabs').getBoundingClientRect().width;
  // ...except before a case is open: #app is [hidden], so every rect is 0
  // and there is nothing to clamp against. Take the stored width as-is and
  // let showApp() re-clamp it once the bar has a real width — clamping
  // against a zero-width bar would otherwise pin the strip at 0px for the
  // whole session, since nothing but a resize re-runs this.
  if (!total) return Math.round(px);
  const max = pageTabsMaxWidth(total);
  return Math.round(Math.min(Math.max(px, Math.min(PAGE_TABS_MIN, max)), max));
}

export function applyPageTabsSize() {
  const strip = $('pageTabs');
  // Collapsed to a dropdown, the strip IS one button whose label is the
  // page that is up — so it has to be content-width, or a stored drag
  // width from the expanded strip leaves "SQL" rattling around in 300px,
  // or clips a long plugin tab's name. The stored width is kept, not
  // cleared: turning the dropdown back off restores the strip the analyst
  // had dragged.
  const split = $('tabSplit');
  if (S.appearance && S.appearance.pagesMenu) {
    strip.style.flexBasis = '';
    strip.style.maxWidth = '';
    // Nothing to drag: the width is the button's. A handle that visibly
    // does nothing is worse than no handle.
    if (split) split.hidden = true;
    return;
  }
  if (split) split.hidden = false;
  if (!S.pageTabPrefs.width) {
    // No preference: back to the stylesheet's content-width-with-a-60%-cap.
    strip.style.flexBasis = '';
    strip.style.maxWidth = '';
    return;
  }
  strip.style.maxWidth = 'none'; // an explicit width IS the cap now
  strip.style.flexBasis = clampPageTabsWidth(S.pageTabPrefs.width) + 'px';
  requestAnimationFrame(syncTabOverflow);
}

 // paints the saved order onto SQL/Timeline before plugins load

/* loadSources' folders, as askTableList is for its tables. */
export const askFolders = newestOnly();

export async function loadSources(select, { navigate = true, openOpts = undefined } = {}) {
  const tablesAreNews = askTableList();
  const foldersAreNews = askFolders();
  const [sources, merges, folders] = await Promise.all([
    api('/api/sources'), api('/api/merges'), api('/api/folders'),
  ]);
  if (tablesAreNews()) S.sources = [...sources, ...merges];
  if (foldersAreNews()) S.folders = folders;
  await loadDashboards();   // populates S.dashboards for the sidebar's Dashboards section
  refreshWatchlistBadge();  // hits that landed since the analyst last looked — opening a case shows them
  const openTabs = renderTabs();
  // select/S.sourceId are only trustworthy if they actually name a tab
  // that's open right now — S.sourceId in particular is never reset on a
  // case switch (there's no single source-level event for "the whole case
  // changed"), so a stale id left over from the *previous* case can survive
  // here. openSource() no-ops on an id it can't find, which used to mean
  // "open a new, empty case while an old source was selected" silently
  // left the previous case's grid on screen instead of falling through to
  // the empty state below.
  const candidate = select ?? S.sourceId;
  const target = (candidate != null && openTabs.some((s) => s.id === candidate))
    ? candidate
    : (openTabs.find((s) => !s.error) || {}).id;
  /* A BACKGROUND refresh must not move the analyst. openSource() switches
     to the grid tab and resets that source's filters and search — right
     for a real navigation, wrong for "another import just finished". A
     30-file import called this once per completion, so it dragged them
     back to whichever table the first file opened, over and over, and
     threw away the filter they had set in between.

     It still opens something when nothing is on screen yet, which is what
     makes the FIRST import land on its table — the behaviour worth
     keeping. `select` is always honoured: passing one IS the navigation. */
  if (!navigate && select == null) {
    const onAPage = S.activeTab !== 'grid';
    const gridIsLive = S.sourceId != null && S.view != null
      && openTabs.some((s) => s.id === S.sourceId);
    if (onAPage || gridIsLive) return;
  }
  // `openOpts` is passed straight through to openSource — search-all's
  // "Open ↦" sends { skipBuild: true }, because it is about to replace
  // the filters and wants to pay for one build, not two.
  if (target) await openSource(target, openOpts);
  else {
    S.sourceId = null;
    // The last tab closed, or the table on screen was removed: the same
    // leave-the-table event as a switch, minus a table to switch to. The
    // pane was showing a row of the one just gone — and a note typed into
    // it after a Remove would post against a deleted source_id.
    hideDetailPane();
    $('empty').hidden = false;
    $('noRows').hidden = true;
    $('viewStats').textContent = '';
    // The stats line is gone, so the hint that sits beside it goes too —
    // there is no row on screen to open.
    syncRowOpenHint();
    // A fresh load with no tables (a quick-look just created, an empty
    // case) never reaches renderHead, so the strip stayed an 18px dashed
    // stub until a table opened.
    renderGroupStrip();
    // No view landed, so no winnow:viewchange either — the histogram strip
    // kept charting the table that just went (or the previous case's)
    // until another table opened.
    refreshHistogram();
    // Nor the column list pinned to the sidebar, which renderHead
    // repaints: it went on listing the closed or removed table's columns
    // (or the previous case's) until another table opened. With
    // S.sourceId null it says to open one instead.
    syncColumnDock();
  }
}

/* "The way I left it", per table: switching tabs used to reset every
   filter, so coming back to a table lost what the analyst was looking at.
   Keyed by source id, in-memory only — a reload starts clean, which is
   also the escape hatch if a stashed filter ever misbehaves. The
   timeframe is recorded but only put back when the analyst has turned
   "Keep applied when switching tables" off (timeframeAcrossTables): on,
   it is one case-wide range that survives the switch untouched (see
   clearAllFilters). The layout/sort aren't here because the server
   already persists those per source. */
const viewStateStash = new Map();

/* Cleared, the stash stays clear of what is still on screen. A case
   switch clears it and then opens the new case's first table, and
   openSource stashes the table being left before it reads the arriving
   one's: the previous case's filters and search, under S.sourceId, which
   a case switch keeps (see loadSources). Source ids restart at 1 in every
   case, so the new table usually has that id, and it opened filtered by
   the old case's values. So the first stash after a clear is skipped;
   closeAllTabs nulls S.sourceId as well, so there it skips nothing. */
let stashOnScreen = true;

/* The filter-undo history goes with the stash, for the same reasons —
   see filterundo.js. */
export function clearViewStateStash() { viewStateStash.clear(); clearFilterHistory(); stashOnScreen = false; }

/* One table's stash, dropped when that table is. SQLite reuses a deleted
   source's id, so a re-import can land on it and inherit the previous
   file's filters and sort — silently showing a slice of a table nobody
   filtered, or a filter on a column the new file doesn't have. closeTab
   already does this; Remove did not. */
export function dropViewStateFor(id) { dropFilterHistory(id); return viewStateStash.delete(id); }

/* A derived column renamed on these tables (derived.js
   renameDerivedColumn): what each one has stashed moves to the new name,
   so coming back to it doesn't rebuild a filter or sort on a column that
   is no longer there. A merge over them has its own entry, keyed by its
   own id, and moves with them when it is the table renamed from. Their
   filter-undo history moves too, for the same reason. */
export function renameColumnInStash(ids, from, to) {
  const all = new Set(ids);
  if (S.sourceId != null && S.sourceId < 0) all.add(S.sourceId);
  for (const id of all) {
    const st = viewStateStash.get(id);
    if (st) renameColumnIn(st, from, to);
    for (const fs of filterHistoryStates(id)) renameColumnIn(fs, from, to);
  }
}

function stashViewState() {
  const keep = stashOnScreen;
  stashOnScreen = true;
  if (!keep || S.sourceId == null || !S.view) return;
  viewStateStash.set(S.sourceId, {
    filters: { ...S.filters },
    search: S.search,
    searchMode: S.searchMode,
    searchTerms: S.searchTerms.map((t) => ({ ...t })),
    advCollapsed: S.advCollapsed,
    filterTree: JSON.parse(JSON.stringify(S.filterTree)),
    sort: S.sort.map((x) => ({ ...x })),
    tagFilter: [...S.tagFilter],
    groupBy: [...S.groupByCols],
    groupSort: S.groupSort,
    groupSortDir: S.groupSortDir,
    hideEmptyRows: S.hideEmptyRows,
    hideDuplicateRows: S.hideDuplicateRows,
    timeRange: { ...S.timeRange },
    scroll: $('body').scrollTop,
  });
}

export async function openSource(id, { skipBuild = false } = {}) {
  // A pop-out has no grid (popout.js). The navigations that do more than
  // open a table are sent whole before they get here; this catches the
  // rest, so the table at least opens where the analyst can see it.
  if (inPopout()) { sendToMain('openSource', id); return; }
  const src = S.sources.find((s) => s.id === id);
  if (!src) return;
  // Every refresh idiom re-enters here for the table already open —
  // loadSources() with no select after a column add, a folder op or
  // closing some OTHER tab, openSource(S.sourceId) from the derived-column
  // modal — and none of those leaves
  // the table, so none of them is a reason to take the detail pane away.
  // Decided before S.sourceId is overwritten below.
  const leaving = S.sourceId !== id;
  // A layout change saveLayout is still waiting to save is the table on
  // screen's, so it goes now, while S is still that table's (columns.js
  // says what happened when it went after). Awaited before the layout
  // fetch below, which on a refresh of this same table reads it back.
  const layoutSaved = flushLayoutSave();
  recordTabVisit({ kind: 'source', id });
  stashViewState();
  // repaint:false — S.view still belongs to the table being left, and this
  // function paints the new one itself once it has swapped state.
  if (S.activeTab !== 'grid') showGridTab({ repaint: false });
  S.sourceId = id;
  S.columns = src.columns;
  /* A cached row's `cells` is an array positional to S.columns, so changing
     the column set invalidates every cached page — and the two were never
     tied together. Adding or removing a derived column re-enters here with
     a different S.columns while the cache still holds rows laid out for the
     old one; rendering those would put values under the wrong headers,
     which for evidence is far worse than a blank cell. Cleared here, before
     anything can paint, rather than in each branch below (only one of which
     used to do it). */
  clearPageCache();
  S.filters = nameMap();
  // Revealed filter boxes name columns of the table being left.
  S.filterOpen = [];
  S.search = '';
  S.searchMode = 'contains';
  S.searchTerms = [];
  S.advCollapsed = null;
  S.filterTree = { type: 'group', op: 'AND', children: [] };
  S.sort = [];
  S.tagFilter = [];
  S.hideEmptyRows = false;
  S.hideDuplicateRows = false;
  // Per table only when the analyst asked for that; otherwise the case-wide
  // range rides along untouched. Only on a real switch: every refresh idiom
  // re-enters here for the table already open, and that must not drop a
  // timeframe just set on it. Before the build below, whose spec carries it.
  if (leaving && !timeframeAcrossTables()) {
    const back = viewStateStash.get(id);
    S.timeRange = back && back.timeRange
      ? { ...back.timeRange } : { enabled: false, column: null, start: '', end: '' };
    updateTimeRangeButton();
  }
  S.cursor = -1;
  if (leaving) hideDetailPane();   // it showed a row of the table being left (hide only — see detail.js)
  selClear();
  S.selUndo = [];      // another table's positions
  S.selHidden = 0;
  dropPendingSelection();
  await closeAllGroupViews();
  S.groupByCols = [];
  S.groups = [];
  S.groupPages.clear();
  S.groupPending.clear();
  $('search').value = '';
  document.querySelectorAll('#searchModeToggle button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.mode === 'contains')));
  syncSearchExpansion(false);
  updateSearchHint();
  updateFiltersButton();
  $('empty').hidden = true;
  $('noRows').hidden = true;

  await layoutSaved;
  const saved = await api(`/api/layout?source_id=${id}`).catch(() => ({}));
  // No per-source layout saved yet (a source opened for the first time) —
  // check for a cross-case default saved for this exact set of column
  // names (Settings > "save default layout" hotkey), same seed-once
  // pattern as the default tag template for a brand-new case.
  const defaultLayout = saved.order ? null : await findDefaultLayout().catch(() => null);
  S.layout = nameMap(saved.columns || (defaultLayout && defaultLayout.columns));
  // Per-source, unlike the per-column overrides inside S.layout: this one is
  // a judgement about *this table's* size, and a cross-case default layout
  // (which is keyed by header set, not row count) has no business carrying it.
  S.valueFilterMode = saved.value_filters || 'auto';
  S.hideEmptyRows = !!saved.hide_empty_rows;   // same per-source reasoning; the stash below wins if we're coming back
  S.hideDuplicateRows = !!saved.hide_duplicate_rows;   // likewise
  // The no-layout seed is the BASE columns only: a derived column is placed
  // by the loop below, next to its input, rather than trailing the list
  // in creation order.
  S.order = (saved.order && saved.order.filter((n) => S.columns.some((c) => c.name === n)))
    || (defaultLayout && defaultLayout.order.filter((n) => S.columns.some((c) => c.name === n)))
    || S.columns.filter((c) => !c.derived).map((c) => c.name);
  // A column the order has never seen — a derived column added since the
  // layout was last saved — goes beside the column it was derived from.
  const placed = placeUnorderedColumns(S.order);

  // Default sort: first datetime column, ascending — a timeline wants time order.
  const dt = S.columns.find((c) => c.type === 'datetime');
  if (dt && !saved.sort) S.sort = [{ column: dt.name, dir: 'asc' }];
  if (saved.sort) S.sort = saved.sort;
  // A placement made against a saved layout is saved back at once, so the
  // layout on disk — what an export orders its columns by — agrees with
  // the grid without waiting for the next drag. (Store._export_columns
  // places the same way for a layout that never saw the column; this
  // keeps that a fallback rather than a second opinion.)
  if (placed && saved.order) saveLayout();

  // Coming BACK to a table: reapply what was on screen when we left it.
  // After the reset above and the layout/sort defaults, before renderHead
  // (the header filter boxes render from S.filters).
  const stash = viewStateStash.get(id);
  if (stash) {
    S.filters = nameMap(stash.filters);
    S.search = stash.search;
    S.searchMode = stash.searchMode;
    S.searchTerms = stash.searchTerms.map((t) => ({ ...t }));
    S.advCollapsed = stash.advCollapsed;
    S.filterTree = JSON.parse(JSON.stringify(stash.filterTree));
    S.sort = stash.sort.map((x) => ({ ...x }));
    S.tagFilter = [...stash.tagFilter];
    if (stash.hideEmptyRows !== undefined) S.hideEmptyRows = stash.hideEmptyRows;
    if (stash.hideDuplicateRows !== undefined) S.hideDuplicateRows = stash.hideDuplicateRows;
    $('search').value = S.searchMode === 'advanced' ? '' : S.search;
    document.querySelectorAll('#searchModeToggle button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.mode === S.searchMode)));
    if (S.searchMode === 'advanced') renderAdvancedChips();
    syncSearchExpansion();
    updateSearchHint();
    if (stash.groupBy.length) setGrouping(stash.groupBy, stash.groupSort, stash.groupSortDir);
    updateFiltersButton();
  }

  if (S.columns.some((c) => c.derived)) await derivedOps().catch(() => {});
  await loadTags();
  renderHead();
  // Whatever the table opens with is where `z` starts from, not a filter
  // change: a case-wide timeframe set on the last table is not this one's
  // to undo.
  syncFilterBaseline(id);
  // A caller about to replace the filters (a dashboard drill) builds the
  // view itself, once, rather than paying for the stashed one first.
  if (skipBuild) { syncTabSelection(); return; }

  const spec = currentSpec();
  const cached = S.viewCache.get(id);
  // A search left running in the background for this table — or landed
  // and waiting for Apply — is the spec the stash just put back, most of
  // the time the analyst comes back to it. The cached view is still the
  // right one to show then: a held build evicts nothing, so the rows the
  // grid had are still what the server pages, and the notice's Apply is
  // how the result installs. Posting the spec again as a normal build
  // would queue on the writer lock behind the search's own scan, run it
  // a second time, evict the held result when it landed, and leave that
  // Apply to 409 into a third run. Any OTHER spec rebuilds below, and
  // that rebuild calls the pending search off (view.js runBuild).
  const pending = S.pendingViews.get(id);
  const pendingIsSpec = !!(pending && cached && pending.cacheKey === specKey(spec));
  if (cached && (cached.key === specKey(spec) || pendingIsSpec)) {
    // Same filter/sort/search as last time we had this source open — the
    // materialized v.view_N table is still alive server-side (Store only
    // evicts views for the SAME source on rebuild), so skip re-materializing.
    // source_id included: refreshTagCounts compares it against S.sourceId
    // and returns early without it, so the tag ribbon silently kept showing
    // whole-table counts beside a filtered view for as long as it lasted.
    // A build still running for this table would land over it otherwise.
    supersedeBuild();
    S.view = { view_id: cached.view_id, row_count: cached.row_count,
               elapsed_ms: cached.elapsed_ms, source_id: id };
    clearPageCache();
    selClear();
    S.selHidden = 0;
    S.anchor = -1;
    clearCellSelection();
    syncSpacer(cached.row_count);
    // The cached view is a real answer, empty or not — this path never
    // went through installView, so nothing else puts the empty state back
    // after the blanket hide above.
    syncNoRows();
    // Through the same writer as a freshly built view, so reopening a
    // table doesn't re-describe it: the line is about the rows, and the
    // fact that nothing had to be rebuilt to show them rides in its
    // tooltip (see writeStatsLine).
    if (pendingIsSpec) $('viewStats').textContent = pendingViewStatsText(pending);
    else writeStatsLine(S.view, { cached: true });
    $('body').scrollTop = stash ? stash.scroll : 0;
    render();
    drawRail();
    updateFiltersButton();
    refreshTagCounts();   // no rebuild happened, so nothing else re-scoped them
    // The cached view is flat — a restored grouping still needs its
    // summary levels rebuilt on top of it.
    if (S.groupByCols.length) await regroupAll();
    // A cached view is still a change of view for whatever follows the
    // grid (a plugin panel, the session-comparison banner) — the same
    // event rebuildView ends with, since that is the path skipped here.
    document.dispatchEvent(new CustomEvent('winnow:viewchange',
      { detail: { sourceId: S.sourceId, viewId: cached.view_id, rowCount: cached.row_count } }));
  } else {
    await rebuildView({ keepScroll: false, keepRow: false });
    // Same view spec as when we left (the stash IS the spec), so the raw
    // scrollTop still points at the same rows.
    if (stash && !S.groupByCols.length) $('body').scrollTop = stash.scroll;
  }
  syncTabSelection(); // moves the strip highlight and the sidebar's .active row onto this table
  checkPresets(id); // fire-and-forget — a suggestion banner, not core to opening the source
}

/* ------------------------------------------------------------- sidebar */

/* Persistent, collapsible equivalent of the old "jump to a table" dropdown
   (openTabJumpMenu, removed) — every table in the case, whether or not it
   currently has a tab open on the horizontal strip up top (which only
   scrolls horizontally — see .tabs' overflow-x:auto and #app > *
   { min-width: 0 } above, which stop a long tab strip from pushing the
   rest of the header off-screen), so with many tables or long names the
   one you want may not even be scrolled into view. This is the reason it
   exists as a *persistent* panel rather than staying a menu you reopen
   for every click: a directory import can add 30+ tabs in one pass (each
   ingest auto-opens its tab), and reopening a dropdown that many times
   over doesn't scale the way clicking down a standing list does.

   Two parts. An OPEN section at the top is the working set — the tables
   with a tab open, in tab-strip order, reorderable by ▲/▼ or drag
   (openSidebarRow); drag a table from the tree onto it to open one. Below
   it, ALL TABLES is a FOLDER TREE: every table sits at the root or inside
   a folder (created by hand, or by a directory import reproducing its
   on-disk structure — see importer.js), open or not. So an open table
   shows in both — the Open section is the tabs you're working with, the
   tree is the whole library. Pages stays its own standing list for the
   *other* strip (SQL, Timeline, plugin tabs). Rows reuse the dropdown's
   .menu-item/.menu-item-action classes. Filtered by S.sidebarFilter — a
   client-side substring match; while a filter is active, folders that
   contain a match are shown and force-expanded.

   Folders: ▸/▾ collapse (persisted per-browser in FOLDERS_KEY), ▲/▼ to
   reorder among siblings, ＋ for a subfolder, ✕ to delete (tables move to
   the parent — a folder is a label, never an owner of evidence). A table
   is filed by dragging its row onto a folder header, via the "Move to a
   folder" button on the row, and dragged back out via the root drop
   zone. */

/* Collapsed folder ids, per browser AND per case: {caseToken: [ids]}.
   Folder ids are numbered per case, so one list for every case collapsed
   folder 3 of whichever case opened next — and every case Winnow opens on
   one port shares this storage. An older plain list (no case to file it
   under) reads as nothing collapsed. */
export const FOLDERS_KEY = 'winnow.folders';
const FOLDERS_CASES_KEPT = 50;

function readCollapsedByCase() {
  try {
    const v = JSON.parse(localStorage.getItem(FOLDERS_KEY) || '{}');
    return v && typeof v === 'object' && !Array.isArray(v) ? v : {};
  } catch { return {}; }
}

export function loadCollapsedFolders() {
  const ids = pageCaseToken() && readCollapsedByCase()[pageCaseToken()];
  return new Set(Array.isArray(ids) ? ids : []);
}
function saveCollapsedFolders() {
  const token = pageCaseToken();
  if (!token) return;
  const all = readCollapsedByCase();
  delete all[token];                       // re-added last: the most recent case
  if (S.collapsedFolders.size) all[token] = [...S.collapsedFolders];
  const keys = Object.keys(all);
  for (const k of keys.slice(0, Math.max(0, keys.length - FOLDERS_CASES_KEPT))) delete all[k];
  try { localStorage.setItem(FOLDERS_KEY, JSON.stringify(all)); } catch { /* full or blocked: this page keeps it */ }
}

/* Within a folder, tables sort alphabetically by label — "what's open" is
   the Open section's job now, so it's no longer a sort key here. */
function cmpTables(a, b) {
  return sourceLabel(a).localeCompare(sourceLabel(b));
}

/* Folders indexed by parent (null → 'root'), each sibling list ordered by
   pos then name — the shape both the tree render and the move-menu walk. */
function foldersByParent() {
  const kids = new Map();
  for (const f of S.folders) {
    const k = f.parent_id ?? 'root';
    if (!kids.has(k)) kids.set(k, []);
    kids.get(k).push(f);
  }
  for (const arr of kids.values()) arr.sort((a, b) => a.pos - b.pos || a.name.localeCompare(b.name));
  return kids;
}

/* Every folder as a flat list with a "Parent / Child" path label, tree
   order — for the row's "Move to a folder" menu and the merge builder's
   folder filter. */
export function foldersFlattened() {
  const kids = foldersByParent();
  const out = [];
  (function walk(key, prefix) {
    for (const f of (kids.get(key) || [])) {
      const pathLabel = prefix ? prefix + ' / ' + f.name : f.name;
      out.push({ id: f.id, pathLabel });
      walk(f.id, pathLabel);
    }
  })('root', '');
  return out;
}

export function renderSidebar() {
  const list = $('sidebarList');
  list.replaceChildren();
  const q = S.sidebarFilter.trim().toLowerCase();
  const tableText = (s) => (sourceLabel(s) + ' ' + (s.name || '')).toLowerCase();
  const tables = S.sources.filter((s) => !q || tableText(s).includes(q));

  const tablesIn = new Map();                 // folder id (null→'root') → [tables]
  for (const s of tables) {
    const k = s.folder_id ?? 'root';
    if (!tablesIn.has(k)) tablesIn.set(k, []);
    tablesIn.get(k).push(s);
  }
  for (const arr of tablesIn.values()) arr.sort(cmpTables);
  const childFolders = foldersByParent();

  // Under a filter, keep a folder only if it (or a descendant) holds a match.
  function folderShown(fid) {
    if (!q) return true;
    if ((tablesIn.get(fid) || []).length) return true;
    return (childFolders.get(fid) || []).some((c) => folderShown(c.id));
  }
  function tableCount(fid) {
    let n = (tablesIn.get(fid) || []).length;
    for (const c of (childFolders.get(fid) || [])) n += tableCount(c.id);
    return n;
  }

  function renderInto(key, depth) {
    const folders = (childFolders.get(key) || []).filter((f) => folderShown(f.id));
    folders.forEach((f, i) => {
      list.append(folderHeaderRow(f, depth, folders, i, tableCount(f.id)));
      const collapsed = S.collapsedFolders.has(f.id) && !q;   // a filter forces open
      if (!collapsed) renderInto(f.id, depth + 1);
    });
    for (const s of (tablesIn.get(key) || [])) list.append(sidebarRow(s, { depth }));
  }

  // OPEN — the working set. Reorder within it (drag or ▲/▼) is the tab-strip
  // order; drag a table from the tree below onto it to open one.
  const openSrcs = openTabsSorted().filter((s) => !q || tableText(s).includes(q));
  if (S.sources.length) {
    const oh = el('div', 'menu-header sidebar-open-header');
    oh.append(el('span', 'sidebar-open-label', 'Open'));
    if (openSrcs.length > 1) {
      const closeAll = el('button', 'sidebar-closeall', 'close all');
      closeAll.title = 'Close every open tab — the tables stay in the case, under All tables';
      closeAll.onclick = (e) => { e.stopPropagation(); closeAllTabs(); };
      oh.append(closeAll);
    }
    wireOpenDrop(oh);
    list.append(oh);
    if (openSrcs.length) {
      openSrcs.forEach((s, i) => list.append(openSidebarRow(s, i, openSrcs.length)));
    } else {
      const z = el('div', 'sidebar-rootzone sidebar-openzone', 'drag a table here to open it');
      wireOpenDrop(z);
      list.append(z);
    }
  }

  // ALL TABLES — every table in the case, organized into folders whether or
  // not it's currently open.
  if (!tables.length && !S.folders.length) {
    list.append(el('div', 'note-status', q ? 'No matching tables.' : 'No tables in this case yet.'));
  } else {
    if (S.sources.length) list.append(allTablesHeader());
    renderInto('root', 0);
    if (S.folders.length) list.append(rootDropZone());  // drag a table back out of a folder
  }

  const pages = pageTabsSorted();
  const shownPages = pages.filter((t) => !q || t.label.toLowerCase().includes(q));
  if (shownPages.length) {
    // The Pages header takes a dropped dashboard: that's how a board is
    // promoted into the page strip (its pin action does the same).
    const ph = el('div', 'menu-header sidebar-pages-header', 'Pages');
    wirePagesDrop(ph);
    list.append(ph);
    for (const t of shownPages) list.append(pageSidebarRow(t, pages.indexOf(t), pages.length));
  }

  // Dashboards are a section here, not a top-strip tab — a dashboard is a
  // function (build several named boards), not one page. dashboard.js owns
  // the rows (open/rename/delete + "New dashboard"). Not gated on the case
  // having tables: a fresh case with a profile applied already has boards,
  // and an empty one still needs the "New dashboard" row to be reachable.
  renderDashboardsInto(list);
}

/* The "All tables" header, with the two bulk opens on it. They sit here
   rather than beside "close all" on the Open header because that is what
   they act on: everything in the tree below, open or not. Close all stays
   with the tabs it closes. Each hides itself when it would do nothing —
   a case with every table already open has no "open all" to offer. */
function allTablesHeader() {
  // Its own class, not the Open header's: that one is a drop target (drop
  // a table on it to open it) and is how the Open section is identified.
  const h = el('div', 'menu-header sidebar-all-header');
  h.append(el('span', 'sidebar-all-label', 'All tables'));
  const closed = tablesToOpen();
  const tagged = taggedTablesToOpen();
  if (tagged.length && tagged.length < closed.length) {
    const t = el('button', 'sidebar-closeall', 'tagged');
    t.title = `Open the ${tagged.length} closed table${tagged.length === 1 ? '' : 's'} that ${tagged.length === 1 ? 'has' : 'have'} tagged rows`;
    t.onclick = async (e) => {
      e.stopPropagation();
      const n = await openTables(tagged);
      toast(`Opened ${n} table${n === 1 ? '' : 's'} with tagged rows`);
    };
    h.append(t);
  }
  if (closed.length) {
    const a = el('button', 'sidebar-closeall', 'open all');
    a.title = `Open all ${closed.length} closed table${closed.length === 1 ? '' : 's'} as tabs`;
    a.onclick = async (e) => {
      e.stopPropagation();
      if (closed.length > OPEN_ALL_CONFIRM_AT
          && !(await confirmDialog(`Open ${closed.length} tables as tabs?`, { okLabel: 'Open all' }))) return;
      const n = await openTables(closed);
      toast(`Opened ${n} table${n === 1 ? '' : 's'}`);
    };
    h.append(a);
  }
  return h;
}

/* A folder in the tree: disclosure + name + recursive table count, the
   ▲/▼/＋/✕ actions, and a drop target (a table dragged onto it joins). */
export function folderHeaderRow(f, depth, siblings, index, count) {
  const collapsed = S.collapsedFolders.has(f.id) && !S.sidebarFilter.trim();
  const row = el('div', 'sidebar-folder');
  row.style.setProperty('--depth', String(depth));
  const tw = el('button', 'folder-twisty', collapsed ? '▸' : '▾');
  tw.title = collapsed ? 'Expand' : 'Collapse';
  tw.onclick = () => toggleFolderCollapsed(f.id);
  const name = el('button', 'menu-item folder-name', f.name);
  name.title = 'Click to collapse or expand · double-click to rename';
  name.onclick = () => toggleFolderCollapsed(f.id);
  name.ondblclick = (e) => { e.preventDefault(); renameFolder(f); };
  const cnt = el('span', 'sidebar-row-count', String(count));
  const acts = el('div', 'sidebar-row-actions');
  const up = el('button', 'menu-item-action', '▲');
  up.title = 'Move folder up';
  up.disabled = index === 0;
  up.onclick = () => reorderFolder(f, siblings, -1);
  const down = el('button', 'menu-item-action', '▼');
  down.title = 'Move folder down';
  down.disabled = index === siblings.length - 1;
  down.onclick = () => reorderFolder(f, siblings, 1);
  const add = el('button', 'menu-item-action', '＋');
  add.title = 'New subfolder';
  add.onclick = () => createFolder(f.id);
  const del = el('button', 'menu-item-action', '✕');
  del.title = 'Delete folder — its tables move out, nothing is deleted';
  del.onclick = () => deleteFolder(f);
  acts.append(up, down, add, del);
  row.append(tw, name, cnt, acts);
  wireFolderDrop(row, f.id);
  return row;
}

function rootDropZone() {
  const z = el('div', 'sidebar-rootzone', 'drop here to remove from folder');
  wireFolderDrop(z, null);
  return z;
}

/* Expand a folder and every folder above it, so the tables an import just
   filed there show in the tree — an import into a folder the analyst had
   collapsed would otherwise land out of sight. */
export function revealFolder(id) {
  const parentOf = new Map(S.folders.map((f) => [f.id, f.parent_id ?? null]));
  const seen = new Set();
  let changed = false;
  for (let fid = id; fid != null && !seen.has(fid); fid = parentOf.get(fid) ?? null) {
    seen.add(fid);
    if (S.collapsedFolders.delete(fid)) changed = true;
  }
  if (changed) saveCollapsedFolders();
}

function toggleFolderCollapsed(id) {
  if (S.collapsedFolders.has(id)) S.collapsedFolders.delete(id);
  else S.collapsedFolders.add(id);
  saveCollapsedFolders();
  renderSidebar();
}

export async function createFolder(parentId = null) {
  const name = await promptDialog(parentId ? 'New subfolder name:' : 'New folder name:', '', { okLabel: 'Create' });
  if (!name || !name.trim()) return;
  try {
    await post('/api/folders', { name: name.trim(), parent_id: parentId });
    if (parentId != null) S.collapsedFolders.delete(parentId);  // reveal the new child
    saveCollapsedFolders();
    await loadSources(S.sourceId);
  } catch (e) { toast('Could not create folder: ' + e.message, 6000); }
}

async function renameFolder(f) {
  const name = await promptDialog('Rename folder:', f.name, { okLabel: 'Rename' });
  if (!name || !name.trim() || name.trim() === f.name) return;
  try { await post(`/api/folders/${f.id}/rename`, { name: name.trim() }); await loadSources(S.sourceId); }
  catch (e) { toast('Could not rename folder: ' + e.message, 6000); }
}

async function deleteFolder(f) {
  if (!(await confirmDialog(`Delete folder “${f.name}”? Its tables move out of it; nothing is deleted.`,
    { danger: true, okLabel: 'Delete folder' }))) return;
  try { await api(`/api/folders/${f.id}`, { method: 'DELETE' }); await loadSources(S.sourceId); }
  catch (e) { toast('Could not delete folder: ' + e.message, 6000); }
}

async function reorderFolder(f, siblings, dir) {
  const ids = siblings.map((x) => x.id);
  const i = ids.indexOf(f.id);
  const j = i + dir;
  if (j < 0 || j >= ids.length) return;
  [ids[i], ids[j]] = [ids[j], ids[i]];
  try {
    await post('/api/folders/reorder', { parent_id: f.parent_id ?? null, ordered_ids: ids });
    await loadSources(S.sourceId);
  } catch (e) { toast('Could not reorder folders: ' + e.message, 6000); }
}

async function moveTableToFolder(sourceId, folderId) {
  try { await post(`/api/source/${sourceId}/folder`, { folder_id: folderId }); await loadSources(S.sourceId); }
  catch (e) { toast('Could not move table: ' + e.message, 6000); }
}

/* The row's "Move to a folder" button — the keyboard/click path to the
   same thing dragging does, and the only way to reach a collapsed or
   scrolled-away target. */
function openMoveMenu(anchor, s) {
  const items = [{ header: 'Move to a folder' }];
  if (s.folder_id != null) items.push({ label: '↥ Remove from folder', onclick: () => moveTableToFolder(s.id, null) });
  items.push({
    label: '＋ New folder…',
    onclick: async () => {
      const name = await promptDialog('New folder name:', '', { okLabel: 'Create' });
      if (!name || !name.trim()) return;
      try {
        const f = await post('/api/folders', { name: name.trim(), parent_id: null });
        await moveTableToFolder(s.id, f.id);
      } catch (e) { toast('Could not create folder: ' + e.message, 6000); }
    },
  });
  const flat = foldersFlattened().filter((f) => f.id !== s.folder_id);
  if (flat.length) items.push('-');
  for (const f of flat) items.push({ label: '🗀 ' + f.pathLabel, onclick: () => moveTableToFolder(s.id, f.id) });
  dropdownMenu(anchor, items);
}

/* Dragging a table row files it into a folder. Its own drag var, separate
   from the tab strip's draggedTabId (wireTabDrag) — the two never share a
   node, and a sidebar drag means "move to folder", not "reorder the strip". */
let draggedTableId = null;

function wireTableDrag(row, id) {
  row.draggable = true;
  row.addEventListener('dragstart', (e) => {
    draggedTableId = id;
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', String(id));   // Firefox won't start a drag without data
    row.classList.add('dragging');
  });
  row.addEventListener('dragend', () => {
    draggedTableId = null;
    document.querySelectorAll('#sidebarList .drop-into').forEach((n) => n.classList.remove('drop-into'));
    row.classList.remove('dragging');
  });
}

function wireFolderDrop(node, folderId) {
  node.addEventListener('dragover', (e) => {
    if (draggedTableId == null) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    node.classList.add('drop-into');
  });
  node.addEventListener('dragleave', () => node.classList.remove('drop-into'));
  node.addEventListener('drop', (e) => {
    if (draggedTableId == null) return;
    e.preventDefault();
    const id = draggedTableId;
    node.classList.remove('drop-into');
    moveTableToFolder(id, folderId);
  });
}

/* A drop target in the Open section: a table dragged out of the tree
   (draggedTableId) is opened. Kept distinct from wireFolderDrop so the same
   tree-row drag can mean "file into a folder" or "open", by where it lands. */
function wireOpenDrop(node) {
  node.addEventListener('dragover', (e) => {
    if (draggedTableId == null) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    node.classList.add('drop-into');
  });
  node.addEventListener('dragleave', () => node.classList.remove('drop-into'));
  node.addEventListener('drop', async (e) => {
    if (draggedTableId == null) return;
    e.preventDefault();
    const id = draggedTableId;
    node.classList.remove('drop-into');
    await post(`/api/source/${id}/open`, { open: true });
    await loadSources(id);
  });
}

/* Drop target for a dashboard dragged up from the Dashboards section —
   pins it, which puts it in the page strip. */
function wirePagesDrop(node) {
  node.addEventListener('dragover', (e) => {
    if (dashDrag.id == null) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    node.classList.add('drop-into');
  });
  node.addEventListener('dragleave', () => node.classList.remove('drop-into'));
  node.addEventListener('drop', async (e) => {
    if (dashDrag.id == null) return;
    e.preventDefault();
    const id = dashDrag.id;
    dashDrag.id = null;
    node.classList.remove('drop-into');
    try {
      await post(`/api/dashboards/${id}`, { pinned: true });
      await loadDashboards();
      renderPageTabs();
      toast('Pinned to the page tabs');
    } catch (err) { toast('Could not pin: ' + err.message, 5000); }
  });
}

/* A row in the Open section — the working set. Reorder with ▲/▼ or drag
   (that IS the horizontal tab strip's order), close with ✕. The table also
   still appears in its folder in the tree below; this is just the tabs you
   have open, in the order you want them. */
export function openSidebarRow(s, index, total) {
  const active = s.id === S.sourceId && S.activeTab === 'grid';
  const row = el('div', 'sidebar-row sidebar-openrow' + (active ? ' active' : ''));
  const label = el('button', 'menu-item', sourceGlyph(s) + sourceLabel(s) + (s.error ? ' ⚠' : ''));
  label.disabled = !!s.error;
  label.title = s.error || sourceTitle(s, TABLE_MENU_HINT);
  label.onclick = () => openSource(s.id);
  if (!s.error) row.oncontextmenu = (e) => openTableContextMenu(e, s.id);
  row.append(label);
  if (!s.error) row.append(el('span', 'sidebar-row-count', s.row_count.toLocaleString()));
  const acts = el('div', 'sidebar-row-actions');
  const up = el('button', 'menu-item-action', '▲');
  up.title = 'Move earlier';
  up.disabled = index === 0;
  up.onclick = () => moveTab(s.id, -1);
  const down = el('button', 'menu-item-action', '▼');
  down.title = 'Move later';
  down.disabled = index === total - 1;
  down.onclick = () => moveTab(s.id, 1);
  const x = el('button', 'menu-item-action', '✕');
  x.title = 'Close tab — stays in the case, still listed under All tables below';
  x.onclick = async () => { await closeTab(s); };
  acts.append(up, down, x);
  row.append(acts);
  wireDragReorder(row, s.id, {
    containerSelector: '#sidebarList', rowSelector: '.sidebar-openrow', horizontal: false,
  });
  wireOpenDrop(row);   // a tree row dropped on an open row opens it too
  return row;
}

/* A page tab's row: click to show it, ▲/▼ or drag to reorder. No ✕ —
   unlike a table tab, a page tab isn't something you can close and reopen
   (SQL and Timeline are always there; a plugin tab comes and goes with its
   plugin's checkbox in Settings), so there's nothing for one to do. */
export function pageSidebarRow(t, index, total) {
  const closed = pageTabClosed(t.key);
  const out = isPoppedOut(t.key);
  const row = el('div', 'sidebar-row' + (S.activeTab === t.key ? ' active' : '') + (closed ? ' sidebar-page-closed' : '')
    + (out ? ' sidebar-page-popped' : ''));
  row.oncontextmenu = (e) => openPageTabMenu(e, t.key);
  const label = el('button', 'menu-item', t.label);
  label.title = closed ? `${t.label} — closed; click to reopen` : (t.title || t.label);
  // Showing a closed page reopens it — the sidebar is the reopen path,
  // same as a closed table's row under All tables.
  label.onclick = () => { reopenPageTab(t.key); t.show(); };
  const badge = t.key === 'watchlist' ? watchlistBadge() : null;
  if (badge) {
    const pill = el('span', 'tab-badge', badge.text);
    pill.title = badge.title;
    label.append(pill);
  }
  row.append(label);
  const acts = el('div', 'sidebar-row-actions');
  const pop = el('button', 'menu-item-action sidebar-popout', '⧉');
  pop.title = out ? 'Open in its own window — click to bring that window forward' : 'Open in its own window';
  pop.onclick = (e) => { e.stopPropagation(); if (out) showPopout(t.key); else popOut(t.key); };
  acts.append(pop);
  if (closed) {
    const add = el('button', 'menu-item-action', '＋');
    add.title = 'Reopen this page tab';
    add.onclick = (e) => { e.stopPropagation(); reopenPageTab(t.key); t.show(); };
    acts.append(add);
  } else {
    const x = el('button', 'menu-item-action', '✕');
    x.title = 'Close this page tab';
    x.onclick = (e) => { e.stopPropagation(); closePageTab(t.key); };
    acts.append(x);
  }
  const up = el('button', 'menu-item-action', '▲');
  up.title = 'Move earlier';
  up.disabled = index === 0;
  up.onclick = () => movePageTab(t.key, -1);
  const down = el('button', 'menu-item-action', '▼');
  down.title = 'Move later';
  down.disabled = index === total - 1;
  down.onclick = () => movePageTab(t.key, 1);
  acts.append(up, down);
  row.append(acts);
  wireDragReorder(row, t.key, {
    containerSelector: '#sidebarList',
    rowSelector: '.sidebar-row',
    horizontal: false,
    currentIds: () => pageTabsSorted().map((x) => x.key),
    onReorder: setPageTabOrder,
  });
  return row;
}

export function sidebarRow(s, { depth = 0 } = {}) {
  const open = s.is_open;
  // S.activeTab !== 'grid' means SQL/Timeline is showing — S.sourceId is
  // still the last-open source in that state (nothing clears it), but
  // nothing in the sidebar represents SQL/Timeline, so no row should read
  // as active; #tabSql/#tabTimeline carry that highlight instead.
  const active = open && s.id === S.sourceId && S.activeTab === 'grid';
  const row = el('div', 'sidebar-row' + (active ? ' active' : ''));
  row.style.setProperty('--depth', String(depth));
  const label = el('button', 'menu-item', sourceGlyph(s) + sourceLabel(s) + (s.error ? ' ⚠' : ''));
  label.disabled = !!s.error;
  if (s.error) label.title = s.error;
  label.onclick = open ? () => openSource(s.id) : async () => {
    await post(`/api/source/${s.id}/open`, { open: true });
    await loadSources(s.id);
  };
  row.append(label);
  if (!s.error) {
    // Same menu the tab strip's right-click opens, on the table's name in
    // the sidebar — including for a closed table, which gets no Close and
    // whose Columns… opens it first (openTableMenu: the dialog's panels all
    // read the live S.layout/S.columns).
    row.oncontextmenu = (e) => openTableContextMenu(e, s.id);
    label.title = sourceTitle(s, TABLE_MENU_HINT);
    row.append(el('span', 'sidebar-row-count', s.row_count.toLocaleString()));
    const acts = el('div', 'sidebar-row-actions');
    const mv = el('button', 'menu-item-action', '🗀');
    mv.title = 'Move to a folder';
    mv.onclick = (e) => openMoveMenu(e.currentTarget, s);
    acts.append(mv);
    row.append(acts);
    wireTableDrag(row, s.id);
  }
  return row;
}

/* Collapse state persisted the same way S.keymap/S.appearance are
   (localStorage, not workspace/ — this is a per-browser UI preference,
   not case- or cross-case-workflow state). #btnTabJump is the same button
   that used to open the dropdown — same position, same "where users
   already look" reasoning — repurposed into a plain visibility toggle. */
export const SIDEBAR_KEY = 'winnow.sidebar';

export function setSidebarVisible(visible) {
  $('sidebar').hidden = !visible;
  $('btnTabJump').textContent = visible ? '◀' : '▶';
  $('btnTabJump').setAttribute('aria-pressed', String(visible));
  $('btnTabJump').title = visible ? 'Hide the table list' : 'Show every table in the case';
  saveSidebarPrefs({ collapsed: !visible });
}

export const SIDEBAR_W_DEFAULT = 220;
export const SIDEBAR_W_MIN = 140;   // narrower than this and the row counts collide with the names
export const SIDEBAR_W_MAX = 640;

export function setSidebarWidth(px) {
  const w = Math.round(Math.min(SIDEBAR_W_MAX, Math.max(SIDEBAR_W_MIN, px)));
  // One custom property on the root, read by .sidebar's width — so nothing
  // has to touch inline styles on the element the CSS already owns.
  document.documentElement.style.setProperty('--sidebar-w', w + 'px');
  return w;
}

/* Exported for the column list pinned to the sidebar's foot
   (columndock.js), whose open flag and height share this key. */
export function saveSidebarPrefs(patch) {
  let cur = {};
  try { cur = JSON.parse(localStorage.getItem(SIDEBAR_KEY) || '{}') || {}; } catch { /* start fresh */ }
  try { localStorage.setItem(SIDEBAR_KEY, JSON.stringify({ ...cur, ...patch })); } catch { /* private mode */ }
}

export function loadSidebarPrefs() {
  try { return JSON.parse(localStorage.getItem(SIDEBAR_KEY) || '{}') || {}; } catch { return {}; }
}

export function initSidebar() {
  const prefs = loadSidebarPrefs();
  setSidebarWidth(prefs.width || SIDEBAR_W_DEFAULT);
  S.collapsedFolders = loadCollapsedFolders();
  // Collapsed by DEFAULT: a case should open showing the evidence, not a
  // panel of navigation. The tab strip already names the open tables; the
  // sidebar is one ` (or the ◀ button) away when the analyst wants the
  // full list — and once they choose to keep it open, that choice
  // persists like every other panel preference here.
  setSidebarVisible(!(prefs.collapsed ?? true));
}

/* Drag the sidebar's right edge to resize it, double-click to reset —
   same shape as the detail pane's handle (see detail.js). Width is
   persisted next to the collapsed flag, so it survives a reload the way
   every other panel size here does. */
export function wireSidebarResize() {
  const handle = $('sidebarResize');
  if (!handle) return;
  handle.addEventListener('mousedown', (e) => {
    e.preventDefault();
    const startX = e.clientX;
    const startW = $('sidebar').getBoundingClientRect().width;
    handle.classList.add('dragging');
    let width = startW;
    const move = (ev) => { width = setSidebarWidth(startW + (ev.clientX - startX)); };
    const up = () => {
      document.removeEventListener('mousemove', move);
      document.removeEventListener('mouseup', up);
      handle.classList.remove('dragging');
      saveSidebarPrefs({ width });
      // The grid sizes itself off the space left over, so it has to be
      // told the viewport changed — the window 'resize' event never fires
      // for a layout change we made ourselves.
      window.dispatchEvent(new Event('resize'));
    };
    document.addEventListener('mousemove', move);
    document.addEventListener('mouseup', up);
  });
  handle.addEventListener('dblclick', () => {
    saveSidebarPrefs({ width: setSidebarWidth(SIDEBAR_W_DEFAULT) });
    window.dispatchEvent(new Event('resize'));
  });
}

/* Row identity (source_id, rid) survives a view rebuild even though pos
   doesn't (see CLAUDE.md — positions are view-specific and get wiped on
   every rebuild). Capture whichever row was under the selection/cell-range/
   cursor so a caller can find that same row again after a rebuild and
   re-center the grid on it (recenterOnRow). A flat view's filter changes no
   longer need this pair — rebuildView carries the cursor row itself
   (keepRow, view.js); it remains for the grouped case in landOnFilters
   and for landings that come from elsewhere (the timeline, a plugin). */
export function selectedRowAnchor() {
  let pos = -1;
  if (S.cellRange) pos = S.cellRange.r0;
  else if (selCount()) pos = selFirst();
  else if (S.cursor >= 0) pos = S.cursor;
  const r = pos >= 0 ? rowAt(pos) : null;
  return r ? { source_id: r.source_id, rid: r.rid } : null;
}

export async function recenterOnRow(anchor) {
  if (!anchor || !S.view || S.groupByCols.length) return;
  let pos;
  try {
    ({ pos } = await api(`/api/row_position?view_id=${S.view.view_id}&source_id=${anchor.source_id}&rid=${anchor.rid}`));
  } catch { return; }
  if (pos == null) return;
  // Checked again on the far side of the await: the view can go while that
  // request is in flight — a case switch, a rebuild, the table being
  // removed — and reading row_count off nothing throws where nobody is
  // catching, which fails the whole page rather than skipping a scroll.
  if (!S.view) return;
  S.cursor = pos;
  // Centers within the row band below the sticky header: the visible band
  // is [scrollTop + headH(), scrollTop + clientHeight], hence the extra
  // headH()/2 term.
  $('body').scrollTop = rScroll($('body'), S.view.row_count,
    pos * ROW_H + ROW_H / 2 + headH() / 2 - $('body').clientHeight / 2, headH());
  render();
}

/* `seed` ({column, raw}) is the one carve-out: "filter to this value and
   nothing else" (Shift+F, the row menu's "…only") is precisely this reset
   plus one filter, and spelling the reset out a second time is how the
   timeframe carve-out below gets forgotten in the copy. */
/* Everything narrowing the table that is open, dropped — and named, so a
   caller can say what it took away. State only: no rebuild, no chrome, so
   the caller can set up the view it wants and pay for exactly one build.

   "Narrowing" is anything that can hide a row: the header boxes, the
   filter builder's tree, the tag filter and the timeframe. Grouping is
   not in the list — it reorganises the rows it is given, it does not
   remove any — and the search box is not either, since the callers here
   are the ones replacing it.

   Used by search-all's "Open ↦". A sweep counts rows in the table itself,
   ignoring every one of these, so landing the analyst on a filtered view
   of it shows fewer rows than the count they just clicked — with nothing
   on screen to say why. The timeframe is in the list for that reason and
   not by analogy: it is case-level, so it is the one most likely to be
   on for a table you have not looked at yet. */
export function clearViewNarrowing() {
  const cleared = [];
  const n = Object.values(S.filters).filter((v) => v !== '' && v != null).length;
  if (n) cleared.push(`${n} column filter${n === 1 ? '' : 's'}`);
  if ((S.filterTree.children || []).length) cleared.push('the filter builder');
  if (S.tagFilter.length) cleared.push('the tag filter');
  if (S.timeRange && S.timeRange.enabled && (S.timeRange.start || S.timeRange.end)) cleared.push('the timeframe');
  S.filters = nameMap();
  S.filterOpen = [];
  S.filterTree = { type: 'group', op: 'AND', children: [] };
  S.tagFilter = [];
  S.timeRange = { enabled: false, column: null, start: '', end: '' };
  // A pivoted session comparison is a filter plus marks, and the marks go
  // with the filter — same reasoning as clearAllFilters below.
  S.diffMarks = null;
  // The chrome that reads these, all of it. renderHead is the one that is
  // easy to forget and the one that shows: the header boxes are painted
  // from S.filters, so without it the grid lands on the unfiltered count
  // with the old filter still typed into the column it was cleared from —
  // which is the same lie as landing on the wrong count, just told by a
  // different part of the screen.
  renderHead();
  renderTagRibbon();
  updateTimeRangeButton();
  updateFiltersButton();
  return cleared;
}

export async function clearAllFilters(seed = null) {
  // A pivoted session comparison is a filter plus marks; clearing the
  // filters clears the marks with it, so the grid never wears comparison
  // chrome over a view that isn't the comparison.
  S.diffMarks = null;
  // A seed is the one filter to land on: a column's box text (`raw`), or a
  // condition for the filter tree (`cond`) when the box would read the text
  // as its own syntax — see filterByContains (detail.js).
  if (seed && seed.cond) return landOnFilters({}, { type: 'group', op: 'AND', children: [seed.cond] });
  return landOnFilters(seed ? { [seed.column]: seed.raw } : {}, { type: 'group', op: 'AND', children: [] });
}

/* Exactly this filter tree and nothing else — no header filter, search,
   tag filter or grouping ANDed underneath it. What a pivot from elsewhere
   (a session comparison's "open these rows") needs: the promise is "these
   N rows", not "these N rows intersected with whatever was on screen". */
export async function replaceFilters(tree, { clearTimeframe = false } = {}) {
  return landOnFilters({}, tree, { clearTimeframe });
}

async function landOnFilters(filters, tree, { clearTimeframe = false } = {}) {
  // Deliberately doesn't touch S.timeRange — the timeframe filter is meant
  // to survive exactly this ("apply/clear filters shouldn't lose my
  // timeframe"), same as it survives applyPreset() and — unless the analyst
  // turned that off (timeframeAcrossTables) — a tab switch. Use
  // the Timeframe filter's own "Clear" button, or toggleTimeRange, for that.
  //
  // Landing on the same row afterwards is rebuildView's job now (keepRow)
  // — except under a grouping, where it has nothing to anchor on: grouped
  // positions are another address space, and dropGrouping below clears
  // the cursor before the build. Capture the row here, while the tree can
  // still resolve it, and recentre once the flat view is up.
  const anchor = S.groupByCols.length ? selectedRowAnchor() : null;
  // Grouping goes with the filters (stashed first, so toggleGrouping can
  // bring it back) — clearing "the filters" should land on the plain
  // table, not on an empty filter under the old grouping.
  if (S.groupByCols.length) {
    S.lastGroupBy = { cols: [...S.groupByCols], sort: S.groupSort, dir: S.groupSortDir };
    await dropGrouping();
  }
  S.filters = nameMap(filters);
  // Whatever survives is stated by the bar's chips; a box left revealed
  // over a filter this just replaced is the empty row all over again.
  S.filterOpen = [];
  S.search = ''; S.tagFilter = []; S.searchTerms = []; S.advCollapsed = null;
  S.filterTree = tree;
  // A pivot from a COUNT has to show the rows behind that count. The
  // numbers it came from — a dashboard widget's SQL, a session diff — are
  // computed against the whole table and know nothing about the timeframe,
  // so leaving it on would show fewer rows than the number promised. The
  // caller says so out loud (it is global state) rather than this being a
  // silent difference between two drills.
  if (clearTimeframe) {
    S.timeRange = { enabled: false, column: null, start: '', end: '' };
    updateTimeRangeButton();
  }
  updateFiltersButton();
  $('search').value = '';
  renderHead(); renderTagRibbon();
  // Either way one awaited build, never a detaching one: the two lines
  // below act on the view it lands (docs/notes/ui.md — a build that goes
  // to the background resolves with the old view still installed, and
  // syncSearchExpansion and recenterOnRow would then run against the
  // rows this function just cleared, under chrome already showing the
  // cleared state).
  if (S.searchMode !== 'contains') await setSearchMode('contains', { detach: false }); // also rebuilds the view
  else await rebuildView({ keepScroll: false });
  syncSearchExpansion(false);
  await recenterOnRow(anchor);
}

/* What the current view exports to, in the order the Export dialog offers
   them: the server's VIEW_EXPORT_FORMATS (store.py), by key. `about` is
   the pane's line on the chosen one; `tags` is what the file's Tags column
   holds in it. */
export const VIEW_EXPORT_FORMATS = [
  { key: 'csv', label: 'CSV', ext: 'csv', title: 'Comma-separated values', tags: 'its tags, separated by “; ”',
    about: 'Comma-separated, UTF-8. Opens in any spreadsheet, and imports back into Winnow.' },
  { key: 'tsv', label: 'TSV', ext: 'tsv', title: 'Tab-separated values', tags: 'its tags, separated by “; ”',
    about: 'Tab-separated, UTF-8. A cell holding a tab or a line break is quoted, the way Excel writes one.' },
  { key: 'xlsx', label: 'Excel', ext: 'xlsx', title: 'An Excel workbook', tags: 'its tags, separated by “; ”',
    about: 'One worksheet named after the table, continued on “Name (2)” past Excel’s 1,048,575 rows. '
      + 'The workbook is written whole before it downloads, so a big one takes a moment.' },
  { key: 'jsonl', label: 'JSON Lines', ext: 'jsonl', title: 'One JSON object per line', tags: 'its tags, as a list', json: true,
    about: 'One JSON object per row, a row to a line, for jq, scripts and log platforms. Every value exactly as the case holds it.' },
  { key: 'json', label: 'JSON', ext: 'json', title: 'One JSON array', tags: 'its tags, as a list', json: true,
    about: 'The same objects as JSON Lines, in a single array. Every value exactly as the case holds it.' },
  { key: 'md', label: 'Markdown', ext: 'md', title: 'A Markdown table', tags: 'its tags, separated by “; ”', report: true,
    about: 'A table to paste into a report, a ticket or a wiki. Characters Markdown would turn into formatting are escaped, so values read as they are.' },
  { key: 'html', label: 'HTML', ext: 'html', title: 'A web page', tags: 'its tags, in their colors', report: true,
    about: 'A page that opens in any browser: the table, its tags in their colors, and what narrows the view. No scripts and nothing fetched, so it is safe to attach to a report.' },
];
const EXPORT_FORMAT_KEY = 'winnow.exportFormat';   // localStorage: the format last exported to
// Past this many rows Markdown and HTML still export, with a warning: they
// are report formats, and a page of a million rows is one nothing opens.
export const REPORT_FORMAT_ROWS = 10000;

const WINNOW_EXPORT_COLUMNS = { 'w:line': 'Line', 'w:table': 'Table', 'w:tags': 'Tags', 'w:note': 'Note' };
/* An export column's name in the file: Winnow's own by name, the table's
   as they are ("c:Host" is Host). */
const colLabel = (key) => WINNOW_EXPORT_COLUMNS[key] || key.slice(2);
const sameColumns = (a, b) => a.length === b.length && a.every((c, i) => c.key === b[i].key && c.on === b[i].on);

/* Names made unique the way the server writes JSON keys (_unique_keys):
   a repeat, compared without case, gets _1, _2… — so the list shows the
   key a table's own Note column really gets. */
function uniqueKeys(names) {
  const used = new Set();
  return names.map((name) => {
    let key = name;
    for (let n = 1; used.has(key.toLowerCase()); n++) key = `${name}_${n}`;
    used.add(key.toLowerCase());
    return key;
  });
}

/* Export, in the table menu's frame: what can be exported down a side
   list — the view on screen, then the whole case as a workbook, tagged
   rows or every row — each with its size under its name; the chosen one
   on the right says what goes in the file, and the one main button on
   the foot exports it, saying how much. It was two paragraphs, each over
   a row of two buttons. The view picks its format too (VIEW_EXPORT_FORMATS),
   remembered from one export to the next, and its columns: which go in
   the file and in what order, starting from the grid's. */
export function openExportModal(section = null) {
  const real = () => (S.sources || []).filter((s) => !s.is_merge && !s.error);
  const sum = (k) => real().reduce((n, s) => n + (s[k] || 0), 0);
  const src = S.sources.find((s) => s.id === S.sourceId);
  let viewTagged = false;
  let viewFormat = 'csv';
  try {
    const kept = localStorage.getItem(EXPORT_FORMAT_KEY);
    if (VIEW_EXPORT_FORMATS.some((f) => f.key === kept)) viewFormat = kept;
  } catch { /* private mode: CSV */ }
  const format = () => VIEW_EXPORT_FORMATS.find((f) => f.key === viewFormat);
  // The view's file, column by column in its order: { key, on } with key
  // "w:line", "w:table", "w:tags", "w:note" for the ones Winnow adds and
  // "c:<name>" for the table's — the names /api/export's `columns` takes.
  // Seeded from the grid: its order (S.order), a hidden column unticked.
  const gridColumns = () => {
    const names = S.columns.map((c) => c.name);
    const order = [...S.order.filter((n) => names.includes(n)), ...names.filter((n) => !S.order.includes(n))];
    return [{ key: 'w:line', on: true }, ...(src && src.is_merge ? [{ key: 'w:table', on: true }] : []),
      { key: 'w:tags', on: true }, { key: 'w:note', on: true },
      ...order.map((n) => ({ key: 'c:' + n, on: !(S.layout[n] || {}).hidden }))];
  };
  let fileCols = gridColumns();
  let plan = null;   // /api/export/all_xlsx/plan, for the every-row pane
  modal('Export', (b) => {
    const go = (url) => { window.location = caseUrl(url); $('modal').hidden = true; };
    const main = el('button', 'btn primary table-menu-close');
    let run = null;
    const setMain = (label, fn, disabled = false) => { main.textContent = label; main.disabled = disabled; run = fn; };
    main.onclick = () => run && run();

    /* The view: its format, what narrows it said in a line, then the
       file's columns as a list — the ones Winnow adds first, then the
       grid's in its order, a hidden one unticked. Ticking chooses what
       goes in the file and dragging (or ⤒ ⤓, or Alt+↑ ↓) where, Winnow's
       own included; only this export, the grid stays as it is. The
       choice lasts while the dialog is open, across formats, and starts
       from the grid again the next time. */
    function buildViewPane(pane) {
      const stats = el('div', 'mb-stats');
      const summary = el('div', 'mb-summary');
      const seg = tableMenuSeg([['all', 'Every row', 'Every row the view shows'], ['tagged', 'Tagged rows only', 'Only the rows of the view that carry a tag']],
        () => (viewTagged ? 'tagged' : 'all'), (key) => { viewTagged = key === 'tagged'; seg.paint(); paint(); });
      summary.append(stats, seg.seg);
      const formats = tableMenuSeg(VIEW_EXPORT_FORMATS.map((f) => [f.key, f.label, f.title]), () => viewFormat, (key) => {
        viewFormat = key;
        try { localStorage.setItem(EXPORT_FORMAT_KEY, key); } catch { /* not remembered, still chosen */ }
        formats.paint(); paint();
        pane.dispatchEvent(new Event('sections:changed'));   // the rail's hint names the format
      }, 'export-formats');
      const formatRow = el('div', 'export-format');
      formatRow.append(el('span', 'export-format-label', 'Format'), formats.seg);
      const notes = el('ul', 'mb-notes');
      const top = el('div', 'tm-cols-top export-cols-top');
      const search = el('input', 'side-search');
      search.type = 'search';
      search.placeholder = 'Filter columns…';
      search.autocomplete = 'off';
      search.setAttribute('aria-label', 'Filter the file’s columns');
      const count = el('span', 'tm-cols-count');
      const tool = (label, title, fn) => {
        const b = el('button', 'btn ghost export-cols-tool', label);
        b.type = 'button';
        b.title = title;
        b.onclick = fn;
        return b;
      };
      // All and None act on the rows the filter shows, so "Payload" then
      // None takes every PayloadData column out in two moves.
      const showing = () => fileCols.filter((c) => matches(c));
      const allBtn = tool('All', 'Put every column the list shows in the file', () => { for (const c of showing()) c.on = true; paint(); });
      const noneBtn = tool('None', 'Leave every column the list shows out of the file', () => { for (const c of showing()) c.on = false; paint(); });
      const resetBtn = tool('Reset to the grid', 'Start again from the grid: its columns, in its order, the hidden ones left out',
        () => { fileCols = gridColumns(); paint(); });
      top.append(search, count, allBtn, noneBtn, resetBtn);
      const box = el('div', 'side-preview tm-cols-box tables-box export-box');
      const head = el('div', 'tables-head export-cols-head');
      head.append(el('span'), el('span', 'tables-name-h', 'Column in the file'), el('span', null, 'Holds'), el('span'));
      const scroller = el('div', 'side-preview-rows');
      const list = el('div', 'tables-list export-cols');
      scroller.append(list);
      const foot = el('div', 'side-preview-foot');
      box.append(head, scroller, foot);
      pane.append(summary, formatRow, notes, top, box);

      const matches = (c) => {
        const q = search.value.trim().toLowerCase();
        return !q || colLabel(c.key).toLowerCase().includes(q);
      };
      search.oninput = () => paint();

      function applied() {
        const out = [];
        const tree = S.filterTree || {};
        const conds = (n) => (!n ? 0 : n.type === 'cond' || n.type === 'raw' ? 1 : (n.children || []).reduce((k, c) => k + conds(c), 0));
        for (const [col, raw] of Object.entries(S.filters || {})) if (raw) out.push(`${col} ${raw}`);
        if (conds(tree)) out.push(plural(conds(tree), 'built condition'));
        if (S.search) out.push(`search “${S.search}”`);
        if (S.timeRange && S.timeRange.enabled) out.push(`${S.timeRange.column} ${S.timeRange.start || '…'} → ${S.timeRange.end || '…'}`);
        if ((S.tagFilter || []).length) out.push(plural(S.tagFilter.length, 'tag') + ' filtered');
        return out;
      }
      /* What narrows the view and how it is sorted, as one clause — the
         pane's note, and the line the HTML page prints under its title. */
      function narrowing() {
        const narrowed = applied();
        const sort = (S.sort || []).map((x) => `${x.column} ${x.dir === 'desc' ? '↓' : '↑'}`).join(', ');
        return (narrowed.length ? `narrowed by ${narrowed.join(' · ')}` : 'nothing narrows it, so every row of the table')
          + (sort ? `, sorted by ${sort}.` : ', in its stored order.');
      }
      const move = (key, to) => {
        const at = fileCols.findIndex((c) => c.key === key);
        const [c] = fileCols.splice(at, 1);
        fileCols.splice(Math.max(0, Math.min(fileCols.length, to === 'top' ? 0 : to === 'bottom' ? fileCols.length : at + to)), 0, c);
        paint();
      };
      function colRow(c, name, holds) {
        const added = c.key.startsWith('w:');
        const r = el('label', 'tables-row export-col-row' + (added ? ' added' : '') + (c.on ? ' open' : ''));
        r.dataset.id = c.key;
        r.hidden = !matches(c);
        const cb = el('input');
        cb.type = 'checkbox';
        cb.checked = c.on;
        cb.dataset.role = 'pick';
        cb.setAttribute('aria-label', `Put ${colLabel(c.key)} in the file`);
        cb.onchange = () => { c.on = cb.checked; paint(); };
        // One step with the keyboard, which a drag can't be.
        cb.onkeydown = (e) => {
          if (!e.altKey || (e.key !== 'ArrowUp' && e.key !== 'ArrowDown')) return;
          e.preventDefault();
          move(c.key, e.key === 'ArrowUp' ? -1 : 1);
        };
        const moves = el('span', 'export-col-moves');
        const up = el('button', 'btn ghost collist-move', '⤒');
        up.type = 'button';
        up.dataset.role = 'top';
        up.title = `Move ${colLabel(c.key)} to the start of the file`;
        up.onclick = (e) => { e.preventDefault(); move(c.key, 'top'); };
        const down = el('button', 'btn ghost collist-move', '⤓');
        down.type = 'button';
        down.dataset.role = 'bottom';
        down.title = `Move ${colLabel(c.key)} to the end of the file`;
        down.onclick = (e) => { e.preventDefault(); move(c.key, 'bottom'); };
        moves.append(up, down);
        r.append(cb, el('span', 'tables-name static', name), el('span', 'tables-sub', holds), moves);
        wireDragReorder(r, c.key, {
          containerSelector: '.export-cols', rowSelector: '.export-col-row', horizontal: false,
          currentIds: () => fileCols.map((x) => x.key),
          onReorder: (keys) => {
            const byKey = new Map(fileCols.map((x) => [x.key, x]));
            fileCols = keys.map((k) => byKey.get(k));
            paint();
          },
        });
        return r;
      }
      function paint() {
        const f = format();
        const rows = S.view ? S.view.row_count : 0;
        const meta = new Map(S.columns.map((c) => [c.name, c]));
        // A column gone since the dialog opened (a derived one deleted) is
        // dropped, one added appears at the end, unticked.
        fileCols = fileCols.filter((c) => c.key.startsWith('w:') || meta.has(c.key.slice(2)));
        for (const c of S.columns) if (!fileCols.some((x) => x.key === 'c:' + c.name)) fileCols.push({ key: 'c:' + c.name, on: false });
        const chosen = fileCols.filter((c) => c.on);
        const winnowHolds = { 'w:line': 'the row’s line in the source', 'w:table': 'the table the row came from',
          'w:tags': f.tags, 'w:note': f.json ? 'its note, or null' : 'its note' };
        // JSON keys are unique where a header need not be: Winnow's own
        // are claimed first, so a table's own Note column is Note_1 in the
        // file wherever it sits, and the list says so (the server's
        // _JsonLinesViewExport does the same).
        const keyOf = new Map();
        if (f.json) {
          const fixed = ['w:line', 'w:table', 'w:tags', 'w:note'].filter((k) => chosen.some((c) => c.key === k));
          const tableCols = chosen.filter((c) => c.key.startsWith('c:')).map((c) => c.key);
          const keys = uniqueKeys([...fixed, ...tableCols].map(colLabel));
          [...fixed, ...tableCols].forEach((k, i) => keyOf.set(k, keys[i]));
        }
        stats.replaceChildren(tableMenuStat(rows, 'rows in the view'), tableMenuStat(src ? src.row_count : 0, 'in the table'),
          tableMenuStat(chosen.length, chosen.length === 1 ? 'column' : 'columns'));
        const lines = [el('li', 'mb-note', `What you are looking at now, as ${f.label}: ${narrowing()}`), el('li', 'mb-note', f.about)];
        if (f.report && !viewTagged && rows > REPORT_FORMAT_ROWS) {
          lines.push(el('li', 'mb-note warn', `${rows.toLocaleString()} rows is a lot for ${f.label}: a file that size is slow to open, `
            + 'or won’t open at all. Narrow the view first, or choose CSV, Excel or JSON Lines.'));
        }
        notes.replaceChildren(...lines);
        keepingFocus(list, () => list.replaceChildren(...fileCols.map((c) => {
          if (c.key.startsWith('w:')) return colRow(c, keyOf.get(c.key) || colLabel(c.key), winnowHolds[c.key]);
          const m = meta.get(c.key.slice(2));
          const hidden = (S.layout[m.name] || {}).hidden;
          const holds = (m.derived ? `derived from ${m.derived_from}` : (m.type || 'text')) + (hidden ? ' · hidden in the grid' : '');
          return colRow(c, keyOf.get(c.key) || m.name, holds);
        })));
        const listed = fileCols.filter(matches).length;
        count.textContent = listed < fileCols.length ? `${listed} of ${fileCols.length} listed`
          : `${chosen.length} of ${fileCols.length} in the file`;
        const asGrid = sameColumns(fileCols, gridColumns());
        resetBtn.disabled = asGrid;
        foot.replaceChildren(el('p', 'fb-help', asGrid
          ? 'As the grid has them. Untick a column to leave it out; drag a row, or use ⤒ ⤓ or Alt+↑ ↓, to move it.'
          : 'Chosen for this export only: the grid stays as it is, and the next export starts from it again.'));
        const url = () => {
          const about = narrowing();
          return `/api/export?view_id=${encodeURIComponent(S.view.view_id)}&format=${f.key}${viewTagged ? '&tagged_only=true' : ''}`
            + `&columns=${encodeURIComponent(JSON.stringify(chosen.map((c) => c.key)))}`
            + (f.key === 'html' ? `&about=${encodeURIComponent(about[0].toUpperCase() + about.slice(1))}` : '');
        };
        if (!S.view) setMain(`Export the view (.${f.ext})`, null, true);
        else if (!chosen.length) setMain('Choose a column to export', null, true);
        else if (viewTagged) setMain(`Export tagged rows (.${f.ext})`, () => go(url()));
        else setMain(`Export ${rows.toLocaleString()} rows (.${f.ext})`, () => go(url()));
      }
      paint();
      return { update: paint };
    }

    /* The whole case as a workbook: one worksheet per table, listed with
       what each sheet gets. Tagged rows skips the tables with none. */
    const buildCasePane = (taggedOnly) => (pane) => {
      const summary = el('div', 'mb-summary');
      const stats = el('div', 'mb-stats');
      summary.append(stats);
      const notes = el('ul', 'mb-notes');
      notes.append(el('li', 'mb-note', 'Every table in the case, not just the open one, each on its own worksheet. '
        + 'A merge has no sheet of its own: its rows are on its tables’ sheets.'));
      const box = el('div', 'side-preview tm-cols-box tables-box export-box');
      const head = el('div', 'tables-head export-head');
      head.append(el('span', 'tables-name-h', 'Worksheet'), el('span', 'tables-num', taggedOnly ? 'Tagged' : 'Rows'), el('span', 'tables-num', 'Sheets'));
      const scroller = el('div', 'side-preview-rows');
      const list = el('div', 'tables-list');
      scroller.append(list);
      const foot = el('div', 'side-preview-foot');
      box.append(head, scroller, foot);
      pane.append(summary, notes, box);
      function paint() {
        const tables = real();
        const n = (s) => (taggedOnly ? s.tagged_row_count || 0 : s.row_count || 0);
        const withRows = tables.filter((s) => n(s) > 0);
        const sheetsOf = (s) => (taggedOnly ? (n(s) ? 1 : 0) : ((plan && plan.tables.find((t) => t.id === s.id)) || { sheets: 1 }).sheets);
        stats.replaceChildren(tableMenuStat(taggedOnly ? sum('tagged_row_count') : sum('row_count'), taggedOnly ? 'tagged rows' : 'rows'),
          tableMenuStat(withRows.length, withRows.length === 1 ? 'worksheet' : 'worksheets'));
        list.replaceChildren(...tables.map((s) => {
          const r = el('div', 'tables-row export-row' + (n(s) ? ' open' : ''));
          const cell = el('span', 'tables-name-cell');
          cell.append(el('span', 'tables-name static', sourceLabel(s)));
          if (!n(s) && taggedOnly) cell.append(el('span', 'tables-sub', 'nothing tagged, no sheet'));
          const sheets = sheetsOf(s);
          r.append(cell, countCell(n(s), taggedOnly ? 'tables-tagged' : 'tables-rows'), countCell(sheets, 'tables-notes'));
          return r;
        }));
        const over = plan ? plan.over_cap : [];
        foot.replaceChildren(el('p', 'fb-help', over.length && !taggedOnly
          ? `${over.length} table${over.length === 1 ? ' is' : 's are'} past Excel’s ${plan.rows_per_sheet.toLocaleString()} rows a sheet, continued on “Name (2)” sheets.`
          : 'Excel holds 1,048,575 rows a sheet; a bigger table continues on “Name (2)”, “Name (3)”…'));
        if (taggedOnly) {
          setMain(`Export ${sum('tagged_row_count').toLocaleString()} tagged rows (.xlsx)`, () => go('/api/export/tagged_xlsx'), !sum('tagged_row_count'));
        } else {
          setMain(`Export ${plural(tables.length, 'table')} (.xlsx)`, async () => {
            // Big cases take a while: past Excel's cap, say so first.
            if (plan && plan.over_cap.length) {
              const names = plan.over_cap.map((x) => `“${x}”`).join(', ');
              const total = plan.tables.reduce((k, t) => k + t.rows, 0);
              if (!(await confirmDialog(`${names} ${plan.over_cap.length === 1 ? 'has' : 'have'} more rows than Excel allows on one worksheet. `
                + `Every row will still be exported, continued on “Name (2)” sheets. ${total.toLocaleString()} rows — this can take a while. Export anyway?`,
              { okLabel: 'Export anyway' }))) return;
            }
            go('/api/export/all_xlsx');
          }, !tables.length);
        }
      }
      paint();
      if (!taggedOnly && !plan) {
        api('/api/export/all_xlsx/plan').then((p) => { plan = p; if (pane.isConnected) paint(); }).catch(() => {});
      }
      return { update: paint };
    };

    const frame = sectionPanes({
      sections: [
        { id: 'view', group: 'This table', title: 'Current view', build: buildViewPane,
          hint: () => (S.view ? `${S.view.row_count.toLocaleString()} rows · .${format().ext}` : 'No table open') },
        { id: 'tagged', group: 'Whole case', title: 'Tagged rows', build: buildCasePane(true),
          hint: () => `${sum('tagged_row_count').toLocaleString()} rows · .xlsx` },
        { id: 'all', group: 'Whole case', title: 'Every row', build: buildCasePane(false),
          hint: () => `${sum('row_count').toLocaleString()} rows · ${plural(real().length, 'sheet')}` },
      ],
      label: 'What to export', cls: 'list-panes export-panes', paneCls: 'list-pane export-pane',
    });
    b.append(frame.panes);
    const foot = el('div', 'table-menu-foot table-menu-strip');
    foot.append(main);
    b.append(foot);
    frame.show(section || (S.view ? 'view' : 'tagged'));
  }, { wide: true, tall: true, focus: (b) => b.querySelector('.side-rail-item[aria-selected="true"]') });
}

/* DOM wiring for this module, called once by main.js. Handlers can't
   fire during load, so the order these run in doesn't matter — the
   startup steps that DO depend on order live in main.js instead. */
export function wireSources() {
for (const id of ['sourceTabs', 'pageTabs']) $(id).addEventListener('scroll', syncTabOverflow, { passive: true });
// A strip's room changes without any render of its own — plugin tabs
// landing in the other strip, the divider dragged, the window resized —
// so the fade follows the strip's box, not just its contents.
if (typeof ResizeObserver !== 'undefined') {
  const ro = new ResizeObserver(() => syncTabOverflow());
  ro.observe($('sourceTabs'));
  ro.observe($('pageTabs'));
}

$('tabSplit').addEventListener('mousedown', (e) => {
  e.preventDefault();
  const strip = $('pageTabs'), handle = $('tabSplit');
  const startX = e.clientX;
  const startW = strip.getBoundingClientRect().width;
  const max = pageTabsMaxWidth(startW + $('sourceTabs').getBoundingClientRect().width);
  const min = Math.min(PAGE_TABS_MIN, max);
  handle.classList.add('dragging');
  strip.style.maxWidth = 'none';
  const move = (ev) => {
    // The handle sits on the page strip's left edge, so dragging left grows
    // it — same "toward the edge it's docked against" rule as detailResize.
    const w = Math.round(Math.min(Math.max(startW + (startX - ev.clientX), min), max));
    strip.style.flexBasis = w + 'px';
    S.pageTabPrefs.width = w;
  };
  const up = () => {
    document.removeEventListener('mousemove', move);
    document.removeEventListener('mouseup', up);
    handle.classList.remove('dragging');
    savePageTabPrefs();
  };
  document.addEventListener('mousemove', move);
  document.addEventListener('mouseup', up);
});

/* Double-click clears the size rather than restoring some hardcoded px —
   "no preference" is a real state (content width), and it's the one a
   fresh profile starts in. */
$('tabSplit').ondblclick = () => {
  S.pageTabPrefs.width = null;
  applyPageTabsSize();
  savePageTabPrefs();
};

$('sidebarFilter').oninput = () => { S.sidebarFilter = $('sidebarFilter').value; renderSidebar(); };
$('btnNewFolder').onclick = () => createFolder(null);

$('btnTabJump').onclick = () => setSidebarVisible($('sidebar').hidden);

/* Everything scoped to the OPEN CASE. Called "Session" until the word
   was needed for something else: a session is now a named snapshot of the
   analysis, stored in the case file, and this menu is one entry among
   several here rather than the thing itself. */
$('btnCase').onclick = () => dropdownMenu($('btnCase'), [
  { label: 'Import…', onclick: openImportModal },
  { label: 'Merge tables…', onclick: () => openMergeBuilder() },
  { label: 'Tables…', onclick: openTablesManager },
  '-',
  { label: 'Export…', onclick: openExportModal },
  { label: 'Sessions…', onclick: openSessionManager },
  { label: 'Case settings…', onclick: openCaseSettings },
  { label: 'Compact case file…', onclick: () => compactCaseFile() },
  '-',
  { label: 'Log…', onclick: openLog },
  { label: 'Shut down Winnow…', onclick: shutdownWinnow },
]);

// Wrapped, not passed directly: an onclick handler is called with the
// MouseEvent, which would arrive as `seed`.
$('btnReset').onclick = () => clearAllFilters();
$('noRowsClear').onclick = () => clearAllFilters();

// The empty-case state's one useful next action, right where the eye lands —
// the same openImportModal the Case menu's "Import…" entry opens.
$('emptyImportBtn').onclick = () => openImportModal();
}

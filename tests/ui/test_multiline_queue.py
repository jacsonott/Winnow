"""Multi-line logs in the frontend: an error log whose stack traces belong
to the line above them. Recognized as it is queued, by either transport
(the server is asked both times, since the timestamp layouts live there),
below a plugin's claim; previewed an entry to a row; taught a timestamp
nobody listed, once, from the import window; and read in the row's detail
pane with its line breaks, which run together made a trace one paragraph."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from spawn import running_server
from winnow import multiline

pytestmark = pytest.mark.ui

TRACE = "java.lang.IllegalStateException: gateway refused\n\tat com.acme.Checkout.pay(Checkout.java:88)\n\t... 14 more"
APP = "\n".join([
    "2024-05-16 19:46:14,007 INFO  [main] Checkout - Started",
    "2024-05-16 19:46:15,123 ERROR [exec-3] Checkout - Payment failed", TRACE,
    "2024-05-16 19:46:16,004 WARN  [main] Stock - Slow query",
]) + "\n"
ONE_LINERS = "2024-05-16 19:46:15 a\n2024-05-16 19:46:16 b\n2024-05-16 19:46:17 c\n"
# "16/05 2024": in nobody's catalog.
ODD = "16/05 2024 19:46:15 | Job 88 failed\nRuntimeError: refused\n17/05 2024 08:00:00 | Job 89 done\n"
READ_AS_TEXT = ["Delimited", "One line per row", "Multi-line log", "Key=value", "Body file", "Secure log"]

DROP = """async (names) => {
  __winnow.S.importQueue = [];
  const ss = await __winnow.api('/api/sources');
  for (const s of ss.filter((s) => names.includes(s.name)))
    await __winnow.api('/api/source/' + s.id, { method: 'DELETE' });
  await __winnow.loadSources();
}"""


def _write(ui_csv, name, text, modified=None):
    d = Path(ui_csv).parent / "app-logs"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(text, newline="")
    if modified is not None:
        t = datetime.fromisoformat(modified).replace(tzinfo=timezone.utc).timestamp()
        os.utime(p, (t, t))
    return str(p)


def _queue_paths(page, *paths):
    page.evaluate("""async (paths) => {
      __winnow.S.importQueue = [];
      await __winnow.queuePaths(paths.map((path) => ({ path, name: path.split(/[\\\\/]/).pop() })));
      __winnow.openImportModal();
    }""", list(paths))
    page.wait_for_selector("#modal:not([hidden]) .import-pane .preview-tbl")


def _kinds(page):
    return page.evaluate("() => __winnow.S.importQueue.map((i) => i.kind)")


def _hint(page, name):
    return page.locator("#modalBody .side-rail-item", has_text=name).locator(".side-rail-hint").inner_text()


def _heads_are(page, want):
    page.wait_for_function("(want) => JSON.stringify([...document.querySelectorAll('#modalBody .preview-colname')]"
                           ".map((n) => n.textContent)) === JSON.stringify(want)", arg=want, timeout=10_000)


def _first_cell_is(page, text):
    page.wait_for_function("(t) => document.querySelector('#modalBody .preview-tbl tr:nth-child(2) td')?.textContent === t",
                           arg=text, timeout=10_000)


def _foot_says(page, text):
    page.wait_for_function("(t) => document.querySelector('#modalBody .import-preview .side-preview-foot').textContent.includes(t)",
                           arg=text, timeout=10_000)


def _import(page, name, rows):
    page.locator("#modalBody .import-foot .btn.primary").click()
    page.wait_for_function("([n, rows]) => __winnow.S.sources.some((s) => s.name === n && s.row_count === rows && s.columns.length)",
                           arg=[name, rows], timeout=20_000)
    return page.evaluate("(n) => __winnow.api('/api/sources').then((ss) => ss.find((s) => s.name === n))", name)


def test_an_error_log_by_path_imports_an_entry_to_a_row(page, ui_csv):
    try:
        _queue_paths(page, _write(ui_csv, "app-ml.log", APP))
        assert _kinds(page) == ["multiline"]
        assert _hint(page, "app-ml.log") == "Multi-line log · a row per entry"
        assert page.locator("#modalBody .import-readas button").all_inner_texts() == [
            "Multi-line log", "Delimited", "One line per row"]
        _heads_are(page, multiline.COLUMNS)
        _foot_says(page, "Multi-line log · 3 entries in the file · starting like 2024-05-16 19:46:14,007")
        # Nothing to settle, so no Year and no Dates to ask about.
        rows = page.locator("#modalBody .import-settings .derived-row:visible .derived-row-label").all_inner_texts()
        assert rows == ["Entries start with"]

        src = _import(page, "app-ml.log", 3)
        assert [(c["name"], c["type"]) for c in src["columns"]] == list(zip(multiline.COLUMNS, multiline.COLUMN_TYPES))
        assert src["ingest"] == {"kind": "multiline"}

        # The row's detail pane, with the trace's line breaks and indents.
        page.evaluate("(id) => __winnow.openSource(id)", src["id"])
        page.wait_for_function("(id) => __winnow.S.sourceId === id && document.querySelectorAll('#body .row').length === 3", arg=src["id"])
        page.locator("#body .row").nth(1).dblclick()
        details = page.locator("#detailFields dd[data-col=Details]")
        details.wait_for()
        assert TRACE in details.inner_text()
        assert details.evaluate("(dd) => dd.getClientRects()[0].height > 2.5 * parseFloat(getComputedStyle(dd).fontSize)")
    finally:
        page.evaluate(DROP, ["app-ml.log"])


def test_an_upload_is_recognized_by_asking_the_server(page):
    """The browser holds the file and the server the layouts, so the start
    of each file nothing else claims is sent to be asked about, in one go."""
    asked = []
    page.on("request", lambda r: asked.append(r.url) if r.url.endswith("/recognise/heads") else None)
    try:
        page.evaluate("""async ([app, one]) => {
          __winnow.S.importQueue = [];
          await __winnow.queueFiles([new File([one], 'plain-ml.log'), new File([app], 'up-ml.log'),
            new File([app], 'up-ml.txt'), new File(['Host,Note\\nws1,a\\n'], 'hosts-ml.csv')]);
          __winnow.openImportModal();
        }""", [APP, ONE_LINERS])
        # In the order they were added, whatever the answers were.
        assert page.evaluate("() => __winnow.S.importQueue.map((i) => [i.name, i.kind])") == [
            ["plain-ml.log", "text"], ["up-ml.log", "multiline"], ["up-ml.txt", "multiline"], ["hosts-ml.csv", "csv"]]
        assert len(asked) == 1
    finally:
        page.evaluate("() => { __winnow.S.importQueue = []; }")


def test_an_uploads_year_comes_from_the_picked_files_date(page):
    text = "Dec 31 23:59:58 web01 app: a\n  more\nJan  1 00:00:01 web01 app: b\n"
    ms = datetime(2022, 1, 5, tzinfo=timezone.utc).timestamp() * 1000
    try:
        page.evaluate("""async ([text, ms]) => {
          __winnow.S.importQueue = [];
          await __winnow.queueFiles([new File([text], 'year-ml.log', { lastModified: ms })]);
          __winnow.openImportModal();
        }""", [text, ms])
        page.wait_for_selector("#modal:not([hidden]) .import-pane .preview-tbl")
        _first_cell_is(page, "2021-12-31 23:59:58")
        year = page.locator("#modalBody input.import-year")
        assert year.is_visible()
        assert page.locator("#modalBody .import-year-hint:visible").inner_text() \
            == "of the first entry · blank: 2021, from the file’s modified date (2022-01-05)"
        year.fill("2015")
        _first_cell_is(page, "2015-12-31 23:59:58")
        src = _import(page, "year-ml.log", 2)
        assert src["ingest"] == {"kind": "multiline", "year": 2015}
    finally:
        page.evaluate(DROP, ["year-ml.log"])


def test_a_date_that_reads_two_ways_can_be_turned_round(page, ui_csv):
    text = "[03/04/24 09:12:01:120 EST] 0000005b SystemErr R x\n\tat a.b\n[03/04/24 09:12:04:870 EST] 0000005b SystemOut O y\n"
    try:
        _queue_paths(page, _write(ui_csv, "SystemOut-ml.log", text, modified="2026-01-01T00:00:00"))
        _first_cell_is(page, "2024-03-04 09:12:01.120000")
        hint = page.locator("#modalBody .derived-row:visible", has=page.locator(".import-date-order")).locator(".import-year-hint")
        assert hint.inner_text() == "month first, assumed: no date here says which"
        page.locator("#modalBody .import-date-order button[data-key=dmy]").click()
        _first_cell_is(page, "2024-04-03 09:12:01.120000")
        src = _import(page, "SystemOut-ml.log", 2)
        assert src["ingest"] == {"kind": "multiline", "date_order": "dmy"}
    finally:
        page.evaluate(DROP, ["SystemOut-ml.log"])


def test_a_mixed_file_can_be_held_to_one_of_its_timestamps(page, ui_csv):
    text = APP + "16-May-2024 19:46:17.000 WARNING [main] org.apache.catalina.loader Not stopped\n"
    try:
        _queue_paths(page, _write(ui_csv, "catalina-ml.out", text))
        _foot_says(page, "4 entries in the file · starting like 2024-05-16 19:46:14,007 and 16-May-2024 19:46:17.000")
        starts = page.locator("#modalBody select.import-starts")
        assert starts.locator("option").all_inner_texts() == [
            "Any timestamp", "2024-05-16 19:46:14,007", "16-May-2024 19:46:17.000", "Custom pattern…"]
        starts.select_option("f:iso")
        _foot_says(page, "3 entries")
        assert starts.input_value() == "f:iso"
        src = _import(page, "catalina-ml.out", 3)
        assert src["ingest"] == {"kind": "multiline", "start_format": "iso"}
    finally:
        page.evaluate(DROP, ["catalina-ml.out"])


def test_a_timestamp_nobody_listed_is_taught_once(page, api, until, ui_csv):
    """Typed as a pattern in the import window, saved there, and the next
    log like it is recognized by itself."""
    path = _write(ui_csv, "odd-ml.log", ODD)
    try:
        _queue_paths(page, path)
        assert _kinds(page) == ["text"]
        assert page.locator("#modalBody .import-readas button").all_inner_texts() == READ_AS_TEXT
        page.locator("#modalBody .import-readas button[data-key=multiline]").click()
        # No timestamp Winnow knows, and it says so rather than guessing.
        _foot_says(page, "No line of this file starts with a timestamp")
        page.locator("#modalBody select.import-starts").select_option("custom")
        box = page.locator("#modalBody input.import-start-pattern")
        assert box.evaluate("(b) => b === document.activeElement")
        box.fill("dd/MM yyyy HH:mm:ss")
        _first_cell_is(page, "2024-05-16 19:46:15")
        assert _hint(page, "odd-ml.log") == "Multi-line log · entries start dd/MM yyyy HH:mm:ss"
        page.locator("#modalBody button", has_text="Save as a format…").click()
        name = page.locator("input.confirm-input")
        assert name.input_value() == "dd/MM yyyy HH:mm:ss"
        name.fill("Billing jobs")
        name.press("Enter")
        until(page, lambda: any(f["name"] == "Billing jobs" for f in api("/api/timestamp_formats")), "the format to be saved")
        _queue_paths(page, path)
        assert _kinds(page) == ["multiline"]
        _first_cell_is(page, "2024-05-16 19:46:15")
        src = _import(page, "odd-ml.log", 2)
        assert src["ingest"] == {"kind": "multiline", "patterns": ["dd/MM yyyy HH:mm:ss"]}
    finally:
        page.evaluate(DROP, ["odd-ml.log"])
        for f in api("/api/timestamp_formats"):
            if f["name"] == "Billing jobs":
                api(f"/api/timestamp_formats/{f['id']}", method="DELETE")


def test_a_plugins_claim_outranks_it(page, ui_csv):
    path = _write(ui_csv, "claimed-ml.log", APP)
    got = page.evaluate("""async ([path, app]) => {
      const was = __winnow.S.pluginFormats;
      __winnow.S.importQueue = [];
      __winnow.S.pluginFormats = [{ id: 'x', label: 'X log', extensions: ['.log'], filename_patterns: [], options: [] }];
      try {
        await __winnow.queuePaths([{ path, name: 'claimed-ml.log' }]);
        await __winnow.queueFiles([new File([app], 'claimed-ml.log')]);
        const q = __winnow.S.importQueue;
        return [q.map((i) => i.kind), q.map((i) => __winnow.readAsOptions(i).map((o) => o[0]))];
      } finally { __winnow.S.pluginFormats = was; __winnow.S.importQueue = []; }
    }""", [path, APP])
    assert got == [["plugin", "plugin"], [["plugin", "multiline"], ["plugin", "multiline", "text"]]]


def test_a_log_dropped_on_the_home_screen_is_in_the_dialog_it_opens(own_page, tmp_path):
    """The home screen opened the dialog without waiting for the queue. A
    CSV was queued by then; a log, whose content is asked about first, was
    not, and the dialog came up empty."""
    with running_server(tmp_path, "--no-fts") as srv:
        srv.post("/api/cases", {"path": str(tmp_path / "cases" / "t.db-winnow"), "name": "T", "group": "", "notes": ""})
        with own_page(base=srv.base + "/", viewport=(1200, 800), wait_until="load",
                      ready="#home:not([hidden]) .home-row", ready_timeout=20_000) as pg:
            pg.evaluate("""(app) => {
              const dt = new DataTransfer();
              dt.items.add(new File([app], 'dropped.log'));
              document.querySelector('#home').dispatchEvent(new DragEvent('drop', { dataTransfer: dt, bubbles: true, cancelable: true }));
            }""", APP)
            pg.wait_for_selector("#modal:not([hidden]) .import-pane .preview-tbl", timeout=20_000)
            assert _hint(pg, "dropped.log") == "Multi-line log · a row per entry"

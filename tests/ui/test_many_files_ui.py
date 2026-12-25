"""A folder of thousands of small files in the page: what it asks the
server for, and what it puts on screen, per batch rather than per file.

Every file that landed cost four more requests (is there a watchlist, does
a column look like a timestamp, what are the tables now, scan this one), a
toast, and a row in the corner panel. With 1,000 files the import was
waiting on the page: over a minute, where the same files without a page
took 11 seconds. The server's half is tests/test_many_files.py."""

from __future__ import annotations

import json
import re
import time

import pytest

pytestmark = pytest.mark.ui

PANEL = "#jobsPanel:not([hidden])"
# Past whatever the shared server has numbered by now.
BASE = 1_000_000
FINISHED = 4_000_000_000_000


def _job(n, status, **kw):
    done = status in ("done", "error", "cancelled")
    return {
        "job_id": BASE + n, "kind": "iis", "name": f"u_ex{n:04d}.log", "status": status,
        "rows_done": 10 if status == "done" else 0, "units_done": 0, "units_total": 0, "unit": "rows",
        "tables_done": 0, "tables_total": 0, "current_table": None, "decompressing": False,
        "source_ids": [BASE + n] if status == "done" else [],
        "result": [{"id": BASE + n, "row_count": 10}] if status == "done" else None,
        "error": "File is empty" if status == "error" else None, "error_kind": None, "cancelled": False,
        "started_at": time.time(), "finished_at": time.time() if done else None,
        "finished_no": FINISHED + n if done else None, **kw,
    }


class _Server:
    """The job list, watchlist and scan routes of a server with a batch
    under way, so a poll lands exactly what the test says it does."""

    def __init__(self, page):
        self.page, self.jobs, self.polls, self.scans, self.cancelled = page, [], [], [], []
        self.scan_running = False
        self.hold, self.held = 0, []   # hold the nth poll from here until let_go
        page.route(re.compile(r"/api/ingest/jobs(\?.*)?$"), self._list)
        page.route("**/api/ingest/jobs/cancel", self._cancel)
        page.route("**/api/watchlist", lambda r: self._json(r, [{"id": 1, "value": "x"}]))
        page.route("**/api/watchlist/scan/start", self._scan)
        page.route("**/api/watchlist/scan/job*", lambda r: self._json(r, self._scan_job()))

    @staticmethod
    def _json(route, body):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    def _list(self, route):
        self.polls.append(route.request.url)
        if self.hold:
            self.hold -= 1
            if not self.hold:
                self.held.append(route)
                return
        self._json(route, {"jobs": self.jobs})

    def let_go(self, *jobs):
        """Answer the poll held, with what the server had when it asked."""
        self._json(self.held.pop(), {"jobs": list(jobs)})

    def _cancel(self, route):
        self.cancelled.append(route.request.post_data_json["job_ids"])
        self._json(route, {"cancelled": len(self.cancelled[-1])})

    def _scan_job(self):
        return {"job_id": len(self.scans), "status": "running" if self.scan_running else "done", "scanned": 0,
                "total": 1, "matched": {}, "by_source": {}, "auto_tagged": [], "watchlist_ids": None,
                "source_ids": None, "elapsed_ms": 1, "error": None, "seeded": {"tables": 0, "pairs": 0}}

    def _scan(self, route):
        self.scans.append([i - BASE for i in route.request.post_data_json["source_ids"]])
        self._json(route, self._scan_job())

    def now(self, *jobs):
        """This is what the server has from here on, and the page knows."""
        self.jobs = list(jobs)
        self.page.evaluate("() => __winnow.startJobsPoll()")
        self.page.wait_for_function(
            "(jobs) => jobs.every(([id, status]) => __winnow.seenJobStatus.get(id) === status)",
            arg=[[j["job_id"], j["status"]] for j in jobs])


@pytest.fixture
def batch(own_page):
    with own_page() as pg:
        yield pg, _Server(pg)


def _rows(page):
    return page.evaluate("""(sel) => [...document.querySelectorAll(sel + ' .job-row')].map((r) =>
        [r.querySelector('.job-name').textContent, r.querySelector('.job-detail')?.textContent || ''])""", PANEL)


def test_a_big_batch_is_a_count_and_its_failures(batch, until):
    page, srv = batch
    srv.now(*[_job(n, "done") for n in range(1, 26)], *[_job(n, "error") for n in range(26, 29)],
            _job(29, "running"), *[_job(n, "queued") for n in range(30, 40)])
    # What went wrong keeps a row of its own: it says why.
    until(page, lambda: _rows(page) == [
        ["u_ex0029.log", ""], ["10 queued", "waiting to import"], ["25 finished", "250 rows"],
        *[[f"u_ex{n:04d}.log", "File is empty"] for n in (28, 27, 26)]], "the panel's six rows")
    assert "Import failed for 3 files" in page.locator("#toast").inner_text()

    # The rest land. The page asks only for what finished since, and keeps
    # count of what it was told before.
    srv.now(*[_job(n, "done") for n in range(29, 40)])
    page.wait_for_function("() => document.getElementById('toast').textContent.includes('files imported')")
    assert page.locator("#toast").inner_text() == "36 files imported: 360 rows"
    assert any(url.endswith(f"?after={FINISHED + 28}") for url in srv.polls)
    until(page, lambda: ["36 finished", "360 rows"] in _rows(page), "the count of all 36")
    page.locator(f"{PANEL} .jobs-clear-btn").click()
    page.wait_for_selector("#jobsPanel[hidden]", state="attached")


def test_more_failures_than_fit_are_counted(batch, until):
    page, srv = batch
    srv.now(*[_job(n, "error") for n in range(1, 31)])
    until(page, lambda: len(_rows(page)) == 21, "twenty failures and a count of the rest")
    assert _rows(page)[0] == ["10 more failed", "Case ▾ → Log… has the reason for each"]


def test_a_file_that_lands_alone_is_still_named(batch, until):
    page, srv = batch
    srv.now(_job(1, "done"), _job(2, "running"), _job(3, "queued"))
    page.wait_for_function("() => document.getElementById('toast').textContent === 'u_ex0001.log: 10 rows imported'")
    until(page, lambda: ["u_ex0001.log", "10 rows"] in _rows(page), "its row")


def test_a_poll_answered_late_does_not_stop_the_polling(batch, until):
    """Files queued one after another each ask for a poll, so two can be out
    at once. The one sent first knew of no import; answered last, it was
    taken for the news, and nothing asked again: the file landed and never
    reached the table list."""
    page, srv = batch
    srv.hold = 1
    page.evaluate("() => __winnow.startJobsPoll()")
    until(page, lambda: srv.held, "the first poll")
    srv.now(_job(1, "running"))
    asked = len(srv.polls)
    srv.let_go()
    srv.jobs = [_job(1, "done")]
    until(page, lambda: len(srv.polls) > asked, "another poll")
    page.wait_for_function("() => document.getElementById('toast').textContent === 'u_ex0001.log: 10 rows imported'")


def test_a_poll_that_ends_the_batch_leaves_the_one_asked_for(batch, until):
    """A file queued while the next poll was already due left it to that
    one. Another poll then found everything before the file finished, and
    called the due one off."""
    page, srv = batch
    srv.jobs, srv.hold = [_job(1, "running")], 2
    page.evaluate("() => { __winnow.startJobsPoll(); __winnow.startJobsPoll(); }")
    until(page, lambda: srv.held, "two polls at once")
    page.wait_for_function("(id) => __winnow.seenJobStatus.get(id) === 'running'", arg=BASE + 1)
    page.evaluate("() => __winnow.startJobsPoll()")   # the second file, queued now
    srv.jobs = [_job(2, "done")]
    srv.let_go(_job(1, "done"))
    page.wait_for_function("(id) => __winnow.seenJobStatus.get(id) === 'done'", arg=BASE + 2)


@pytest.mark.parametrize("first", ["loadSources(undefined, { navigate: false })", "refreshSourcesQuietly()"])
def test_a_table_list_answered_late_does_not_undo_a_newer_one(own_page, until, first):
    """Two imports landing close together refresh the list twice, and the
    answer from before the second landed can be the last to arrive."""
    with own_page() as pg:
        held = []

        def answer(route):
            tables = route.fetch().json()
            if not held:
                held.append((route, tables))
                return
            newer = {**tables[0], "id": BASE, "name": "newer.csv", "tab_open": 0}
            route.fulfill(status=200, content_type="application/json", body=json.dumps([*tables, newer]))
        pg.route("**/api/sources", answer)
        pg.evaluate(f"() => {{ window.first = __winnow.{first}; }}")
        until(pg, lambda: held, "the first request")
        pg.evaluate("() => __winnow.loadSources(undefined, { navigate: false })")
        route, tables = held[0]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(tables))
        pg.evaluate("() => window.first")
        assert "newer.csv" in pg.evaluate("() => __winnow.S.sources.map((s) => s.name)")
        assert "newer.csv" in pg.locator("#sidebarList").inner_text()


def test_a_batch_is_scanned_for_the_watchlist_once(batch, until):
    """A scan per file, each replacing the one before it and taking over
    what that had left, started the whole batch again at every landing."""
    page, srv = batch
    srv.scan_running = True
    srv.now(*[_job(n, "done") for n in range(1, 6)], *[_job(n, "queued") for n in range(6, 9)])
    assert srv.scans == []
    srv.now(*[_job(n, "done") for n in range(6, 9)])
    until(page, lambda: srv.scans == [[1, 2, 3, 4, 5, 6, 7, 8]], "one scan of all eight")
    # Files that land while it runs wait for it, and go together.
    srv.now(_job(9, "done"))
    srv.now(_job(10, "done"))
    assert len(srv.scans) == 1
    srv.scan_running = False
    until(page, lambda: srv.scans[1:] == [[9, 10]], "one scan of the two that came after")


def test_cancelling_what_waits_is_one_request(batch, until):
    page, srv = batch
    srv.now(_job(1, "running"), *[_job(n, "queued") for n in range(2, 60)])
    page.locator(f"{PANEL} .job-row", has=page.locator(".job-name", has_text="58 queued")).locator(".job-x").click()
    until(page, lambda: srv.cancelled, "the cancel")
    assert sorted(srv.cancelled[0]) == [BASE + n for n in range(2, 60)] and len(srv.cancelled) == 1


def test_a_folder_asks_the_server_once_not_once_a_file(own_page, api, tmp_path):
    """The real thing, 40 files. An epoch column in every one: the page asks
    whether a new table has a timestamp to convert, and one answer does
    for all that share its columns."""
    names = [f"many{n:02d}.csv" for n in range(40)]
    for i, n in enumerate(names):
        (tmp_path / n).write_text("when,who\n" + "".join(f"{1767225600 + i * 60 + k},u{k}\n" for k in range(20)))
    try:
        with own_page() as pg:
            asked = []
            pg.on("request", lambda r: asked.append(f"{r.method} {re.sub('[?].*', '', r.url).split('/api/')[-1]}"))
            pg.evaluate("(r) => __winnow.openDirectoryImportModal({ root: r })", str(tmp_path))
            pg.locator("#modalBody button", has_text="Import checked (40)").click()
            pg.wait_for_selector(".toast:has-text('looks like')", timeout=30_000)
            pg.wait_for_function("(n) => __winnow.S.sources.filter((s) => s.name.startsWith('many')).length === n"
                                 " && !__winnow.ingestJobs.some((j) => ['queued', 'running'].includes(j.status))", arg=40)
            assert asked.count("POST ingest/jobs/paths") == 1 and "POST ingest/jobs/path" not in asked
            assert asked.count("GET derived/suggestions") == 1
            assert asked.count("GET watchlist") <= 4
            assert [s["name"] for s in api("/api/sources") if s["name"] in names] == names
    finally:
        for s in api("/api/sources"):
            if s["name"] in names:
                api(f"/api/source/{s['id']}", "DELETE")


def test_a_small_table_without_an_index_is_not_a_missing_one(own_page):
    """In a case with hundreds of tables (Store._index_not_worth_it)."""
    with own_page() as pg:
        def skipped(route):
            resp = route.fetch()
            body = resp.json()
            for s in body:
                s.update(has_fts=0, fts_building=False, fts_skipped=True)
            route.fulfill(response=resp, json=body)
        pg.route("**/api/sources", skipped)
        pg.evaluate("() => __winnow.loadSources().then(() => __winnow.openTablesManager('indexes'))")
        pane = pg.locator('#modal .tables-manager-pane[data-section="indexes"]')
        pane.wait_for()
        assert pane.locator(".index-status").first.inner_text() == "not needed"
        # Nothing to build all of, but one at a time is still there.
        assert pane.locator(".row-actions .btn", has_text="missing").count() == 0 or \
            not pane.locator(".row-actions .btn", has_text="missing").first.is_visible()
        pane.locator(".tables-build").first.wait_for()
        assert "goes without one" in pane.locator(".mb-notes").inner_text()

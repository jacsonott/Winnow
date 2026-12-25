"""Importing a folder of thousands of small files (a web server's logs), the
way the folder import does it: one job per file.

1,000 IIS logs took 463 s where plain SQLite took 4, and the last hundred
took thirteen times as long as the first. These pin what made it so: the
reads an import does once its rows are in stay off the reader pool, a small
file is one transaction, a case with many tables stops growing search
indexes nobody needs, and the job list says what finished since it was last
asked. And what it must not cost: a small file that fails part way still
keeps what it had read, as a big one does.
"""

from __future__ import annotations

import gzip
import json
import os
import sqlite3
import struct
import threading
import time

import pytest

from winnow import store as store_mod
from winnow.store import DEFAULT_TAGS, Store

from conftest import STANDARD_ROWS

FULL = "database or disk is full"


# ------------------------------------------------------------ small files

def _wtmp() -> bytes:
    """Three logins, in the 384-byte record (tests/test_utmp_logs.py has
    the layout)."""
    out = b""
    for i in range(1, 4):
        buf = bytearray(384)
        struct.pack_into("<hxxi", buf, 0, 7, i)
        for at, text in ((8, b"pts/0"), (40, b"ts/0"), (44, b"user%d" % i), (76, b"10.0.0.%d" % i)):
            buf[at:at + len(text)] = text
        struct.pack_into("<iIi", buf, 336, i, 1735689600 + i, 5)
        out += bytes(buf)
    return out


IIS_HEAD = "#Software: Microsoft IIS\n#Fields: date time cs-method cs-uri-stem sc-status\n"


def _iis(day: int, rows: int = 5) -> str:
    return IIS_HEAD + "".join(f"2026-01-{day:02d} 00:00:{i:02d} GET /p{i}.aspx 200\n" for i in range(rows))


SMALL = {
    "csv": ("a.csv", "Time,Host,n\n2026-01-02 03:04:05,h1,1\n2026-01-02 03:04:06,h2,2\n"),
    "text": ("notes.txt", "one\ntwo\n"),
    "json": ("e.jsonl", '{"a": 1, "b": {"c": 2}}\n{"a": 2}\n'),
    "iis": ("u_ex260102.log", _iis(2)),
    "kv": ("fg.log", 'date=2026-01-02 time=03:04:05 devname="fw" srcip=10.0.0.1\n' * 3),
    "utmp": ("wtmp", _wtmp()),
    "bodyfile": ("bodyfile.txt", "0|/etc/passwd|12|r/rrw-r--r--|0|0|99|1735689600|1735689601|0|0\n"),
    "secure": ("auth.log", "Jan  2 03:04:05 host sshd[7]: Failed password for root from 10.1.1.1 port 22 ssh2\n"),
    "multiline": ("error.log", "2026-01-02 03:04:05 ERROR no route\nSystem.Exception: no route\n   at A.B()\n2026-01-02 03:04:06 INFO up\n"),
}


def _write(folder, name, content) -> str:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    return str(path)


def _import(store, kind, path, **options):
    job = store.start_ingest_job(kind, path, options=options)
    return store.wait_for_ingest_job(job["job_id"], timeout=30)


def _statements(store, run) -> list[str]:
    for t in (store._derived_typer, store._number_typer):   # opening a case writes too
        if t:
            t.join(10)
    said: list[str] = []
    store.db.set_trace_callback(said.append)
    try:
        run()
    finally:
        store.db.set_trace_callback(None)
    return said


def _commits(said: list[str]) -> int:
    return sum(1 for s in said if s.strip().upper().startswith(("COMMIT", "RELEASE", "END")))


def _contents(store) -> list:
    """Every table: what it says of itself and all it holds."""
    out = []
    for s in store.list_sources():
        rows = [tuple(r) for r in store.db.execute(f'SELECT * FROM "{s["table_name"]}" ORDER BY rid')]
        out.append((s["name"], s["path"], s["columns"], s["row_count"], s["file_hash"], s["ingest"],
                    s["folder_id"], s["is_open"], sorted(x["column"] for x in store.list_column_indexes(s["id"])), rows))
    return out


@pytest.mark.parametrize("kind", SMALL)
def test_a_small_file_is_one_transaction(store, tmp_path, kind):
    """It was a dozen: the table, its rows, its types, each index, its
    folder, its tab. The search index waits for that one to commit, and
    has its own."""
    assert kind in Store.ONE_COMMIT_KINDS
    path = _write(tmp_path, *SMALL[kind])
    done = {}
    said = _statements(store, lambda: done.update(_import(store, kind, path, build_fts=False, folder_path="logs")))
    assert done["status"] == "done" and done["rows_done"] > 0
    a, b = said.index("SAVEPOINT one_commit"), said.index("RELEASE one_commit")
    inside, outside = said[a:b + 1], said[:a] + said[b + 1:]
    assert _commits(inside) == 1 and not any(s.startswith("ROLLBACK") for s in inside)
    assert not [s for s in outside if s.startswith(("INSERT", "CREATE", "UPDATE sources"))]
    assert not store.db.in_transaction
    [src] = store.list_sources()
    assert src["row_count"] == done["rows_done"] and not src["is_open"]


def test_a_big_file_still_commits_as_it_goes(store, write_csv, monkeypatch):
    """Its rows are parsed with the writer lock free between batches, so a
    tag click never waits for the whole of it."""
    monkeypatch.setattr(Store, "ONE_COMMIT_MAX_BYTES", 10)
    monkeypatch.setattr(store_mod, "BATCH", 1)
    said = _statements(store, lambda: _import(store, "csv", write_csv(STANDARD_ROWS), build_fts=False))
    batches = [n for n, s in enumerate(said) if s.startswith("INSERT INTO \"src_1\"")]
    assert len(batches) == len(STANDARD_ROWS) - 1
    for a, b in zip(batches, batches[1:]):
        assert _commits(said[a:b]) == 1


BROKEN = {
    "stops half way.json": ("json", '[{"a": 1}, {"a": 2}, {"a":'),
    "one bad line.jsonl": ("json", '{"a": 1}\nnot json\n{"a": 2}\n'),
    "empty.csv": ("csv", ""),
    "header only.csv": ("csv", "a,b\n"),
    "ragged.csv": ("csv", "a,b\n1\n1,2,3\n1,2\n"),
    "empty.json": ("json", ""),
    "u_ex260103.log": ("iis", ""),
    "u_ex260104.log": ("iis", "#Software: Microsoft IIS\n"),
    "u_ex260105.log.gz": ("iis", gzip.compress(_iis(5).encode())),
    "u_ex260106.log.gz": ("iis", b"\x1f\x8b\x08 not gzip"),
}


def test_one_transaction_or_many_the_case_ends_up_the_same(tmp_path, monkeypatch):
    """Every kind, and files that fail: the same tables, types, indexes,
    folders and messages whether a file was small enough or not."""
    files = [(k, _write(tmp_path / "f", *v)) for k, v in SMALL.items()]
    files += [(k, _write(tmp_path / "f", n, c)) for n, (k, c) in BROKEN.items()]

    def run(limit, name):
        monkeypatch.setattr(Store, "ONE_COMMIT_MAX_BYTES", limit)
        s = Store(str(tmp_path / name), default_tags=DEFAULT_TAGS)
        try:
            jobs = [_import(s, k, p, folder_path="web/logs" if i % 2 else "") for i, (k, p) in enumerate(files)]
            return [(j["name"], j["status"], j["error"], j["rows_done"]) for j in jobs], _contents(s)
        finally:
            s.close()

    small, big = run(1 << 20, "small.db"), run(-1, "big.db")
    assert small == big
    assert {status for _, status, _, _ in small[0]} == {"done", "error"}, "nothing failed, so half of this proved nothing"


def test_a_small_file_that_fails_keeps_what_it_had_read(store, tmp_path, monkeypatch):
    """One transaction rolls back to nothing, so the import is done again
    the ordinary way, and stops where it stopped."""
    from winnow import store as store_mod

    monkeypatch.setattr(store_mod, "BATCH", 2)
    real = store._commit_ingest_batch

    def stops_at_the_sixth_row(sql, batch, source_id, total, *a, **kw):
        if total >= 4:
            raise sqlite3.OperationalError("disk I/O error")
        return real(sql, batch, source_id, total, *a, **kw)

    monkeypatch.setattr(store, "_commit_ingest_batch", stops_at_the_sixth_row)
    done = _import(store, "text", _write(tmp_path, "n.txt", "".join(f"line {i}\n" for i in range(9))))
    assert done["status"] == "error" and "disk I/O error" in done["error"]
    assert [(s["id"], s["row_count"]) for s in store.list_sources()] == [(1, 4)]


def test_a_disk_that_fills_under_a_small_file_keeps_nothing(store, tmp_path, monkeypatch):
    def full(*a, **kw):
        raise sqlite3.OperationalError(FULL)

    monkeypatch.setattr(store, "_commit_ingest_batch", full)
    done = _import(store, "csv", _write(tmp_path, *SMALL["csv"]))
    assert done["error_kind"] == "disk_full"
    assert done["error"].endswith(" free). Nothing was imported.")
    assert store.list_sources() == [] and not store.db.in_transaction


def test_an_error_swallowed_inside_still_undoes_the_transaction(store, tmp_path, monkeypatch):
    """A `with self.db:` block that raises has rolled its own writes back,
    and some callers carry on. Held in one transaction there is no half to
    roll back, so it is all done again."""
    calls = []

    def files_badly(ids, **kw):
        calls.append(ids)
        with store.lock, store.db:
            store.db.execute("UPDATE sources SET name='half done'")
            raise sqlite3.OperationalError("no")

    monkeypatch.setattr(store, "file_imported_sources", files_badly)
    done = _import(store, "csv", _write(tmp_path, *SMALL["csv"]), folder_path="x")
    assert done["status"] == "done" and len(calls) == 2
    assert [s["name"] for s in store.list_sources()] == ["a.csv"]


def test_what_was_learned_of_a_table_rolled_back_is_forgotten(store, tmp_path, monkeypatch):
    """The next import is given the same table id, and with it whatever was
    remembered about the one that never was."""
    real, calls = store._place_job_tables, []

    def fails_once(job, results):
        calls.append(1)
        if len(calls) == 1:
            store._date_led[(results[0]["id"], "Time")] = "stale"
            store._text_sorts_by_time_cache[(results[0]["id"], "Time")] = "stale"
            raise RuntimeError("once")
        return real(job, results)

    monkeypatch.setattr(store, "_place_job_tables", fails_once)
    done = _import(store, "text", _write(tmp_path, *SMALL["text"]))
    assert done["status"] == "done" and done["source_ids"] == [1] and len(calls) == 2
    assert len(store.list_sources()) == 1
    assert "stale" not in [*store._date_led.values(), *store._text_sorts_by_time_cache.values()]


def test_a_cancel_inside_a_small_file_leaves_nothing(store, tmp_path, monkeypatch):
    """Undone with the transaction, and not tried again."""
    from winnow import store as store_mod

    monkeypatch.setattr(store_mod, "BATCH", 2)
    real, calls = store._commit_ingest_batch, []

    def cancelled_under_it(*a, **kw):
        calls.append(1)
        store.cancel_ingest_job(1)
        return real(*a, **kw)

    monkeypatch.setattr(store, "_commit_ingest_batch", cancelled_under_it)
    done = _import(store, "text", _write(tmp_path, "n.txt", "x\n" * 9))
    assert done["status"] == "cancelled" and len(calls) == 1
    assert store.list_sources() == []


@pytest.mark.parametrize("limit", [1 << 20, -1], ids=["small file", "big file"])
def test_an_import_never_reads_through_the_pool(store, tmp_path, monkeypatch, limit):
    """Each import changes the case's schema, and a pooled connection that
    finds it changed reads all of it again: every table in the case, for
    each of the few lookups an import makes about its own. That was 0.5 s
    a file with 1,000 tables, and what made each file dearer than the last."""
    monkeypatch.setattr(Store, "ONE_COMMIT_MAX_BYTES", limit)
    real, pooled = store._reader, []

    def watched():
        if threading.current_thread() is store._ingest_jobs[1]["thread"] and not getattr(store._reading, "on_writer", False):
            pooled.append(1)
        return real()

    monkeypatch.setattr(store, "_reader", watched)
    assert _import(store, "iis", _write(tmp_path, *SMALL["iis"]))["status"] == "done"
    assert pooled == []


def test_files_come_in_in_the_order_they_were_queued(store, tmp_path):
    """Two at a time, and one in six overtook the log before it: a folder
    of daily logs that no longer listed by date."""
    paths = [_write(tmp_path, f"u_ex2601{d:02d}.log", _iis(d, rows=1 + 37 * (d % 3))) for d in range(1, 29)]
    for p in paths:
        store.start_ingest_job("iis", p, options={"build_fts": False})
    store.wait_for_ingest_job(timeout=30)
    assert [s["path"] for s in store.list_sources()] == paths


def test_waiting_files_have_no_thread_each(store, tmp_path):
    path = _write(tmp_path, *SMALL["text"])
    before = threading.active_count()
    with store.lock:   # nothing can finish
        for _ in range(100):
            store.start_ingest_job("text", path, options={"build_fts": False})
        assert threading.active_count() - before <= Store.MAX_CONCURRENT_INGESTS
    store.wait_for_ingest_job(timeout=30)
    assert len(store.list_sources()) == 100


def test_close_with_files_waiting_removes_their_spools(case_path, tmp_path):
    """An uploaded file's copy goes with its job, one that never started
    included."""
    s = Store(case_path, default_tags=DEFAULT_TAGS)
    spools = [_write(tmp_path / f"spool{i}", "u.txt", "x\n") for i in range(12)]
    with s.lock:
        for p in spools:
            s.start_ingest_job("text", p, delete_after=True, spool_dir=os.path.dirname(p))
        closing = threading.Thread(target=s.close)
        closing.start()
        until = time.monotonic() + 10
        while not s._closing and time.monotonic() < until:
            time.sleep(0.01)
    closing.join(30)
    assert not closing.is_alive()
    assert [p for p in spools if os.path.exists(p) or os.path.exists(os.path.dirname(p))] == []


# ---------------------------------------------------------- search indexes

@pytest.fixture
def few_indexes(monkeypatch):
    monkeypatch.setattr(Store, "FTS_MANY_TABLES", 2)
    monkeypatch.setattr(Store, "FTS_SMALL_ROWS", 5)


def _until_built(store):
    until = time.monotonic() + 20
    while any(t.is_alive() for t in list(store._fts_threads.values())):
        assert time.monotonic() < until, "a search index never finished"
        time.sleep(0.02)


def test_a_case_with_many_tables_gives_a_small_one_no_search_index(store, tmp_path, few_indexes):
    """What an index costs every connection grows with the square of how
    many there are (0.8 s to open a case with 2,000), and a small table is
    read through in a few milliseconds without one."""
    for d in range(1, 6):
        _import(store, "iis", _write(tmp_path, f"u_ex26010{d}.log", _iis(d, rows=5)))
    _import(store, "iis", _write(tmp_path, "u_ex260110.log", _iis(10, rows=6)))
    _until_built(store)
    by_name = {s["name"]: s for s in store.list_sources()}
    assert [bool(s["has_fts"]) for s in by_name.values()] == [True, True, False, False, False, True]
    assert [s["fts_skipped"] for s in by_name.values()] == [False, False, True, True, True, False]

    # Searched all the same, and searching doesn't start the build either.
    small = by_name["u_ex260104.log"]["id"]
    spec = {"filters": [], "sort": [], "search": "p3.aspx", "search_mode": "contains"}
    assert store.build_view(small, spec)["row_count"] == 1
    _until_built(store)
    assert not store.get_source(small)["has_fts"]

    # Unless the analyst asks for it (the Tables manager's Build).
    store.start_search_index(small)
    _until_built(store)
    assert store.get_source(small)["has_fts"]
    assert store.build_view(small, spec)["row_count"] == 1


def test_tables_queued_for_an_index_count_towards_the_many(store, tmp_path, few_indexes, monkeypatch):
    """A folder's files land faster than their indexes are built."""
    let_go = threading.Event()
    real = store.build_fts
    monkeypatch.setattr(store, "build_fts", lambda sid: (let_go.wait(20), real(sid)))
    try:
        for d in range(1, 6):
            _import(store, "iis", _write(tmp_path, f"u_ex26010{d}.log", _iis(d)))
    finally:
        let_go.set()
    _until_built(store)
    assert sum(s["has_fts"] for s in store.list_sources()) == 2


# ------------------------------------------------------------ the job list

def test_the_job_list_says_what_finished_since(store, tmp_path):
    path = _write(tmp_path, *SMALL["text"])
    for _ in range(3):
        _import(store, "text", path, build_fts=False)
    jobs = store.list_ingest_jobs()
    assert [j["job_id"] for j in jobs] == [3, 2, 1]
    third, second, first = (j["finished_no"] for j in jobs)
    assert third > second > first
    assert [j["job_id"] for j in store.list_ingest_jobs(after=second)] == [3]
    assert store.list_ingest_jobs(after=third) == []
    # One still going has no number, and is always news.
    with store.lock:
        waiting = store.start_ingest_job("text", path, options={"build_fts": False})
        assert [j["job_id"] for j in store.list_ingest_jobs(after=third)] == [waiting["job_id"]]
    store.wait_for_ingest_job(timeout=30)


def test_a_page_that_outlives_the_server_still_hears_what_finished(case_path, tmp_path):
    """Winnow stopped and started again under an open window, which asks
    for what finished after the last thing the one before it told of."""
    path, last = _write(tmp_path, *SMALL["text"]), 0
    for _ in range(2):
        s = Store(case_path, default_tags=DEFAULT_TAGS)
        try:
            _import(s, "text", path, build_fts=False)
            [job] = s.list_ingest_jobs(after=last)
            assert job["job_id"] == 1
            last = job["finished_no"]
        finally:
            s.close()


def test_a_finished_job_is_kept_until_every_window_has_seen_it(store, tmp_path, monkeypatch):
    """Only the last 20 were, and a folder finishes more than that between
    two polls: a file that failed among them was never mentioned."""
    path = _write(tmp_path, *SMALL["text"])
    for _ in range(Store.INGEST_JOB_KEEP + 10):
        store.start_ingest_job("text", path, options={"build_fts": False})
    store.wait_for_ingest_job(timeout=30)
    assert len(store.list_ingest_jobs()) == Store.INGEST_JOB_KEEP + 10
    # Long after, the newest are.
    monkeypatch.setattr(Store, "INGEST_JOB_KEEP_SEC", 0)
    store._ingest_jobs_prune_at = 0
    left = store.list_ingest_jobs()
    assert len(left) == Store.INGEST_JOB_KEEP and min(j["job_id"] for j in left) > 10 - Store.MAX_CONCURRENT_INGESTS


# ---------------------------------------------------------------- routes

HDR = {"X-Timeline-Lite-Client": "1"}


def _wait_idle(client):
    until = time.monotonic() + 30
    while any(j["status"] in ("queued", "running") for j in client.get("/api/ingest/jobs").json()["jobs"]):
        assert time.monotonic() < until
        time.sleep(0.02)


def test_a_folder_is_queued_in_one_request(client, tmp_path):
    good = [_write(tmp_path, f"W3SVC1/u_ex26010{d}.log", _iis(d)) for d in (1, 2)]
    host = client.post("/api/folders", json={"name": "DC01", "parent_id": None}, headers=HDR).json()
    r = client.post("/api/ingest/jobs/paths", headers=HDR, json={"folder_id": host["id"], "files": [
        {"path": good[0], "name": "u_ex260101.log", "folder_path": "W3SVC1", "kind": "iis"},
        {"path": str(tmp_path / "gone.log"), "kind": "iis"},
        {"path": good[1], "name": "u_ex260102.log", "folder_path": "W3SVC1", "kind": "iis"},
    ]})
    assert r.status_code == 200
    # The one that can't be is said by name, and the rest go ahead.
    assert len(r.json()["queued"]) == 2
    assert r.json()["failed"] == [{"path": str(tmp_path / "gone.log"), "error": f"No file at {tmp_path / 'gone.log'}"}]
    _wait_idle(client)
    folders = {f["id"]: f for f in client.get("/api/folders").json()}
    filed = [folders[s["folder_id"]] for s in client.get("/api/sources").json()]
    assert [(f["name"], f["parent_id"]) for f in filed] == [("W3SVC1", host["id"])] * 2


def test_a_folder_for_a_table_folder_that_is_gone_is_refused_whole(client, store, tmp_path):
    path = _write(tmp_path, *SMALL["iis"])
    r = client.post("/api/ingest/jobs/paths", headers=HDR, json={"folder_id": 99, "files": [{"path": path, "kind": "iis"}]})
    assert r.status_code == 400 and "no longer exists" in r.json()["detail"]
    assert store.list_ingest_jobs() == []


def test_everything_waiting_is_cancelled_in_one_request(client, store, tmp_path):
    path = _write(tmp_path, *SMALL["text"])
    with store.lock:
        ids = [store.start_ingest_job("text", path)["job_id"] for _ in range(30)]
        r = client.post("/api/ingest/jobs/cancel", headers=HDR, json={"job_ids": [*ids, 12345]})
        assert r.json() == {"cancelled": 30}
    _wait_idle(client)
    jobs = client.get("/api/ingest/jobs").json()["jobs"]
    assert {j["status"] for j in jobs} == {"cancelled"}
    assert store.list_sources() == []
    last = max(j["finished_no"] for j in jobs)
    assert client.get("/api/ingest/jobs", params={"after": last}).json() == {"jobs": []}


def test_job_records_stay_plain_json(client, store, tmp_path):
    """The routes hand them to json.dumps as they are (JSONResponse)."""
    _import(store, "csv", _write(tmp_path, *SMALL["csv"]))
    assert json.dumps(store.list_ingest_jobs()) and json.dumps(store.list_sources())

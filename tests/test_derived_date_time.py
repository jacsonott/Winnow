"""A date in one column and a time of day in another, as one timestamp
(the date_time op), and columns joined as text (combine_columns).

The report: a data set with the date in one column and the time in the
next took three derived columns to get a timestamp out of (Row as JSON
over the two, a regex to put them side by side, then a timestamp parse).
"""

from __future__ import annotations

import csv

import pytest

from winnow import timeparse
from winnow.store import Store

HEADERS = {"X-Timeline-Lite-Client": "1"}


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "case.db-winnow"))
    yield s
    s.close()


@pytest.fixture
def table(store, tmp_path):
    """table(header, rows, name=...) -> the id of a table holding them."""
    def _make(header, rows, name="log.csv"):
        p = tmp_path / name
        with open(p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(rows)
        return store.ingest_csv(str(p), name=name, build_fts=False)["id"]
    return _make


def _derive(store, sid, name, column, op_id, params):
    res = store.add_derived_column(sid, name, column, op_id, params)
    for job in res.get("job_ids") or [res["job_id"]]:
        store.wait_for_ingest_job(job, timeout=30)
    return store.get_derived_column(res["definition"]["id"])


def _values(store, sid, name):
    view = store.build_view(sid, {"filters": [], "sort": []})
    names = [c["name"] for c in store.get_source(sid)["columns"]]
    got = store.fetch_rows(view["view_id"], 0, 500)
    return [r["cells"][names.index(name)] for r in got["rows"]]


def _join(date, clock, **params):
    return timeparse.OPERATIONS["date_time"]["parse_multi"]([date, clock], params, {})


# --------------------------------------------------------------- the reading

@pytest.mark.parametrize("date, clock, want", [
    ("2024-01-05", "13:22:01", "2024-01-05 13:22:01"),
    ("2024/1/5", "9:22", "2024-01-05 09:22:00"),
    ("1/5/2024", "1:22:01 PM", "2024-01-05 13:22:01"),
    ("01/05/24", "13:22:01", "2024-01-05 13:22:01"),           # Windows DHCP server log
    ("5-1-2024", "13:22:01", "2024-01-05 13:22:01"),
    ("05.01.2024", "13:22:01,5", "2024-01-05 13:22:01.500000"),
    ("05-Jan-24", "12:05 a.m.", "2024-01-05 00:05:00"),
    ("Fri, January 5th, 2024", "13:22:01", "2024-01-05 13:22:01"),
    ("20240105", "92201", "2024-01-05 09:22:01"),              # SQL Agent's run_date, run_time
    ("2024-01-05", "13:22:01:123", "2024-01-05 13:22:01.123000"),   # WindowsUpdate.log
    ("2024-01-05", "T13:22:01Z", "2024-01-05 13:22:01"),
    ("2024-01-05", "01:22:01 +0200", "2024-01-04 23:22:01"),   # over midnight, to UTC
])
def test_a_date_and_a_time_make_one_timestamp(date, clock, want):
    assert _join(date, clock) == want
    # Whichever of the two the dialog was opened on.
    assert _join(clock, date) == want


@pytest.mark.parametrize("date, clock, want", [
    # What a spreadsheet, a database and .NET make of the two halves. As
    # joined text each of these starts with a complete timestamp, which
    # reads as midnight on every row.
    ("2024-01-05 00:00:00", "1899-12-30 13:22:01", "2024-01-05 13:22:01"),
    ("2024-01-05T00:00:00.000Z", "1900-01-01 13:22:01.500", "2024-01-05 13:22:01.500000"),
    ("1/5/2024 12:00:00 AM", "12/30/1899 1:22:01 PM", "2024-01-05 13:22:01"),
    ("2024-01-05 00:00:00", "1970-01-01T00:00:00", "2024-01-05 00:00:00"),
])
def test_the_half_a_spreadsheet_adds_is_not_read(date, clock, want):
    assert _join(date, clock) == want
    assert _join(clock, date) == want


@pytest.mark.parametrize("date, clock", [
    ("2024-01-05", ""), ("2024-01-05", None), (None, "13:22:01"), ("-", "13:22:01"),
    ("2024-01-05 09:00:00", "13:22:01"),    # two times of day: which one?
    ("2024-01-05", "2024-01-06 13:22:01"),  # two dates
    ("2024-01-05", "2024-01-05"),
    ("2024-01-05", "13:22:01 EST"),         # a zone that can't be converted
    ("2024-01-05", "13:22:01 logon"),       # more than a time of day
    ("2024-01-05", "1322"),                 # 13:22, or 00:13:22
    ("2024-01-05", "25:00:00"), ("2024-04-31", "13:22:01"),
    ("24-01-05", "13:22:01"),               # 2024 or 2005
    ("2024-01-05", "12345678901234567890"), ("x" * 100_000, "13:22:01"),
])
def test_what_is_not_clearly_a_date_and_a_time_is_not_read(date, clock):
    assert _join(date, clock) is None
    assert _join(clock, date) is None


def test_the_date_order_settles_dates_all_in_numbers():
    assert _join("05/01/2024", "13:22:01") == "2024-05-01 13:22:01"
    assert _join("05/01/2024", "13:22:01", date_order="day first") == "2024-01-05 13:22:01"
    assert _join("5-1-24", "13:22:01", date_order="month first") == "2024-05-01 13:22:01"
    # A date the order can't be isn't read the other way round.
    assert _join("25/12/2024", "13:22:01") is None
    # Year first and month names say it themselves.
    for order in timeparse.DATE_ORDERS:
        assert _join("2024-01-05", "13:22:01", date_order=order) == "2024-01-05 13:22:01"
        assert _join("5 Jan 2024", "13:22:01", date_order=order) == "2024-01-05 13:22:01"


def test_the_source_offset_shifts_a_time_without_a_zone_only():
    assert _join("2024-01-05", "20:22:01", utc_offset="-05:00") == "2024-01-06 01:22:01"
    assert _join("2024-01-05", "20:22:01Z", utc_offset="-05:00") == "2024-01-05 20:22:01"


def test_which_half_a_column_holds():
    half = timeparse.timestamp_half
    assert half(["2024-01-05", "", None, "2024-01-06"]) == "date"
    assert half(["25/12/2024", "26/12/2024"]) == "date"
    assert half(["13:22:01", "9:05"]) == "time"
    assert half(["2024-01-05 13:22:01"]) is None
    assert half([]) is None and half(["", None]) is None
    # A record number is valid HHMMSS for a while; its name isn't a time.
    counter = [str(100000 + i) for i in range(50)]
    assert half(counter, "RecordNumber") is None
    assert half(counter, "run_time") == "time"
    # One bad value in ten is a dirty column, two is another column.
    assert half(["13:22:01"] * 9 + ["-"]) == "time"
    assert half(["13:22:01"] * 8 + ["-"] * 2) is None


# ----------------------------------------------------------------- the column

def test_the_column_is_a_datetime_column_that_sorts_and_filters_by_time(store, table):
    sid = table(["Id", "Date", "Time"], [
        ["1", "25/12/2024", "13:22:01"], ["2", "05/01/2024", "23:59:59"],
        ["3", "05/01/2024", "00:00:01"], ["4", "", ""], ["5", "05/01/2024", ""]])
    d = _derive(store, sid, "When", "Date", "date_time", {"other_column": "Time", "date_order": "day first"})
    assert d["status"] == "ready"
    assert _values(store, sid, "When") == [
        "2024-12-25 13:22:01", "2024-01-05 23:59:59", "2024-01-05 00:00:01", None, None]
    # A row with neither is empty; one with a date and no time is not a
    # midnight, it is a row that couldn't be read.
    assert d["parse_failures"] == 1
    col = next(c for c in store.get_source(sid)["columns"] if c["name"] == "When")
    assert col["type"] == "datetime"

    view = store.build_view(sid, {"filters": [], "sort": [{"column": "When", "dir": "asc"}]})
    ids = [r["cells"][0] for r in store.fetch_rows(view["view_id"], 0, 10)["rows"]]
    assert [i for i in ids if i in "123"] == ["3", "2", "1"]
    view = store.build_view(sid, {"filters": [], "sort": [], "time_range": {"enabled": True,
        "column": "When", "start": "2024-01-05T12:00", "end": "2024-01-06T00:00"}})
    assert [r["cells"][0] for r in store.fetch_rows(view["view_id"], 0, 10)["rows"]] == ["2"]

    # "Show 1 unparsed row" is that row.
    sql = store.unparsed_where_fragment(d["id"])
    view = store.build_view(sid, {"filters": [], "sort": [],
                                  "filter_tree": {"type": "group", "op": "AND",
                                                  "children": [{"type": "raw", "sql": sql}]}})
    assert [r["cells"][0] for r in store.fetch_rows(view["view_id"], 0, 10)["rows"]] == ["5"]


def test_both_columns_are_inputs_the_column_depends_on(store, table):
    sid = table(["Raw", "Time"], [["on 2024-01-05", "13:22:01"]])
    _derive(store, sid, "Day", "Raw", "regex_extract", {"pattern": r"(\d{4}-\d\d-\d\d)"})
    d = _derive(store, sid, "When", "Time", "date_time", {"other_column": "Day"})
    assert _values(store, sid, "When") == ["2024-01-05 13:22:01"]
    day = next(c for c in store.list_derived_columns(sid) if c["name"] == "Day")
    with pytest.raises(ValueError):
        store.remove_derived_column(day["id"])
    store.rename_derived_column(day["id"], "Logged on")
    assert store.get_derived_column(d["id"])["params"]["other_column"] == "Logged on"


def test_on_a_merge_every_table_gets_it(store, table):
    header = ["Date", "Time", "Host"]
    a = table(header, [["2024-01-05", "13:22:01", "A"]], "a.csv")
    b = table(header, [["2024-01-04", "09:00:00", "B"]], "b.csv")
    m = store.create_merge("both", [a, b])["id"]
    assert store.suggest_date_time(m, "Time") == {
        "half": "time", "other_column": "Date", "date_order": "auto", "confidence": 1.0}
    res = store.preview_derived(m, "Date", "date_time", {"other_column": "Time"})
    assert (res["sampled"], res["failures"]) == (2, 0)
    _derive(store, m, "When", "Date", "date_time", {"other_column": "Time"})
    view = store.build_view(m, {"filters": [], "sort": [{"column": "When", "dir": "asc"}]})
    names = [c["name"] for c in store.get_source(m)["columns"]]
    rows = [r["cells"] for r in store.fetch_rows(view["view_id"], 0, 10)["rows"]]
    assert [(r[names.index("When")], r[names.index("Host")]) for r in rows] == [
        ("2024-01-04 09:00:00", "B"), ("2024-01-05 13:22:01", "A")]


def test_the_preview_shows_both_values_and_judges_more_rows_than_it_shows(store, table):
    # The first day of the log reads either way round; only a later one
    # says which. Ten rows would have passed it.
    rows = [["05/01/2024", "13:22:01"]] * 50 + [["25/01/2024", "13:22:01"]] * 50
    sid = table(["Date", "Time"], rows)
    res = store.preview_derived(sid, "Date", "date_time", {"other_column": "Time"})
    assert res["preview"][0] == {"input": "05/01/2024", "inputs": ["05/01/2024", "13:22:01"],
                                 "output": "2024-05-01 13:22:01"}
    assert (len(res["preview"]), res["sampled"], res["failures"]) == (10, 100, 50)


# ---------------------------------------------------------------- the offer

def test_the_date_order_is_looked_for_past_the_head_of_the_table(store, table):
    """A log's first few hundred rows are often one day. Here the only day
    above 12 is in the last tenth of the table."""
    rows = [["05/01/2024", "13:22:01"]] * 1800 + [["25/01/2024", "13:22:01"]] * 200
    sid = table(["Date", "Time"], rows)
    assert store.suggest_date_time(sid, "Date") == {
        "half": "date", "other_column": "Time", "date_order": "day first", "confidence": 1.0}


def test_the_column_that_goes_with_it_is_the_one_named_for_it(store, table):
    header = ["Created Date", "Modified Date", "Created Time", "Modified Time", "User"]
    sid = table(header, [["2024-01-05", "2024-01-06", "13:22:01", "14:00:00", "amy"]] * 3)
    want = {"Created Date": "Created Time", "Modified Date": "Modified Time",
            "Created Time": "Created Date", "Modified Time": "Modified Date"}
    for column, other in want.items():
        assert store.suggest_date_time(sid, column)["other_column"] == other, column
    assert store.suggest_date_time(sid, "User") is None
    with pytest.raises(KeyError):
        store.suggest_date_time(sid, "Nope")


def test_no_offer_without_the_other_half(store, table):
    sid = table(["Date", "Host"], [["2024-01-05", "WS01"]] * 3)
    assert store.suggest_date_time(sid, "Date") is None
    empty = table(["Date", "Time"], [], "empty.csv")
    assert store.suggest_date_time(empty, "Date") is None


def test_the_import_notice_offers_the_pair_once(store, table):
    sid = table(["Date", "Time", "Event"], [["2024-01-05", "13:22:01", "x"]] * 3)
    [hint] = store.detect_source_suggestions(sid)
    assert hint["op_id"] == "date_time"
    assert (hint["column"], hint["other_column"]) == ("Date", "Time")
    assert hint["preview"][0]["output"] == "2024-01-05 13:22:01"
    # What it offers is what it says it makes.
    _derive(store, sid, "When", hint["column"], hint["op_id"], hint["params"])
    assert store.detect_source_suggestions(sid) == []


def test_no_import_notice_when_the_table_has_a_timestamp(store, table):
    """An IIS log or a key=value one arrives with the two already joined
    and both halves still beside the result."""
    sid = table(["Timestamp", "Date", "Time"], [["2024-01-05 13:22:01", "2024-01-05", "13:22:01"]] * 3)
    assert store.detect_source_suggestions(sid) == []
    # Asked about the column itself, the dialog still offers it.
    assert store.suggest_date_time(sid, "Date")["other_column"] == "Time"


def test_the_route(store, table, monkeypatch):
    from fastapi.testclient import TestClient
    import server as server_mod

    monkeypatch.setattr(server_mod, "store", lambda: store)
    c = TestClient(server_mod.app, headers=HEADERS)
    sid = table(["Date", "Time", "Host"], [["2024-01-05", "13:22:01", "A"]] * 2)
    r = c.post("/api/derived/date_time", json={"source_id": sid, "column": "Time"})
    assert r.status_code == 200 and r.json()["other_column"] == "Date", r.text
    r = c.post("/api/derived/date_time", json={"source_id": sid, "column": "Host"})
    assert r.status_code == 200 and r.json() is None, r.text
    assert c.post("/api/derived/date_time", json={"source_id": sid, "column": "No"}).status_code == 404


# ------------------------------------------------------------ combine_columns

def _combine(values, **params):
    return timeparse.OPERATIONS["combine_columns"]["parse_multi"](
        values, timeparse.validate_params("combine_columns", {"extra_columns": ["x"], **params}), {})


def test_columns_join_in_order_with_the_separator_as_typed():
    assert _combine(["CORP", "amy"]) == "CORP amy"
    assert _combine(["CORP", "amy"], separator="\\") == "CORP\\amy"
    assert _combine(["a", "b", "c"], separator=", ") == "a, b, c"
    # Empty is no separator, not the default one.
    assert _combine(["10", "5"], separator="") == "105"
    # Each value as stored.
    assert _combine([" a ", "b"], separator="|") == " a |b"


def test_a_blank_cell_takes_its_separator_with_it_unless_told_not_to():
    assert _combine([None, "amy"], separator="\\") == "amy"
    assert _combine(["a", " ", "c"], separator="|") == "a|c"
    assert _combine(["a", "", "c"], separator="|", skip_empty=False) == "a||c"
    assert _combine([None, "", "  "], separator="|", skip_empty=False) is None


def test_a_combined_column_on_a_table(store, table):
    sid = table(["Domain", "User", "Port"], [["CORP", "amy", "443"], ["", "bob", "80"], ["", "", ""]])
    d = _derive(store, sid, "Account", "Domain", "combine_columns", {"extra_columns": ["User"], "separator": "\\"})
    assert _values(store, sid, "Account") == ["CORP\\amy", "bob", None]
    assert d["parse_failures"] == 0
    # The space survives being stored and read back.
    d = _derive(store, sid, "Both", "User", "combine_columns", {"extra_columns": ["Port"]})
    assert store.get_derived_column(d["id"])["params"]["separator"] == " "
    assert _values(store, sid, "Both") == ["amy 443", "bob 80", None]

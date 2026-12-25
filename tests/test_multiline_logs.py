"""Logs whose entries run over several lines (winnow/multiline.py,
Store.ingest_multiline): an application's error log, where the line that
starts with a timestamp reports the error and the lines under it are the
exception. One row per entry, wherever a file's type is decided.

The load-bearing tests are the layouts and what happens around them. The
samples are written in each logger's documented default layout (`source`
in multiline.SHAPES says where), because a start that isn't recognized is
an event folded into another event's row, under that event's time, with
nothing on screen to say so. For the same reason every line of a file has
to come out in some row, and a session re-import has to split the file at
the same lines: it names rows by number.
"""
from __future__ import annotations

import gzip
import os
import time
from datetime import datetime, timezone

import pytest

from winnow import log as wlog
from winnow import multiline
from winnow import store as store_mod
from winnow import workspace as WS
from winnow.store import IngestCancelled, Store, looks_like_multiline

TRACE = [
    "java.net.SocketTimeoutException: connect timed out",
    "\tat java.base/java.net.Socket.connect(Socket.java:751)",
    "\tat com.acme.shop.Checkout.pay(Checkout.java:88)",
    "Caused by: java.io.IOException: 2024-05-16 19:46:15 was the last good reply",
    "\t... 42 more",
]
APP = [
    "2024-05-16 19:46:15,123 ERROR [http-nio-8080-exec-3] c.a.shop.Checkout - Payment failed for order 1182",
    *TRACE,
    "",
    "2024-05-16 19:46:16,004 INFO  [main] c.a.shop.Checkout - Retrying order 1182",
    "2024-05-16 19:46:18,771 WARN  [main] c.a.shop.Stock - Slow query",
    "    SELECT sku, on_hand",
    "      FROM stock",
    "",
    "     WHERE sku = 'A-100'",
]


def _write(tmp_path, name, lines, *, raw=None, encoding="utf-8", newline="\n", modified=None):
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    if raw is not None:
        p.write_bytes(raw)
    else:
        p.write_text(newline.join(lines) + newline, encoding=encoding, newline="")
    if modified is not None:
        t = datetime.fromisoformat(modified).replace(tzinfo=timezone.utc).timestamp()
        os.utime(p, (t, t))
    return str(p)


def _read(lines, starts=None, **kw):
    """(plan, rows as dicts, stats) of a list of lines."""
    starts = starts or multiline.Starts()
    numbered = list(multiline.numbered_lines(lines, {}))
    plan = multiline.plan(numbered, starts, **kw)
    stats: dict = {}
    rows = [dict(zip(multiline.COLUMNS, r)) for r in multiline.rows(numbered, plan, stats)] if plan["columns"] else []
    return plan, rows, stats


# ------------------------------------------------------------ the layouts

# What each logger writes by default: two entries, the first with a line
# under it. (layout id, lines, the two Timestamps, the two Levels, the
# first Message.)
WRITERS = {
    "log4j": ("iso", [
        "2024-05-16 19:46:15,123 ERROR [main] com.acme.App - It broke", "java.lang.IllegalStateException: x",
        "2024-05-16 19:46:16,004 INFO  [main] com.acme.App - Fine"],
        ["2024-05-16 19:46:15.123000", "2024-05-16 19:46:16.004000"], ["ERROR", "INFO"],
        "ERROR [main] com.acme.App - It broke"),
    "python": ("iso", [
        "2024-05-16 19:46:15,123 - root - ERROR - It broke", "Traceback (most recent call last):",
        "2024-05-16 19:46:16,004 - root - INFO - Fine"],
        ["2024-05-16 19:46:15.123000", "2024-05-16 19:46:16.004000"], ["ERROR", "INFO"],
        "root - ERROR - It broke"),
    "tomcat": ("dmon", [
        "16-May-2024 19:46:15.123 SEVERE [main] org.apache.catalina.core.StandardService.initInternal Failed",
        "\torg.apache.catalina.LifecycleException: Protocol handler initialization failed",
        "16-May-2024 19:46:16.004 INFO [main] org.apache.catalina.startup.Catalina.load Done"],
        ["2024-05-16 19:46:15.123000", "2024-05-16 19:46:16.004000"], ["SEVERE", "INFO"],
        "SEVERE [main] org.apache.catalina.core.StandardService.initInternal Failed"),
    # Two lines to an entry, the level on the second.
    "java.util.logging": ("mon", [
        "May 16, 2024 7:46:15 PM com.acme.App start", "SEVERE: It broke",
        "May 16, 2024 7:46:16\u202fPM com.acme.App start", "INFO: Fine"],
        ["2024-05-16 19:46:15", "2024-05-16 19:46:16"], ["SEVERE", "INFO"], "com.acme.App start"),
    "postgresql": ("iso", [
        "2024-05-16 19:46:15.123 UTC [5404] postgres@shop LOG:  duration: 37.598 ms  statement: SELECT 1",
        "\t  FROM orders",
        "2024-05-16 19:46:16.004 UTC [5404] postgres@shop FATAL:  terminating connection"],
        ["2024-05-16 19:46:15.123000", "2024-05-16 19:46:16.004000"], ["LOG", "FATAL"],
        "[5404] postgres@shop LOG:  duration: 37.598 ms  statement: SELECT 1"),
    "mysql": ("iso", [
        "2024-05-16T19:46:15.123456Z 0 [Warning] TIMESTAMP with implicit DEFAULT value is deprecated.",
        "Version: '5.7.44'  socket: '/tmp/mysql.sock'  port: 3306",
        "2024-05-16T19:46:16.004000Z 0 [Note] Event Scheduler: Loaded 0 events"],
        ["2024-05-16 19:46:15.123456", "2024-05-16 19:46:16.004000"], ["Warning", "Note"],
        "0 [Warning] TIMESTAMP with implicit DEFAULT value is deprecated."),
    "mysql 5.5": ("yymmdd", [
        "240516 19:46:15 [ERROR] Can't start server", "Do you already have another mysqld server running?",
        "240516  9:46:16 [Note] Shutdown complete"],
        ["2024-05-16 19:46:15", "2024-05-16 09:46:16"], ["ERROR", "Note"], "[ERROR] Can't start server"),
    # The stamp is on a line of its own, so the next one is the message.
    "oracle": ("iso", [
        "2024-05-16T19:46:15.123456+02:00", "Errors in file /u01/diag/rdbms/orcl/trace/orcl_ora_1.trc:",
        "ORA-00600: internal error code", "2024-05-16T19:46:16.004000+02:00", "Thread 1 opened at log sequence 5"],
        ["2024-05-16 17:46:15.123456", "2024-05-16 17:46:16.004000"], ["", ""],
        "Errors in file /u01/diag/rdbms/orcl/trace/orcl_ora_1.trc:"),
    "oracle 11g": ("mon", [
        "Thu May 16 19:46:15 2024", "Errors in file /u01/diag/rdbms/orcl/trace/orcl_ora_1.trc:",
        "ORA-00600: internal error code", "Thu May 16 19:46:16 2024", "Thread 1 opened at log sequence 5"],
        ["2024-05-16 19:46:15", "2024-05-16 19:46:16"], ["", ""],
        "Errors in file /u01/diag/rdbms/orcl/trace/orcl_ora_1.trc:"),
    # Its offset is in minutes: -240 is UTC-4.
    "db2": ("db2", [
        "2024-05-16-19.46.15.123000-240 I27204F655          LEVEL: Error", "PID     : 3228   TID  : 8796",
        "2024-05-16-19.46.16.004000-240 I27860F655          LEVEL: Info"],
        ["2024-05-16 23:46:15.123000", "2024-05-16 23:46:16.004000"], ["Error", "Info"],
        "I27204F655          LEVEL: Error"),
    "websphere": ("numeric", [
        "[5/16/24 19:46:15:123 EST] 0000005b SystemErr     R java.lang.NullPointerException", "\tat com.acme.App",
        "[5/16/24 19:46:16:004 EST] 0000005b SystemOut     O Fine"],
        ["2024-05-16 19:46:15.123000", "2024-05-16 19:46:16.004000"], ["", ""],
        "0000005b SystemErr     R java.lang.NullPointerException"),
    "weblogic": ("mon", [
        "####<May 16, 2024 7:46:15 PM UTC> <Error> <HTTP> <host1> <> <BEA-101017> <It broke", "java.lang.Error: x",
        "####<May 16, 2024 7:46:16 PM UTC> <Notice> <Security> <host1> <> <BEA-090082> <Fine>"],
        ["2024-05-16 19:46:15", "2024-05-16 19:46:16"], ["Error", "Notice"],
        "<Error> <HTTP> <host1> <> <BEA-101017> <It broke"),
    "apache httpd": ("mon", [
        "[Thu May 16 19:46:15.123456 2024] [core:error] [pid 35708] AH00126: Invalid URI in request", "  GET /../ HTTP/1.1",
        "[Thu May 16 19:46:16.004000 2024] [mpm_event:notice] [pid 35708] AH00489: resuming"],
        ["2024-05-16 19:46:15.123456", "2024-05-16 19:46:16.004000"], ["error", "notice"],
        "[core:error] [pid 35708] AH00126: Invalid URI in request"),
    "nginx": ("iso", [
        "2024/05/16 19:46:15 [error] 1234#0: *5 FastCGI sent in stderr: \"PHP message: x", "Stack trace:",
        "2024/05/16 19:46:16 [notice] 1234#0: signal process started"],
        ["2024-05-16 19:46:15", "2024-05-16 19:46:16"], ["error", "notice"],
        "1234#0: *5 FastCGI sent in stderr: \"PHP message: x"),
    "php": ("dmon", [
        "[16-May-2024 19:46:15 UTC] PHP Fatal error:  Uncaught Error: Call to undefined function", "Stack trace:",
        "[16-May-2024 19:46:16 Europe/Berlin] PHP Warning:  Undefined variable $x"],
        ["2024-05-16 19:46:15", "2024-05-16 19:46:16"], ["Fatal error", "Warning"],
        "PHP Fatal error:  Uncaught Error: Call to undefined function"),
    "ruby": ("iso", [
        "E, [2024-05-16T19:46:15.123456 #5117] ERROR -- : It broke (RuntimeError)", "app.rb:3:in `<main>'",
        "I, [2024-05-16T19:46:16.004000 #5117]  INFO -- : Fine"],
        ["2024-05-16 19:46:15.123456", "2024-05-16 19:46:16.004000"], ["ERROR", "INFO"],
        "#5117] ERROR -- : It broke (RuntimeError)"),
    "laravel": ("iso", [
        "[2024-05-16 19:46:15] production.ERROR: It broke {\"exception\":\"[object] (Exception)", "#0 {main}",
        "[2024-05-16 19:46:16] production.INFO: Fine"],
        ["2024-05-16 19:46:15", "2024-05-16 19:46:16"], ["ERROR", "INFO"],
        "production.ERROR: It broke {\"exception\":\"[object] (Exception)"),
    # The level ahead of the stamp, so it is in the stamp's column too.
    "dropwizard": ("iso", [
        "ERROR [2024-05-16 19:46:15,123] com.acme.App: It broke", "! java.lang.IllegalStateException: x",
        "INFO  [2024-05-16 19:46:16,004] com.acme.App: Fine"],
        ["2024-05-16 19:46:15.123000", "2024-05-16 19:46:16.004000"], ["ERROR", "INFO"], "com.acme.App: It broke"),
    "serilog": ("iso", [
        "2024-05-16 19:46:15.123 +02:00 [ERR] It broke", "System.InvalidOperationException: x",
        "2024-05-16 19:46:16.004 +02:00 [INF] Fine"],
        ["2024-05-16 17:46:15.123000", "2024-05-16 17:46:16.004000"], ["ERR", "INF"], "[ERR] It broke"),
    "nlog": ("iso", [
        "2024-05-16 19:46:15.1234|ERROR|Acme.App|It broke", "System.InvalidOperationException: x",
        "2024-05-16 19:46:16.0040|INFO|Acme.App|Fine"],
        ["2024-05-16 19:46:15.123400", "2024-05-16 19:46:16.004000"], ["ERROR", "INFO"], "ERROR|Acme.App|It broke"),
    "sql server": ("iso", [
        "2024-05-16 19:46:15.12 Server      Microsoft SQL Server 2019 (RTM-CU16)", "\tDeveloper Edition (64-bit)",
        "2024-05-16 19:46:16.00 spid51      Starting up database 'shop'."],
        ["2024-05-16 19:46:15.120000", "2024-05-16 19:46:16.000000"], ["", ""],
        "Server      Microsoft SQL Server 2019 (RTM-CU16)"),
    "elasticsearch": ("iso", [
        "[2024-05-16T19:46:15,123][ERROR][o.e.b.Elasticsearch] [node-1] fatal exception", "java.lang.Error: x",
        "[2024-05-16T19:46:16,004][INFO ][o.e.n.Node] [node-1] started"],
        ["2024-05-16 19:46:15.123000", "2024-05-16 19:46:16.004000"], ["ERROR", "INFO"],
        "[ERROR][o.e.b.Elasticsearch] [node-1] fatal exception"),
    "go": ("iso", [
        "2024/05/16 19:46:15.123456 main.go:23: panic: x", "goroutine 1 [running]:",
        "2024/05/16 19:46:16.004000 main.go:24: fine"],
        ["2024-05-16 19:46:15.123456", "2024-05-16 19:46:16.004000"], ["", ""], "main.go:23: panic: x"),
    "klog": ("klog", [
        "E0516 19:46:15.123456   12345 reflector.go:138] Failed to watch", "goroutine 1 [running]:",
        "I0516 19:46:16.004000   12345 server.go:50] Fine"],
        ["2024-05-16 19:46:15.123456", "2024-05-16 19:46:16.004000"], ["E", "I"],
        "12345 reflector.go:138] Failed to watch"),
    "syslog": ("syslog", [
        "May 16 19:46:15 web01 app[812]: It broke", "Traceback (most recent call last):",
        "<11>May 16 19:46:16 web01 app[812]: ERROR again"],
        ["2024-05-16 19:46:15", "2024-05-16 19:46:16"], ["", "ERROR"], "web01 app[812]: It broke"),
    "log4j basic": ("compact", [
        "20240516T194615,123 ERROR It broke", "java.lang.Error: x", "20240516T194616,004 INFO Fine"],
        ["2024-05-16 19:46:15.123000", "2024-05-16 19:46:16.004000"], ["ERROR", "INFO"], "ERROR It broke"),
    "nx-os": ("ymon", [
        "2024 May 16 19:46:15.123 sw1 %KERN-3-SYSTEM_MSG: It broke", "  more", "2024 May 16 19:46:16.004 sw1 Fine"],
        ["2024-05-16 19:46:15.123000", "2024-05-16 19:46:16.004000"], ["", ""],
        "sw1 %KERN-3-SYSTEM_MSG: It broke"),
}
# nginx's "[error]" is a level that stands in front of the message, not
# part of the stamp: it stays in Message like every other.
WRITERS["nginx"] = (*WRITERS["nginx"][:4], "[error] " + WRITERS["nginx"][4])

MODIFIED = datetime(2024, 5, 17, 12, tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize("writer", WRITERS)
def test_what_each_logger_writes_is_read_an_entry_to_a_row(writer):
    fmt, lines, stamps, levels, message = WRITERS[writer]
    plan, rows, _ = _read(lines, modified=MODIFIED)
    assert [f["id"] for f in plan["formats"]] == [fmt]
    assert [r["Timestamp"] for r in rows] == stamps
    assert [r["Level"] for r in rows] == levels
    assert rows[0]["Message"] == message
    assert multiline.looks_like("\n".join(lines) + "\n"), "not recognized"
    # Nothing is lost: the first line is the stamp and the message, and
    # every other line is one of the Details as it was.
    for line in lines:
        assert any(line == r["Message"] or line in r["Details"].split("\n")
                   or line == r["Timestamp (as logged)"]   # a line of its own
                   or (line.startswith(r["Timestamp (as logged)"]) and line.endswith(r["Message"]))
                   for r in rows), line


def test_the_catalog_reads_its_own_examples():
    for shape in multiline.SHAPES:
        st = multiline.Starts().match(shape["example"] + " something happened")
        assert st is not None and st.fmt == shape["id"], shape
        only = multiline.Starts(start_format=shape["id"]).match(shape["example"])
        assert only is not None and only.fmt == shape["id"], shape
        assert shape["source"].startswith("https://") and shape["writers"], "say where the layout is documented"
    # Tried in any order, a line that starts with a digit has one reading.
    digits = [s for s in multiline.SHAPES if s["first"] == "digit"]
    for shape in digits:
        hits = [s["id"] for s in digits if multiline._RX[s["id"]].match(shape["example"])]
        assert hits == [shape["id"]]


def test_an_error_log_keeps_each_exception_with_its_error():
    plan, rows, stats = _read(APP)
    assert [(r["Timestamp"], r["Level"], r["Lines"], r["File line"]) for r in rows] == [
        ("2024-05-16 19:46:15.123000", "ERROR", 6, 1),
        ("2024-05-16 19:46:16.004000", "INFO", 1, 8),
        ("2024-05-16 19:46:18.771000", "WARN", 5, 9)]
    # The trace as logged, its indents kept, and the line in it that quotes
    # a timestamp part way along still part of it.
    assert rows[0]["Details"] == "\n".join(TRACE)
    # A blank line inside an entry is part of it; one after it is not.
    assert rows[2]["Details"] == "    SELECT sku, on_hand\n      FROM stock\n\n     WHERE sku = 'A-100'"
    assert rows[0]["Timestamp (as logged)"] == "2024-05-16 19:46:15,123"
    assert (plan["entries"], plan["others"], plan["before"], stats) == (3, 8, 0, {})


def test_an_indented_timestamp_does_not_start_an_entry():
    _, rows, _ = _read(["2024-05-16 19:46:15 ERROR two lines follow", "  2024-05-16 19:46:14 retry 1",
                        "\t[2024-05-16 19:46:15] retry 2", "2024-05-16 19:46:16 done"])
    assert [r["Lines"] for r in rows] == [3, 1]


def test_a_file_that_mixes_layouts_starts_an_entry_at_each():
    """catalina.out: Tomcat's own lines and the application's. Settling on
    the first would fold the other's entries out of sight."""
    lines = ["16-May-2024 19:46:15.123 INFO [main] org.apache.catalina.startup.Catalina.start Server startup",
             "2024-05-16 19:46:16,004 ERROR [exec-1] com.acme.App - It broke", "java.lang.Error: x",
             "16-May-2024 19:46:17.000 WARNING [main] org.apache.catalina.loader Not stopped"]
    plan, rows, _ = _read(lines)
    assert [r["Timestamp"][11:19] for r in rows] == ["19:46:15", "19:46:16", "19:46:17"]
    assert [(f["id"], f["count"], f["example"]) for f in plan["formats"]] == [
        ("dmon", 2, "16-May-2024 19:46:15.123"), ("iso", 1, "2024-05-16 19:46:16,004")]
    # Held to one, the other is text.
    _, rows, _ = _read(lines, multiline.Starts(start_format="dmon"))
    assert [r["Lines"] for r in rows] == [3, 1]


def test_lines_above_the_first_timestamp_are_a_row_without_one():
    """A log rotated in the middle of a trace starts with the rest of it."""
    plan, rows, stats = _read([*TRACE[1:], "", *APP])
    assert (rows[0]["Timestamp"], rows[0]["Timestamp (as logged)"], rows[0]["Lines"]) == ("", "", 4)
    assert rows[0]["Message"] == TRACE[1] and rows[0]["Details"] == "\n".join(TRACE[2:])
    assert plan["before"] == stats["unparsed"] == 4 and len(rows) == 4
    assert rows[1]["File line"] == 6


def test_an_entry_too_long_for_a_cell_goes_on_in_another_row(monkeypatch):
    monkeypatch.setattr(multiline, "DETAILS_MAX_CHARS", 100)
    dump = [f"frame {i:03d} {'x' * 20}" for i in range(12)]
    _, rows, stats = _read(["2024-05-16 19:46:15 ERROR dump follows", *dump, "2024-05-16 19:46:16 INFO done"])
    assert stats["continued"] == len(rows) - 2 > 0
    assert {(r["Timestamp"], r["Level"]) for r in rows[:-1]} == {("2024-05-16 19:46:15", "ERROR")}
    assert [bool(r["Timestamp (as logged)"]) for r in rows] == [True] + [False] * stats["continued"] + [True]
    kept = [line for r in rows[:-1] for line in [r["Message"], *r["Details"].split("\n")] if line.startswith("frame")]
    assert kept == dump
    # File line still says where each is.
    assert [r["File line"] for r in rows[1:]] == [1 + sum(r["Lines"] for r in rows[:i]) for i in range(1, len(rows))]


# ------------------------------------------------------------- the times

def test_offsets_are_applied_and_named_zones_are_not():
    plan, rows, _ = _read([
        "2024-05-16T19:46:15Z a", "2024-05-16T19:46:15.5-0430 b", "2024-05-16 19:46:15+02 c",
        "2024-05-16 19:46:15 CEST d", "2024-05-16 19:46:15 -10 items e", "2024-05-16 19:46:15 -9999 f"])
    assert [r["Timestamp"] for r in rows] == [
        "2024-05-16 19:46:15", "2024-05-17 00:16:15.500000", "2024-05-16 17:46:15",
        "2024-05-16 19:46:15", "2024-05-16 19:46:15", "2024-05-16 19:46:15"]
    assert plan["zones"] == ["CEST"]
    assert [r["Message"] for r in rows][3:] == ["d", "-10 items e", "-9999 f"]


@pytest.mark.parametrize("dates, order, how", [
    (["16/05/2024", "17/05/2024"], "dmy", "dates"),          # no month is 16
    (["5/16/2024", "5/17/2024"], "mdy", "dates"),
    (["16/05/24", "17/05/24"], "dmy", "dates"),              # and not 2016, 2017: the first number moved
    (["03/04/2024", "03/05/2024", "03/06/2024"], "mdy", "dates"),   # the one that moves is the day
    (["03/04/2024", "04/04/2024", "05/04/2024"], "dmy", "dates"),
    (["03/04/2024"], "mdy", "assumed"),
    (["03.04.2024"], "dmy", "assumed"),
    (["17/06/09", "17/06/10", "17/06/11"], "ymd", "dates"),  # Spark's yy/MM/dd
])
def test_which_number_is_the_day_comes_from_the_files_own_dates(dates, order, how):
    plan, rows, _ = _read([f"{d} 10:00:00 INFO x" for d in dates])
    assert (plan["date_order"], plan["date_order_from"]) == (order, how)
    assert all(r["Timestamp"] for r in rows)


@pytest.mark.parametrize("date, written, order, how", [
    ("03/04/2024", "2024-04-03T18:00:00", "dmy", "modified"),
    ("03/04/2024", "2024-03-05T01:00:00", "mdy", "modified"),   # a log in local time, past midnight UTC
    ("16/05/24", "2024-05-16T18:00:00", "dmy", "modified"),
    ("16/05/24", "2016-05-24T18:00:00", "ymd", "modified"),
    ("03/04/2024", "2026-01-01T00:00:00", "mdy", "assumed"),    # copied since
])
def test_one_days_dates_are_settled_by_the_day_the_file_was_written(date, written, order, how):
    t = datetime.fromisoformat(written).replace(tzinfo=timezone.utc).timestamp()
    plan, _, _ = _read([f"{date} 10:00:00 INFO x"] * 3, modified=t)
    assert (plan["date_order"], plan["date_order_from"]) == (order, how)


def test_the_analysts_date_order_wins():
    plan, rows, _ = _read(["03/04/2024 10:00:00 x"], date_order="dmy")
    assert (rows[0]["Timestamp"], plan["date_order_from"]) == ("2024-04-03 10:00:00", "set")
    with pytest.raises(ValueError, match="date order"):
        _read(["03/04/2024 10:00:00 x"], date_order="ydm")


def test_stamps_without_a_year_are_dated_from_the_files_date():
    lines = ["Dec 31 23:59:58 web01 app: a", "  more", "Jan  1 00:00:01 web01 app: b"]
    plan, rows, _ = _read(lines, modified=datetime(2026, 1, 5, tzinfo=timezone.utc).timestamp())
    assert [r["Timestamp"] for r in rows] == ["2025-12-31 23:59:58", "2026-01-01 00:00:01"]
    assert (plan["first_year"], plan["year_from"]) == (2025, "modified")
    plan, rows, _ = _read(lines, year=2019)
    assert rows[1]["Timestamp"] == "2020-01-01 00:00:01" and plan["year_from"] == "set"


def test_a_time_alone_starts_entries_only_when_nothing_has_a_date():
    clock = ["19:46:15,123 ERROR It broke", "java.lang.Error: x", "19:46:16,004 INFO Fine"]
    plan, rows, _ = _read(clock)
    assert plan["clock"] and [r["Lines"] for r in rows] == [2, 1]
    assert (rows[0]["Timestamp"], rows[0]["Timestamp (as logged)"], rows[0]["Level"]) == ("", "19:46:15,123", "ERROR")
    # Beside dated entries, a line that starts with a time is one's text.
    plan, rows, _ = _read(["2024-05-16 19:46:15 schedule:", "08:00:00 backup", "2024-05-16 19:46:16 done"])
    assert not plan["clock"] and [r["Lines"] for r in rows] == [2, 1]
    # And it is not enough to recognize a file by.
    assert not multiline.looks_like("\n".join(clock))


def test_a_stamp_no_calendar_has_still_starts_an_entry():
    _, rows, _ = _read(["2024-02-30 10:00:00 ERROR a", "  more", "2024-03-01 10:00:00 INFO b"])
    assert [(r["Timestamp"], r["Timestamp (as logged)"]) for r in rows] == [
        ("", "2024-02-30 10:00:00"), ("2024-03-01 10:00:00", "2024-03-01 10:00:00")]


# -------------------------------------------------------- the analyst's own

def test_a_pattern_nobody_listed_starts_entries():
    lines = ["Q 2024~137 x", "16~05~2024 19h46m15 It broke", "  more", "17~05~2024 08h00m00 Fine"]
    assert not multiline.looks_like("\n".join(lines[1:]))
    pattern = "dd~MM~yyyy HH'h'mm'm'ss"
    plan, rows, _ = _read(lines[1:], multiline.Starts(start_pattern=pattern))
    assert [r["Timestamp"] for r in rows] == ["2024-05-16 19:46:15", "2024-05-17 08:00:00"]
    assert plan["formats"][0]["pattern"] == pattern
    # Saved, it is one of the ways an entry starts, and enough to
    # recognize the file by; a saved pattern that is broken is passed over.
    assert multiline.looks_like("\n".join(lines[1:]), ["nonsense", pattern])
    # A saved date with no time would start prose.
    assert not multiline.looks_like("16~05~2024 a\nb\n17~05~2024 c\n", ["dd~MM~yyyy"])


def test_a_saved_pattern_says_which_way_round_a_date_is():
    lines = ["03/04/2024 10:00:00 a", "  more", "03/04/2024 10:00:01 b"]
    _, rows, _ = _read(lines, multiline.Starts(patterns=["dd/MM/yyyy HH:mm:ss"]))
    assert rows[0]["Timestamp"] == "2024-04-03 10:00:00"


# ------------------------------------------------------------ recognizing

NOT_MULTILINE = {
    "a row per line already": ["2024-05-16 19:46:15 a", "2024-05-16 19:46:16 b", "2024-05-16 19:46:17 c"],
    "one entry": ["2024-05-16 19:46:15 a", "b", "c"],
    "prose": ["Meeting notes", "2024-05-16 we agreed", "2024-05-17 we did not"],
    "a table's header": ["Time,User,Action", "2024-05-16 19:46:15,ann,login", "2024-05-16 19:46:16,bo,logout"],
    "a W3C log under another name": ["#Software: Microsoft Exchange Server", "#Fields: date time x",
                                     "2024-05-16 19:46:15 a", "2024-05-16 19:46:16 b", "#Fields: date time y"],
    "a web access log": ['10.0.0.1 - - [16/May/2024:19:46:15 +0000] "GET / HTTP/1.1" 200 5'] * 4,
    "nothing": [""],
}


@pytest.mark.parametrize("what", NOT_MULTILINE)
def test_what_is_not_recognized(what):
    assert not multiline.looks_like("\n".join(NOT_MULTILINE[what]) + "\n")


def test_a_header_block_or_a_rotated_trace_is_enough():
    stamped = ["2024-05-16 19:46:15 a", "2024-05-16 19:46:16 b"]
    assert multiline.looks_like("\n".join(["*** Start Display Current Environment ***", "Host is Linux", *stamped]))
    # Not in a .txt, which has to start with an entry.
    assert not multiline.looks_like("\n".join(["Host is Linux", *APP]), first_line=True)
    assert multiline.looks_like("\n".join(APP), first_line=True)
    # A line cut off by the end of the sample is not one that has no stamp.
    assert not multiline.looks_like("\n".join([*stamped, "2024-05-1"]), complete=False)


def test_probing_a_file(tmp_path):
    assert looks_like_multiline(_write(tmp_path, "app.log", APP))
    assert looks_like_multiline(_write(tmp_path, "wide.log", APP, encoding="utf-16"))
    assert looks_like_multiline(_write(tmp_path, "app.log.1.gz", None, raw=gzip.compress("\n".join(APP).encode())))
    assert not looks_like_multiline(_write(tmp_path, "notes.txt", ["My notes", *APP]))
    assert not looks_like_multiline(_write(tmp_path, "a.bin", None, raw=b"\x00\x01" + "\n".join(APP).encode()))
    assert not looks_like_multiline(str(tmp_path / "missing.log"))


def test_a_crafted_line_costs_no_more_than_its_length():
    """Every line of a file is asked whether it starts an entry, and a log
    holds whatever a client sent."""
    n = 100_000
    t0 = time.perf_counter()
    for line in ("ERROR" + " " * n, "[" + " " * n, "May" + " " * n + "x", "May 16 2024" + " " * n + "x",
                 "Mon" + "a" * n, "2024-05-16 19:46:15" + "-" * n + "x", "<" * n, "[INFO" + " " * n + "]",
                 "May 16 19:46:15" + " " * n + "CEST" + " " * n, "2024-05-16 19:46:15 " + "[a:" * n):
        _read([line, "2024-05-16 19:46:15 x"])
    assert time.perf_counter() - t0 < 5


# ------------------------------------------------------------- the import

def _table(store, sid):
    src = store.get_source(sid)
    cols = ", ".join(store_mod.q(c["name"]) for c in src["columns"])
    return [tuple(r) for r in store.db.execute(f"SELECT {cols} FROM {src['table_name']} ORDER BY rid")]


def test_ingest_multiline(store, tmp_path):
    rec = store.ingest_multiline(_write(tmp_path, "app.log", APP), build_fts=False)
    assert [(c["name"], c["type"]) for c in rec["columns"]] == list(zip(multiline.COLUMNS, multiline.COLUMN_TYPES))
    assert rec["row_count"] == 3 and rec["ingest"] == {"kind": "multiline"}
    assert _table(store, rec["id"])[0][3] == "\n".join(TRACE)
    # Found by what is in the exception.
    view = store.build_view(rec["id"], {"filters": [
        {"column": "Details", "op": "contains", "value": "SocketTimeout"}]})
    assert [r["rid"] for r in store.fetch_rows(view["view_id"], 0, 10)["rows"]] == [1]


@pytest.mark.parametrize("how", [dict(newline="\r\n"), dict(encoding="utf-8-sig"), dict(encoding="utf-16")])
def test_line_endings_and_encodings(store, tmp_path, how):
    rec = store.ingest_multiline(_write(tmp_path, "app.log", APP, **how), build_fts=False)
    rows = _table(store, rec["id"])
    assert rows[0][3] == "\n".join(TRACE) and rows[0][6] == "2024-05-16 19:46:15,123"
    assert [int(r[5]) for r in rows] == [1, 8, 9]


def test_nul_gaps_and_a_gzipped_copy(store, tmp_path):
    raw = "\n".join(APP).encode()
    gap = raw.replace(b"\n2024-05-16 19:46:18", b"\n" + b"\x00" * 64 + b"2024-05-16 19:46:18")
    rec = store.ingest_multiline(_write(tmp_path, "crash.log", None, raw=gap), build_fts=False)
    assert rec["row_count"] == 3
    rec = store.ingest_multiline(_write(tmp_path, "app.log.1.gz", None, raw=gzip.compress(raw)), build_fts=False)
    assert rec["row_count"] == 3 and rec["path"].endswith("app.log.1.gz")


def test_what_the_import_settled_is_in_the_log(store, tmp_path):
    seen = wlog.seq()
    lines = ["Host is Linux", "03/04/2024 10:00:00 EST ERROR a", "  more", "May 16 19:46:15 b", "  more"]
    rec = store.ingest_multiline(_write(tmp_path, "mixed.log", lines, modified="2024-05-17T00:00:00"), build_fts=False)
    said = " ".join(e["message"] for e in wlog.entries() if e["seq"] > seen)
    assert "2 entries, each starting with a timestamp like" in said
    assert "read month first" in said and "name a time zone (EST)" in said
    assert "dated 2024 from the file's modified date (2024-05-17)" in said
    assert "1 line before the first timestamp was kept in the first row" in said
    assert (rec["date_order"], rec["date_order_from"], rec["syslog_year"], rec["unparsed_lines"]) == (
        "mdy", "assumed", 2024, 1)


def test_a_file_with_nothing_to_split_on_is_refused(store, tmp_path):
    p = _write(tmp_path, "words.log", ["just words", "a,b,c"])
    with pytest.raises(ValueError, match="No line of words.log starts with a timestamp Winnow knows"):
        store.ingest_multiline(p)
    with pytest.raises(ValueError, match="like 16-May-2024 19:46:15.123"):
        store.ingest_multiline(_write(tmp_path, "app.log", APP), start_format="dmon")
    with pytest.raises(ValueError, match="in the pattern dd.MM.yyyy HH:mm"):
        store.ingest_multiline(p, start_pattern="dd.MM.yyyy HH:mm")
    with pytest.raises(ValueError):
        store.ingest_multiline(p, start_format="nope")
    with pytest.raises(ValueError, match="empty"):
        store.ingest_multiline(_write(tmp_path, "empty.log", None, raw=b""))
    assert store.list_sources() == []


def test_a_cancel_while_the_file_is_being_looked_at_leaves_nothing(store, tmp_path, monkeypatch):
    monkeypatch.setattr(store_mod, "BATCH", 2)
    with pytest.raises(IngestCancelled):
        store.ingest_multiline(_write(tmp_path, "app.log", APP), cancel=lambda: True)
    assert store.list_sources() == []


def test_long_entries_are_committed_by_size_as_well_as_by_number(store, tmp_path, monkeypatch):
    """A row here can be a whole thread dump, so a batch counted in rows
    alone is a gigabyte in memory."""
    monkeypatch.setattr(store_mod, "BATCH_BYTES", 256 * 1024)
    lines = []
    for i in range(200):
        lines += [f"2024-05-16 19:{i // 60:02d}:{i % 60:02d} dump", *(["x" * 1000] * 20)]
    batches = []
    commit = store._commit_ingest_batch
    monkeypatch.setattr(store, "_commit_ingest_batch", lambda ins, batch, *a: batches.append(len(batch)) or commit(ins, batch, *a))
    rec = store.ingest_multiline(_write(tmp_path, "dumps.log", lines), build_fts=False)
    assert rec["row_count"] == 200 == sum(batches) and max(batches) <= 128


# ------------------------------------------------- how a file's type is told

def test_the_routers_ask_it_last(client, store, tmp_path):
    import server

    assert server._ingest_kind_for_path(_write(tmp_path, "app.log", APP)) == "multiline"
    assert server._ingest_kind_for_path(_write(tmp_path, "app", APP)) == "multiline"
    assert server._ingest_kind_for_path(_write(tmp_path, "app.txt", APP)) == "multiline"
    assert server._ingest_kind_for_path(_write(tmp_path, "app.csv", APP)) == "csv"
    assert server._ingest_kind_for_path(_write(tmp_path, "plain.log", NOT_MULTILINE["a row per line already"])) == "text"
    # auth.log is the secure log reader's by name, folded lines or not.
    assert server._ingest_kind_for_path(_write(tmp_path, "auth.log", APP)) == "secure"
    paths = [str(tmp_path / n) for n in ("app.log", "plain.log", "missing.log")]
    assert client.post("/api/ingest/recognise", json={"paths": paths}).json() == {"kinds": ["multiline", None, None]}
    # A session from before tables recorded their reader read these as text.
    assert Store._guess_session_reader(paths[0]) == {"kind": "text"}


def test_an_uploads_head_is_asked_about_here(client, tmp_path):
    body = "\n".join(APP).encode()
    r = client.post("/api/ingest/recognise/heads", files=[
        ("files", ("app.log", body)), ("files", ("plain.log", b"2024-05-16 19:46:15 a\n" * 3)),
        ("files", ("app.log.1.gz", gzip.compress(body))), ("files", ("notes.txt", b"Notes\n" + body)),
        ("files", ("a.bin", b"\x00" * 64))])
    assert r.status_code == 200, r.text
    assert r.json() == {"kinds": ["multiline", None, "multiline", None, None]}


def test_a_saved_timestamp_format_makes_its_logs_recognized(client, store, tmp_path):
    p = _write(tmp_path, "odd.log", ["16~05~2024 19:46:15 It broke", "  more", "17~05~2024 08:00:00 Fine"])
    assert client.post("/api/ingest/recognise", json={"paths": [p]}).json()["kinds"] == [None]
    WS.timestamp_formats.create("Odd app", "dd~MM~yyyy HH:mm:ss")
    assert client.post("/api/ingest/recognise", json={"paths": [p]}).json()["kinds"] == ["multiline"]
    r = client.post("/api/ingest/jobs/path", json={"path": p})
    done = store.wait_for_ingest_job(r.json()["job_id"], timeout=30)
    assert done["status"] == "done", done
    src = store.get_source(done["source_ids"][0])
    assert src["row_count"] == 2 and src["ingest"] == {"kind": "multiline", "patterns": ["dd~MM~yyyy HH:mm:ss"]}


def test_a_plugins_claim_outranks_it(client, store, tmp_path, monkeypatch):
    """It says how a file is laid out, not what wrote it."""
    import server

    p = _write(tmp_path, "app.log", APP)
    asked = []
    monkeypatch.setattr(server.PLUGINS, "format_for_filename", lambda name: asked.append(name) or None)
    out = server._assoc_ingest(p)
    assert asked == ["app.log"] and out["kind"] == "multiline"
    assert store.wait_for_ingest_job(out["job_id"], timeout=30)["status"] == "done"
    kinds = {m["rel_path"]: m["kind"] for m in store.scan_import_directory(str(tmp_path), extensions=[".log"])["matched"]}
    assert kinds["app.log"] == "plugin"


def test_a_folder_scan_says_which_files_are_multiline(client, tmp_path):
    root = tmp_path / "logs"
    _write(root, "app/app.log", APP)
    _write(root, "app/app.txt", APP)
    _write(root, "app/plain.log", NOT_MULTILINE["a row per line already"])
    r = client.post("/api/ingest/dir/scan", json={"root": str(root), "extensions": [".txt", "*"]}).json()
    assert {m["rel_path"]: m["kind"] for m in r["matched"]} == {
        "app/app.log": "multiline", "app/app.txt": "multiline", "app/plain.log": "text"}


# -------------------------------------------------------- routes and jobs

def test_the_previews(client, tmp_path, monkeypatch):
    import server

    p = _write(tmp_path, "app.log", APP)
    body = client.post("/api/ingest/preview/path", json={"path": p}).json()
    assert body["columns"] == multiline.COLUMNS and body["inferred_types"] == multiline.COLUMN_TYPES
    assert (body["entries"], len(body["sample_rows"]), body["formats"][0]["id"]) == (3, 3, "iso")
    with open(p, "rb") as f:
        up = client.post("/api/ingest/preview", data={"kind": "multiline", "start_format": "iso"},
                         files={"file": ("app.log", f)}).json()
    assert up["sample_rows"] == body["sample_rows"]
    # What can be set, by either transport.
    syslog = _write(tmp_path, "messages.old", ["May 16 19:46:15 h a", "  more", "May 16 19:46:16 h b"],
                    modified="2024-05-17T00:00:00")
    body = client.post("/api/ingest/preview/path", json={"path": syslog}).json()
    assert (body["syslog_year"], body["year_from"]) == (2024, "modified")
    body = client.post("/api/ingest/preview/path", json={"path": syslog, "kind": "multiline", "year": 2011}).json()
    assert body["sample_rows"][0][0] == "2011-05-16 19:46:15"
    with open(syslog, "rb") as f:
        body = client.post("/api/ingest/preview", files={"file": ("messages.old", f)}, data={
            "kind": "multiline", "modified": str(MODIFIED), "start_pattern": "MMM dd HH:mm:ss"})
    assert body.status_code == 400 and "year" in body.json()["detail"]
    r = client.post("/api/ingest/preview/path", json={"path": p, "kind": "multiline", "start_format": "db2"})
    assert r.status_code == 400 and "No line of this file starts with a timestamp like 2024-05-16-19.46.15" in r.json()["detail"]
    monkeypatch.setattr(server, "PREVIEW_SAMPLE_BYTES", 200)
    assert client.post("/api/ingest/preview/path", json={"path": p, "kind": "multiline"}).json()["complete"] is False


def test_the_jobs_routes(client, store, tmp_path):
    p = _write(tmp_path, "app.txt", ["03/04/2024 10:00:00 ERROR a", "  more", "03/04/2024 10:00:01 INFO b"])
    r = client.post("/api/ingest/jobs/path", json={"path": p})
    assert r.status_code == 200 and r.json()["kind"] == "multiline", r.text
    res = store.wait_for_ingest_job(r.json()["job_id"], timeout=30)["result"][0]
    assert (res["row_count"], res["date_order"], res["date_order_from"], res["continued_rows"]) == (2, "mdy", "assumed", 0)
    with open(p, "rb") as f:
        r = client.post("/api/ingest/jobs/upload", files={"file": ("app.txt", f)}, data={
            "kind": "multiline", "date_order": "dmy", "start_format": "numeric"})
    done = store.wait_for_ingest_job(r.json()["job_id"], timeout=30)
    src = store.get_source(done["source_ids"][0])
    assert src["ingest"] == {"kind": "multiline", "start_format": "numeric", "date_order": "dmy"}
    assert _table(store, src["id"])[0][0] == "2024-04-03 10:00:00"
    # Refused before a job starts, so the import window can say why.
    for bad, why in (({"start_pattern": "zz"}, ""), ({"start_format": "nope"}, "nope"),
                     ({"date_order": "ydm"}, "ydm"), ({"year": 19}, "between 1970 and 2100")):
        r = client.post("/api/ingest/jobs/path", json={"path": p, "kind": "multiline", **bad})
        assert r.status_code == 400 and why in r.json()["detail"], bad


def test_a_session_reimports_it_split_at_the_same_lines(store, tmp_path):
    """On a machine that has not saved the pattern, with the file's date
    moved on: the record says what was used, so the rows are the same."""
    lines = ["May 16 19:46:15 h a", "16~05~2024 19:46:16 b", "  more", "03/04/2024 10:00:00 c", "May 17 08:00:00 h d"]
    p = _write(tmp_path, "odd.log", lines, modified="2019-06-01T00:00:00")
    rec = store.ingest_multiline(p, build_fts=False, patterns=["yyyy.MM.dd HH", "dd~MM~yyyy HH:mm:ss"])
    assert rec["row_count"] == 4
    assert rec["ingest"] == {"kind": "multiline", "patterns": ["dd~MM~yyyy HH:mm:ss"], "year": 2019, "date_order": "mdy"}
    before = _table(store, rec["id"])
    tag = store.upsert_tag(None, "Look", "#ff0000", None)["id"]
    store.set_tags(rec["id"], [3], tag, True)
    session = store.export_case_session()
    now = time.time()
    os.utime(p, (now, now))
    other = Store(str(tmp_path / "b.db"))
    try:
        res = other.import_case_session(session)
        assert res["sources_reimported"] == 1 and res["warnings"] == []
        src = other.list_sources()[0]
        assert _table(other, src["id"]) == before
        assert other.db.execute("SELECT rid FROM row_tags WHERE source_id=?", (src["id"],)).fetchone()[0] == 3
    finally:
        other.close()


def test_two_of_them_merge(store, tmp_path):
    """Fixed columns, so a web server's log and its database's are one table."""
    a = store.ingest_multiline(_write(tmp_path, "app.log", APP), build_fts=False)["id"]
    b = store.ingest_multiline(_write(tmp_path, "pg.log", WRITERS["postgresql"][1]), build_fts=False)["id"]
    m = store.create_merge("both", [a, b])
    view = store.build_view(m["id"], {"filters": [{"column": "Details", "op": "contains", "value": "FROM"}],
                                      "sort": [{"column": "Timestamp", "dir": "asc"}]})
    assert len(store.fetch_rows(view["view_id"], 0, 10)["rows"]) == 2

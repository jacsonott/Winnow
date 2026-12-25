r"""Reading multi-line logs for import: a log whose entries each start with a
timestamp, and whose other lines belong to the entry above them. An
application's error log is the usual one, with the exception under the line
that reports it:

    2024-05-16 19:46:15,123 ERROR [http-nio-8080-exec-3] c.a.Checkout - Payment failed
    java.net.SocketTimeoutException: connect timed out
            at com.acme.Checkout.pay(Checkout.java:88)
            ... 42 more
    2024-05-16 19:46:16,004 INFO  [main] c.a.Checkout - Retrying

Read a line to a row, those are five rows and three of them have no time;
read here they are two, and the exception is part of the first.

Stdlib only. Imports iisread (FileChanged, the NUL rule), secureread (the
year of a stamp that has none) and timeparse, and nothing else from the app.

**The rule is the entry's, not the continuation's.** A line that starts
with a timestamp starts an entry; every other line belongs to the entry
above it. That is what Filebeat (`multiline.negate: true, match: after`),
Fluent Bit and the Datadog Agent do with such a log, and it is the only
rule that works whatever wrote the rest: a Java trace is indented, a
Python one mostly isn't, a SQL statement or an XML document has any shape
at all. A stamp has to be at the very start of the line (after a bracket,
a level or a syslog priority: _LEAD), so an indented line that quotes one
stays where it is.

**The format is looked up from the file, not set.** SHAPES is the
catalog: every layout of date and time the loggers below write, from their
own documentation or source (`source`), as one regex each. A line is asked
whether it starts with any of them, and with any pattern the analyst has
saved for timestamps (workspace.TimestampFormats), so a layout nobody
listed is one saved pattern away. All of them are tried on every line
rather than one being settled on for the file, because files mix them: a
Tomcat's catalina.out has Tomcat's own `04-Nov-2023 10:12:01.123` beside
whatever the application's Log4j writes, and MySQL's error log changed
layout between the mysqld_safe script's lines and the server's. Settling on
one would fold the other's entries into it, events hidden under another
event's time; trying all can at worst split an entry whose own text starts
a line with a full date and time. `start_format` and `start_pattern` are
the analyst's way to hold a file to one when that happens.

A date and a time are both required, as the Datadog Agent requires them: a
line that starts with only a date is too often prose. A time alone (Log4j's
ABSOLUTE, `19:46:15,123`) starts entries only in a file with no dated stamp
in it, and is never recognized automatically (looks_like).

**Columns** (COLUMNS, fixed, so every multi-line log in a case merges with
the others and matches one header set). Timestamp is the stamp in
timeparse's canonical form; Level what the entry's first line calls itself
(ERROR, warn, Severe, as written); Message the rest of the first line;
Details every other line, as logged, joined by newlines; Lines how many
lines the entry is, and File line where in the file it starts, since a
row's own number no longer says; Timestamp (as logged) the start of the
line as written, which Message then leaves out. An entry
whose stamp is on a line of its own (Oracle's alert log) takes its next
line as the Message. Lines before the first stamp are an entry with no
Timestamp: a log rotated in the middle of a trace starts with the rest of it.

**Times.** An offset or Z is applied and the Timestamp is UTC. A zone named
by its letters (`CEST`, `Europe/Berlin`) can't be, so the time stays the
one written, as it does when no zone is named; `zones` in the plan says
which were met. A layout with no year (syslog, klog) takes it from the
file's modified time exactly as a secure log does (secureread.first_year).
A numeric date that could be read two ways (03/04/2024) is settled for the
whole file by its other dates, or by the day the file was last written
(_DateOrder), and the import says so when neither could.

**An entry stops growing at DETAILS_MAX_CHARS.** A file that turns into
something else half way (a dump appended to a log) would otherwise become
one cell of gigabytes, and a page of the grid is thousands of rows. The
lines go on in another row with the same Timestamp and Level and no
Timestamp (as logged), and are counted. The size is esxi_logs' for the
same folding: a deep Java trace with its causes is well under it.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Iterable, Iterator

from . import timeparse
from .iisread import FileChanged
from .secureread import first_year

__all__ = ["COLUMNS", "COLUMN_TYPES", "SHAPES", "DATE_ORDERS", "Starts", "numbered_lines",
           "looks_like", "plan", "rows", "example_of", "check_options"]

AS_LOGGED = "Timestamp (as logged)"
# "File line" and not "Line": the grid's own row number is headed that
# (store.TEXT_COLUMN), and here the two are different numbers.
COLUMNS = ["Timestamp", "Level", "Message", "Details", "Lines", "File line", AS_LOGGED]
COLUMN_TYPES = ["datetime", "text", "text", "text", "number", "number", "text"]

DETAILS_MAX_CHARS = 64 * 1024

# How much of a file looks_like is shown. More than the other readers'
# probes: what tells this kind of log apart is its first exception, and a
# server logs its whole start-up before that. Reading a quarter of a
# megabyte this way takes a few milliseconds.
PROBE_BYTES = 256 * 1024

DATE_ORDERS = {"mdy": "month first", "dmy": "day first", "ymd": "year first"}

# ------------------------------------------------------------- the stamps

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
_WEEKDAY = r"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+)?"
# The time of day, and a fraction after a dot, a comma (Log4j, Python) or a
# colon (WebSphere, some hand-made layouts). One digit will do for any part:
# a program that builds its stamps by hand writes 22:16:0, and a stamp not
# taken for one is an event folded into the one before it.
_CLOCK = r"(\d{1,2}):(\d{1,2}):(\d{1,2})(?:[.,:](\d{1,9}))?(?!\d)"
# \s and not a space: since JDK 20 Java puts a narrow no-break space
# (U+202F) before AM and PM.
_AMPM = r"(?:\s?([ap])\.?m\b\.?)?"

# The catalog. `rx` is matched where the lead (_LEAD) ends; `id` is what
# start_format names and the plan counts by. No line that starts with a digit
# starts with two of them, so the order those are tried in is only speed
# (Starts.match changes it). `mon` has to stay ahead of `syslog`, which is
# how "May 16 19:46:15 2024" begins too. `source` is where the layout is
# documented, or the code that writes it; `example` is held to the reader by
# tests/test_multiline_logs.py.
SHAPES: list[dict[str, Any]] = [
    {"id": "iso", "label": "Year first", "first": "digit",
     "example": "2024-05-16 19:46:15,123",
     "writers": "Log4j, Logback, Python logging, log4net, NLog, Serilog, PostgreSQL, MySQL 5.7 and later, "
                "SQL Server ERRORLOG, Oracle 12.2 and later, Elasticsearch, nginx, Go, Laravel",
     "source": "https://logging.apache.org/log4j/2.x/manual/pattern-layout.html",
     "rx": r"(\d{4})([-/.])(\d{1,2})\2(\d{1,2})(?:'?T'?|_|,?\s+)" + _CLOCK},
    {"id": "dmon", "label": "Day, month name, year", "first": "both",
     "example": "16-May-2024 19:46:15.123",
     "writers": "Tomcat, PHP error_log, Log4j DATE",
     "source": "https://tomcat.apache.org/tomcat-10.1-doc/api/org/apache/juli/OneLineFormatter.html",
     "rx": _WEEKDAY + r"(\d{1,2})[-/ ](" + _MONTH + r")[a-z]*\.?[-/ ](\d{4}|\d{2})(?::|T|,?\s+)" + _CLOCK},
    {"id": "mon", "label": "Month name, day, year", "first": "alpha",
     "example": "May 16, 2024 7:46:15 PM",
     "writers": "java.util.logging, WebLogic, Apache httpd error log, Oracle before 12.2",
     "source": "https://docs.oracle.com/en/java/javase/21/docs/api/java.logging/java/util/logging/SimpleFormatter.html",
     "rx": _WEEKDAY + r"(" + _MONTH + r")[a-z]*\.?\s+(\d{1,2}),?\s+(?:((?:19|20)\d{2}),?\s+(?:at\s+)?"
           + _CLOCK + _AMPM + r"|" + _CLOCK + r"(?:\s+([A-Z]{2,5}|[+-]\d{4}))?\s+((?:19|20)\d{2})(?![\w.:]))"},
    {"id": "syslog", "label": "Month name and day, no year", "first": "alpha",
     "example": "May 16 19:46:15",
     "writers": "syslog (RFC 3164), journalctl",
     "source": "https://www.rfc-editor.org/rfc/rfc3164#section-4.1.2",
     "rx": r"(" + _MONTH + r")\s{1,2}(\d{1,2})\s" + _CLOCK},
    {"id": "numeric", "label": "Numbers, day or month first", "first": "digit",
     "example": "5/16/24 19:46:15:123",
     "writers": "WebSphere, .NET and Windows locale formats, Spark (yy/MM/dd)",
     "source": "https://www.ibm.com/docs/en/was/8.5.5?topic=logs-jvm-log-interpretation",
     "rx": r"(\d{1,2})([/.-])(\d{1,2})\2(\d{4}|\d{2})(?:T|,?\s+)" + _CLOCK + _AMPM},
    {"id": "compact", "label": "Year first, no separators", "first": "digit",
     "example": "20240516T194615,123",
     "writers": "Log4j ISO8601_BASIC",
     "source": "https://logging.apache.org/log4j/2.x/manual/pattern-layout.html",
     "rx": r"((?:19|20)\d{2})(\d{2})(\d{2})[-T_ ](?:(\d{2})(\d{2})(\d{2})(?:[.,](\d{1,9}))?(?!\d)|" + _CLOCK + r")"},
    {"id": "yymmdd", "label": "yymmdd", "first": "digit",
     "example": "240516 19:46:15",
     "writers": "MySQL before 5.7, mysqld_safe, MariaDB before 10.1",
     "source": "https://dev.mysql.com/doc/refman/5.6/en/error-log.html",
     "rx": r"(\d{2})(\d{2})(\d{2})\s{1,2}(\d{1,2}):(\d{2}):(\d{2})(?![\d:])"},
    {"id": "ymon", "label": "Year, month name, day", "first": "digit",
     "example": "2024 May 16 19:46:15.123",
     "writers": "Cisco NX-OS",
     "source": "https://docs.dynatrace.com/docs/shortlink/lma-supported-timestamp-formats",
     "rx": r"(\d{4})[-/ ](" + _MONTH + r")[-/ ]{1,2}(\d{1,2})\s" + _CLOCK},
    {"id": "db2", "label": "Db2", "first": "digit",
     "example": "2024-05-16-19.46.15.123000-240",
     "writers": "Db2 db2diag.log",
     "source": "https://www.ibm.com/docs/en/db2/11.5?topic=logs-interpreting-diagnostic-log-file-entries",
     "rx": r"(\d{4})-(\d{2})-(\d{2})-(\d{2})\.(\d{2})\.(\d{2})\.(\d{1,9})([+-]\d{1,3})?(?!\d)"},
    {"id": "klog", "label": "klog and glog, no year", "first": "alpha",
     "example": "E0516 19:46:15.123456",
     "writers": "Kubernetes, and other Go and C++ programs using glog",
     "source": "https://github.com/kubernetes/klog/blob/main/klog.go",
     "rx": r"([IWEF])(\d{2})(\d{2}) " + _CLOCK},
    {"id": "clock", "label": "Time only", "first": "digit",
     "example": "19:46:15,123",
     "writers": "Log4j ABSOLUTE, Logback's default, JBoss console",
     "source": "https://logging.apache.org/log4j/2.x/manual/pattern-layout.html",
     "rx": r"\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?(?![\w:])"},
]
_BY_ID = {s["id"]: s for s in SHAPES}
_RX = {s["id"]: re.compile(s["rx"], re.IGNORECASE) for s in SHAPES}
_DIGIT = [(s["id"], _RX[s["id"]]) for s in SHAPES if s["first"] in ("digit", "both")]
_ALPHA = [(s["id"], _RX[s["id"]]) for s in SHAPES if s["first"] in ("alpha", "both")]
YEARLESS = ("syslog", "klog")

PATTERN = "pattern:"   # and the pattern: the format id of a stamp the analyst's own read

_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}

# The zone after a stamp. Attached or one space off; a bare +05 only when
# attached (PostgreSQL's %t), since " -10 " further on is as likely a number.
_ZONE = re.compile(
    r"\s?(?:(Z|UTC|GMT)(?![A-Za-z0-9+/-])"
    r"|(?:UTC|GMT)?([+-])(\d{2}):?(\d{2})(?![\d:.])"
    r"|(" + "|".join(sorted(timeparse._ZONE_ABBREVIATIONS)) + r")(?![A-Za-z0-9])"
    r"|([A-Z][A-Za-z]+/[A-Z][A-Za-z_]+(?:/[A-Z][A-Za-z_]+)?)(?![A-Za-z0-9]))")
_ZONE_HOURS = re.compile(r"([+-])(\d{2})(?![\d:.])")

# What may stand in front of the stamp: a byte order mark, a syslog
# priority (RFC 5424's version after it), a level (Dropwizard's
# "ERROR [2024-…", Ruby's "E, [2024-…"), an opening bracket (WebLogic's
# "####<"). The spaces are counted out because two open-ended runs of them
# side by side take a line of nothing but spaces quadratic time.
_WORDS = ("trace|debug|info|information|notice|warn|warning|error|err|severe|fatal|critical|crit|alert"
          "|emerg|emergency|panic|verbose|fine|finer|finest|config")
_LEAD = re.compile(
    r"\ufeff?(?:<\d{1,3}>(?:1 )?)?"
    r"(?:(" + _WORDS + r")\s{0,8}[:|,-]?\s{0,8}(?=[\[(<\d])"
    r"|\[\s{0,8}(" + _WORDS + r")\s{0,8}\]\s{0,8}[:|,-]?\s{0,8}"
    r"|[DIWEFAU],\s(?=\[))?"
    r"(#{2,4}<|[\[(<\"'])?", re.IGNORECASE)
_CLOSERS = {"[": "]", "(": ")", "<": ">", '"': '"', "'": "'"}
# One separator between the stamp and the message: NLog's "|", CBS.log's
# ",", ZooKeeper's " - ".
_SEPARATOR = re.compile(r"\s*(?:[|,;:]|-+(?=\s))?\s*")

# ------------------------------------------------------------- the level
#
# In the first line only, near its start, and spelled the way loggers spell
# it: in brackets in any case ([Error], <Warning>, [core:error], |WARN|),
# bare in capitals (ERROR, production.ERROR:), after a level key
# (LEVEL: Info, level=warn), or as the very first word (CBS.log's "Info",
# vpxd's "warning"). PostgreSQL's LOG, DETAIL and the rest only before
# their colon. The first one wins; the words of a message that happens to
# say "error" in lower case are not a level.
_LEVEL_CHARS = 200
_LEVEL = re.compile(
    r"[\[<|]\s*(?:[\w.$-]+:)?(?P<a>(?i:" + _WORDS + r"|note|system|vrb|dbg|inf|wrn|ftl))\s*[\]>|]"
    r"|(?<![\w-])(?P<b>" + _WORDS.upper() + r"|VRB|DBG|INF|WRN|FTL)(?![\w-])"
    r"|(?<![\w-])(?P<c>LOG|DETAIL|HINT|STATEMENT|CONTEXT|QUERY)(?=:)"
    r"|(?<!\w)(?i:level|severity)\s*[:=]\s*\"?(?P<d>(?i:" + _WORDS + r"|event))\b"
    r"|^(?P<e>(?i:" + _WORDS + r"|dbug|trce|fail))(?=[\s:])"
    r"|^PHP (?P<f>[A-Z][a-z]+(?: error)?)(?=:)")
# java.util.logging puts the level on the line under the stamp.
_LEVEL_NEXT = re.compile(r"(" + _WORDS.upper() + r"): ")


_LETTERS = re.compile(r"[a-z]+")
_LEVEL_WORDS = frozenset((_WORDS + "|note|system|vrb|dbg|inf|wrn|ftl|log|detail|hint|statement|context|query"
                          "|event|dbug|trce|fail|php").split("|"))


def level_of(text: str) -> str:
    # At the very start as often as not. Where it isn't, the pattern is
    # only worth running over a line with one of its words in it, and most
    # lines without a level at the start have none (a third of the import's
    # time, on a WebSphere log).
    m = _LEVEL.match(text)
    if m is None:
        head = text[:_LEVEL_CHARS]
        if _LEVEL_WORDS.isdisjoint(_LETTERS.findall(head.lower())):
            return ""
        m = _LEVEL.search(head)
    return m.group(m.lastgroup) if m is not None else ""


# ------------------------------------------------------- where entries start

def _micros(frac: str | None) -> int:
    return int((frac + "00000")[:6]) if frac else 0


def _make(y, mo, d, h, mi, s, frac) -> datetime | None:
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), _micros(frac))
    except ValueError:
        return None


def _year2(yy: str) -> int:
    # As RFC 2822 widens them, and timeparse's patterns do.
    n = int(yy)
    return n if len(yy) == 4 else n + (1900 if n >= 50 else 2000)


def _offset(sign: str, hours: str, minutes: str | None) -> timedelta | None:
    """The offset of a zone a clock can be in, or None for a number that
    only looks like one ("-9999")."""
    h, m = int(hours), int(minutes or 0)
    if h > 14 or m not in (0, 15, 30, 45):
        return None
    off = timedelta(hours=h, minutes=m)
    return -off if sign == "-" else off


class Start:
    """The start of an entry: which layout its stamp is in (`fmt`), what
    it says (`value`, by `kind`), the zone it names, and where on the line
    the message begins.

    kind: "dt" a datetime, None for one no calendar has; "bsd" a
    (month, day, h, m, s) with no year; "num" a numeric date's three parts
    and its time, their order still to be settled; "clock" nothing."""

    __slots__ = ("fmt", "kind", "value", "frac", "offset", "zone", "end", "level")

    def __init__(self, fmt, kind, value, frac, end):
        self.fmt = fmt
        self.kind = kind
        self.value = value
        self.frac = frac
        self.offset = None
        self.zone = None
        self.end = end
        self.level = ""


def _read(fmt: str, m: re.Match) -> Start:
    g = m.groups()
    end = m.end()
    if fmt == "iso":
        y, _, mo, d, h, mi, s, frac = g
        return Start(fmt, "dt", _make(y, mo, d, h, mi, s, frac), frac, end)
    if fmt == "dmon":
        d, name, y, h, mi, s, frac = g
        return Start(fmt, "dt", _make(_year2(y), _MONTHS[name.lower()], d, h, mi, s, frac), frac, end)
    if fmt == "mon":
        name, d, y, h, mi, s, frac, ampm, h2, mi2, s2, frac2, zone, y2 = g
        if y is None:
            y, h, mi, s, frac = y2, h2, mi2, s2, frac2
        st = Start(fmt, "dt", _make(y, _MONTHS[name.lower()], d, timeparse.hour24(int(h), ampm), mi, s, frac),
                   frac, end)
        if zone:   # Date.toString() and `date`: the zone sits before the year
            if zone[0] in "+-":
                st.offset = _offset(zone[0], zone[1:3], zone[3:5])
            elif zone.upper() in ("UTC", "GMT", "UT"):
                st.offset = timedelta(0)
            else:
                st.zone = zone
        return st
    if fmt == "syslog":
        name, d, h, mi, s, frac = g
        return Start(fmt, "bsd", (_MONTHS[name.lower()], int(d), int(h), int(mi), int(s)), frac, end)
    if fmt == "klog":
        letter, mo, d, h, mi, s, frac = g
        st = Start(fmt, "bsd", (int(mo), int(d), int(h), int(mi), int(s)), frac, end)
        st.level = letter
        return st
    if fmt == "numeric":
        a, sep, b, c, h, mi, s, frac, ampm = g
        return Start(fmt, "num", (a, b, c, sep, timeparse.hour24(int(h), ampm), mi, s), frac, end)
    if fmt == "compact":
        y, mo, d, h, mi, s, frac = g[:7]
        if h is None:
            h, mi, s, frac = g[7:]
        return Start(fmt, "dt", _make(y, mo, d, h, mi, s, frac), frac, end)
    if fmt == "yymmdd":
        y, mo, d, h, mi, s = g
        return Start(fmt, "dt", _make(_year2(y), mo, d, h, mi, s, None), None, end)
    if fmt == "ymon":
        y, name, d, h, mi, s, frac = g
        return Start(fmt, "dt", _make(y, _MONTHS[name.lower()], d, h, mi, s, frac), frac, end)
    if fmt == "db2":
        y, mo, d, h, mi, s, frac, off = g
        st = Start(fmt, "dt", _make(y, mo, d, h, mi, s, frac), frac, end)
        if off:
            st.offset = timedelta(minutes=int(off))   # minutes, not hhmm
        return st
    return Start(fmt, "clock", None, None, end)


class Starts:
    """Tells the lines that start an entry from the ones that don't.

    `start_format` holds it to one layout of the catalog and
    `start_pattern` to one of the analyst's own (timeparse's pattern
    letters); with neither, any layout does, and any of `patterns`, the
    ones the analyst has saved. A pattern is asked before the catalog: the
    person who wrote dd/MM/yyyy knows which way round it is."""

    def __init__(self, start_format: str | None = None, start_pattern: str | None = None,
                 patterns: Iterable[str] = ()):
        if start_format and start_format not in _BY_ID:
            raise ValueError(f"Unknown timestamp layout {start_format!r}")
        self.only = start_format or None
        self.patterns = []
        if start_pattern:
            self.patterns = [timeparse.compile_pattern(start_pattern)]
            self._digit = self._alpha = []
        elif start_format:
            only = [(start_format, _RX[start_format])]
            first = _BY_ID[start_format]["first"]
            self._digit = only if first != "alpha" else []
            self._alpha = only if first != "digit" else []
        else:
            for p in patterns:
                try:
                    cp = timeparse.compile_pattern(p)
                except timeparse.PatternError:
                    continue   # one a hand edit broke; the list route says so
                if "hour" in cp.kinds:   # a date alone starts too much prose
                    self.patterns.append(cp)
            self._digit = list(_DIGIT)
            self._alpha = _ALPHA

    def match(self, line: str) -> Start | None:
        """The start of an entry at the start of `line`, or None."""
        if not line or line[0] in " \t":
            return None
        lead = _LEAD.match(line)
        at = lead.end()
        st = self._pattern(line, at) if self.patterns else None
        if st is None:
            c = line[at:at + 1]
            if "0" <= c <= "9":
                shapes = self._digit
            elif c.isalpha():
                shapes = self._alpha
            else:
                return None
            for i, (fmt, rx) in enumerate(shapes):
                m = rx.match(line, at)
                if m is not None:
                    break
            else:
                return None
            if i and shapes is self._digit:
                # A file is nearly all one layout: ask for it first next time.
                shapes.insert(0, shapes.pop(i))
            st = _read(fmt, m)
        end = st.end
        if st.offset is None and st.zone is None and st.kind != "clock":
            z = _ZONE.match(line, end)
            if z is not None:
                utc, sign, hh, mm, abbr, iana = z.groups()
                if utc:
                    st.offset, end = timedelta(0), z.end()
                elif sign:
                    off = _offset(sign, hh, mm)
                    if off is not None:
                        st.offset, end = off, z.end()
                else:
                    st.zone, end = abbr or iana, z.end()
            else:
                z = _ZONE_HOURS.match(line, end)
                if z is not None and int(z.group(2)) <= 14:
                    st.offset, end = _offset(z.group(1), z.group(2), None), z.end()
        opened = lead.group(3)
        if opened and line[end:end + 1] == _CLOSERS[opened[-1]]:
            end += 1
        st.end = end
        level = lead.group(1) or lead.group(2)
        if level:
            st.level = level
        return st

    def _pattern(self, line: str, at: int) -> Start | None:
        value = line[at:]
        for cp in self.patterns:
            m = cp.regex.match(value)
            if m is None:
                continue
            rest = value[m.end():]
            if "hour" not in cp.kinds and timeparse._TIME_FOLLOWS_RE.match(rest):
                continue
            if "meridiem" not in cp.kinds and timeparse._MERIDIEM_FOLLOWS_RE.match(rest):
                continue
            text = timeparse.parse_with_pattern(cp, m.group(0), {})
            st = Start(PATTERN + cp.pattern, "dt", datetime.fromisoformat(text) if text else None,
                       "0" if text and "." in text else None, at + m.end())
            if "zone" in cp.kinds:
                st.offset = timedelta(0)   # already applied
            return st
        return None


def message_of(line: str, st: Start) -> str:
    return line[_SEPARATOR.match(line, st.end).end():]


# ------------------------------------------------------------- the lines

_NUL_RUN = re.compile("\x00+")


def numbered_lines(lines: Iterable[str], stats: dict) -> Iterator[tuple[int, str]]:
    r"""(line number, line) for a log read with newline="\n", without the
    line ending. iisread.logical_lines with two differences: blank lines
    are kept (one inside an entry is part of it), and each line knows its
    number. A run of NUL bytes is still a gap that ends a line."""
    n = 0
    for raw in lines:
        n += 1
        line = raw[:-1] if raw.endswith("\n") else raw
        if line.endswith("\r"):
            line = line[:-1]
        if "\x00" in line:
            stats["nul_lines"] = stats.get("nul_lines", 0) + 1
            for piece in _NUL_RUN.split(line):
                if piece and not piece.isspace():
                    yield n, piece
        else:
            yield n, line


# ------------------------------------------------------------ recognizing

# The first line of a W3C extended log: IIS's under another name, or
# Exchange's. Its directives come round again part way through, and are a
# header, not the rest of an entry.
_W3C = re.compile(r"\ufeff?#(?:Software|Version|Date|Fields):", re.I)

LEAD_IN_MAX = 200     # lines before the first stamp, at most
LINES_PER_ENTRY = 300   # an entry at least this often, on average


def looks_like(text: str, patterns: Iterable[str] = (), *, first_line: bool = False,
               complete: bool = True) -> bool:
    """Whether the start of a file (`text`, PROBE_BYTES of it) reads as a
    multi-line log: at least two lines that start with a date and time, and
    at least one after the first of them that doesn't, or a block of them
    ahead of it (WebSphere's header, the end of a trace in a rotated log).
    One line alone at the top is no block: it is as likely a table's header.
    A log whose every line has a stamp is not one of these: a row per line
    already reads it.

    `first_line` asks for the first line to be an entry's too. It is for a
    .txt, which would otherwise be read as delimited: a table whose first
    column is a timestamp starts with a header line, a log rarely does.
    `complete` as the previews': when it is False the last line may be cut.
    A NUL near the start is a binary file (store.looks_binary's rule)."""
    if "\x00" in text[:8192]:
        return False
    physical = text.split("\n")
    if not complete and len(physical) > 1:
        physical.pop()
    starts = Starts(patterns=patterns)
    entries = others = before = 0
    for _, line in numbered_lines(physical, {}):
        if not line or line.isspace():
            continue
        if not entries and not before and _W3C.match(line):
            return False
        st = starts.match(line)
        if st is not None and st.kind != "clock":
            entries += 1
        elif entries:
            others += 1
        else:
            before += 1
            if first_line or before > LEAD_IN_MAX:
                return False
    return entries >= 2 and (others >= 1 or before >= 2) and others <= entries * LINES_PER_ENTRY


# ------------------------------------------------------------ the two passes

class _DateOrder:
    """Which of a numeric date's three numbers is the day, from all of a
    file's dates. A number past 12 is no month; and in a log, which is
    written in order, the number that changes while the other two stay is
    the day. For a file of one day's dates, the day it was last written is
    a third witness: the reading that puts its last date there is the one.
    What none of them settles is read the usual way for how it is written:
    slashes month first, dots and dashes day first, and a two-digit year
    that can't be month first, year first (Spark)."""

    def __init__(self):
        self.max = [0, 0, 0]
        self.alone = [0, 0, 0]   # how often each number changed by itself
        self.last = None
        self.value = None
        self.sep = "/"
        self.short = False

    def see(self, value: tuple) -> None:
        parts = (int(value[0]), int(value[1]), int(value[2]))
        if parts == self.last:
            return
        self.value = value
        self.sep = value[3]
        self.short = self.short or len(value[2]) == 2
        for i, n in enumerate(parts):
            if n > self.max[i]:
                self.max[i] = n
        if self.last is not None:
            changed = [i for i in range(3) if parts[i] != self.last[i]]
            if len(changed) == 1:
                self.alone[changed[0]] += 1
        self.last = parts

    def settle(self, modified: float | None = None) -> tuple[str | None, str | None]:
        """(order, where from): "dates" when the file's dates say,
        "modified" when the day it was last written does, or "assumed".
        (None, None) with no numeric date in the file."""
        if self.last is None:
            return None, None
        a, b, c = self.max
        fits = {"mdy": a <= 12 and b <= 31, "dmy": b <= 12 and a <= 31,
                "ymd": self.short and b <= 12 and c <= 31}
        usual = ["mdy", "ymd", "dmy"] if self.sep == "/" else (
            ["dmy", "ymd", "mdy"] if self.sep == "." or not self.short else ["ymd", "dmy", "mdy"])
        possible = [o for o in usual if fits[o]]
        if len(possible) == 1:
            return possible[0], "dates"
        day = {"mdy": 1, "dmy": 0, "ymd": 2}
        moved = [o for o in possible if self.alone[day[o]]
                 and not any(self.alone[day[x]] for x in possible if x != o)]
        if len(moved) == 1:
            return moved[0], "dates"
        if modified is not None:
            # A day either way, for a log in local time.
            written = datetime(1970, 1, 1) + timedelta(seconds=modified)
            near = [o for o in possible if (d := _numeric(self.value, o, None)) is not None
                    and abs(d - written) <= timedelta(days=1)]
            if len(near) == 1:
                return near[0], "modified"
        return (possible or usual)[0], "assumed"


def _numeric(value: tuple, order: str, frac: str | None) -> datetime | None:
    a, b, c, _, h, mi, s = value
    if order == "ymd" and len(c) == 2:
        return _make(_year2(a), b, c, h, mi, s, frac)
    if order == "dmy":
        a, b = b, a
    return _make(_year2(c), a, b, h, mi, s, frac)


def _text(dt: datetime | None, st: Start) -> str:
    if dt is None:
        return ""
    if st.offset:
        try:
            dt = dt - st.offset
        except OverflowError:
            return ""
    out = (f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d} "
           f"{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}")
    return f"{out}.{dt.microsecond:06d}" if st.frac else out


def _check_order(date_order: str | None) -> None:
    if date_order and date_order not in DATE_ORDERS:
        raise ValueError(f"Unknown date order {date_order!r}")


def check_options(start_format: str | None, start_pattern: str | None, date_order: str | None) -> None:
    """ValueError for an option an import would fail on, before it starts."""
    _check_order(date_order)
    Starts(start_format, start_pattern)


def plan(lines: Iterable[tuple[int, str]], starts: Starts, *, year: int | None = None,
         modified: float | None = None, date_order: str | None = None) -> dict:
    """Pass one (store._ingest_planned_lines): how many entries there are
    and what their stamps look like. No columns when no line starts with a
    stamp, which the store refuses.

    `formats` lists the layouts met, commonest first, each with its first
    stamp and, for one of the analyst's patterns, the pattern; `clock` is
    whether times with no date are what starts an entry here, which is only
    so when nothing in the file has both. `first_year` and `year_from`,
    `date_order` and `date_order_from` are what was settled for stamps that
    needed it, from the analyst's `year` and `date_order` when given ("set"). `starts` rides along for pass two."""
    _check_order(date_order)
    counts: dict[str, int] = {}
    first: dict[str, str] = {}
    zones: dict[str, int] = {}
    order = _DateOrder()
    last = None
    wraps = before = others = 0
    for _, line in lines:
        st = starts.match(line)
        if st is None:
            if counts:
                others += bool(line and not line.isspace())
            elif line and not line.isspace():
                before += 1
            continue
        if st.fmt not in counts:
            first[st.fmt] = line[:st.end].lstrip("\ufeff")
        counts[st.fmt] = counts.get(st.fmt, 0) + 1
        if st.kind == "num":
            order.see(st.value)
        elif st.kind == "bsd":
            if last is not None and st.value[0] < last[0]:
                wraps += 1
            last = st.value
        if st.zone:
            zones[st.zone] = zones.get(st.zone, 0) + 1
    clock = bool(counts) and set(counts) == {"clock"}
    if not clock:
        others += counts.pop("clock", 0)
    found = sorted(counts, key=lambda k: -counts[k])
    out = {
        "columns": list(COLUMNS) if counts else [], "types": list(COLUMN_TYPES) if counts else [],
        "starts": starts, "clock": clock, "entries": sum(counts.values()),
        "before": before, "others": others,
        "formats": [{"id": k, "label": _BY_ID[k]["label"] if k in _BY_ID else k[len(PATTERN):],
                     "pattern": None if k in _BY_ID else k[len(PATTERN):],
                     "count": counts[k], "example": first[k]} for k in found],
        "zones": sorted(zones, key=lambda z: -zones[z]),
        "first_year": None, "year_from": None, "date_order": None, "date_order_from": None,
    }
    if last is not None:
        if year is not None:
            out["first_year"], out["year_from"] = int(year), "set"
        else:
            out["first_year"], out["year_from"] = first_year(last, wraps, modified), "modified"
    settled, how = order.settle(modified)
    if settled is not None:
        out["date_order"], out["date_order_from"] = (date_order, "set") if date_order else (settled, how)
    return out


class _Entry:
    __slots__ = ("ts", "level", "message", "details", "size", "number", "end", "logged", "blank")

    def __init__(self, ts, level, message, number, logged):
        self.ts = ts
        self.level = level
        self.message = message
        self.details: list[str] = []
        self.size = 0
        self.number = number
        self.end = number      # the last line that isn't blank
        self.logged = logged
        self.blank = 0         # blank lines seen since it, in or out

    def add(self, number: int, line: str) -> None:
        if self.blank:
            # Between two lines of the entry, so they are part of it.
            self.details.extend([""] * self.blank)
            self.size += self.blank
            self.blank = 0
        if not self.message:
            # A stamp on a line of its own: what it stamps is the next one.
            self.details.clear()
            self.message = line
            self.level = self.level or level_of(line)
        else:
            if not self.details and not self.level:
                m = _LEVEL_NEXT.match(line)
                if m is not None:
                    self.level = m.group(1)
            self.details.append(line)
            self.size += len(line) + 1
        self.end = number

    def row(self) -> list:
        return [self.ts, self.level, self.message, "\n".join(self.details),
                self.end - self.number + 1, self.number, self.logged]


def rows(lines: Iterable[tuple[int, str]], plan: dict, stats: dict) -> Iterator[list]:
    """Pass two: a row per entry in COLUMNS order. `stats["unparsed"]`
    counts the lines before the first stamp, `stats["continued"]` the rows
    an entry past DETAILS_MAX_CHARS went on in."""
    if not plan["columns"]:
        raise FileChanged()
    starts: Starts = plan["starts"]
    clock, order, year = plan["clock"], plan["date_order"], plan["first_year"]
    last_month = None
    entry: _Entry | None = None
    stamped = False
    for number, line in lines:
        st = starts.match(line)
        if st is not None and st.kind == "clock" and not clock:
            st = None
        if st is None:
            if not line or line.isspace():
                if entry is not None:
                    entry.blank += 1
                continue
            if not stamped:
                stats["unparsed"] = stats.get("unparsed", 0) + 1
            if entry is None:
                entry = _Entry("", "", "", number, "")
            elif entry.size + len(line) > DETAILS_MAX_CHARS:
                yield entry.row()
                stats["continued"] = stats.get("continued", 0) + 1
                entry = _Entry(entry.ts, entry.level, "", number, "")
            entry.add(number, line)
            continue
        if entry is not None:
            yield entry.row()
        stamped = True
        if st.kind == "dt":
            ts = _text(st.value, st)
        elif st.kind == "num":
            if order is None:
                raise FileChanged()   # the last line, grown into one since pass one
            ts = _text(_numeric(st.value, order, st.frac), st)
        elif st.kind == "bsd":
            if year is None:
                raise FileChanged()
            month, day, h, mi, s = st.value
            if last_month is not None and month < last_month:
                year += 1
            last_month = month
            ts = _text(_make(year, month, day, h, mi, s, st.frac), st)
        else:
            ts = ""
        message = message_of(line, st)
        entry = _Entry(ts, st.level or level_of(message), message, number, line[:st.end].lstrip("\ufeff"))
    if entry is not None:
        yield entry.row()


def example_of(start_format: str) -> str:
    return _BY_ID[start_format]["example"]

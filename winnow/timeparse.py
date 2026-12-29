"""Timestamp-parsing operations for derived datetime columns.

Each operation turns one raw cell value (arbitrary analyst data — epoch
integers, BSD syslog lines, ISO variants, FILETIME ticks, ...) into the
canonical shape the rest of the app already understands:

    "YYYY-MM-DD HH:MM:SS"            second-resolution sources
    "YYYY-MM-DD HH:MM:SS.ffffff"     sub-second sources (fixed 6 digits)

That shape is deliberate: store.py's _TS_ISO_RE / TS_NORMALIZE / DAY_BUCKET
and app.js's parseTimestamp all prefix-match it today, so a derived column's
values sort, filter, group and display with zero new regexes to keep in sync
(the two hand-synced regex twins in store.py/app.js stay untouched). The
fraction is fixed-width so lexicographic order == chronological order, and
sub-second precision is kept when the source has it — a timestomped value
with .000000 subseconds next to populated ones is a classic tell (same
rationale as examples/plugins/mft_usn's filetime_to_iso).

Timezone rules (per the feature decision): values carrying an explicit
offset (ISO Z/±HH:MM, Apache CLF, RFC 2822) are converted to UTC; epoch
family values are inherently UTC; naive text values keep their components
exactly as written — no TZ database, no DST guessing — unless the analyst
sets the optional `utc_offset` param, a *fixed* offset the value is shifted
by to reach UTC. Never `datetime.fromtimestamp` without an explicit tz, and
never locale-dependent %b month names (airgapped analysis boxes are often
not en_US) — months go through the explicit MONTHS table.

Unparseable input returns None (stored as NULL — excluded from timeframe
filters and comparisons rather than masquerading as data). Empty input is
None too; the caller distinguishes "empty" from "failed to parse" when
counting failures.

register_op() is module-internal for now but is the single seam a future
PluginAPI.register_timestamp_op would call — don't inline the registry.
It is also what `structparse.py` registers its JSON/XML field-extraction
operations through: the registry is "operations that define a derived
column", of which timestamp parsing is one family (`family: "datetime"`,
the default) and extraction another. Everything below this docstring is
still timestamps only.
"""

from __future__ import annotations

import functools
import math
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Iterable

# Explicit month table instead of strptime's %b (locale-dependent).
MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

# An English month name, abbreviated or in full ("Sept" too), for patterns
# compiled case-insensitively. Strict, so a weekday or a word that only
# starts like a month is not one; its first three letters are its MONTHS
# key. store.py's month-name family (DATE_RE, _TS_MONTH_RE) is built on
# this same alternation, and tsformat.js mirrors it.
MONTH_NAME = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?"
              r"|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")

# A weekday name, abbreviated or in full, read and dropped — the date
# already says which day it was.
WEEKDAY_NAME = (r"(?:mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:r(?:s(?:day)?)?)?"
                r"|fri(?:day)?|sat(?:urday)?|sun(?:day)?)")

# The ordinal suffix a day of the month may be written with, "Jul 28th
# 2026", for patterns compiled case-insensitively; optional. Which suffix
# goes with which number is not checked: "21th" still names the 21st, and
# refusing it would turn a typo into a missing timestamp.
ORDINAL = r"(?:st|nd|rd|th)?"

# A day-first numeric date written with dashes, dd-mm-yyyy: "23-06-2026",
# "5-1-2026". Captures (day, month, year). A dashed numeric date is read
# day first because that is how the tools and locales that write one
# write it. The US writes month first with SLASHES, which _US_RE and
# store.py's _TS_US_RE read, so the two never compete for a value. The
# day and month are held to 1-31 and 1-12 in the pattern itself, and the
# year may not run on into a fifth digit. That keeps IDs and phone-shaped
# runs out, and it keeps a month-first column written with dashes
# ("12-25-2026") from being typed as day-first at import: most of its
# values put 13-31 where the month goes, short of DATE_RE's 80% bar.
# store.py's DATE_RE and _TS_DMY_RE are built on this, and tsformat.js's
# TS_DMY_RE mirrors it character for character.
DMY_DATE = r"(0?[1-9]|[12]\d|3[01])-(0?[1-9]|1[0-2])-(\d{4})(?!\d)"

# Same plausibility window store.py's _webkit_to_iso uses: a numeric value
# only counts as a timestamp in some unit if the resulting date is one an
# analyst could plausibly be looking at. This is also what makes epoch
# auto-ranging deterministic — the s/ms/us/ns windows are x1000 apart while
# the window itself spans only ~x6.5, so at most one unit ever fits.
PLAUSIBLE_MIN_YEAR = 1990
PLAUSIBLE_MAX_YEAR = 2100

_UTC = timezone.utc
_FILETIME_EPOCH = datetime(1601, 1, 1)
_DOTNET_EPOCH = datetime(1, 1, 1)
_MAC_EPOCH = datetime(2001, 1, 1, tzinfo=_UTC)
_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=_UTC)
# Lotus 1-2-3 convention (day 1 = 1900-01-01, with the phantom 1900-02-29
# Excel inherited) — 1899-12-30 as day zero makes modern serials come out
# right without special-casing the 1900 leap bug for dates that predate
# any log an analyst will meet.
_EXCEL_EPOCH = datetime(1899, 12, 30)

_OFFSET_RE = re.compile(r"^([+-])(\d{1,2}):?(\d{2})?$")


def _parse_utc_offset(text: str) -> timedelta:
    """"+05:30" / "-0700" / "+5" / "Z"/"UTC" -> a fixed timedelta. Raises
    ValueError on anything else — a bad offset should fail column creation
    loudly, not silently produce unshifted values."""
    s = str(text).strip()
    if s.upper() in ("Z", "UTC", "+00:00", "-00:00", ""):
        return timedelta(0)
    m = _OFFSET_RE.match(s)
    if not m:
        raise ValueError(f"Bad UTC offset {text!r} — expected e.g. +05:30 or -0700")
    sign = -1 if m.group(1) == "-" else 1
    hours, minutes = int(m.group(2)), int(m.group(3) or 0)
    if hours > 14 or minutes > 59:
        raise ValueError(f"Bad UTC offset {text!r} — beyond ±14:00")
    return sign * timedelta(hours=hours, minutes=minutes)


def _value_offset(text: str) -> timezone | None:
    """The offset a VALUE carries ("+05:30" in an ISO stamp, "-0700" in a
    CLF line), or None when it is not one a clock can have.

    Not `_parse_utc_offset`, whose ValueError is right for the analyst's
    `utc_offset` param (a typo there should fail column creation loudly)
    and wrong here: an offset inside the data is one cell's problem. It
    used to escape the parser, and one `+15:00` among a million good
    stamps failed the whole backfill and left the column stuck
    'building'. A value whose offset is out of range is a value that does
    not parse — NULL, counted with the other failures."""
    try:
        return timezone(_parse_utc_offset(text))
    except ValueError:
        return None


def _fmt(dt: datetime | None, subsecond: bool) -> str | None:
    """Canonical output. An aware datetime is converted to UTC first; a naive
    one is emitted exactly as its components stand (the no-TZ-math rule).

    Total, like every parser built on it: None in is None out (so
    `_fmt(_shift_naive(...))` needs no check between the two), and a
    conversion that falls off either end of datetime's range — year 1 at
    a positive offset is year 0 in UTC, `0001-01-01T00:00:00+05:00` —
    is None rather than the OverflowError that used to fail a whole
    backfill over one .NET MinValue sentinel.

    Written out field by field rather than with strftime: `%Y` is not
    zero-padded below year 1000 on glibc ("999-01-01", which sorts after
    "2024" and which _TS_ISO_RE does not accept), and what it does there
    is up to each platform's C library."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        try:
            dt = dt.astimezone(_UTC).replace(tzinfo=None)
        except (OverflowError, ValueError):
            return None
    out = (f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d} "
           f"{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}")
    return f"{out}.{dt.microsecond:06d}" if subsecond else out


# A 12-hour marker in any of the ways exporters write one — "PM", "pm",
# "Pm", "p.m.", "P.M." — capturing just the letter. Not followed by
# another letter, so "Amsterdam" is not "AM". Shared by _US_RE here and
# mirrored in store.py's _TS_US_RE/_TS_MONTH_RE and tsformat.js's
# TS_US_RE/TS_MONTH_RE: a fraction between the seconds and the marker,
# or any spelling but the four the old `(AM|PM|am|pm)` named, left it
# unmatched and the time read as morning — 12 hours early, silently.
MERIDIEM = r"([AaPp])\.?[Mm]\.?(?![A-Za-z])"

# What may stand between a date and its time of day: a T (either case),
# whitespace of any kind (a tab, a non-breaking space), a comma or "@",
# or "-" or "at" followed by a space — "2026-06-23T01:02:03",
# "6/23/2026, 1:02:03 PM", "June 23, 2026 at 5:11:22 PM",
# "2026-06-23 @ 01:02:03", "23 Jun 2026 - 12:34". The space after "-" is
# what keeps "2026-06-23 -05:00" a date and an offset rather than five
# o'clock. Shared by store.py's _TS_ISO_RE/_TS_US_RE/
# _TS_MONTH_RE and parse_datetime_lenient here, and mirrored in
# tsformat.js's DATE_TIME_SEP. DATE_RE types a column as datetime on its
# date alone, whatever follows it, and the old `[ T]` and `[ ,]+` read
# every other separator as "no time given": the whole column showed
# 00:00:00 in every timestamp format, and sorted and filtered as
# midnight, while As stored showed the real time.
DATE_TIME_SEP = r"(?:\s*(?:[Tt]|[,@]|(?:-|[Aa][Tt])(?=\s))\s*|\s+)"


def hour24(h: int, meridiem: str | None) -> int:
    """12-hour clock to 24 from MERIDIEM's captured letter."""
    if meridiem:
        if meridiem in "Pp" and h < 12:
            return h + 12
        if meridiem in "Aa" and h == 12:
            return 0
    return h


# Zone abbreviations a value may end in that name an offset this module
# cannot know (several are ambiguous, all of them shift with daylight
# saving). Uppercase only, as zone abbreviations are written — a
# lowercase word after a timestamp in a log line is the log line.
_ZONE_ABBREVIATIONS = frozenset(
    "EST EDT CST CDT MST MDT PST PDT AKST AKDT HST HDT AST ADT NST NDT "
    "CET CEST EET EEST WET WEST BST IST MSK JST KST HKT SGT PHT ICT WIB "
    "AEST AEDT ACST ACDT AWST NZST NZDT SAST WAT CAT EAT".split())
_TRAIL_UTC_RE = re.compile(r"(?:Z|UTC|GMT)(?![A-Za-z])", re.IGNORECASE)
_TRAIL_OFFSET_RE = re.compile(r"([+\-\u2212])(\d{1,2})(?::?(\d{2}))?(?![\d:])")
_TRAIL_IANA_RE = re.compile(r"[A-Za-z_]+/[A-Za-z_]")
_TRAIL_ABBR_RE = re.compile(r"[A-Z]{2,5}(?![A-Za-z])")


def _trailing_zone(rest: str) -> tuple[bool, timedelta | None]:
    """What the text after a parsed timestamp says about its zone:
    (False, None) when it names none — trailing text that is not a zone is
    left alone, as it always was; (True, offset) for one that can be
    applied — Z/UTC/GMT, GMT+02:00, ±HH:MM, ±HHMM, ±HH, with U+2212 as a
    minus; (True, None) for one that cannot — an abbreviation, an IANA
    name, an offset out of range or malformed. The callers turn that last
    one into a parse failure: dropping the zone reads the wall-clock time
    as if it were already UTC (or the analyst's fixed offset), hours off,
    and nothing in the column would say so."""
    s = rest.lstrip()
    if not s:
        return False, None
    m = _TRAIL_UTC_RE.match(s)
    if m:
        s = s[m.end():]
        if not (s[:1] in ("+", "-", "\u2212") and s[1:2].isdigit()):
            return True, timedelta(0)
    if s[:1] in ("+", "-", "\u2212") and s[1:2].isdigit():
        om = _TRAIL_OFFSET_RE.match(s)
        if not om:
            return True, None
        try:
            return True, _parse_utc_offset(
                ("-" if om.group(1) != "+" else "+") + om.group(2) + ":" + (om.group(3) or "00"))
        except ValueError:
            return True, None
    if m:
        return True, timedelta(0)
    if _TRAIL_IANA_RE.match(s):
        return True, None
    am = _TRAIL_ABBR_RE.match(s)
    if am and am.group(0) in _ZONE_ABBREVIATIONS:
        return True, None
    return False, None


def _zoned(dt: datetime, rest: str, params: dict) -> datetime | None:
    """dt with the zone `rest` names applied (aware, so _fmt converts it
    to UTC), or shifted by the analyst's fixed offset when it names none —
    an explicit zone in the value wins over the parameter, as ISO 8601's
    Z/±HH:MM always did. None when the zone named can't be applied."""
    named, off = _trailing_zone(rest)
    if not named:
        return _shift_naive(dt, params)
    if off is None:
        return None
    return dt.replace(tzinfo=timezone(off))


def _plausible(dt: datetime) -> bool:
    return PLAUSIBLE_MIN_YEAR <= dt.year <= PLAUSIBLE_MAX_YEAR


def _shift_naive(dt: datetime, params: dict) -> datetime | None:
    """Apply the optional fixed `utc_offset` param to a naive local-time
    value: UTC = local - offset (a -05:00 log line moves 5 hours later).
    None when that moves it outside datetime's range (`1/1/0001 12:00:00
    AM`, .NET's DateTime.MinValue, under any positive offset) — see
    _fmt, which passes the None straight through."""
    off = params.get("utc_offset")
    if off:
        try:
            return dt - _parse_utc_offset(off)
        except OverflowError:
            return None
    return dt


OPERATIONS: "dict[str, dict[str, Any]]" = {}


def register_op(op: dict) -> None:
    """Insertion order is the autodetect tie-break priority — register the
    less ambiguous / more common interpretation first."""
    if "detect" not in op:
        op["detect"] = _success_rate_detect(op)
    # Ops that read several columns of a row at once. `parse_multi(values,
    # params, state)` gets them in op_inputs() order: the input column
    # first, then whatever the op's `column`/`columns` params name — and
    # the store puts those names in state["inputs"], same order, for an
    # op whose output names its inputs (row_json), and their types on the
    # table being derived in state["input_types"] ('datetime', 'number',
    # 'text'; None for one the table lacks), for an op whose output
    # depends on them (coalesce over timestamps). An op written against
    # the older parse_pair(a, b, params) is wrapped here, so the store has
    # exactly one multi-column calling convention.
    op.setdefault("parse_multi", None)
    if op.get("parse_pair") and op["parse_multi"] is None:
        pair = op["parse_pair"]
        op["parse_multi"] = lambda vals, params, state: pair(vals[0], vals[1], params)
    op["multi_input"] = op["parse_multi"] is not None
    op.setdefault("value_type", "datetime")
    op.setdefault("hidden_from_detect", False)
    op.setdefault("params", [])
    # Which question the operation answers, and so which picker offers it:
    # "datetime" ops turn a column into a sortable moment, "extract" ops
    # (structparse.py) lift a field out of a document. Listing them
    # together would put "JSON field" in the Add-datetime-column dropdown.
    op.setdefault("family", "datetime")
    OPERATIONS[op["id"]] = op


def _success_rate_detect(op: dict) -> Callable:
    def detect(samples: Iterable, params: dict) -> float:
        vals = [v for v in samples if v is not None and str(v).strip()]
        if not vals:
            return 0.0
        state: dict = {}
        ok = 0
        for v in vals:
            if parse_or_none(op, v, params, state) is not None:
                ok += 1
        return ok / len(vals)
    return detect


def parse_or_none(op: dict, value: Any, params: dict, state: dict) -> Any:
    """`op["parse"]`, with a value that raises answered as a value that
    does not parse.

    The built-in parsers are meant to be total, but the registry is open
    (structparse, combine and enrich register into it, and nothing stops
    a plugin doing the same) and a sample is evidence: one cell nobody anticipated must cost that cell,
    not the answer for every other one. Detection, the previews and the
    post-import suggestions all run every parser over real values, and
    they used to turn one such cell into a 500 for the whole table. The
    backfill guards each value the same way inline (it also counts them)."""
    try:
        return op["parse"](value, params, state)
    except Exception:  # noqa: BLE001 — see above: one value, not the column
        return None


def parse_multi_or_none(op: dict, values: list, params: dict, state: dict) -> Any:
    """parse_or_none for an op that reads several columns of a row."""
    try:
        return op["parse_multi"](values, params, state)
    except Exception:  # noqa: BLE001 — as parse_or_none
        return None


def detect_defaults(op: dict) -> dict:
    """Params to run detection with, before the analyst has filled any in —
    required params fall back to their detect_default (e.g. syslog's base
    year := the current UTC year, a provisional value good enough to judge
    'does this look like syslog at all')."""
    out = {}
    for spec in op["params"]:
        if spec.get("default") is not None:
            out[spec["name"]] = spec["default"]
        elif spec.get("detect_default") == "current_year":
            out[spec["name"]] = datetime.now(_UTC).year
    return out


def detect(samples: Iterable, custom_formats: Iterable[dict] | None = None) -> list[dict]:
    """Rank every visible operation by the fraction of non-empty samples it
    parses. Stable sort ⇒ registry order breaks confidence ties (the same
    sample-and-round-trip spirit as store.py's preview_sqlite_tables
    heuristic for WebKit columns). Genuinely ambiguous inputs (a number in
    both the unix-seconds and Mac-absolute windows) legitimately return two
    high-confidence rows — the caller's live preview is the disambiguator.

    `custom_formats` are the patterns the analyst saved ({id, name,
    pattern}, workspace.TimestampFormats), each ranked as a
    `custom_pattern` row carrying its `format_id`. They go ahead of the
    built-in formats, so they win a tie: a day-first pattern someone saved
    is a statement about their evidence, and "05/01/2026" reads 100% both
    day-first and as US month-first."""
    samples = list(samples)
    results = []
    for fmt in custom_formats or ():
        conf = detect_pattern(samples, fmt.get("pattern") or "")
        if conf > 0:
            results.append({"op_id": "custom_pattern", "label": fmt.get("name") or fmt.get("pattern"),
                            "confidence": conf, "params": {"pattern": fmt.get("pattern")},
                            "format_id": fmt.get("id")})
    for op in OPERATIONS.values():
        if op["hidden_from_detect"]:
            continue
        params = detect_defaults(op)
        try:
            conf = op["detect"](samples, params)
        except Exception:  # noqa: BLE001 — a custom detector that breaks ranks nothing
            continue
        if conf > 0:
            results.append({"op_id": op["id"], "label": op["label"], "confidence": conf, "params": params})
    results.sort(key=lambda r: -r["confidence"])
    return results


def validate_params(op_id: str, params: dict | None) -> dict:
    """Normalize and validate analyst-supplied params against the op's
    schema. Returns only known keys, coerced; raises ValueError with a
    message fit to show the analyst."""
    op = OPERATIONS.get(op_id)
    if op is None:
        raise ValueError(f"Unknown operation: {op_id}")
    params = params or {}
    out: dict = {}
    for spec in op["params"]:
        name = spec["name"]
        val = params.get(name)
        if spec.get("verbatim") and val is not None:
            # Text whose spaces are the point (combine_columns' separator):
            # kept as typed, and empty is a value, not a missing one.
            out[name] = str(val)
            continue
        if val is None or (isinstance(val, str) and not val.strip()):
            if spec.get("required"):
                raise ValueError(f"Operation {op['label']!r} needs the {spec.get('label', name)!r} parameter")
            if spec.get("default") is not None:
                out[name] = spec["default"]
            continue
        kind = spec.get("type", "text")
        if kind == "int":
            try:
                val = int(val)
            except (TypeError, ValueError):
                raise ValueError(f"{spec.get('label', name)} must be a whole number")
            lo, hi = spec.get("min"), spec.get("max")
            if (lo is not None and val < lo) or (hi is not None and val > hi):
                raise ValueError(f"{spec.get('label', name)} must be between {lo} and {hi}")
        elif kind == "select":
            val = str(val)
            if val not in spec["options"]:
                raise ValueError(f"{spec.get('label', name)} must be one of: {', '.join(spec['options'])}")
        elif kind == "offset":
            val = str(val).strip()
            _parse_utc_offset(val)  # raises on garbage
        elif kind == "bool":
            # A checkbox: the UI sends true/false, a hand-written spec may
            # say "yes"/"no"/"1"/"0". `default` carries the unchecked value.
            if not isinstance(val, bool):
                s = str(val).strip().lower()
                if s in ("1", "true", "yes", "on"):
                    val = True
                elif s in ("0", "false", "no", "off"):
                    val = False
                else:
                    raise ValueError(f"{spec.get('label', name)} must be yes or no")
        elif kind == "columns":
            # An ordered list of column names. A comma-joined string is
            # accepted for hand-written specs; the UI sends a list. Order
            # is meaning (coalesce tries them in turn), duplicates are not.
            if isinstance(val, str):
                val = val.split(",")
            if not isinstance(val, (list, tuple)):
                raise ValueError(f"{spec.get('label', name)} must be a list of column names")
            seen: set[str] = set()
            cleaned: list[str] = []
            for v in val:
                item = str(v).strip()
                if item and item.lower() not in seen:
                    seen.add(item.lower())
                    cleaned.append(item)
            if not cleaned:
                if spec.get("required"):
                    raise ValueError(f"Operation {op['label']!r} needs at least one column under {spec.get('label', name)!r}")
                continue
            val = cleaned
        else:
            val = str(val).strip()
        out[name] = val
    # Per-op validation for anything the type-level schema can't express —
    # a field path's syntax, say. Raises ValueError with an analyst-facing
    # message, same contract as the checks above, so a bad path is caught
    # at column-creation time rather than becoming a column of NULLs the
    # analyst has to work out the cause of.
    validate = op.get("validate")
    if validate:
        validate(out)
    return out


def op_inputs(op_id: str, input_column: str, params: dict | None) -> list[str]:
    """Every column an operation reads, in the order parse_multi receives
    them: the input column, then each `column`/`columns` param's value(s)
    in declaration order. The one place that knows which params name
    columns — the store's validation, backfill, preview, dependency checks
    and session round-trip all ask this rather than spelling
    `params["other_column"]` out five times over. Tolerates unvalidated
    params (a raw list or a comma string) so it can run before
    validate_params on a merge's member check."""
    out = [input_column]
    op = OPERATIONS.get(op_id)
    if op is None:
        return out
    for spec in op["params"]:
        v = (params or {}).get(spec["name"])
        if not v:
            continue
        kind = spec.get("type")
        if kind == "column":
            out.append(str(v))
        elif kind == "columns":
            items = v.split(",") if isinstance(v, str) else list(v)
            out.extend(str(x).strip() for x in items if str(x).strip())
    return out


def table_label_param(op_id: str) -> str | None:
    """The name of the op's `table_label` param, or None for an op that
    cannot read a table's name.

    A merge's "From table" column is no member's column: each member
    shows its own name there (Store._member_projection). An op that
    declares a `table_label` param can still take that column as an
    input; the store sets the param to the input's name, and each table
    then reads that input as its own name rather than as a column. Row
    as JSON is the one that does, so the object can say which table its
    row came from. The param is the store's to set, never the analyst's
    (`hidden`, so the dialog draws nothing for it)."""
    op = OPERATIONS.get(op_id)
    if op is None:
        return None
    return next((p["name"] for p in op["params"] if p.get("type") == "table_label"), None)


def table_label_input(op_id: str, input_column: str, params: dict | None) -> str | None:
    """Which of the op's inputs (op_inputs) reads as its table's own name:
    the one its table_label param names, as op_inputs spells it, or None.
    A param naming no input says nothing — the analyst took that column
    back out of the list."""
    key = table_label_param(op_id)
    named = str((params or {}).get(key) or "").strip() if key else ""
    if not named:
        return None
    return next((c for c in op_inputs(op_id, input_column, params) if c.lower() == named.lower()), None)


def list_ops() -> list[dict]:
    """JSON-able registry listing for the UI — everything but the callables."""
    out = []
    for op in OPERATIONS.values():
        out.append({
            "id": op["id"],
            "label": op["label"],
            "description": op["description"],
            "params": op["params"],
            "multi_input": op["multi_input"],
            "value_type": op["value_type"],
            "derived_kind": op.get("derived_kind", "datetime"),
            "family": op["family"],
            "preview_inputs": bool(op.get("preview_inputs")),
        })
    return out


_UTC_OFFSET_PARAM = {
    "name": "utc_offset", "label": "Source UTC offset", "type": "offset",
    "required": False,
    "help": "If these timestamps are local time, the fixed offset to shift them to UTC (e.g. -05:00). Leave blank to keep them as written.",
}


# ----------------------------------------------------------- epoch family

_EPOCH_UNITS = (("s", 1), ("ms", 1_000), ("us", 1_000_000), ("ns", 1_000_000_000))


def _finite(value: Any) -> float | None:
    """A float that arithmetic can survive, or None. "inf", "-inf", "nan"
    and "1e400" all parse happily as floats and then raise from int(),
    timedelta() or round() — OverflowError or a ValueError deep inside the
    stdlib, whichever the call site happens to hit. A value that is not
    finite is not a timestamp in any of these encodings, so it is rejected
    once, here, instead of four times in four different ways."""
    try:
        f = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# A whole number short enough for int() to take without tripping Python's
# digit limit — far longer than any timestamp, far shorter than that limit.
_WHOLE_RE = re.compile(r"^[+-]?\d{1,30}$")


def _exact_int(s: str) -> int | None:
    """`s` as an int when it is written as one, else None. The integer
    encodings below are converted with integer arithmetic for these: a
    float holds ~16 significant digits, a nanosecond epoch has 19 and a
    WebKit value 17, so `v / scale` was off by up to a microsecond either
    way, and a value at the very end of the window rounded into 2101 and
    was refused."""
    return int(s) if _WHOLE_RE.match(s) else None


def _parse_unix(value: Any, params: dict, state: dict) -> str | None:
    s = str(value).strip()
    exact = _exact_int(s)
    v = exact if exact is not None else _finite(s)
    if v is None or v <= 0:
        return None
    unit = params.get("unit", "auto")
    for name, scale in _EPOCH_UNITS:
        if unit != "auto" and unit != name:
            continue
        try:
            if exact is not None:
                # Truncated to the microsecond, as FILETIME's ticks // 10 is.
                dt = _UNIX_EPOCH + timedelta(microseconds=exact * 1_000_000 // scale)
            else:
                dt = datetime.fromtimestamp(v / scale, tz=_UTC)
        except (OverflowError, OSError, ValueError):
            continue
        if not _plausible(dt):
            continue
        # Sub-second output when the resolved unit is finer than seconds, or
        # a seconds value carries an explicit fraction.
        return _fmt(dt, subsecond=(name != "s" or "." in s))
    return None


register_op({
    "id": "unix_epoch",
    "label": "Unix epoch",
    "description": "Seconds/milliseconds/microseconds/nanoseconds since 1970-01-01 UTC. Auto mode picks the one unit that lands in a plausible year (1990–2100).",
    "params": [{
        "name": "unit", "label": "Unit", "type": "select",
        "options": ["auto", "s", "ms", "us", "ns"], "default": "auto",
    }],
    "parse": _parse_unix,
})


# FILETIMEs past year 9999 overflow datetime — seen in the wild in
# timestomped/corrupt records (same guard as examples/plugins/mft_usn).
_FILETIME_MAX = int((datetime(9999, 12, 28) - _FILETIME_EPOCH).total_seconds() * 10_000_000)
_BARE_HEX_RE = re.compile(r"^[0-9A-Fa-f]+$")


def _decimal_ticks(s: str) -> bool:
    """Whether `int(s)` can read `s` as a tick count worth range-checking.

    `isdecimal`, not `isdigit`: superscripts ("²", common in pasted
    spreadsheet text) are digits but not decimal, so `isdigit` let them
    through to an int() that raises. And a length cap, because int()
    refuses a decimal string over 4,300 digits outright (CPython's
    int_max_str_digits, leading zeros included) — a value that long is
    not a timestamp. Both tick formats top out at 19 digits; the rest of
    the allowance is for zero padding."""
    return s.isdecimal() and len(s) <= 24


def _parse_filetime(value: Any, params: dict, state: dict) -> str | None:
    s = str(value).strip()
    ticks: int | None = None
    if s.lower().startswith("0x"):
        try:
            ticks = int(s, 16)
        except ValueError:
            return None
    elif _decimal_ticks(s):
        ticks = int(s)
    elif _BARE_HEX_RE.match(s) and re.search(r"[A-Fa-f]", s):
        # Bare hex only when a letter proves it's hex — an all-digit string
        # is a plausible decimal timestamp and stays decimal.
        ticks = int(s, 16)
    if ticks is None or ticks <= 0 or ticks > _FILETIME_MAX:
        return None
    dt = _FILETIME_EPOCH + timedelta(microseconds=ticks // 10)
    if not _plausible(dt):
        return None
    return _fmt(dt, subsecond=True)


register_op({
    "id": "windows_filetime",
    "label": "Windows FILETIME",
    "description": "100-nanosecond ticks since 1601-01-01 UTC ($MFT, registry, AD attributes). Accepts decimal, 0x-prefixed hex, or bare hex containing a letter.",
    "parse": _parse_filetime,
})


# Same constant as store.py's WEBKIT_EPOCH_OFFSET_US; kept local so this
# module stays importable on its own (and store.py's SQLite-ingest path
# keeps its own conversion untouched).
_WEBKIT_OFFSET_US = 11_644_473_600_000_000


def _parse_webkit(value: Any, params: dict, state: dict) -> str | None:
    s = str(value).strip()
    v = _exact_int(s)
    if v is None:
        f = _finite(s)
        if f is None:
            return None
        v = int(f)
    unix_us = v - _WEBKIT_OFFSET_US
    if unix_us <= 0:
        return None
    try:
        # Integer microseconds end to end (see _exact_int).
        dt = _UNIX_EPOCH + timedelta(microseconds=unix_us)
    except (OverflowError, OSError, ValueError):
        return None
    if not _plausible(dt):
        return None
    return _fmt(dt, subsecond=True)


register_op({
    "id": "webkit_epoch",
    "label": "WebKit/Chrome epoch",
    "description": "Microseconds since 1601-01-01 UTC — Chromium History/Cookies/Downloads timestamps.",
    "parse": _parse_webkit,
})


# ----------------------------------------------------------- text family

_SYSLOG_RE = re.compile(r"^([A-Za-z]{3})\s+(\d{1,2})\s+(\d{1,2}):(\d{2}):(\d{2})")


def _parse_syslog(value: Any, params: dict, state: dict) -> str | None:
    m = _SYSLOG_RE.match(str(value).strip())
    if not m:
        return None
    month = MONTHS.get(m.group(1).lower())
    if month is None:
        return None
    # Year rollover: syslog lines carry no year, so the analyst supplies the
    # year of the FIRST line and we advance it whenever the month decreases
    # while walking the file in rid order (Dec 31 → Jan 1; a multi-year file
    # increments once per wrap). Assumption, documented in the op
    # description: syslog files are appended chronologically — an
    # out-of-order line whose month is lower than its predecessor's gets
    # attributed to the next year. (A refinement — only increment when the
    # drop exceeds ~6 months — would tolerate small reorderings, but the
    # simple rule is predictable and matches what log2timeline does.)
    if not state:
        state["year"] = int(params["base_year"])
        state["last_month"] = None
    if state["last_month"] is not None and month < state["last_month"]:
        state["year"] += 1
    state["last_month"] = month
    try:
        dt = datetime(state["year"], month, int(m.group(2)),
                      int(m.group(3)), int(m.group(4)), int(m.group(5)))
    except ValueError:
        # e.g. Feb 29 against a non-leap resolved year — genuinely ambiguous
        # evidence, surfaced as a parse failure rather than guessed at.
        return None
    return _fmt(_shift_naive(dt, params), subsecond=False)


register_op({
    "id": "syslog_bsd",
    "label": "BSD syslog (Mmm dd hh:mm:ss)",
    "description": "Classic syslog timestamps with no year. Set the year of the first line; the year advances automatically when the file crosses Dec 31 → Jan 1 (assumes lines are appended chronologically).",
    "params": [
        {"name": "base_year", "label": "Year of first line", "type": "int",
         "required": True, "min": 1970, "max": 2100, "detect_default": "current_year"},
        _UTC_OFFSET_PARAM,
    ],
    "parse": _parse_syslog,
})


# Any number of fraction digits (truncated to microseconds): capping it
# at nine left a tenth digit unmatched, and the offset after it unread.
# The zone is read from what follows by _trailing_zone.
_ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})"
    r"(?::(\d{2})(?:[.,](\d+))?)?"
)


def _parse_iso(value: Any, params: dict, state: dict) -> str | None:
    s = str(value).strip()
    m = _ISO_RE.match(s)
    if not m:
        return None
    y, mo, d, h, mi, sec, frac = m.groups()
    try:
        dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec or 0),
                      int(frac[:6].ljust(6, "0")) if frac else 0)
    except ValueError:
        return None
    # An explicit zone → converted to UTC; "+0530", "+05:30" and "+05"
    # all allowed (_trailing_zone).
    dt = _zoned(dt, s[m.end():], params)
    if dt is None:
        return None
    return _fmt(dt, subsecond=bool(frac))


register_op({
    "id": "iso8601",
    "label": "ISO 8601",
    "description": "YYYY-MM-DDThh:mm:ss with optional fraction (. or ,) and offset. Z/UTC/±HH:MM/±HH values are converted to UTC; values without an offset are kept as written; a zone that can't be converted (EST, Europe/Paris) doesn't parse.",
    "params": [_UTC_OFFSET_PARAM],
    "parse": _parse_iso,
})


_DD_MMM_RE = re.compile(r"^(\d{1,2})[ -]([A-Za-z]{3})[ -](\d{4})[ ,]+(\d{1,2}):(\d{2}):(\d{2})(?:[.,]\d+)?")


def _parse_dd_mmm(value: Any, params: dict, state: dict) -> str | None:
    s = str(value).strip()
    m = _DD_MMM_RE.match(s)
    if not m:
        return None
    month = MONTHS.get(m.group(2).lower())
    if month is None:
        return None
    try:
        dt = datetime(int(m.group(3)), month, int(m.group(1)),
                      int(m.group(4)), int(m.group(5)), int(m.group(6)))
    except ValueError:
        return None
    dt = _zoned(dt, s[m.end():], params)
    return None if dt is None else _fmt(dt, subsecond=False)


register_op({
    "id": "dd_mmm_yyyy",
    "label": "dd Mmm yyyy hh:mm:ss",
    "description": "e.g. \"05 Jan 2024 13:22:01\" (also 5-Jan-2024). English month abbreviations. A trailing offset (+0200, GMT) is converted to UTC.",
    "params": [_UTC_OFFSET_PARAM],
    "parse": _parse_dd_mmm,
})


# Month first, as US-English writes a date out in words. The year must be
# four digits, so a year-less syslog line ("Jul 28 01:02:22") is not one.
_MMM_DD_RE = re.compile(
    r"^(" + MONTH_NAME + r")\.?\s+(\d{1,2})" + ORDINAL + r"\s*,?\s*(\d{4})[ ,]+"
    r"(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?\s*(?:" + MERIDIEM + r")?",
    re.IGNORECASE)


def _parse_mmm_dd(value: Any, params: dict, state: dict) -> str | None:
    s = str(value).strip()
    m = _MMM_DD_RE.match(s)
    if not m:
        return None
    name, d, y, h, mi, sec, frac, ampm = m.groups()
    try:
        dt = datetime(int(y), MONTHS[name[:3].lower()], int(d), hour24(int(h), ampm),
                      int(mi), int(sec or 0), int(frac[:6].ljust(6, "0")) if frac else 0)
    except ValueError:
        return None
    dt = _zoned(dt, s[m.end():], params)
    return None if dt is None else _fmt(dt, subsecond=bool(frac))


register_op({
    "id": "mmm_dd_yyyy",
    "label": "Mmm dd yyyy hh:mm:ss",
    "description": "e.g. \"Jul 28th 2026 01:02:22\" or \"July 28, 2026 1:02 PM\". English month names, abbreviated or in full; "
                   "the day may carry 1st/2nd/3rd/th. Optional AM/PM. A trailing offset (+0200, UTC) is converted to UTC.",
    "params": [_UTC_OFFSET_PARAM],
    "parse": _parse_mmm_dd,
})


_COMPACT_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})$")


def _parse_compact(value: Any, params: dict, state: dict) -> str | None:
    m = _COMPACT_RE.match(str(value).strip())
    if not m:
        return None
    try:
        dt = datetime(*(int(g) for g in m.groups()))
    except ValueError:
        return None
    if not _plausible(dt):
        return None
    return _fmt(_shift_naive(dt, params), subsecond=False)


register_op({
    "id": "compact_ymd",
    "label": "Compact YYYYMMDDhhmmss",
    "description": "14-digit run-together timestamps (e.g. 20240105132201), common in tool exports and filenames.",
    "params": [_UTC_OFFSET_PARAM],
    "parse": _parse_compact,
})


def _parse_mac(value: Any, params: dict, state: dict) -> str | None:
    s = str(value).strip()
    v = _finite(s)
    # Negative is before 2001 and still inside the plausible window back to
    # 1990 — a 1990s file or photo date in a plist or Photos store is a
    # real value, and refusing it left a NULL in a column the analyst asked
    # for. Zero stays refused: it is the unset default far more often than
    # midnight on 2001-01-01.
    if v is None or v == 0:
        return None
    try:
        dt = _MAC_EPOCH + timedelta(seconds=v)
    except OverflowError:
        return None
    if not _plausible(dt):
        return None
    return _fmt(dt, subsecond="." in s)


# Detection only: the smallest value detection will call Cocoa time,
# 2004-03-03. Mac time is the one numeric encoding whose epoch sits INSIDE
# the plausible window, so every small number parses as a moment just
# after 2001-01-01 — and in evidence a column of small numbers is a record
# number, an event id, a process id or a duration in seconds far more often
# than a Cocoa timestamp from the first three years of OS X. EvtxECmd's
# RecordNumber (1, 2, 3…) was offered as "Mac absolute (Cocoa) time — 100%
# of sampled values parse". Floored by magnitude rather than by "is it a
# whole number" because durations carry fractions.
_MAC_DETECT_FLOOR = 100_000_000


def _parse_mac_for_detect(value: Any, params: dict, state: dict) -> str | None:
    # Below the floor is a miss, and that includes every negative: a column
    # of small negative integers is a -1 sentinel far more often than 1990s
    # Cocoa time. The parser itself still reads all of these — an analyst
    # who picks the operation for such a column gets what they asked for.
    v = _finite(str(value).strip())
    if v is None or v < _MAC_DETECT_FLOOR:
        return None
    return _parse_mac(value, params, state)


register_op({
    "id": "mac_absolute",
    "label": "Mac absolute (Cocoa) time",
    "description": "Seconds since 2001-01-01 UTC (macOS/iOS plists, sqlite stores); negative for dates before 2001. Overlaps the unix-seconds range — check the preview to pick the right one.",
    "parse": _parse_mac,
    "detect": _success_rate_detect({"parse": _parse_mac_for_detect}),
})


def _parse_excel(value: Any, params: dict, state: dict) -> str | None:
    s = str(value).strip()
    v = _finite(s)
    if v is None or v <= 0:
        return None
    # Round to the nearest second: a fractional day stored as a float
    # carries ~µs-scale binary noise that would otherwise surface as
    # spurious .999999 subseconds.
    try:
        dt = _EXCEL_EPOCH + timedelta(seconds=round(v * 86400))
    except OverflowError:
        return None
    if not _plausible(dt):
        return None
    return _fmt(_shift_naive(dt, params), subsecond=False)


def _parse_excel_for_detect(value: Any, params: dict, state: dict) -> str | None:
    # Detection only, the same trap as _MAC_DETECT_FLOOR: Excel's whole
    # plausible window is 32874–73050, and a whole number in it is an
    # event record id, a process id or an ephemeral port (49152–65535 is
    # 2034–2079) far more often than a date-only serial — a spreadsheet
    # date that reaches a CSV with no time of day usually arrives as text.
    # A serial with a fraction is still a candidate, and the parser still
    # reads a whole one for an analyst who picks the operation.
    if _WHOLE_RE.match(str(value).strip()):
        return None
    return _parse_excel(value, params, state)


register_op({
    "id": "excel_serial",
    "label": "Excel serial date",
    "description": "Days since 1899-12-30, fraction of a day = time of day (spreadsheet exports).",
    "params": [_UTC_OFFSET_PARAM],
    "parse": _parse_excel,
    "detect": _success_rate_detect({"parse": _parse_excel_for_detect}),
})


def _parse_dotnet(value: Any, params: dict, state: dict) -> str | None:
    s = str(value).strip()
    if not _decimal_ticks(s):
        return None
    ticks = int(s)
    dt_max_ticks = 3155378975999999999  # DateTime.MaxValue.Ticks
    if ticks <= 0 or ticks > dt_max_ticks:
        return None
    dt = _DOTNET_EPOCH + timedelta(microseconds=ticks // 10)
    if not _plausible(dt):
        return None
    return _fmt(dt, subsecond=True)


register_op({
    "id": "dotnet_ticks",
    "label": ".NET ticks",
    "description": "100-nanosecond ticks since 0001-01-01 (DateTime.Ticks, some log frameworks). Overlaps the nanosecond-epoch range — check the preview.",
    "parse": _parse_dotnet,
})


_CLF_RE = re.compile(r"^\[?(\d{1,2})/([A-Za-z]{3})/(\d{4}):(\d{2}):(\d{2}):(\d{2})\s*([+-]\d{4})?")


def _parse_clf(value: Any, params: dict, state: dict) -> str | None:
    m = _CLF_RE.match(str(value).strip())
    if not m:
        return None
    month = MONTHS.get(m.group(2).lower())
    if month is None:
        return None
    try:
        dt = datetime(int(m.group(3)), month, int(m.group(1)),
                      int(m.group(4)), int(m.group(5)), int(m.group(6)))
    except ValueError:
        return None
    if m.group(7):
        tz = _value_offset(m.group(7))
        if tz is None:
            return None
        dt = dt.replace(tzinfo=tz)
    else:
        dt = _shift_naive(dt, params)
    return _fmt(dt, subsecond=False)


register_op({
    "id": "apache_clf",
    "label": "Apache access log",
    "description": "dd/Mmm/yyyy:hh:mm:ss +zzzz (Common Log Format, with or without the surrounding brackets). Offset-bearing values are converted to UTC.",
    "params": [_UTC_OFFSET_PARAM],
    "parse": _parse_clf,
})


# RFC 5322 §4.3's obsolete years: two digits mean 19xx from 50 up and 20xx
# below, three digits mean 1900 + n. email.utils splits two-digit years at
# 68 (the POSIX strptime rule, not the RFC's) and keeps three digits as
# written, so "Jan 55" came out 2055 — a plausible, wrong date — and
# "Jan 124" year 124. The year is widened here before it gets there.
_RFC2822_YEAR_RE = re.compile(r"^((?:[A-Za-z]{3},\s*)?\d{1,2}\s+[A-Za-z]{3,}\s+)(\d{2,3})(?=\s)")


def _widen_rfc2822_year(m: re.Match) -> str:
    y = int(m.group(2))
    y += 1900 if len(m.group(2)) == 3 or y >= 50 else 2000
    return f"{m.group(1)}{y:04d}"


# The zones RFC 2822 §3.3/§4.3 defines, as the fixed offsets it gives
# them, plus UTC (unambiguous, and what most software writes). Not
# email.utils' own table: that adds AST/ADT — Atlantic time to it, Arabia
# Standard Time (+03:00) to a Gulf mail server, and an abbreviation cannot
# say which — and, worse, drops any zone it does not know without a word,
# so "15:04:05 CET" came back as 15:04:05 in UTC, an hour off, while
# "15:04:05 EST" was converted. The RFC's single-letter military zones
# (other than Z) are not here either: §4.3 says RFC 822 defined their
# signs backwards, so "A" is +01:00 or -01:00 depending on the sender.
_RFC2822_ZONES = {
    "UT": 0, "UTC": 0, "GMT": 0, "Z": 0,
    "EST": -5, "EDT": -4, "CST": -6, "CDT": -5,
    "MST": -7, "MDT": -6, "PST": -8, "PDT": -7,
}
_RFC2822_NUMERIC_ZONE_RE = re.compile(r"[+-]\d{4}")
_RFC2822_DAYNAMES = frozenset(("mon", "tue", "wed", "thu", "fri", "sat", "sun"))


def _rfc2822_zone_token(text: str) -> str:
    """The token email.utils reads as the zone ('' when there is none).

    Mirrors the token selection in email._parseaddr._parsedate_tz, which
    is lenient about layout — `date`'s "Mon Jan  2 15:04:05 CET 2006"
    puts the zone before the year — so "whatever follows the time" is not
    the same token. Only the selection is mirrored: the date and time
    still come from the stdlib, and _parse_rfc2822 refuses a value whose
    zone this reads differently from the stdlib, so a future Python that
    changed the rules would fail values rather than misplace them."""
    data = text.split()
    if not data:
        return ""
    if data[0].endswith(",") or data[0].lower() in _RFC2822_DAYNAMES:
        del data[0]
    else:
        i = data[0].rfind(",")
        if i >= 0:
            data[0] = data[0][i + 1:]
    if len(data) == 3:
        parts = data[0].split("-")
        if len(parts) == 3:
            data = parts + data[1:]
    if len(data) == 4:
        s = data[3]
        i = s.find("+")
        if i == -1:
            i = s.find("-")
        if i > 0:
            data[3:] = [s[:i], s[i:]]
        else:
            data.append("")
    if len(data) < 5:
        return ""
    _dd, _mm, yy, tm, tz = data[:5]
    if yy.find(":") > 0:
        yy = tm
    if yy.endswith(","):
        yy = yy[:-1]
    if yy and not yy[0].isdigit():
        tz = yy
    return tz


def _rfc2822_offset(zone: str) -> timedelta | None:
    """The offset a non-empty RFC 2822 zone token stands for, or None
    when it is not one the RFC defines — which the caller turns into a
    parse failure, never into the wall-clock time read as UTC.

    "-0000" is the RFC's own spelling for "this time IS in UT, and the
    sender's local zone is unknown" (RFC 5322 §3.3) — so it is UTC, and
    the analyst's `utc_offset` (which is for values that carry no zone at
    all) must not shift it. email.utils returns it as a naive datetime,
    exactly like a value with no zone, which is why it is named here."""
    z = zone.upper()
    if z in _RFC2822_ZONES:
        return timedelta(hours=_RFC2822_ZONES[z])
    if z == "-0000":
        return timedelta(0)
    if _RFC2822_NUMERIC_ZONE_RE.fullmatch(z):
        tz = _value_offset(z)   # ±14:00 and 59 minutes at most, as everywhere else
        return tz.utcoffset(None) if tz is not None else None
    return None


def _parse_rfc2822(value: Any, params: dict, state: dict) -> str | None:
    try:
        text = _RFC2822_YEAR_RE.sub(_widen_rfc2822_year, str(value).strip(), count=1)
        dt = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if dt is None or not _plausible(dt):
        return None
    zone = _rfc2822_zone_token(text)
    if not zone:
        # No zone at all: local time as written, or the analyst's offset.
        # (A stdlib that saw one where the mirror saw none is refused.)
        return _fmt(_shift_naive(dt, params), subsecond=False) if dt.tzinfo is None else None
    off = _rfc2822_offset(zone)
    if off is None:
        return None
    if (dt.tzinfo is None) != (zone == "-0000") or (dt.tzinfo is not None and dt.utcoffset() != off):
        return None   # the stdlib read this zone differently from the mirror above
    return _fmt(dt.replace(tzinfo=timezone(off)), subsecond=False)


register_op({
    "id": "rfc2822",
    "label": "RFC 2822 (email date)",
    "description": "Mon, 02 Jan 2006 15:04:05 -0700 (email headers, HTTP dates). Offset-bearing values are converted to UTC; "
                   "a zone abbreviation RFC 2822 does not define (CET, IST, …) is a parse failure, not a guess.",
    "params": [_UTC_OFFSET_PARAM],
    "parse": _parse_rfc2822,
})


_US_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})[ ,]+(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,]\d+)?)?"
                    r"\s*(?:" + MERIDIEM + r")?")


def _parse_us(value: Any, params: dict, state: dict) -> str | None:
    s = str(value).strip()
    m = _US_RE.match(s)
    if not m:
        return None
    mo, d, y, h, mi, sec, ampm = m.groups()
    # Same 12-hour rules as store.py's _ts_normalize US branch.
    hh = hour24(int(h), ampm)
    try:
        dt = datetime(int(y), int(mo), int(d), hh, int(mi), int(sec or 0))
    except ValueError:
        return None
    dt = _zoned(dt, s[m.end():], params)
    return None if dt is None else _fmt(dt, subsecond=False)


register_op({
    "id": "us_datetime",
    "label": "US MM/DD/YYYY hh:mm:ss",
    "description": "US-style dates with optional AM/PM (Timeline Explorer / EZTools exports). A trailing offset (-0500, UTC) is converted to UTC.",
    "params": [_UTC_OFFSET_PARAM],
    "parse": _parse_us,
})


# DMY_DATE, then the time: seconds, a fraction and AM/PM optional, after
# any separator DATE_TIME_SEP allows. A zone after it is _zoned's.
_DMY_RE = re.compile(r"^" + DMY_DATE + DATE_TIME_SEP
                     + r"(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?\s*(?:" + MERIDIEM + r")?")


def _parse_dmy(value: Any, params: dict, state: dict) -> str | None:
    s = str(value).strip()
    m = _DMY_RE.match(s)
    if not m:
        return None
    d, mo, y, h, mi, sec, frac, ampm = m.groups()
    try:
        dt = datetime(int(y), int(mo), int(d), hour24(int(h), ampm), int(mi), int(sec or 0),
                      int(frac[:6].ljust(6, "0")) if frac else 0)
    except ValueError:
        # 31-04-2026: a day the month does not have.
        return None
    dt = _zoned(dt, s[m.end():], params)
    return None if dt is None else _fmt(dt, subsecond=bool(frac))


register_op({
    "id": "dmy_datetime",
    "label": "dd-mm-yyyy hh:mm:ss",
    "description": "Day-first dates with dashes, e.g. \"23-06-2026 13:05:01\" (also 5-1-2026 1:05 PM). Seconds, "
                   "a fraction and AM/PM are optional. A trailing offset (+0200, UTC) is converted to UTC.",
    "params": [_UTC_OFFSET_PARAM],
    "parse": _parse_dmy,
})


# ------------------------------------------- a datetime column's value, canonical
#
# What a value of a DATETIME column says, written the way every derived
# datetime column holds one. An imported column is typed datetime when its
# values are in any of four families (store.py's DATE_RE): ISO, US
# month-first with slashes, day-first with dashes and month names, each in
# its own writing. The grid reads all four (tsformat.js's parseTimestamp)
# and shows them in one format, and sort and the timeframe filter compare
# them through TS_NORMALIZE, so two such columns look and behave alike
# however each was stored. A derived column is different: every reader of
# one takes its values as canonical, so a coalesce of two datetime columns
# has to write them canonical to be one (combine.py).
#
# The four families as the grid reads them, a fraction captured too and
# kept as written (EvtxECmd writes seven digits): the separator between
# date and time is DATE_TIME_SEP, the hour may be one digit, and the
# seconds and the time itself are optional, midnight when there is none.
_FRACTION = r"(?:[.,](\d+))?"
_CLOCK = r"(\d{1,2}):(\d{2})(?::(\d{2})" + _FRACTION + r")?"
_COLUMN_ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:" + DATE_TIME_SEP + _CLOCK + r")?")
_COLUMN_US_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?:" + DATE_TIME_SEP + _CLOCK
                           + r"\s*(?:" + MERIDIEM + r")?)?")
_COLUMN_DMY_RE = re.compile(r"^" + DMY_DATE + r"(?:" + DATE_TIME_SEP + _CLOCK
                            + r"\s*(?:" + MERIDIEM + r")?)?")
_COLUMN_MONTH_RE = re.compile(
    r"^(?:(" + MONTH_NAME + r")\s+(\d{1,2})" + ORDINAL + r"|(\d{1,2})" + ORDINAL + r"\s+(" + MONTH_NAME + r"))"
    r"\s*,?\s*(\d{4})(?:" + DATE_TIME_SEP + _CLOCK + r"\s*(?:" + MERIDIEM + r")?)?",
    re.IGNORECASE)


def _column_parts(s: str) -> tuple[tuple, str, int] | None:
    """((y, mo, d, h, mi, sec, meridiem), fraction digits, end) for a value
    in one of the four families, tried in parseTimestamp's order; None for
    anything else."""
    m = _COLUMN_ISO_RE.match(s)
    if m:
        y, mo, d, h, mi, sec, frac = m.groups()
        return (y, mo, d, h, mi, sec, None), frac or "", m.end()
    m = _COLUMN_US_RE.match(s)
    if m:
        mo, d, y, h, mi, sec, frac, ampm = m.groups()
        return (y, mo, d, h, mi, sec, ampm), frac or "", m.end()
    m = _COLUMN_DMY_RE.match(s)
    if m:
        d, mo, y, h, mi, sec, frac, ampm = m.groups()
        return (y, mo, d, h, mi, sec, ampm), frac or "", m.end()
    m = _COLUMN_MONTH_RE.match(s)
    if m:
        name1, d1, d2, name2, y, h, mi, sec, frac, ampm = m.groups()
        mo = MONTHS[(name1 or name2)[:3].lower()]
        return (y, mo, d1 or d2, h, mi, sec, ampm), frac or "", m.end()
    return None


def canonical_timestamp(value: Any) -> str | None:
    """A datetime column's value as "YYYY-MM-DD HH:MM:SS", then ".digits"
    when it had a fraction (as written: neither padded nor cut), or None
    when it is not a time the grid would show as one.

    The date and time are the ones the grid shows for the value in any
    timestamp format. A zone after it is applied as the datetime ops apply
    one (_trailing_zone): Z, UTC, GMT and an offset such as +02:00 are
    converted to UTC, and one that can't be (EST, Europe/Paris) makes the
    value one this does not read, since keeping the wall-clock time would
    put it hours off among the others. Whole minutes, so the fraction is
    the same in UTC. A date the calendar does not have (2024-02-30) is not
    read either: SQLite's date functions, which the histogram and the
    Timeline use, would answer NULL for it."""
    if value is None:
        return None
    s = str(value).strip()
    got = _column_parts(s)
    if got is None:
        return None
    (y, mo, d, h, mi, sec, ampm), frac, end = got
    try:
        dt = datetime(int(y), int(mo), int(d), hour24(int(h or 0), ampm), int(mi or 0), int(sec or 0))
    except ValueError:
        return None
    named, off = _trailing_zone(s[end:])
    if named:
        if off is None:
            return None
        try:
            dt -= off
        except OverflowError:
            return None
    out = (f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d} "
           f"{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}")
    return f"{out}.{frac}" if frac else out


# ----------------------------------------------------------- duration delta

_LENIENT_ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})(?:" + DATE_TIME_SEP + r"(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,9}))?)?)?"
)


def parse_datetime_lenient(value: Any) -> datetime | None:
    """A naive datetime from the numeric shapes the app treats as a
    datetime — the canonical/ISO one (which every derived datetime column
    holds), the US one, or the day-first dashed one — for computing
    deltas. Offsets are deliberately not handled here: delta inputs should
    be datetime-typed columns, which are canonical or were typed at ingest
    by the same regexes."""
    if value is None:
        return None
    s = str(value).strip()
    m = _LENIENT_ISO_RE.match(s)
    if m:
        y, mo, d, h, mi, sec, frac = m.groups()
        try:
            return datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(sec or 0),
                            int((frac or "")[:6].ljust(6, "0")) if frac else 0)
        except ValueError:
            return None
    m = _US_RE.match(s)
    if m:
        mo, d, y, h, mi, sec, ampm = m.groups()
        hh = hour24(int(h), ampm)
        try:
            return datetime(int(y), int(mo), int(d), hh, int(mi), int(sec or 0))
        except ValueError:
            return None
    m = _DMY_RE.match(s)
    if m:
        d, mo, y, h, mi, sec, frac, ampm = m.groups()
        try:
            return datetime(int(y), int(mo), int(d), hour24(int(h), ampm), int(mi), int(sec or 0),
                            int(frac[:6].ljust(6, "0")) if frac else 0)
        except ValueError:
            return None
    return None


def _parse_delta_pair(end_raw: Any, start_raw: Any, params: dict) -> str | None:
    end = parse_datetime_lenient(end_raw)
    start = parse_datetime_lenient(start_raw)
    if end is None or start is None:
        return None
    return f"{(end - start).total_seconds():.6f}"


register_op({
    "id": "duration_delta",
    "label": "Duration between two columns",
    "description": "Time difference (this column minus another datetime column), stored as seconds. Negative when this column is earlier.",
    "params": [{
        "name": "other_column", "label": "Subtract column", "type": "column", "required": True,
        "help": "The start time; the derived value is this column's time minus that column's.",
    }],
    "value_type": "number",
    "derived_kind": "duration",
    "hidden_from_detect": True,
    "parse": None,
    "parse_pair": _parse_delta_pair,
})


# ------------------------------------------- a date and a time in two columns
#
# Plenty of logs keep them apart (Windows DHCP server and
# WindowsUpdate.log, SQL Agent's run_date/run_time, most spreadsheets), and
# neither half is a timestamp. Joining the two as text and parsing the
# result with the formats above is not enough: a spreadsheet's date column
# arrives as "2024-01-05 00:00:00" and its time column as "1899-12-30
# 13:22:01", so the joined text starts with a complete timestamp that reads
# as midnight, and ISO dates beside "01:22:01 PM" read as one in the
# morning. So each half is read for what it is, and a value that is not
# clearly that half is not read at all.
#
# The two shapes never overlap: a time of day has a colon or is five or six
# bare digits, a date has neither (a midnight after it is dropped). That is
# what lets the op take its columns in either order.

DATE_ORDERS = ["auto", "month first", "day first"]

# Longer than any date or time of day; a cell past it is something else.
_HALF_MAX = 64

_DATE_YEAR_FIRST_RE = re.compile(r"^(\d{4})([-/.])(\d{1,2})\2(\d{1,2})$")
_DATE_COMPACT_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_DATE_NUMERIC_RE = re.compile(r"^(\d{1,2})([-/.])(\d{1,2})\2(\d{4}|\d{2})$")
_DATE_NAMED_RE = re.compile(
    r"^(?:" + WEEKDAY_NAME + r"\.?,?\s+)?"
    r"(?:(\d{1,2})" + ORDINAL + r"[\s\-/.]*(" + MONTH_NAME + r")\.?[\s\-/,.]*"
    r"|(" + MONTH_NAME + r")\.?[\s\-/.]*(\d{1,2})" + ORDINAL + r"[\s\-/,.]+)"
    r"(\d{4}|\d{2})$", re.IGNORECASE)
# The midnight a date-only column picks up on its way through a
# spreadsheet, a database or .NET. "12:00:00" alone is noon, so the
# 12-hour spelling needs its AM.
_MIDNIGHT_RE = re.compile(
    DATE_TIME_SEP + r"(?:0?0:00(?::00(?:[.,]0+)?)?|12:00(?::00(?:[.,]0+)?)?\s*[Aa]\.?[Mm]\.?)"
    r"\s*(?:Z|UTC|GMT|[+-]00:?00)?$")
# The date a time-only column picks up the same way: Excel's and Access's
# day zero, SQL Server's, Unix's and .NET's.
_NO_DATE = frozenset(((1899, 12, 30), (1899, 12, 31), (1900, 1, 0), (1900, 1, 1), (1970, 1, 1), (1, 1, 1)))
# ":123" after the seconds is a fraction too (WindowsUpdate.log).
_CLOCK_RE = re.compile(r"(?<![\d:.])(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d+)|:(\d{3}))?)?(?![:\d])"
                       r"\s*(?:" + MERIDIEM + r")?")
_CLOCK_COMPACT_RE = re.compile(r"^\d{5,6}$")


def _full_year(text: str) -> int:
    """Two digits widened as _parse_rfc2822 and a custom pattern's yy
    widen them: 50-99 are 19xx, 00-49 are 20xx."""
    y = int(text)
    return y if len(text) == 4 else y + (1900 if y >= 50 else 2000)


def read_date(text: str, order: str = "auto") -> tuple[int, int, int] | None:
    """(year, month, day) of a value that is a date and nothing else, or
    None. Not checked against the calendar: the caller's datetime() does
    that.

    `order` settles a date written all in numbers with the year last. On
    "auto" it is what the rest of Winnow reads: slashes month first,
    dashes day first (DMY_DATE), and dots day first, which is how
    everywhere that writes them does. Two-digit years with dashes are not
    read on "auto": "24-01-05" is as likely the 5th of January 2024 as the
    24th of January 2005."""
    s = text.strip()
    return _read_date(s, order) if s and len(s) <= _HALF_MAX else None


@functools.lru_cache(maxsize=4096)
def _read_date(s: str, order: str) -> tuple[int, int, int] | None:
    # Cached: a log's date column says the same day for thousands of rows.
    # Behind read_date's length check, so no huge cell is kept as a key.
    s = _MIDNIGHT_RE.sub("", s)
    m = _DATE_YEAR_FIRST_RE.match(s)
    if m:
        return int(m.group(1)), int(m.group(3)), int(m.group(4))
    m = _DATE_COMPACT_RE.match(s)
    if m:
        y, mo, d = (int(g) for g in m.groups())
        # Bare digits are held to the numeric formats' window.
        return (y, mo, d) if PLAUSIBLE_MIN_YEAR <= y <= PLAUSIBLE_MAX_YEAR else None
    m = _DATE_NUMERIC_RE.match(s)
    if m:
        a, sep, b, year = m.groups()
        if order == "auto":
            if sep == "-" and len(year) == 2:
                return None
            month_first = sep == "/"
        else:
            month_first = order == "month first"
        mo, d = (a, b) if month_first else (b, a)
        return _full_year(year), int(mo), int(d)
    m = _DATE_NAMED_RE.match(s)
    if m:
        d1, name1, name2, d2, year = m.groups()
        return _full_year(year), MONTHS[(name1 or name2)[:3].lower()], int(d1 or d2)
    return None


def read_clock(text: str, order: str = "auto") -> tuple[tuple[int, int, int, int], bool, str] | None:
    """((hour, minute, second, microsecond), whether it had a fraction,
    the zone written after it) of a value that is a time of day and
    nothing else, or None.

    Five or six bare digits are HHMMSS (SQL Agent's run_time is an
    integer, so 09:22:01 is 92201). Four are not read: "1322" is 13:22 in
    one tool's output and 00:13:22 in another's. Text after the time that
    is not a zone means the value is more than a time of day."""
    s = text.strip()
    if not s or len(s) > _HALF_MAX:
        return None
    if _CLOCK_COMPACT_RE.match(s):
        s = s.zfill(6)
        return (int(s[:2]), int(s[2:4]), int(s[4:]), 0), False, ""
    m = _CLOCK_RE.search(s)
    if not m:
        return None
    before = re.sub(r"[\s,@Tt]+$", "", s[:m.start()])
    if before and read_date(before, order) not in _NO_DATE:
        return None
    rest = s[m.end():].strip()
    if rest and not _trailing_zone(rest)[0]:
        return None
    h, mi, sec, frac, millis, ampm = m.groups()
    frac = frac or millis
    return ((hour24(int(h), ampm), int(mi), int(sec or 0), int(frac[:6].ljust(6, "0")) if frac else 0),
            bool(frac), rest)


def _parse_date_time(first: Any, second: Any, params: dict) -> str | None:
    if first is None or second is None:
        return None
    a, b = str(first), str(second)
    order = params.get("date_order") or "auto"
    for date_text, clock_text in ((a, b), (b, a)):
        date = read_date(date_text, order)
        clock = read_clock(clock_text, order) if date else None
        if clock is None:
            continue
        (h, mi, sec, micro), fraction, zone = clock
        try:
            dt = datetime(*date, h, mi, sec, micro)
        except ValueError:
            return None   # 31 April, or 25 for a month: the other order's date
        return _fmt(_zoned(dt, zone, params), subsecond=fraction)
    return None


register_op({
    "id": "date_time",
    "label": "Date and time columns",
    "description": "One timestamp from two columns, the date in one and the time of day in the other. "
                   "Either can be the column above.",
    "params": [
        {"name": "other_column", "label": "Combine with", "type": "column", "required": True, "pair": True,
         "help": "The column holding the other half."},
        {"name": "date_order", "label": "Date order", "type": "select", "options": DATE_ORDERS, "default": "auto",
         "help": "For dates all in numbers. auto reads slashes month first, dashes and dots day first."},
        _UTC_OFFSET_PARAM,
    ],
    "value_type": "datetime",
    "derived_kind": "datetime",
    # Listed under Combine as an entry of its own, not among Parse a
    # timestamp's formats, which each read one column.
    "family": "combine",
    "hidden_from_detect": True,
    "preview_inputs": True,
    "parse": None,
    "parse_pair": _parse_date_time,
})


def _is_calendar_date(date: tuple[int, int, int] | None) -> bool:
    if date is None:
        return False
    try:
        datetime(*date)
    except ValueError:
        return False
    return True


# How many of a column's sampled values have to be one half for the column
# to be offered as that half.
HALF_MIN_RATE = 0.9


def timestamp_half(values: Iterable, name: str = "") -> str | None:
    """Which half of a timestamp a column holds: "date" when nearly all
    its values are dates with no time of day, "time" when they are times
    of day with no date, else None. For offering the date_time op.

    A column of five or six bare digits only counts as times when its name
    says time: 100000 to 100059 are all valid HHMMSS, and are a record
    number."""
    vals = [str(v) for v in values if v is not None and str(v).strip()]
    digits_ok = "time" in name.lower()

    def is_date(v: str) -> bool:
        return any(_is_calendar_date(read_date(v, o)) for o in DATE_ORDERS)

    def is_clock(v: str) -> bool:
        clock = read_clock(v) if digits_ok or ":" in v else None
        return clock is not None and clock[0][0] < 24 and clock[0][1] < 60 and clock[0][2] < 60

    def mostly(test: Callable) -> bool:
        # Stops as soon as too many have missed: this is asked of every
        # column of every import, and most are neither.
        spare = len(vals) - math.ceil(len(vals) * HALF_MIN_RATE)
        for v in vals:
            if not test(v):
                spare -= 1
                if spare < 0:
                    return False
        return bool(vals)

    return "date" if mostly(is_date) else "time" if mostly(is_clock) else None


def guess_date_order(values: Iterable) -> str:
    """The date_order that reads the most of these dates, "auto" on a tie:
    25/12/2024 anywhere in the sample settles a column of slashed dates as
    day first."""
    vals = [str(v) for v in values if v is not None and str(v).strip()]
    return max(DATE_ORDERS, key=lambda o: sum(1 for v in vals if _is_calendar_date(read_date(v, o))))


# ----------------------------------------------------------- custom patterns
#
# The analyst's own layout, for timestamps none of the formats above read.
# Written the way Timeline Explorer and the EZ Tools take one
# (`dd-MM-yyyy HH:mm:ss`, .NET's letters), or as strftime (`%d-%m-%Y
# %H:%M:%S`) when it holds a %-directive. Both compile to the same list of
# parts and from that to one anchored regex — the shape every built-in
# text format already has, so a value the pattern does not read is NULL
# and counted with the failures, never a guess.
#
# The letters are read the way people write them, not only the way .NET
# does. "dd-mm-yyyy hh:mm:ss" is how a vendor's manual or a ticket
# describes a timestamp, and to .NET that is day-MINUTE-year on a 12-hour
# clock, with no month at all. So: an m-run is a minute when an hour comes
# right before it or a second right after it (`HH:mm`, `mm:ss`, `HHmmss`)
# and a month anywhere else, whatever its case; an hour is read 0–23 and
# made 12-hour only by an AM/PM the pattern reads (`tt`), so `hh` and `HH`
# are the same; and y, d and s may be upper case (`YYYY-MM-DD`, how
# Winnow's own display formats are labelled).
#
# Not on the registry's detection path (hidden_from_detect): with no
# pattern it reads nothing. The patterns an analyst saved
# (workspace.TimestampFormats) are what detection tries, through
# detect(samples, custom_formats).

PATTERN_MAX_LEN = 200


class PatternError(ValueError):
    """A pattern that does not compile; the message is for the analyst."""


# A zone where the pattern puts one: Z, UTC, GMT, UT, or an offset
# (+05:00, +0500, +05, GMT+2, with U+2212 as a minus).
_PATTERN_ZONE = r"(?:(?:UTC|GMT|UT)?[+\-−]\d{1,2}(?::?\d{2})?|Z|UTC|GMT|UT)(?![A-Za-z])"
_PATTERN_OFFSET_RE = re.compile(r"^(?:UTC|GMT|UT)?([+\-])(\d{1,2})(?::?(\d{2}))?$")

# A date-only pattern over "14-03-2026 13:22:01" would read every value
# as midnight — the silent wrong answer docs/notes/derived.md warns about
# for the ingest readers. A time of day after a date-only match is a
# value that does not parse, so the preview says "can't parse" and the
# analyst adds the time to the pattern.
_TIME_FOLLOWS_RE = re.compile(r"^" + DATE_TIME_SEP + r"\d{1,2}[:.]\d{2}")
# Likewise an AM/PM the pattern does not read: "1:22:01 PM" through
# `HH:mm:ss` would be 01:22, twelve hours early.
_MERIDIEM_FOLLOWS_RE = re.compile(r"^\s*" + MERIDIEM)

_NUMERIC_KINDS = frozenset(("year4", "year2", "month", "day", "hour", "minute", "second", "fraction"))
# Fields that may appear once: the kind, or the group two kinds share.
_FIELD_GROUP = {"year4": "year", "year2": "year", "month_name": "month"}
_FIELD_WORD = {
    "year": "year", "month": "month", "day": "day", "weekday": "weekday", "hour": "hour",
    "minute": "minute", "second": "second", "fraction": "fraction of a second",
    "meridiem": "AM/PM", "zone": "time zone",
}

# The one moment examples are written for: the day above 12 so a
# day-first pattern can't be mistaken for a month-first one, an afternoon
# hour so a 24-hour clock shows as one, and minute, second and month all
# different. A Saturday.
_EXAMPLE = datetime(2026, 3, 14, 13, 22, 1, 482391)

# strftime directives, each one part or (%T, %F, …) a run of them. %j
# and %s are not here: neither is a layout of a calendar date.
_STRFTIME = {
    "Y": [("year4", 4)], "G": [("year4", 4)], "y": [("year2", 2)],
    "m": [("month", 2)], "b": [("month_name", 3)], "h": [("month_name", 3)], "B": [("month_name", 4)],
    "d": [("day", 2)], "e": [("day", 1)], "a": [("weekday", 3)], "A": [("weekday", 4)],
    "H": [("hour", 2)], "I": [("hour", 2)], "k": [("hour", 1)], "l": [("hour", 1)],
    "M": [("minute", 2)], "S": [("second", 2)], "f": [("fraction", 6)],
    "p": [("meridiem", 2)], "P": [("meridiem", 2)], "z": [("zone", 3)], "Z": [("zone", 3)],
    "T": [("hour", 2), ":", ("minute", 2), ":", ("second", 2)],
    "R": [("hour", 2), ":", ("minute", 2)],
    "F": [("year4", 4), "-", ("month", 2), "-", ("day", 2)],
    "D": [("month", 2), "/", ("day", 2), "/", ("year2", 2)],
}
_STRFTIME_RE = re.compile(r"%[-#_0^]?[A-Za-z%]")


class CompiledPattern:
    """A pattern as the parts a value is read as, in order — ("lit",
    text), ("ws",), ("field", kind, letters, letter) — and the regex they
    make. `kinds` is the set of fields it reads."""

    __slots__ = ("pattern", "parts", "kinds", "regex")

    def __init__(self, pattern: str, parts: list):
        self.pattern = pattern
        self.parts = parts
        self.kinds = {p[1] for p in parts if p[0] == "field"}
        self.regex = re.compile(_pattern_regex(parts), re.IGNORECASE)

    def example(self) -> str:
        """A value this pattern reads, written for _EXAMPLE — so the
        analyst can see "dd-mm-yyyy" means the 14th of March, not the 3rd
        of something."""
        twelve = "meridiem" in self.kinds
        out = []
        for p in self.parts:
            if p[0] == "lit":
                out.append(p[1])
            elif p[0] == "ws":
                out.append(" ")
            else:
                out.append(_example_field(p[1], p[2], twelve, p[3]))
        return "".join(out)


def _example_field(kind: str, letters: int, twelve: bool, letter: str = "") -> str:
    e = _EXAMPLE
    if kind == "year4":
        return f"{e.year:04d}"
    if kind == "year2":
        return f"{e.year % 100:02d}"
    if kind == "month_name":
        return "March" if letters >= 4 else "Mar"
    if kind == "weekday":
        return "Saturday" if letters >= 4 else "Sat"
    if kind == "fraction":
        return f"{e.microsecond:06d}000"[:letters]
    if kind == "meridiem":
        return "PM"
    if kind == "zone":
        return "Z" if letter in ("Z", "K") and letters == 1 else "+00:00"
    n = {"month": e.month, "day": e.day, "minute": e.minute, "second": e.second,
         "hour": (e.hour % 12 or 12) if twelve else e.hour}[kind]
    return f"{n:02d}" if letters >= 2 else str(n)


def _token_kind(c: str, run: int) -> str | None:
    """What a run of one letter stands for in the .NET-letter syntax;
    "m?" until _settle_minutes knows its neighbours, "lit" for a T."""
    if c in "yY":
        return "year2" if run <= 2 else ("year4" if run <= 4 else None)
    if c in "Mm":
        return "m?" if run <= 2 else ("month_name" if run <= 4 else None)
    if c == "d":
        return "day" if run <= 2 else ("weekday" if run <= 4 else None)
    if c == "D":
        return "day" if run <= 2 else None
    if c in "Hh":
        return "hour" if run <= 2 else None
    if c in "sS":
        return "second" if run <= 2 else ("fraction" if run <= 9 else None)
    if c in "fF":
        return "fraction" if run <= 9 else None
    if c == "t":
        return "meridiem" if run <= 2 else None
    if c == "T":
        return "lit" if run == 1 else ("meridiem" if run == 2 else None)
    if c in "aA":
        return "meridiem" if run == 1 else None
    if c in "zZX":
        return "zone" if run <= 3 else None
    if c == "K":
        return "zone" if run == 1 else None
    return None


def _word_around(text: str, i: int) -> str:
    a = b = i
    while a > 0 and text[a - 1].isalpha():
        a -= 1
    while b < len(text) and text[b].isalpha():
        b += 1
    return text[a:b]


def _read_letter_pattern(pattern: str) -> list:
    parts: list = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c in "'\"":
            j = pattern.find(c, i + 1)
            if j == -1:
                raise PatternError(f"The {c} at position {i + 1} is never closed. Text in quotes needs a closing {c}.")
            parts.append(("lit", pattern[i + 1:j] or c))   # '' is a quote mark itself, as in .NET
            i = j + 1
        elif c == "\\":
            if i + 1 >= n:
                raise PatternError("A pattern can't end with a backslash.")
            parts.append(("lit", pattern[i + 1]))
            i += 2
        elif c.isspace():
            while i < n and pattern[i].isspace():
                i += 1
            parts.append(("ws",))
        elif c.isascii() and c.isalpha():
            j = i
            while j < n and pattern[j] == c:
                j += 1
            kind = _token_kind(c, j - i)
            if kind is None:
                word = _word_around(pattern, i)
                if len(word) > j - i:
                    raise PatternError(f"“{word}” isn't part of a date or time. "
                                       f"Put text the values carry in quotes, like '{word}'.")
                raise PatternError(f"“{pattern[i:j]}” isn't part of a date or time.")
            parts.append(("lit", "T") if kind == "lit" else ("field", kind, j - i, c))
            i = j
        else:
            parts.append(("lit", c))
            i += 1
    return _settle_minutes(parts)


def _settle_minutes(parts: list) -> list:
    """Each m-run a minute or a month, by what is beside it: a minute when
    the nearest field before it is an hour or the nearest after it is a
    second, with only punctuation between (`HH:mm`, `HH.mm`, `mm:ss`,
    `HHmm`); a month otherwise. When that leaves two months and no
    minute, the lower-case one is the minute, as .NET would read
    `yyyy-MM-dd HH mm`."""
    def near(k: int, step: int) -> str | None:
        j = k + step
        while 0 <= j < len(parts):
            if parts[j][0] == "field":
                return parts[j][1]
            if parts[j][0] == "ws":
                return None
            j += step
        return None

    out = list(parts)
    runs = [k for k, p in enumerate(parts) if p[0] == "field" and p[1] == "m?"]
    for k in runs:
        minute = near(k, -1) == "hour" or near(k, +1) == "second"
        out[k] = ("field", "minute" if minute else "month", parts[k][2], parts[k][3])
    months = [k for k in runs if out[k][1] == "month"]
    if len(months) == 2 and not any(out[k][1] == "minute" for k in runs):
        lower = [k for k in months if parts[k][3] == "m"]
        if len(lower) == 1:
            out[lower[0]] = ("field", "minute", parts[lower[0]][2], "m")
    return out


def _read_strftime_pattern(pattern: str) -> list:
    parts: list = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "%":
            j = i + 1
            if j < n and pattern[j] in "-#_0^":   # glibc/Windows padding flags; reading is lenient anyway
                j += 1
            if j >= n:
                raise PatternError("A pattern can't end with %.")
            d = pattern[j]
            if d == "%":
                parts.append(("lit", "%"))
            elif d in "nt":
                parts.append(("ws",))
            elif d in _STRFTIME:
                for item in _STRFTIME[d]:
                    parts.append(("lit", item) if isinstance(item, str) else ("field", item[0], item[1], "%"))
            else:
                raise PatternError(f"%{d} isn't one Winnow reads. It reads %Y %y %m %b %B %d %e %a %A "
                                   f"%H %I %M %S %f %p %z %Z %T %R %F %D and %%.")
            i = j + 1
        elif c.isspace():
            while i < n and pattern[i].isspace():
                i += 1
            parts.append(("ws",))
        else:
            parts.append(("lit", c))
            i += 1
    return parts


def _check_parts(parts: list) -> None:
    seen: set[str] = set()
    for p in parts:
        if p[0] != "field":
            continue
        group = _FIELD_GROUP.get(p[1], p[1])
        if group in seen:
            if group == "month":
                raise PatternError("This pattern has two months. mm right after an hour (HH:mm) or "
                                   "right before a second (mm:ss) is minutes; anywhere else it is a month.")
            raise PatternError(f"This pattern has the {_FIELD_WORD[group]} twice.")
        seen.add(group)
    missing = [w for w in ("year", "month", "day") if w not in seen]
    if missing:
        listed = missing[0] if len(missing) == 1 else ", ".join(missing[:-1]) + " or " + missing[-1]
        raise PatternError("A pattern needs a year (yyyy), a month (MM or MMM) and a day (dd). "
                           f"This one has no {listed}.")
    for part, needs, how in (("minute", "an hour", "HH:mm"), ("second", "a minute", "mm:ss"),
                             ("fraction", "a second", "ss.fff"), ("meridiem", "an hour", "hh:mm tt")):
        if part in seen and needs.split()[1] not in seen:
            what = "AM/PM" if part == "meridiem" else f"A {_FIELD_WORD[part]}"
            raise PatternError(f"{what} needs {needs} with it ({how}).")


def _pattern_regex(parts: list) -> str:
    n = len(parts)

    def numeric(j: int) -> bool:
        return 0 <= j < n and parts[j][0] == "field" and parts[j][1] in _NUMERIC_KINDS

    def fraction_at(j: int) -> bool:
        return 0 <= j < n and parts[j][0] == "field" and parts[j][1] == "fraction"

    out = []
    for k, p in enumerate(parts):
        if p[0] == "lit":
            # A . or , before the fraction is the fraction's own, and goes
            # with it: either may be written, and both may be missing.
            if p[1] in (".", ",") and fraction_at(k + 1):
                continue
            out.append(re.escape(p[1]))
        elif p[0] == "ws":
            # An AM/PM or a zone may sit against the time or apart from it.
            nxt = parts[k + 1] if k + 1 < n else None
            out.append(r"\s*" if nxt and nxt[0] == "field" and nxt[1] in ("meridiem", "zone") else r"\s+")
        else:
            kind, letters = p[1], p[2]
            # A number run up against another (yyyyMMdd, HHmmss) has to be
            # its full width, or "2026314" could be March 14 or Dec 3...
            tight = numeric(k - 1) or numeric(k + 1)
            if kind == "year4":
                out.append(r"(?P<year>\d{4})")
            elif kind == "year2":
                out.append(r"(?P<year2>\d{2})")
            elif kind in ("month", "day", "hour", "minute", "second"):
                out.append(rf"(?P<{kind}>\d{{2}})" if tight else rf"(?P<{kind}>\d{{1,2}})")
            elif kind == "month_name":
                out.append(r"(?P<month_name>" + MONTH_NAME + r")\.?")
            elif kind == "weekday":
                out.append(WEEKDAY_NAME + r"\.?")
            elif kind == "fraction":
                digits = rf"\d{{{letters}}}" if numeric(k + 1) else r"\d+"
                sep = k > 0 and parts[k - 1][0] == "lit" and parts[k - 1][1] in (".", ",")
                out.append(rf"(?:[.,](?P<fraction>{digits}))?" if sep else rf"(?P<fraction>{digits})")
            elif kind == "meridiem":
                out.append(r"(?P<meridiem>[AaPp])\.?[Mm]\.?(?![A-Za-z])")
            elif kind == "zone":
                out.append(r"(?P<zone>" + _PATTERN_ZONE + r")")
    # The pattern has to account for every digit of the time it reads: a
    # value that goes on with ":01" or ".5" is not this layout, and reading
    # it as if it were would drop the seconds or the fraction unseen.
    return "".join(out) + r"(?![:.,]?\d)"


@functools.lru_cache(maxsize=256)
def compile_pattern(pattern: str) -> CompiledPattern:
    """A pattern compiled, or PatternError saying what is wrong with it.
    Cached: the backfill asks once per value."""
    p = str(pattern or "").strip()
    if not p:
        raise PatternError("Write a pattern, like dd-MM-yyyy HH:mm:ss.")
    if len(p) > PATTERN_MAX_LEN:
        raise PatternError(f"A pattern can be at most {PATTERN_MAX_LEN} characters.")
    parts = _read_strftime_pattern(p) if _STRFTIME_RE.search(p) else _read_letter_pattern(p)
    _check_parts(parts)
    return CompiledPattern(p, parts)


def _pattern_zone_offset(text: str) -> timedelta | None:
    t = text.strip().upper().replace("−", "-")
    if t in ("Z", "UTC", "GMT", "UT"):
        return timedelta(0)
    m = _PATTERN_OFFSET_RE.match(t)
    if not m:
        return None
    try:
        return _parse_utc_offset(f"{m.group(1)}{m.group(2)}:{m.group(3) or '00'}")
    except ValueError:
        return None


def parse_with_pattern(cp: CompiledPattern, value: Any, params: dict) -> str | None:
    s = str(value).strip()
    m = cp.regex.match(s)
    if not m:
        return None
    rest = s[m.end():]
    if "hour" not in cp.kinds and _TIME_FOLLOWS_RE.match(rest):
        return None
    if "meridiem" not in cp.kinds and _MERIDIEM_FOLLOWS_RE.match(rest):
        return None
    g = m.groupdict()
    if g.get("year") is not None:
        year = int(g["year"])
    else:
        # Two-digit years as RFC 2822 widens them (and _parse_rfc2822
        # here): 50–99 are 19xx, 00–49 are 20xx.
        yy = int(g["year2"])
        year = yy + (1900 if yy >= 50 else 2000)
    month = int(g["month"]) if g.get("month") is not None else MONTHS[g["month_name"][:3].lower()]
    frac = g.get("fraction")
    try:
        dt = datetime(year, month, int(g["day"]), hour24(int(g.get("hour") or 0), g.get("meridiem")),
                      int(g.get("minute") or 0), int(g.get("second") or 0),
                      int(frac[:6].ljust(6, "0")) if frac else 0)
    except ValueError:
        return None
    if "zone" in cp.kinds:
        off = _pattern_zone_offset(g["zone"])
        if off is None:
            return None
        dt = dt.replace(tzinfo=timezone(off))
    else:
        # A zone after the match is read as every text format reads one;
        # anything else after it (the rest of a log line) is left alone.
        dt = _zoned(dt, rest, params)
        if dt is None:
            return None
    return _fmt(dt, subsecond=frac is not None)


def _parse_custom(value: Any, params: dict, state: dict) -> str | None:
    cp = state.get("pattern")
    if cp is None:
        try:
            cp = state["pattern"] = compile_pattern(params.get("pattern") or "")
        except PatternError:
            # Total, like every parser here: validate_params refuses a bad
            # pattern before a column exists, so this is a caller that
            # skipped it (a plugin, a hand-built probe) — nothing reads.
            return None
    return parse_with_pattern(cp, value, params)


def _validate_custom(params: dict) -> None:
    compile_pattern(params.get("pattern") or "")   # raises PatternError, a ValueError


def detect_pattern(samples: list, pattern: str) -> float:
    """The fraction of non-empty samples a saved pattern reads to a date
    in the plausible window — the window the numeric formats are held to,
    applied here for detection only: a pattern of bare digits
    (yyyyMMdd) reads a column of record numbers as dates too."""
    vals = [v for v in samples if v is not None and str(v).strip()]
    if not vals:
        return 0.0
    try:
        cp = compile_pattern(pattern)
    except PatternError:
        return 0.0
    ok = 0
    for v in vals:
        try:
            out = parse_with_pattern(cp, v, {})
        except Exception:  # noqa: BLE001 — as parse_or_none: one value, not the column
            out = None
        if out is not None and PLAUSIBLE_MIN_YEAR <= int(out[:4]) <= PLAUSIBLE_MAX_YEAR:
            ok += 1
    return ok / len(vals)


PATTERN_HELP = ("yyyy year · MM month · MMM Jan · dd day · HH hour · mm minute · ss second · "
                "fff fraction · tt AM/PM · zzz offset · 'text' as written. %Y-%m-%d strftime works too.")

register_op({
    "id": "custom_pattern",
    "label": "Custom pattern",
    "description": "Your own layout, for timestamps no other format reads: dd.MM.yyyy HH:mm:ss reads "
                   "14.03.2026 13:22:01. mm beside an hour or a second is minutes, anywhere else the month. "
                   "A trailing offset (+0200, UTC) is converted to UTC.",
    "params": [
        {"name": "pattern", "label": "Pattern", "type": "text", "required": True,
         "placeholder": "dd-MM-yyyy HH:mm:ss", "help": PATTERN_HELP},
        _UTC_OFFSET_PARAM,
    ],
    "parse": _parse_custom,
    "validate": _validate_custom,
    "hidden_from_detect": True,
})

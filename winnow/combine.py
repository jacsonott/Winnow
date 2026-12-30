"""Derived-column operations that read SEVERAL columns of the same row.

Registered into timeparse.OPERATIONS through register_op, the same seam
structparse.py and enrich.py use — a derived column needs the same
materialisation, sidecar and lifecycle whatever produced it. Stdlib only;
imports timeparse and nothing else from the app. store.py imports this
module for the registration side effect.

Coalesce is "the first of these columns that has anything in it". Tool
output is full of the same fact under three names (SubjectUserName /
TargetUserName / User; SourceIp / IpAddress / Client), and a filter or a
group-by wants one column, not three. combine_columns is the opposite
case, one fact split over several columns (Domain and User, address and
port), joined as text. A date and a time in two columns are a fact split
the same way, but what they make is a timestamp, so that op (date_time)
is in timeparse.py with the readers it needs.
"""

from __future__ import annotations

import json
import re

from .timeparse import canonical_timestamp, register_op


# ------------------------------------------------------- columns as one text

def _combine(values: list, params: dict, state: dict) -> str | None:
    """The row's values in order with the separator between them, each as
    stored. With skip_empty a blank one takes its separator with it, so a
    row with no domain reads "jdoe" and not "\\jdoe"; without it every
    column keeps its place. All blank is NULL: a row with nothing to
    combine, not a value made of separators."""
    texts = ["" if v is None else str(v) for v in values]
    if not any(t.strip() for t in texts):
        return None
    if params.get("skip_empty", True):
        texts = [t for t in texts if t.strip()]
    return params.get("separator", " ").join(texts)


register_op({
    "id": "combine_columns",
    "label": "Combine columns",
    "description": "This column and the listed ones as one piece of text, in order: a domain and a user name, "
                   "an address and a port. For a date and a time, Date and time columns makes a timestamp.",
    "params": [
        {
            "name": "extra_columns", "label": "Then add", "type": "columns", "required": True, "any_type": True,
            "help": "Added after the column above, in this order.",
        },
        {
            "name": "separator", "label": "Separator", "type": "text", "default": " ", "verbatim": True,
            "placeholder": "nothing",
            "help": "Goes between the values, exactly as typed. A space to start with; empty for nothing.",
        },
        {
            "name": "skip_empty", "label": "Skip empty cells", "type": "bool", "default": True,
            "help": "Leave a blank cell and its separator out.",
        },
    ],
    "value_type": "text",
    "family": "combine",
    "derived_kind": "combine",
    "hidden_from_detect": True,
    "preview_inputs": True,
    "parse": None,
    "parse_multi": _combine,
})


# ------------------------------------------------------- first non-empty value

def _all_timestamps(state: dict) -> bool:
    """Whether every listed column the table has is a datetime column.
    `input_types` is each input's type on the table being derived (None
    for one it lacks, which a merge's member reads as empty), set by the
    store beside `inputs`."""
    held = [t for t in state.get("input_types") or () if t is not None]
    return bool(held) and all(t == "datetime" for t in held)


def _coalesce(values: list, params: dict, state: dict) -> str | None:
    """First value that is non-NULL and not whitespace-only, in the order
    the analyst listed the columns. Returned untrimmed: the derived column
    is a copy of what the source held, not a tidied version of it. All
    empty is NULL — not a parse failure (those count non-empty inputs that
    produced nothing), just a row no column had the fact for.

    Timestamps are the exception. When every column is a datetime column
    the answer is the first value that reads as a time, written canonical
    (timeparse.canonical_timestamp), so the column is a datetime column
    (Store._infer_derived_type) whatever shape each one stores its times
    in: an ISO stamp with a Z in one table and a US date in the other look
    alike in the grid, and a copy of each put both shapes, as stored, in a
    text column. A value that doesn't read as a time is passed over like a
    blank one; a row with something in it and no time anywhere is NULL,
    and counted as unparsed, as a timestamp parse's would be."""
    if _all_timestamps(state):
        for v in values:
            ts = canonical_timestamp(v)
            if ts is not None:
                return ts
        return None
    for v in values:
        if v is None:
            continue
        s = v if isinstance(v, str) else str(v)
        if s.strip():
            return s
    return None


register_op({
    "id": "coalesce",
    "label": "First non-empty value",
    "description": "The value of the first column in the list that isn't empty — this column first, "
                   "then the others in order. Rows where every listed column is blank stay blank. "
                   "When every column is a timestamp column, the result is one too, whatever format "
                   "each stores its times in.",
    "params": [{
        "name": "extra_columns", "label": "Then try", "type": "columns", "required": True,
        "help": "Checked in order after the column above. The first one with a value wins.",
    }],
    "value_type": "text",
    "family": "combine",
    "derived_kind": "combine",
    "hidden_from_detect": True,
    "parse": None,
    "parse_multi": _coalesce,
})


# ------------------------------------------------------------- row as JSON

# What is emitted unquoted. Deliberately narrow: a plain integer of at most
# sixteen digits (a hash, a GUID fragment or a 20-digit record id must not
# lose precision in whatever reads the JSON next) and a plain decimal.
# Leading zeros, exponents, hex and signs other than a leading '-' stay
# strings — "007" is a string, and so is "1e5".
_JSON_INT = re.compile(r"-?(?:0|[1-9]\d{0,15})")
_JSON_DEC = re.compile(r"-?(?:0|[1-9]\d{0,15})\.\d{1,12}")


def _json_value(v):
    """A cell as the JSON value to write. A number is written unquoted only
    when the number json.dumps writes back IS the cell's text: "1.10"
    would come out 1.1, "9999999999999999.99" 1e+16 and "-0" 0, and the
    object would then say something the evidence did not — so those stay
    strings. fullmatch, not match with `$`: `$` also matches before a
    trailing newline, which wrote the cell "42\\n" as 42."""
    if v is None:
        return None
    s = v if isinstance(v, str) else str(v)
    if _JSON_INT.fullmatch(s):
        n = int(s)
        return n if str(n) == s else s
    if _JSON_DEC.fullmatch(s):
        f = float(s)
        return f if repr(f) == s else s
    return s


def _row_json(values: list, params: dict, state: dict) -> str | None:
    """The row's columns as one compact JSON object: column names as keys,
    in the order listed; cells that look like plain numbers unquoted;
    NULL as null. With skip_empty, a cell that is NULL or blank (whitespace
    counts) is left out — an object of only what the row has. Never a
    parse failure: even an all-empty row is a (possibly empty) object."""
    names = state.get("inputs") or [f"col_{i + 1}" for i in range(len(values))]
    skip = bool(params.get("skip_empty"))
    obj = {}
    for name, v in zip(names, values):
        if skip and (v is None or not str(v).strip()):
            continue
        obj[name] = _json_value(v)
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


register_op({
    "id": "row_json",
    "label": "Row as JSON",
    "description": "This column and the listed ones as one JSON object per row — column names as keys, "
                   "one line, plain numbers unquoted. For copying a row into a ticket, a note or an LLM.",
    "params": [
        {
            "name": "extra_columns", "label": "Columns", "type": "columns", "required": False,
            "any_type": True, "prefill": "all",
            "help": "After the column above, in this order. Every other column is filled in — remove what you don't want.",
        },
        {
            "name": "skip_empty", "label": "Skip empty cells", "type": "bool", "default": False,
            "help": "Leave out columns whose cell is blank, so the object carries only what the row has.",
        },
        {
            # On a merge, which of the columns is its "From table" column:
            # each table then writes its own name under that key, as the
            # merge shows it (timeparse.table_label_param). The store sets
            # it from the merge; the dialog shows nothing for it.
            "name": "table_column", "label": "From table column", "type": "table_label",
            "required": False, "hidden": True,
        },
    ],
    "value_type": "text",
    "family": "combine",
    "derived_kind": "combine",
    "hidden_from_detect": True,
    "parse": None,
    "parse_multi": _row_json,
})

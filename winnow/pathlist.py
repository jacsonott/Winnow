"""A pasted list of paths, one per line, read into the files it names.

The Import window's "Paste a list of paths…" sends its text here
(POST /api/ingest/paths/check): the lines come out of a File Explorer
"Copy as path", a shell, a spreadsheet or another tool's report, so each
is taken the way those write it, and one that can't be imported says why
rather than dropping out of the list.

Stdlib only; imports nothing from the app."""

from __future__ import annotations

import errno
import os
import stat

# Marks an editor or a copied Windows dialog leaves ahead of a path: a
# byte order mark, and the left-to-right marks the Security tab's Object
# name carries. No full path starts with one, so taking them off the front
# never changes which file a line names.
_LEADING_MARKS = "\ufeff\u200e\u202a"


def _forms(line: str) -> list[str]:
    """The paths `line` could mean, the most literal first. A name may end
    in a space anywhere but on Windows, which ignores it when it opens the
    file and would leave it on the name. Quotes around the whole line are
    Copy as path's."""
    exact = line.lstrip().lstrip(_LEADING_MARKS).lstrip()
    trimmed = exact.rstrip()
    forms = [trimmed] if os.name == "nt" or exact == trimmed else [exact, trimmed]
    if len(trimmed) > 2 and trimmed[0] == trimmed[-1] and trimmed[0] in "\"'":
        forms.append(trimmed[1:-1].strip())
    return [os.path.expanduser(f) for f in forms]


def _problem(path: str) -> tuple[str | None, int]:
    """(why `path` can't be imported, its size): the reason is None for a
    file that can be."""
    if not os.path.isabs(path):
        return "not a full path", 0
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return "no file there", 0
    except NotADirectoryError:   # a file part way down the path
        return "no file there", 0
    except PermissionError:
        return "no permission to read it", 0
    except ValueError:           # an embedded NUL
        return "not a valid path", 0
    except OSError as e:         # an unreachable share, a name too long
        return ("not a valid path" if e.errno == errno.ENAMETOOLONG
                else e.strerror or "could not be read"), 0
    if stat.S_ISDIR(st.st_mode):
        return "a folder, not a file", 0
    # A FIFO would hang the import waiting for a writer, as the folder
    # scan's own check says (docs/notes/ingest.md).
    if not stat.S_ISREG(st.st_mode):
        return "not a regular file", 0
    if not os.access(path, os.R_OK):
        return "no permission to read it", 0
    return None, st.st_size


def read(text: str) -> dict:
    """{files: [{path, name, size}], problems: [{line, text, reason}],
    repeated}: what each line of `text` names, in its order. Blank lines
    are skipped, and a file named again is counted in `repeated` rather
    than listed twice. `line` counts from 1 over every line, blank ones
    included, as an editor numbers them."""
    files: list[dict] = []
    problems: list[dict] = []
    seen: set[str] = set()
    repeated = 0
    # Split on \n alone: the other characters str.splitlines() breaks at
    # are legal in a file name everywhere but Windows.
    for number, line in enumerate(text.split("\n"), 1):
        line = line.removesuffix("\r")
        if not line.strip().strip(_LEADING_MARKS):
            continue
        reason = None
        for path in _forms(line):
            reason, size = _problem(path)
            if reason is None:
                break
        if reason is not None:
            problems.append({"line": number, "text": line.strip(), "reason": reason})
            continue
        key = os.path.normcase(os.path.abspath(path))
        if key in seen:
            repeated += 1
            continue
        seen.add(key)
        files.append({"path": path, "name": os.path.basename(path), "size": size})
    return {"files": files, "problems": problems, "repeated": repeated}

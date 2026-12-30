"""Winnow — a local web app for reading very large CSVs out of SQLite.

    python server.py --case case.db-winnow --open sample.csv

Then browse to http://127.0.0.1:8777
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import functools
import anyio
import hashlib
import heapq
import html
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path, PureWindowsPath
from typing import Any

from fastapi import FastAPI, HTTPException, Request, UploadFile, File, Form, Query
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse, FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from winnow import assoc as file_assoc
from winnow import browser
from winnow import console
from winnow import elevation
from winnow import instances
from winnow import multicase
from winnow import pathlist
from winnow import paths
from winnow import plugin_api
from winnow import updater
from winnow import userenv
from winnow import version
from winnow import archive
from winnow import bodyread
from winnow import diskspace
from winnow import gzipped
from winnow import iisread
from winnow import secureread
from winnow import multiline
from winnow import timeparse
from winnow import utmpread
from winnow import workspace as WS
from winnow.sqlresults import ResultExpired, TooBig
from winnow.store import (CASE_SUFFIX, DEFAULT_IMPORT_EXTENSIONS, PLASO_IMPORT_EXTENSIONS, SQLITE_IMPORT_EXTENSIONS, XLSX_IMPORT_EXTENSIONS, MissingTable, OpCancelled, RecordGone, Store, ViewExpired,
                   case_lock_path, check_delimiter, decode_text_sample, describe_case_lock, fold_leftover_wal, is_winnow_case_file,
                   looks_like_bodyfile, looks_like_kv_log, looks_like_multiline, looks_like_utmp, probe_case_lock, q, sniff_text_encoding,
                   sweep_orphan_views)
from winnow.store import VIEW_EXPORT_FORMATS, case_session_document_problem, pane_cell_json, session_document_problem

HERE = paths.INSTALL_ROOT  # static/, plugins/, examples/plugins/ all hang off the install root


# ------------------------------------------------------------ idle shutdown
#
# A server whose browser windows are all gone shuts itself down. Two things
# made this necessary at once: file associations spawn extra instances on
# ephemeral ports (see winnow/instances.py), which nobody will ever find a
# terminal for, and the long-standing failure mode the ⏻ button exists for —
# a forgotten server holding a case lock all weekend — stops requiring the
# analyst to remember anything.
#
# "A browser is connected" cannot be inferred from request traffic: an
# analyst reading the grid makes no requests at all, sometimes for hours.
# So every page holds open an EventSource to /api/presence, and the signal
# is the count of live streams — connection-oriented, immune to background-
# tab timer throttling, and torn down by the browser the moment a window
# closes. Zero streams sustained past a grace period, with nothing else
# going on, means nobody is here.
#
# Three holds keep this from ever destroying work:
#  - any live stream (the grace period also covers a reload's brief dip
#    to zero);
#  - in-flight HTTP (a multi-minute CSV export keeps downloading after its
#    tab closes — that connection counts until it finishes);
#  - running or queued ingest jobs (auto-exit closing the store would drop
#    a partial import, which is exactly what close() is documented to do).
#
# A server nothing ever connected to gets a much longer fuse: --no-browser
# plus a manual visit is a legitimate flow, and so is a launcher whose
# browser failed to open — the long fuse is what still reaps that one.

IDLE_EXIT_S = float(os.environ.get("WINNOW_IDLE_EXIT_S", "120"))
# A window that goes quiet is not necessarily a window that closed. Edge
# and Chrome suspend background tabs, a laptop sleeps, a VM is paused — the
# presence stream drops in all of those exactly as it does when the analyst
# closes the window, and in all of those the window is still there waiting.
# So the short fuse above applies only when a page SAID it was going (the
# keepalive POST to /api/goodbye that connection.js sends on pagehide); a
# stream that merely stopped gets this longer one, and a suspended tab that
# wakes up finds its server still running.
SUSPENDED_EXIT_S = float(os.environ.get("WINNOW_SUSPENDED_EXIT_S", "1800"))
NEVER_CONNECTED_EXIT_S = float(os.environ.get("WINNOW_NEVER_CONNECTED_EXIT_S", "900"))
IDLE_TICK_S = float(os.environ.get("WINNOW_IDLE_TICK_S", "10"))


class _Presence:
    def __init__(self):
        self.streams = 0            # open /api/presence connections
        self.inflight = 0           # other HTTP requests mid-flight
        self.ever_connected = False
        self.said_goodbye = False   # the LAST window reported itself closing,
                                    # so its stream ending means gone, not asleep
        self.started = time.monotonic()
        self.last_zero = time.monotonic()
        self.enabled = True         # main() clears this for --no-idle-shutdown
        # Per page (connection.js names each page load): open streams, the
        # pages that said goodbye while their stream was still open, and
        # the page whose stream took the count to zero. Only open pages are
        # kept, so these are bounded by the windows actually there. See
        # _presence_close for why a goodbye has to be matched to its page.
        self.pages: dict[str, int] = {}
        self.farewells: set[str] = set()
        self.last_gone: str | None = None
        # The server is going down: every stream ends (_end_presence_streams).
        # One event per open stream, made on the loop that waits on it.
        self.closing = False
        self.wakers: set[asyncio.Event] = set()
        # The loop the streams wait on, so a case switch — a sync route, on
        # a worker thread — can wake them to say so (_announce_case).
        self.loop: asyncio.AbstractEventLoop | None = None


PRESENCE = _Presence()


def _busy_reason() -> str | None:
    """What background work the case has running right now, named the way
    an analyst would name it, or None if it has none.

    Four kinds qualify, and all four block the same two things. An import
    (queued or running) is the original one: a source mid-ingest has an
    accurate-but-growing row_count. A view-as-table copy is the same
    situation under another name — the source it fills has a growing
    row_count and columns='[]' until it finishes. A watchlist scan is a
    writer too: it replaces hits per table and writes auto-tags. A
    background view build is the analyst's pending search, whose result is
    what they will come back for.

    The idle monitor only wants "is anything running" and reads this as a
    boolean. The two routes that refuse while it is (copy_sources,
    save_as) put the answer in their 409 — the predicate stopped being
    "an import is running" when the other three joined it, and a scan
    reported as "Still importing" sends the analyst to look at a jobs
    panel with no import in it."""
    if STORE is None or STORE.closed:
        return None
    try:
        if any(j["status"] in ("running", "queued") for j in STORE.list_ingest_jobs()):
            return "Still importing"
        if STORE.copies_in_flight() > 0:
            return "A table is still being saved"
        if STORE.running_watchlist_scan_jobs() > 0:
            return "A watchlist scan is still running"
        if STORE.running_view_jobs() > 0:
            return "A search is still running"
    except Exception:  # noqa: BLE001 — a store mid-close must read as "not busy"
        return None
    return None


def _idle_exit_reason(now: float, p: _Presence, busy: bool) -> str | None:
    """Why this server should exit right now, or None. Pure on its inputs —
    the monitor passes live state, the tests pass constructed ones."""
    if not p.enabled or p.streams > 0 or busy:
        return None
    if p.ever_connected:
        idle = now - p.last_zero
        if p.said_goodbye:
            if idle >= IDLE_EXIT_S:
                return (f"the last window closed {int(idle)}s ago — "
                        "shutting down (disable with --no-idle-shutdown)")
        elif idle >= SUSPENDED_EXIT_S:
            # No window said goodbye: it may have been suspended or asleep
            # all this time, which is why this fuse is the long one.
            return (f"no browser has been connected for {int(idle)}s — "
                    "shutting down (disable with --no-idle-shutdown)")
    else:
        up = now - p.started
        if up >= NEVER_CONNECTED_EXIT_S:
            return (f"no browser ever connected in {int(up)}s — "
                    "shutting down (disable with --no-idle-shutdown)")
    return None


async def _idle_monitor():
    while True:
        await asyncio.sleep(IDLE_TICK_S)
        reason = _idle_exit_reason(time.monotonic(), PRESENCE,
                                   PRESENCE.inflight > 0 or _busy_reason() is not None)
        if reason:
            print(reason, flush=True)
            _trigger_shutdown()
            return


@contextlib.asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Startup/shutdown for the views scratch databases (invariant #3).

    Both halves exist for the same bug: those files are created per open
    case and deleted in Store.close(), and *nothing used to call close() on
    the way out*. main() blocks in uvicorn.run and the only other caller is
    a case switch, so Ctrl+C, a closed terminal, SIGTERM and every crash
    left a `winnow-views-*.db` (+ -wal/-shm) behind for good — in /dev/shm
    on Linux, in the platform tempdir (`C:\\Windows\\Temp` for an account
    with no TMP/TEMP) on Windows, at whatever size that session's largest
    materialised view reached.

    Shutdown closing the store fixes every *clean* exit, including Ctrl+C —
    uvicorn runs the lifespan for SIGINT/SIGTERM — and it's the only half
    that can be exact. Startup sweeping is what covers the rest (SIGKILL,
    OOM, power loss) plus whatever backlog a machine already has; it can't
    hurt a second live Winnow, see sweep_orphan_views. Attached here rather
    than in main() so `uvicorn server:app` gets both too."""
    global STORE, _LAST_CASE
    swept = sweep_orphan_views()
    with contextlib.suppress(Exception):
        gone = _sweep_quicklook()
        if gone:
            print(f"Cleaned up {gone} abandoned quick-look case(s)")
    # An update can replace the brand icon in place; the OS keeps showing
    # the old one (Explorer caches association icons, and the Linux theme
    # copy was a one-time copy) until someone re-syncs. Cheap no-op when
    # Winnow isn't registered or the icon didn't change.
    with contextlib.suppress(Exception):
        a = file_assoc.adapter(background=_assoc_background())
        if a and a.refresh_icons(_assoc_catalogue()):
            print("File-association icon refreshed after an icon update")
        # Same idea for the Open With entry's name and icon: an install
        # registered before the verb carried them gets them on the next
        # start rather than on the next re-registration.
        if a and a.refresh_verb():
            print("File-association Open With entry renamed to Winnow")
    if swept["removed"]:
        print(f"Cleaned up {swept['removed']} orphaned temp file(s) from previous runs "
              f"({swept['bytes_freed'] / (1 << 20):.1f} MB)")
    monitor = asyncio.create_task(_idle_monitor())
    try:
        yield
    finally:
        monitor.cancel()
        # Take this server out of the instance registry FIRST, so a launcher
        # racing our shutdown doesn't pick a server that is mid-teardown.
        with contextlib.suppress(Exception):
            instances.unregister()
        old, STORE = STORE, None
        # What a restart reopens (_relaunch): the case open at the end, not
        # the one the server started with.
        _LAST_CASE = old.path if old is not None and not old.closed else None
        if old is not None:
            # Also cancels and joins running ingest jobs (bounded by one
            # batch commit each), so Ctrl+C mid-import drops its partial
            # source instead of stranding a half-table that looks complete.
            with contextlib.suppress(Exception):
                old.close()


app = FastAPI(title="Winnow", lifespan=_lifespan)
STORE: Store | None = None

# Held by every route that replaces STORE (case open, the quick-look
# save-as and discard, the association open, deleting the open case's
# file) for the whole of the swap — the routes are thin wrappers that take
# it around the real work. Each swap is a read of STORE, a Store opened
# or closed, and a write of STORE, and
# two of them interleaving is ordinary: a double-click on a case card is two
# POSTs to /api/case/open, and sync routes run on parallel worker threads.
# Unserialised, both read the same `old` and both open; the Store whose
# assignment lost was never closed, its flock and heartbeat held for the
# life of the process, so that case then read as "open in another Winnow" —
# naming this one. On one path it was worse: both requests passed the
# already-open check, and the case got two writer Stores. Serialised, the
# second request sees what the first left, which for the same path is the
# already-open no-op.
_CASE_SWITCH = threading.Lock()

# ---------------------------------------------------------------- plugins

# Loaded from plugins/ next to server.py plus an optional WINNOW_PLUGINS_DIR
# env var (main() adds any --plugins-dir flags on top): at import for
# `uvicorn server:app`, and by main() for `python server.py`, once it knows
# which case it is opening — see the load at the bottom of this section.
# A plugin that fails to load is recorded with its error and skipped — it
# shows up in GET /api/plugins with the reason, and never takes the server
# down. See plugin_api.py for the whole model (and its security note: a
# plugin is arbitrary local Python, same trust model as a Notepad++
# plugin — the analyst putting it in plugins/ is the consent step).
PLUGINS = plugin_api.PluginRegistry()


BUNDLED_PLUGIN_DIR = HERE / "examples" / "plugins"


def _plugin_dirs(extra: list[str] | None = None) -> list[Path]:
    # plugins/ first: it's the install target (PLUGIN_DIRS[0]), and load()'s
    # first-directory-wins rule means an analyst's installed copy of an
    # example shadows the bundled one. The bundled dir makes the shipped
    # examples appear in Settings → Plugins with no install step — default
    # OFF (see PluginPrefs.enabled_bundled), so nothing runs unasked.
    dirs = [HERE / "plugins", BUNDLED_PLUGIN_DIR]
    env = os.environ.get("WINNOW_PLUGINS_DIR")
    if env:
        dirs.append(Path(env))
    dirs.extend(Path(p) for p in (extra or []))
    return dirs


# Module-level and mutable on purpose: main() swaps in a longer list when
# --plugins-dir flags are given, and tests point it at a tmp dir. The first
# entry is where /api/plugins/install copies new plugins to.
PLUGIN_DIRS: list[Path] = _plugin_dirs()


def _case_plugin_overrides() -> dict[str, bool]:
    """The open case's per-plugin overrides ({fs_name: bool}), or {} when no
    case is open. Stored in the case file (case_settings) rather than the
    workspace on purpose: "this case needs the pivot tab" is a statement
    about the investigation, and it should still be true when the case file
    is handed to another analyst."""
    if STORE is None or STORE.closed:
        return {}
    try:
        raw = STORE.get_case_settings().get("plugin_overrides")
        overrides = json.loads(raw) if raw else {}
        return {k: bool(v) for k, v in overrides.items()} if isinstance(overrides, dict) else {}
    except Exception:
        return {}


# Bundled examples that became part of the app, each with the one line the
# analyst sees in its Settings → Plugins row. The updater removes the folder
# (examples/ is not in updater.PROTECTED), but a zip install that has never
# run an update carries no manifest and keeps every folder it shipped with —
# so a copy can outlive the feature it demonstrated, and loading it would
# put a second Histogram button and route beside the built-in one.
RETIRED_BUNDLED_EXAMPLES = {
    "table_histogram": "Retired — the histogram is built into Winnow (the Histogram button in the toolbar); "
                       "delete examples/plugins/table_histogram",
}


def _reload_plugins() -> None:
    """Rescan PLUGIN_DIRS under the effective enablement policy: the open
    case's override wins where set, else the machine default (installed
    plugins default on via the disabled list; bundled examples default off
    via the enabled list). Cheap enough (a directory listing plus importing
    whatever's enabled) that toggles, installs and case switches just call
    it — no server restart involved. Case switches MUST call it: "a
    disabled plugin's code never runs" is a per-case statement now.

    Serialised as a whole, not just the load inside it: the policy is
    read from whatever case is open NOW, so a toggle's reload that read
    case A, then lost the race to a case switch's reload that read case
    B, would finish last and leave B running A's plugin set."""
    with _PLUGIN_RELOAD_LOCK:
        _reload_plugins_locked()


_PLUGIN_RELOAD_LOCK = threading.Lock()


def _reload_plugins_locked() -> None:
    overrides = _case_plugin_overrides()

    def enabled_for(fs_name: str, directory: str) -> bool:
        # A retired example is never loaded from examples/, whatever the
        # prefs or the case file say. This is the one place both layers
        # pass through — a case-level override is consulted right below,
        # so a tombstone in PluginPrefs would be one a case could undo.
        # An analyst's own copy in plugins/ is theirs and still loads.
        if fs_name in RETIRED_BUNDLED_EXAMPLES and Path(directory) == BUNDLED_PLUGIN_DIR:
            return False
        if fs_name in overrides:
            return overrides[fs_name]
        default_on = Path(directory) != BUNDLED_PLUGIN_DIR
        return WS.plugin_prefs.machine_enabled(fs_name, default_on)

    PLUGINS.load(PLUGIN_DIRS, enabled_for=enabled_for, bundled_dirs=[BUNDLED_PLUGIN_DIR])
    # The tombstoned folder is still listed (load has no discovery filter,
    # and the folder is the thing to delete), so say why it is off where the
    # panel will show it; api_plugins_toggle refuses the name outright.
    for p in PLUGINS.plugins:
        if p["bundled"] and p["fs_name"] in RETIRED_BUNDLED_EXAMPLES:
            p["error"] = RETIRED_BUNDLED_EXAMPLES[p["fs_name"]]


# Not under `python server.py`: main() loads them itself once the case
# named by --case (or a double-clicked case file) is open. The effective set
# is that case's call, and loading the machine set here first would import —
# run — a plugin the case has switched off, which unloading it a moment later
# cannot take back. `uvicorn server:app` opens no case at startup, so the
# machine set is the right one there.
if __name__ != "__main__":
    _reload_plugins()

# ---------------------------------------------------------------------- csrf

# Winnow has no login/auth by design — it's a local, single-analyst
# tool (see CLAUDE.md). That means the only thing standing between a
# malicious web page (open in the same browser, on some other tab) and this
# server is the browser's cross-origin request rules. Plain JSON POSTs are
# already safe: fetch() with a JSON body forces a CORS preflight, and since
# this app sends no CORS headers, the browser blocks it. But a handful of
# routes take multipart/form-data (file uploads: CSV import, session import,
# saved-filters import) — that's a CORS-*simple* content type, so a
# cross-origin page can fire one at this server with zero preflight and no
# way to read the response, but every side effect (importing a fabricated
# CSV into whatever case happens to be open, tampering with session state)
# still happens. Requiring this header on every state-changing request closes
# that gap: a cross-origin page can't attach a custom header without
# triggering a preflight, and that preflight fails the same way a JSON
# POST's already does.
CSRF_HEADER = "X-Timeline-Lite-Client"

# Host names this server will answer to. The custom-header gate above rests
# on a cross-origin page being unable to set the header — which holds right
# up until the page IS same-origin. DNS rebinding does exactly that: a page
# on evil.com re-resolves its own name to 127.0.0.1, and the browser then
# treats it as same-origin with Winnow, so it can set any header it likes
# and read the responses. The TCP peer really is 127.0.0.1, so _is_loopback
# does not help either.
#
# The Host header is what distinguishes the two, because the browser sends
# the name it resolved. An IP literal cannot be rebound (there is no name to
# re-resolve), and the loopback names below are the ones a browser can only
# reach by being on this machine. Anything else is a name we never told
# anyone to use, and is refused — add it with --allow-host if you meant it.
LOOPBACK_HOST_NAMES = {"localhost", "localhost.localdomain", "127.0.0.1", "::1", "[::1]"}
ALLOWED_HOSTS: set[str] = set(LOOPBACK_HOST_NAMES)


def _host_is_allowed(raw: str) -> bool:
    """`raw` is the Host header: "name", "name:port", or "[v6]:port"."""
    host = (raw or "").strip()
    if not host:
        return False          # HTTP/1.1 requires it; absent means crafted
    if host.startswith("["):  # bracketed IPv6, with or without a port
        host = host[: host.index("]") + 1] if "]" in host else host
    elif ":" in host:
        host = host.rsplit(":", 1)[0]
    host = host.strip("[]").lower()
    if host in ALLOWED_HOSTS:
        return True
    try:                      # an IP literal has no name to rebind
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _attachment(filename: str) -> dict:
    """The Content-Disposition header for a download named `filename`, as
    a headers dict. Every download goes through here.

    Starlette encodes header values as Latin-1, so an f-string
    `filename="{name}"` was a 500 — and no file — for one en dash or one
    Cyrillic letter, and download names are exactly the text that carries
    them: a SQL tab's name, an evidence file's own name, whatever the
    analyst typed. RFC 6266: the real name goes in `filename*` (UTF-8,
    percent-encoded), which every current browser prefers, beside a plain
    ASCII `filename` for anything that does not read it. Control
    characters become `_` in both — a CR/LF would end the header line —
    and the fallback also loses `"` and `\\`, which would end or escape
    its quoted string."""
    name = re.sub(r"[\x00-\x1f\x7f]", "_", filename or "") or "download"
    fallback = re.sub(r'[^\x20-\x7e]|["\\]', "_", name)
    encoded = urllib.parse.quote(name, safe="")
    return {"Content-Disposition": f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"}


# ------------------------------------------------------------ log
#
# The ring itself lives in winnow/log.py so the store's job threads can
# write to it too (an import failing inside a job used to be a toast and
# nothing else). Case menu -> Log shows it; only "error" entries light the
# badge. record_log stays as the name the routes here use.
from winnow import log as wlog

record_log = wlog.record


@app.get("/api/log")
def api_log():
    return wlog.snapshot()


@app.get("/api/log/marks")
def api_log_marks():
    return wlog.marks()


class ClientLogBody(BaseModel):
    level: str = "warn"
    message: str = ""


@app.post("/api/log/client")
def api_log_client(body: ClientLogBody):
    """The browser's side of the story — a job poll whose fetch rejected, a
    response that wouldn't parse. Those never reach a route, so the
    catch-all below can't see them, and they are exactly what a "the
    progress bar stopped updating" report is made of. Never "error": the
    badge means the SERVER hit something, and a client can't vouch for
    that."""
    level = "info" if body.level.strip().lower() == "info" else "warn"
    wlog.record(level, "[client] " + body.message.strip()[:500])
    return {"seq": wlog.seq()}


# ------------------------------------------------------------ full disk
#
# A full disk, said as one, from any route (winnow/diskspace.py for the
# why). Three ways one reaches a route's caller, and all three end here:
#
# - An upload whose temp folder filled while it was still ARRIVING. The
#   form parse writes it to a temp file before the route runs, and FastAPI
#   answers a failed parse with a bare 400 "There was an error parsing the
#   body", the OSError only in its __cause__ — and logs nothing. An
#   analyst dragging a file onto a full C: drive got that in a toast.
# - A route that caught the error itself and re-raised it as an
#   HTTPException(400, str(e)) — the upload routes' own copy of the file
#   into the spool ("[Errno 28] No space left on device"), a synchronous
#   import's "database or disk is full".
# - Anything else that got as far as the catch-all.
#
# 507 Insufficient Storage, logged as an error so Case ▾ lights up: the
# toast is gone in seconds and the disk is still full.

def _disk_full_account(request: Request, exc: BaseException) -> tuple[str | None, str, list[tuple[str, str]]]:
    """(what happened, what to do, where it writes) for diskspace.brief
    and .message."""
    found = diskspace.find_disk_full_error(exc)
    path = request.url.path
    importing = path.startswith("/api/ingest/")
    if found is None and importing and path.endswith("/upload") and isinstance(diskspace.root_cause(exc), OSError):
        # The file itself did not fit — an OSError, where a synchronous
        # import's own writes fail in SQLite. The size, because the free space is measured after the partial
        # copy was thrown away: "6.0 MB free" reads as plenty until it sits
        # beside the file that did not fit. (Content-Length counts the
        # form's few hundred bytes of framing too, which no size this
        # rounds to shows.) Only the temp folder: the upload, and the spool
        # it is copied to, are written nowhere else.
        try:
            size = int(request.headers.get("content-length") or 0)
        except ValueError:
            size = 0
        what = f"The {diskspace.format_size(size)} file" if size else "The file"
        return f"{what} was not received", "import it again", [("the temp folder", tempfile.gettempdir())]
    if found is not None:                      # a reader that stopped, and knows what it kept
        outcome, advice = found.outcome, found.advice
    elif importing:
        outcome, advice = "The import did not finish", "import the file again"
    else:
        outcome, advice = None, "try again"
    # An import writes to the case and the temp folder; anything else may
    # have been building a view, in the views database's folder too.
    places = (STORE.storage_places(views=not importing) if STORE is not None
              else [("the temp folder", tempfile.gettempdir())])
    return outcome, advice, places


def _disk_full_response(request: Request, exc: BaseException) -> JSONResponse:
    # One line for the caller (the jobs panel's row, a toast); the drives
    # and what to do go to the log.
    outcome, advice, places = _disk_full_account(request, exc)
    cause = diskspace.root_cause(exc)
    record_log("error", f"{request.method} {request.url.path} — {diskspace.message(outcome, advice, places)} "
                        f"[{type(cause).__name__}: {cause}]")
    return JSONResponse({"detail": diskspace.brief(outcome, places)}, status_code=507)


# FastAPI's answer to a form it could not parse, whatever the reason.
_BODY_PARSE_FAILED = "There was an error parsing the body"


def _passes_error_through(exc: StarletteHTTPException) -> bool:
    """Whether an HTTPException's detail is nothing but an error it was
    raised over — `raise HTTPException(400, str(e))` — or FastAPI's parse
    failure, which says less than that. Those are the ones rewritten when
    the disk is full. A route that wrote its own message ("Could not move
    the case file: …") keeps it: it knows what was being done."""
    if exc.detail == _BODY_PARSE_FAILED:
        return True
    return any(exc.detail == str(e) for e in diskspace.chain(exc) if e is not exc)


@app.exception_handler(StarletteHTTPException)
async def _http_error_handler(request: Request, exc: StarletteHTTPException):
    # Only a full disk is rewritten, and only where the route passed the
    # error's own text through — every other HTTPException goes out
    # exactly as FastAPI's own handler sends it.
    if exc.status_code < 500 and diskspace.is_disk_full(exc) and _passes_error_through(exc):
        return _disk_full_response(request, exc)
    return await http_exception_handler(request, exc)


@app.exception_handler(Exception)
async def _unhandled_error_handler(request: Request, exc: Exception):
    # Any route error that isn't an HTTPException / the two specific handlers
    # below lands here: record it (so it's visible in the app, not just the
    # terminal) and answer a clean 500 rather than a raw traceback.
    if diskspace.is_disk_full(exc):
        return _disk_full_response(request, exc)
    record_log("error", f"{request.method} {request.url.path} — {type(exc).__name__}: {exc}")
    return JSONResponse({"detail": f"Internal error: {exc}"}, status_code=500)


# A request that was already executing against the previous case's Store
# when a case switch closed it can't be salvaged — sqlite3 raises
# ProgrammingError("Cannot operate on a closed database") from whatever
# query it runs next. That's not a server bug, it's "the case you were
# talking to is gone": answer 409 with a message that says so, instead of
# letting it explode into a full 500 traceback in the console (seen in the
# wild with several browsers on one --host 0.0.0.0 server — one client
# switching cases while another was mid-request). Deliberately worded
# WITHOUT "expired": app.js's ensurePage auto-rebuilds on 409s whose
# message contains "expired", and a stale tab auto-rebuilding against the
# newly opened case could silently show the wrong case's data under the
# old tab's name. Any other ProgrammingError is a genuine bug and stays a
# 500.
#
# Structured, like the case guard's `case_changed`, because the commonest
# way to get here is not another window at all: it is this window's own
# case switch closing the Store under a request it sent a moment earlier
# (a Timeline build, a page of rows). core.js's caseRefused tells the two
# apart by the token the request carried and drops this one quietly; read
# as a bare string it was a toast telling the analyst to reload a window
# that was fine.
@app.exception_handler(sqlite3.ProgrammingError)
async def closed_database_handler(request: Request, exc: sqlite3.ProgrammingError):
    # JSONResponse with a `detail` key, matching HTTPException's shape —
    # core.js's api() reads err.message from detail.message.
    if "closed database" in str(exc).lower():
        return JSONResponse(
            {"detail": {"error": "case_closed",
                        "message": "The case this request targeted has been closed or switched — reload the page."}},
            status_code=409,
        )
    return JSONResponse({"detail": f"Internal error: {exc}"}, status_code=500)


# A write that names a table, tag or row this case no longer has — a
# second window acting on something the first deleted. The Store raises it
# before writing anything, so this is a clean refusal, not an error after
# the fact; 404 rather than 409 because no rebuild brings the thing back,
# and worded without "expired" for the reason the handler above gives.
@app.exception_handler(RecordGone)
async def record_gone_handler(request: Request, exc: RecordGone):
    return JSONResponse({"detail": str(exc)}, status_code=404)


# The read side of the same race: a request still in flight for a table
# another window (or this one, a moment earlier) just deleted. The Store's
# lookups say so as KeyError("No table N") / ("No merge N"), and a route
# that never expected its table to vanish mid-request let that out into
# the catch-all — a 500 "Internal error" and an error badge for something
# nobody did wrong. Only those two messages are matched: any other
# KeyError is still a bug, and is raised on to the catch-all — re-raised
# rather than handed to it, because only the propagated exception keeps
# its traceback in the terminal (and in the test client).
_GONE_TABLE_RE = re.compile(r"No (?:table|merge) -?\d+")


@app.exception_handler(KeyError)
async def gone_table_handler(request: Request, exc: KeyError):
    msg = exc.args[0] if exc.args and isinstance(exc.args[0], str) else ""
    if _GONE_TABLE_RE.fullmatch(msg):
        return JSONResponse({"detail": "That table is no longer in this case"}, status_code=404)
    raise exc


# An id, count or rid past SQLite's 64-bit INTEGER can't be bound as a
# parameter, and sqlite3 raises OverflowError for it — from any of the
# forty-odd routes that take an int straight from the path, query or body
# and hand it to a query. That is a request this server can't answer, not
# a defect in it, so it is the client's 400 rather than a 500 that blames
# the server; one handler instead of a bound on every int parameter, and
# keyed on sqlite3's own message so an OverflowError from anywhere else
# (date arithmetic, say) still surfaces as the bug it would be — raised on
# to the catch-all, as the KeyError handler above does and for its reason.
@app.exception_handler(OverflowError)
async def int_out_of_range_handler(request: Request, exc: OverflowError):
    if "too large to convert to SQLite" in str(exc):
        return JSONResponse({"detail": "A number in this request is out of range."},
                            status_code=400)
    raise exc


@app.exception_handler(OpCancelled)
async def op_cancelled_handler(request: Request, exc: OpCancelled):
    # 499 ("client closed request"): not an error and not the analyst's
    # fault — the frontend treats it as "keep what you had". Deliberately
    # not 4xx-per-endpoint: any cancellable operation can raise this.
    return JSONResponse({"detail": "Cancelled"}, status_code=499)


# ------------------------------------------------------------------ case guard
#
# A server has one case open, and any number of windows can be pointed at
# it. When one of them opens another case, the others are still showing the
# old one, and nothing on the wire said which case a request was about: a
# source id, a rid and a tag id are small numbers that every case reuses. So
# a window left on case A, after another window opened B on the same server,
# read B's rows under A's tabs and wrote its tags onto B's rows, on whatever
# line had the same rid. Reported as tags from one case "showing up in the
# other", applied to the wrong lines.
#
# Every request from a page carries the case its state belongs to
# (CASE_HEADER, from core.js's api(); `case_token` in the query for the
# downloads that are plain navigations), and a request naming any other
# case is refused, touching nothing, with a 409 the page turns into "this
# window is out of date". A request that names no case is let through: a
# script, the launcher, an older page.
#
# The token names the case FILE (realpath + normcase, the same canonical
# form as _same_case_path), not the Store: a window that outlives a restart
# of its server on the same case carries on as it always has; one that
# finds another case there is stopped.
CASE_HEADER = "X-Winnow-Case"

# What a window may still ask while its case isn't the one open here: the
# switch itself, the home screen's list, and the plumbing that has no case.
_CASE_FREE_PATHS = ("/api/case/open", "/api/case/current", "/api/case/quicklook/new",
                    "/api/cases", "/api/case_groups", "/api/presence", "/api/goodbye", "/api/version",
                    "/api/shutdown", "/api/restart", "/api/log")


@functools.lru_cache(maxsize=64)
def _case_token_for(path: str) -> str:
    canon = os.path.normcase(os.path.realpath(path))
    return hashlib.sha256(canon.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _case_token() -> str | None:
    """The open case's token, or None when no case is open."""
    s = STORE
    if s is None or s.closed:
        return None
    return _case_token_for(s.path)


def _open_case_brief() -> dict | None:
    """The open case as a page is told about it: what to call it, and its
    token. None when no case is open."""
    token = _case_token()
    if token is None:
        return None
    s = STORE
    return {"token": token, "name": "Quick look" if _is_temp_case(s.path) else _case_display_name(s.path)}


def _case_is_free(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in _CASE_FREE_PATHS)


# Added before the Host and client-header checks, so it runs after both
# (the last middleware added is the outermost): a page that may not talk
# to this server at all is refused before this says what case is open.
@app.middleware("http")
async def require_same_case(request: Request, call_next):
    claimed = request.headers.get(CASE_HEADER)
    navigation = False
    if not claimed:
        claimed = request.query_params.get("case_token")
        navigation = bool(claimed)
    path = request.url.path
    if claimed and path.startswith("/api/") and not _case_is_free(path) and claimed != _case_token():
        now = await run_in_threadpool(_open_case_brief)   # reads the case registry
        theirs = f"“{now['name']}”" if now else "no case"
        message = (f"This window is out of date: Winnow now has {theirs} open, opened from another "
                   "window. Nothing was changed. Reload this window to carry on.")
        if navigation:
            # A download is a plain navigation, so this page replaces the
            # app; it has to say what happened and how to get back.
            return HTMLResponse(
                "<!doctype html><meta charset='utf-8'><title>Winnow</title>"
                f"<p style='font:14px system-ui;margin:2em'>{html.escape(message)} "
                "<a href='/'>Back to Winnow</a></p>", status_code=409)
        return JSONResponse({"detail": {"error": "case_changed", "message": message, "open": now}},
                            status_code=409)
    return await call_next(request)


@app.middleware("http")
async def check_host_header(request: Request, call_next):
    """Refuse a Host this server was never meant to answer to. See
    ALLOWED_HOSTS — this is what keeps the client-header gate meaningful
    against a page that has made itself same-origin by rebinding DNS."""
    if not _host_is_allowed(request.headers.get("host", "")):
        return PlainTextResponse(
            "Unrecognised Host header. Reach Winnow at the address it printed "
            "on startup, or pass --allow-host if you front it with a name.",
            status_code=421,   # Misdirected Request
        )
    return await call_next(request)


@app.middleware("http")
async def require_client_header(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/"):
        if request.headers.get(CSRF_HEADER) != "1":
            return PlainTextResponse(
                "Missing required client header — this endpoint can't be called cross-origin.",
                status_code=403,
            )
    return await call_next(request)


@app.middleware("http")
async def no_cache_static(request: Request, call_next):
    """StaticFiles sends Last-Modified/ETag but no Cache-Control, which
    leaves the browser free to serve a stale index.html/app.js/style.css
    from its own disk cache for an unbounded time — even across a normal
    reload, only a hard refresh forces it to re-check. There's no build
    step or content-hashed filenames here (CLAUDE.md: airgapped, no build
    step) to cache-bust with, and this app's own static assets change
    often during active use — so force revalidation on every load instead.
    Still cheap: browsers get a 304 back from StaticFiles' own ETag/
    Last-Modified support when nothing actually changed, so this doesn't
    mean re-downloading the file every time, just always double-checking."""
    response = await call_next(request)
    # /plugin_assets/ gets the same treatment as /static/ for the same
    # reason — a plugin's tab JS changes during development, and a stale
    # cached module is the same class of confusing non-bug. (import() also
    # carries a ?v=<gen> cache-buster, but that only changes when the
    # registry reloads, not on every save while iterating on a tab.)
    if request.url.path.startswith(("/static/", "/plugin_assets/")) or request.url.path == "/":
        response.headers["Cache-Control"] = "no-cache"
    return response


class _InflightCounter:
    """In-flight request counting for idle shutdown, as plain ASGI.

    It used to ride the no-cache middleware above, which is a
    BaseHTTPMiddleware — and there `call_next` returns as soon as the
    response HEADERS exist; the body streams after the middleware has
    already returned. So a multi-minute CSV export, the very download this
    hold exists to protect, stopped counting the moment it started, and
    idle shutdown could begin under it. A raw ASGI wrapper's `await` only
    returns once the app has sent its last body chunk, which is the
    meaning the count needs.

    /api/presence is excluded: its response streams for the LIFETIME of a
    page, so counting it would read as "busy" forever; it has its own
    stream counter. Added after every @app.middleware above, which makes
    it the outermost layer — it sees the whole response, whatever the
    others do to it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") == "/api/presence":
            return await self.app(scope, receive, send)
        PRESENCE.inflight += 1
        try:
            await self.app(scope, receive, send)
        finally:
            PRESENCE.inflight -= 1


app.add_middleware(_InflightCounter)


def store() -> Store:
    # 400, not 500: nothing is broken — the request needs a case and there
    # isn't one open yet (the home screen, or a stale tab after a close).
    if STORE is None:
        raise HTTPException(400, "No case file open")
    return STORE


def _default_tags_tuples() -> list[tuple]:
    return WS.tags.as_tuples()


def _open_store(path: str) -> Store:
    # Every Store this server opens comes through here, so this is the
    # backstop for any door that forgets: an EXISTING file must already
    # be a case (is_winnow_case_file says why). A path that does not
    # exist yet is a new case, which is the only thing Store may create.
    if os.path.exists(path) and not is_winnow_case_file(path):
        raise ValueError(f"{path} is not a Winnow case file — opening it would write into it")
    return Store(path, default_tags=_default_tags_tuples())


# ------------------------------------------------------------------ schemas

class ViewSpec(BaseModel):
    source_id: int
    filters: list[dict] = []
    sort: list[dict] = []
    search: str = ""
    search_mode: str = "contains"  # "contains" | "regex" | "advanced"
    search_terms: list[dict] = []  # advanced mode: [{term, connector: "AND"|"OR", exclude: bool}]
    filter_tree: dict | None = None  # guided filter-builder tree; group/cond/raw nodes
    tags: list = []
    time_range: dict | None = None  # {enabled, column, start, end} — see _compile_where; survives filter/preset changes
    hide_empty_rows: bool = False   # the table menu's toggle — rows with every column NULL/'' are dropped; see _compile_where
    dedupe_columns: list[str] = []  # "Hide duplicate rows": one row per set matching in all of these (the visible columns) — see Store._dedupe_columns
    op_token: str | None = None  # client-generated cancel handle — see Store.cancel_op


class TagWrite(BaseModel):
    source_id: int = 0
    rids: list[int] = []
    pairs: list[list[int]] | None = None  # [[source_id, rid], ...] — merged-view tagging, mixed real sources
    tag_id: int
    on: bool = True


class TagDef(BaseModel):
    id: int | None = None
    name: str
    color: str = "#8899aa"
    hotkey: str | None = None


class NoteWrite(BaseModel):
    source_id: int
    rid: int
    note: str = ""


class LayoutWrite(BaseModel):
    source_id: int
    payload: dict


class SqlQuery(BaseModel):
    """Rows inline, capped — winnow.api.sql and dashboards. The SQL pane
    has no cap and goes through /api/sql/run instead, which holds its
    rows server-side; this default is what keeps an uncapped answer from
    ever being one JSON response here by omission."""
    sql: str
    limit: int = 5000
    # The run's one-shot id (jobs.js opToken), so the busy chip's Cancel
    # reaches it through /api/cancel_op. Optional: a run without one is
    # still stopped by its client leaving, or by shutdown.
    op_token: str | None = None


class SqlRun(BaseModel):
    sql: str
    op_token: str | None = None   # the pane's Stop and the busy chip's Cancel, through /api/cancel_op
    release: list[str] = []       # the result(s) this run replaces — see Store.run_sql_result


class IngestPath(BaseModel):
    path: str
    name: str | None = None
    delimiter: str | None = None
    build_fts: bool = True
    has_header: bool = True
    # One per column, in order; None leaves that column to the import's own
    # inference (the preview sends only the types the analyst picked)
    column_types: list[str | None] | None = None
    folder_id: int | None = None   # the table folder to file the new table in (GET /api/folders); None = top level


class IngestJsonPath(BaseModel):
    path: str
    name: str | None = None
    flatten_mode: str = "none"
    flatten_depth: int = 0
    build_fts: bool = True
    folder_id: int | None = None   # as IngestPath's


class IngestPluginPath(BaseModel):
    path: str
    format_id: str          # namespaced "<plugin>.<format>" — see GET /api/plugins
    name: str | None = None
    options: dict = {}      # values for the format's declared options
    build_fts: bool = True
    folder_path: str | None = None   # directory import: the on-disk subfolder to file this under
    folder_id: int | None = None     # the table folder to file it in (folder_path nests beneath it)


class DirectoryScan(BaseModel):
    root: str
    recursive: bool = True
    extensions: list[str] | None = None
    include_patterns: list[str] = []
    exclude_patterns: list[str] = []
    filename_patterns: list[str] = []  # plugin formats' bare-name patterns ($MFT, $J) — see scan_import_directory


class ImportProfileWrite(BaseModel):
    id: int | None = None
    name: str
    extensions: list[str] | None = None
    include_patterns: list[str] = []
    exclude_patterns: list[str] = []
    recursive: bool = True
    # How the "other text files" type's files are split: None reads them
    # one line per row (raw text), else they import delimited on this.
    text_delimiter: str | None = None
    text_has_header: bool = False


class CaseOpen(BaseModel):
    path: str
    force: bool = False  # open even though another Winnow holds it — see probe_case_lock


class CaseCreate(BaseModel):
    path: str
    name: str
    group: str = ""
    notes: str = ""
    # Register a case file that is already there, and nothing else — the
    # home screen's "Open existing case file…". Without it a missing path
    # is a new case, created (+ New case).
    must_exist: bool = False


class CaseUpdate(BaseModel):
    name: str | None = None
    group: str | None = None
    notes: str | None = None


# ------------------------------------------------------------------- routes

def _case_display_name(path: str) -> str:
    """The name shown in the UI (brand button, home screen list) for a case
    file — whatever's registered in workspace/cases.json, falling back to
    the bare filename for the (normally unreachable) case where a Store got
    opened without ever going through CaseRegistry.create."""
    rec = WS.cases.find_by_path(path)
    return rec["name"] if rec else os.path.splitext(os.path.basename(path))[0]


@app.get("/api/case/current")
def api_case_current():
    if STORE is None:
        return {"open": False, "case_token": None}
    # case_token is what the page sends back on every request from here on
    # (see the case guard): the case its state belongs to.
    rec = WS.cases.find_by_path(STORE.path) or {}
    group = rec.get("group") or ""
    return {"open": True, "path": STORE.path, "name": _case_display_name(STORE.path),
            "temp": _is_temp_case(STORE.path), "case_token": _case_token(),
            # The folder browser pins the group's folders for every case in
            # the group (Import → Add from this machine…, Import a folder).
            "group": group, "group_folders": WS.cases.group_folder_paths(group)}


# ------------------------------------------------------------ group folders
#
# The folders a case group files under — see CaseRegistry's group folder
# section in winnow/workspace.py. The first comes from the group's first
# case; more are added, removed and reordered from the group's list on the
# home screen.

def _file_in_group(rec: dict) -> dict:
    """After a case is created in a group or moved into one: a group with
    no folder takes this case's."""
    if rec.get("group"):
        WS.cases.claim_group_folder(rec["id"])
    return rec


class GroupFoldersBody(BaseModel):
    group: str
    add: str | None = None
    remove: str | None = None
    make_first: str | None = None


@app.get("/api/case_groups")
def api_case_groups():
    return {"groups": WS.cases.group_folders()}


@app.post("/api/case_groups/folders")
def api_case_group_folders(body: GroupFoldersBody):
    """One change to a group's folders: add one, remove one, or make one
    the first, where new cases in the group start."""
    group = (body.group or "").strip()
    if not group:
        raise HTTPException(400, "Name the group")
    ops = [k for k in ("add", "remove", "make_first") if (getattr(body, k) or "").strip()]
    if len(ops) != 1:
        raise HTTPException(400, "Say one change: add, remove or make_first")
    if not any(c.get("group") == group for c in WS.cases.list()):
        raise HTTPException(404, f"No case is in a group named {group}")
    folder = getattr(body, ops[0]).strip()
    if ops[0] == "add":
        folder = os.path.abspath(os.path.expanduser(folder))
        if not os.path.isdir(folder):
            raise HTTPException(400, f"No folder at {folder}")
    elif not any(os.path.normcase(p) == os.path.normcase(os.path.abspath(folder))
                 for p in WS.cases.group_folder_paths(group)):
        raise HTTPException(404, f"{folder} is not one of {group}’s folders")
    WS.cases.edit_group_folders(group, **{ops[0]: folder})
    return api_case_groups()


# ------------------------------------------------------------ quick-look cases
#
# A file opened through an OS file association lands in a TEMPORARY case:
# the analyst is looking at one artifact, and making them name and file a
# case first is exactly the friction the association exists to remove. A
# temp case is an ordinary case file in <cases_dir>/quicklook/ — temp-ness
# is a fact about the path, not a flag anywhere, so it survives restarts
# and needs no state. It stays out of the home screen's registry until the
# analyst saves it; from the banner they can name it (the file moves out of
# quicklook/ and registers), push its tables into an existing case
# (copy_sources_to), or discard it.

def _default_cases_dir() -> str:
    """Where case files go until the analyst picks a folder: cases/ in the
    install root, beside server.py — wherever the server was started
    from. The first-run prompt shows and stores this exact path."""
    return str(paths.INSTALL_ROOT / "cases")


def _cases_dir() -> str:
    configured = os.environ.get("WINNOW_CASES_DIR") or WS.machine_prefs.get("cases_dir")
    base = configured or _default_cases_dir()
    return os.path.abspath(os.path.expanduser(base))


QUICKLOOK_DIRNAME = "quicklook"


def _is_temp_case(path: str) -> bool:
    return os.path.basename(os.path.dirname(os.path.abspath(path))) == QUICKLOOK_DIRNAME


def _same_case_path(a: str, b: str) -> bool:
    """Whether two spellings name the same case file. realpath + normcase,
    the same canonical form case_lock_path uses: a case reached through a
    symlink (or, on Windows, in other letter case) is the case it points
    at, and comparing abspaths called it a different one."""
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _remove_case_file(path: str) -> None:
    """Delete a case file and what lives beside it: SQLite's -wal/-shm
    (left behind whenever the last connection to it didn't close cleanly)
    and a stale .winnow-lock marker. Deleting only the .db-winnow left
    those three in the cases folder for good, the lock marker under a name
    no case would ever own again."""
    for p in (path, path + "-wal", path + "-shm", case_lock_path(path)):
        with contextlib.suppress(OSError):
            os.remove(p)


def _new_temp_case_path() -> str:
    d = os.path.join(_cases_dir(), QUICKLOOK_DIRNAME)
    os.makedirs(d, exist_ok=True)
    # The pid as well as the time: "doesn't exist yet" is checked here and
    # the file only made when the case opens, so two Winnows started by
    # double-clicks in the same second picked the same name and opened ONE
    # quick look between them, each importing its file into the other's.
    stamp = __import__("datetime").datetime.now().strftime("%Y%m%d-%H%M%S")
    stamp = f"{stamp}-{os.getpid()}"
    path = os.path.join(d, f"quicklook-{stamp}{CASE_SUFFIX}")
    n = 1
    while os.path.exists(path):
        path = os.path.join(d, f"quicklook-{stamp}-{n}{CASE_SUFFIX}")
        n += 1
    return path


# Every table whose contents can only exist because someone did something.
# The sweep keeps a quick-look case forever if ANY of them has a row.
#
# Deliberately not here: `open_tabs` and `tag_defs`, which a fresh case is
# born with (1 and 3 rows), `sources`, which every quick-look has by
# definition, `subset_rids`, which only ever accompanies a `sources` row (a
# subset table with nothing tagged or noted on it is a derived copy of rows
# the case already had, not work — see docs/notes/server.md), and
# `layouts`/`case_settings`/`plugin_ui_state`, which are incidental UI state
# rather than findings (a plugin tab's saved sheet definitions are the shape
# of a question, and the rows they would produce are still in the case
# whether or not the sweep keeps it).
# Everything else in the case file got there because an analyst
# — or a plugin acting for them — put it there.
_WORK_TABLES = (
    "row_tags", "row_notes", "sessions",        # the original three
    "case_notes", "case_variables",
    "dashboards", "dashboard",                  # `dashboard` is the pre-rename single-row table
    "derived_columns", "filter_presets", "merges",
    "saved_views",                              # gone from new case files; an old one may still have rows
    "source_folders", "watchlist", "sql_tabs", "sql_history",
)


def _case_holds_work(conn) -> bool:
    """Whether this case file contains anything worth keeping. Errs toward
    True: a janitor that can eat findings is worse than the disk it saves."""
    present = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    for t in _WORK_TABLES:
        if t in present and conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]:
            return True
    # A plugin's own tables (plugin:<fs_name>:<table>) are case data too —
    # an LLM plugin's chat transcript is often the ONLY thing in a
    # quick-look, and it was being swept as "no analysis".
    return any(n.startswith("plugin:") for n in present)


def _sweep_quicklook(max_age_days: int = 7) -> int:
    """Delete abandoned quick-look cases: old, unlocked, and holding no
    analysis at all (see _case_holds_work). Anything with work in it is
    kept forever — a janitor that can eat findings is worse than the disk
    it saves."""
    d = os.path.join(_cases_dir(), QUICKLOOK_DIRNAME)
    if not os.path.isdir(d):
        return 0
    cutoff = __import__("time").time() - max_age_days * 86400
    removed = 0
    for fn in os.listdir(d):
        # New quick-looks are CASE_SUFFIX; ".db" keeps sweeping the ones a
        # pre-change build left in this directory.
        if not (fn.endswith(CASE_SUFFIX) or fn.endswith(".db")):
            continue
        path = os.path.join(d, fn)
        try:
            if os.path.getmtime(path) > cutoff or probe_case_lock(path):
                continue
            # Only ever a CASE file. _case_holds_work reads "none of the
            # work tables" as empty, which is also what a browser History
            # database or any other SQLite file dropped here looks like —
            # and the janitor has no business deleting those at all.
            if not is_winnow_case_file(path):
                continue
            conn = sqlite3.connect(paths.sqlite_peek_uri(path), uri=True)
            try:
                busy = _case_holds_work(conn)
            finally:
                conn.close()
            if busy:
                continue
            for suffix in ("", "-wal", "-shm"):
                with contextlib.suppress(OSError):
                    os.remove(path + suffix)
            with contextlib.suppress(OSError):
                os.remove(path + ".winnow-lock")
            removed += 1
        except (OSError, sqlite3.Error):
            # One file the sweep can't read is not proven empty, so it is
            # kept — and it is that file's problem, not the end of the
            # sweep (a corrupt one used to stop it for every file after).
            continue
    return removed


_SHUTDOWN_ONCE = threading.Lock()


def _trigger_shutdown() -> None:
    """Deliver SIGINT to this process shortly after the response flushes.

    A separate function so tests can monkeypatch it instead of killing the
    pytest process. signal.raise_signal rather than os.kill because it also
    works on Windows (where SIGINT can't be delivered via kill); uvicorn
    treats it exactly like Ctrl+C — graceful shutdown, so _lifespan's
    Store.close() still runs and the views scratch files are deleted. The
    short delay is what lets the HTTP response reach the browser first.

    Once only: uvicorn reads a SECOND SIGINT as the impatient Ctrl+C and
    force-quits, skipping the lifespan — Store.close() never runs, the
    case lock and views file are left behind. Two windows pressing Shut
    down together, or the idle monitor firing during one, must not be
    that."""
    import signal
    if not _SHUTDOWN_ONCE.acquire(blocking=False):
        return
    threading.Timer(0.3, lambda: signal.raise_signal(signal.SIGINT)).start()


# ------------------------------------------------------------ restart
#
# An update replaces the program files under a server that has already
# imported the old ones, so the new version only runs once the process
# starts again. POST /api/restart does that from Settings → Updates: the
# same graceful shutdown as Shut down (_trigger_shutdown), then main(),
# once uvicorn has returned and _lifespan has closed the case, starts
# Winnow again (_relaunch) on the same port and the same case, with no new
# window. The windows already open reload themselves when the new server
# answers (connection.js awaitRestart), which they tell by BOOT_ID.

# Which run of this server is answering. A restart on POSIX keeps the pid
# (execve), so the pid can't say a window is talking to the new one.
BOOT_ID = secrets.token_hex(8)
# main()'s parsed arguments, launch environment and working directory:
# what _relaunch starts again with. None when main() never ran (a bare
# `uvicorn server:app`, the test client), and then nothing can restart.
_LAUNCH: dict | None = None
# The socket main() serves on, so a restart can hand it down.
_LISTENER: socket.socket | None = None
# The case _lifespan closed on the way out, which a restart reopens.
_LAST_CASE: str | None = None
# Set by POST /api/restart: main() relaunches once uvicorn has returned,
# handing `listener` (a second handle on _LISTENER) to the next process.
_RESTART: dict = {"requested": False, "listener": None}
_RESTART_LOCK = threading.Lock()
# Where a restarting Winnow tells the next one which inherited socket is
# its listener (_adopt_listener).
_LISTENER_ENV = "WINNOW_LISTENER"
# How long a restarted Winnow that couldn't take over the listener keeps
# trying to bind the port by number while the old process lets go of it.
RESTART_BIND_S = 15.0
# How long the "does the new version start" check may take.
RESTART_CHECK_S = 60.0


def _restart_blocker() -> str | None:
    """Why this server can't start itself again, or None if it can."""
    if _LAUNCH is None:
        return ("This Winnow wasn't started with \"python server.py\", so it can't start "
                "itself again. Restart it the way you started it.")
    return None


def _new_version_problem() -> str | None:
    """Why the program files on disk now would not start, or None.

    A restart runs whatever an update just installed. A new version that
    needs a package this Python doesn't have (what the wiki's "pip install
    -r requirements.txt after an update" is about) would stop the server
    the analyst was working in and never bring it back. `server.py --help`
    imports everything a start imports and stops before it touches a port,
    a case or a window, under the interpreter and environment the restart
    would use."""
    launch = _LAUNCH
    try:
        r = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--help"],
            env=launch["env"], cwd=launch["cwd"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=RESTART_CHECK_S,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"Couldn't check that the installed version of Winnow starts ({e})."
    if r.returncode == 0:
        return None
    lines = (r.stderr or r.stdout or "").strip().splitlines()
    detail = lines[-1] if lines else f"exit code {r.returncode}"
    return (f"The installed version of Winnow doesn't start ({detail}). Run "
            "\"pip install -r requirements.txt\" in the Winnow folder, then restart Winnow; "
            "\"python update.py --rollback\" puts the previous version back.")


def _relaunch_argv(args: argparse.Namespace, case: str | None) -> list[str]:
    """The command line that starts this server again: the same
    interpreter and address, the case it had open when it stopped (not the
    --case it started with, since the analyst may have opened another
    since), and no window, because the ones already open reload
    themselves. What a start DID rather than what it is stays behind:
    --open and --assoc would import their files a second time (--folder
    only says where --open's go), and --force
    was for a lock this process has just let go of."""
    argv = [sys.executable, str(Path(__file__).resolve()),
            "--host", args.host, "--port", str(args.port), "--no-browser"]
    for h in args.allow_host:
        argv += ["--allow-host", h]
    for d in args.plugins_dir:
        argv += ["--plugins-dir", d]
    if args.no_idle_shutdown:
        argv.append("--no-idle-shutdown")
    if case:
        argv += ["--case", os.path.abspath(case)]
    return argv


def _relaunch(in_place: bool = os.name != "nt") -> int:
    """Start Winnow again in place of this process, once it has shut down:
    the case lock and views file are released by then, so the new process
    finds them as a fresh start would. Returns the exit code to leave with.

    POSIX replaces the process (execve), so its pid, its terminal and
    whatever launched it all carry on. Windows has no exec: os.execv
    starts a new process and lets the old one go, so a terminal would
    return to its prompt with the server still writing into it. There the
    new process is started and this one waits for it and leaves with its
    exit code, which keeps the console, the launcher and Ctrl+C as they
    were. Either way the listening socket goes with it (_adopt_listener).
    `in_place` picks between the two, so tests can run Windows' way here."""
    launch = _LAUNCH
    # Back where it started (a plugin may have moved it), so the relative
    # paths in its command line mean what they meant then.
    with contextlib.suppress(OSError):
        os.chdir(launch["cwd"])
    argv = _relaunch_argv(launch["args"], _LAST_CASE)
    env = dict(launch["env"])
    sock = _RESTART["listener"]
    if sock is not None and not _release_completion_port(sock):
        # The next process couldn't serve on it: let the port go, and
        # have that one bind it by number (_adopt_listener's retries).
        sock.close()
        sock = None
        env[_LISTENER_ENV] = "port"
    if sock is not None:
        sock.set_inheritable(True)
        env[_LISTENER_ENV] = str(sock.fileno())
    print("Restarting Winnow" + (f" on {_LAST_CASE}" if _LAST_CASE else "") + " …", flush=True)
    console.drain()
    try:
        if in_place:
            os.execve(argv[0], argv, env)
        # close_fds=False is what lets the socket through: Python makes
        # every other handle non-inheritable, so only it and the standard
        # handles go.
        proc = subprocess.Popen(argv, env=env, close_fds=False)
    except OSError as e:
        print(f"ERROR: Winnow could not start again: {e}\n"
              "  Start it the way you usually do.", file=sys.stderr, flush=True)
        console.drain()
        return 1
    if sock is not None:
        sock.close()
    while True:
        try:
            return proc.wait()
        except KeyboardInterrupt:
            # The console's Ctrl+C reached the new process too, which shuts
            # down on it. Wait for that rather than leaving it behind.
            continue


def _release_completion_port(sock: socket.socket) -> bool:
    """Untie `sock` from the I/O completion port this process's event loop
    tied it to, so the next process's loop can tie it to its own. False if
    it is still tied.

    asyncio serves through a completion port on Windows, and a socket
    belongs to at most one for as long as it is open. It is the socket
    that is tied, not the handle, so the handle the next Winnow inherits
    is tied to this process's port too, closed loop or not, and that
    server's first accept fails ("[WinError 87] The parameter is
    incorrect"): it starts, says where, and never answers. Windows 8.1
    added the one way to untie it, FileReplaceCompletionInformation with
    no port. Elsewhere there is nothing to untie."""
    if os.name != "nt":
        return True
    import ctypes
    from ctypes import wintypes

    class IoStatusBlock(ctypes.Structure):
        _fields_ = [("status", ctypes.c_void_p), ("information", ctypes.c_size_t)]

    class CompletionInformation(ctypes.Structure):
        _fields_ = [("port", wintypes.HANDLE), ("key", ctypes.c_void_p)]

    file_replace_completion_information = 61
    try:
        set_info = ctypes.WinDLL("ntdll").NtSetInformationFile
    except (OSError, AttributeError):
        return False
    set_info.restype = ctypes.c_long
    set_info.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                         wintypes.ULONG, ctypes.c_int]
    info = CompletionInformation()
    status = set_info(sock.fileno(), ctypes.byref(IoStatusBlock()), ctypes.byref(info),
                      ctypes.sizeof(info), file_replace_completion_information)
    return status == 0


def _adopt_listener(handle: str, host: str, port: int | None) -> socket.socket:
    """The listening socket a restarting Winnow handed down (_relaunch).

    Taken over rather than bound again, so the port is never free in
    between: nothing else can take it, and a window asking for the new
    server while the old one is still stopping waits in the socket's
    backlog instead of being refused. A Windows socket closed under
    SO_EXCLUSIVEADDRUSE can also keep its port from being bound again for
    as long as its last connections linger. If it can't be taken over, the
    port is bound by number, retried while the old process lets go."""
    try:
        sock = socket.socket(fileno=int(handle))
    except (ValueError, OSError):
        sock = None
    if sock is not None:
        if port is None or sock.getsockname()[1] == port:
            # Not on to anything this process starts (a plugin's helper).
            sock.set_inheritable(False)
            return sock
        sock.detach()   # somebody else's descriptor: leave it be
    deadline = time.monotonic() + RESTART_BIND_S
    while True:
        try:
            return _claim_port(host, port)
        except socket.gaierror:
            raise
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)


class UpdateCheck(BaseModel):
    """`dev` asks for the tip of the develop branch rather than the latest
    release — `update.py --dev --check`, reached from Settings → Updates
    only by an Alt+right-click nothing on screen mentions (buildUpdatesPanel
    in settings.js says why). No body is the release check."""
    dev: bool = False


class UpdateApply(BaseModel):
    """Applying is a separate, explicit POST from checking — a check must
    never be able to install anything as a side effect. `dev` syncs to
    the develop tip instead, as UpdateCheck's does."""
    confirm: bool = False
    dev: bool = False


def _presence_open(page: str = "") -> None:
    """A window is here. Clearing said_goodbye matters when several are
    open: one closing must not put the survivors on the closed-window
    fuse."""
    PRESENCE.streams += 1
    PRESENCE.ever_connected = True
    PRESENCE.said_goodbye = False
    if page:
        PRESENCE.pages[page] = PRESENCE.pages.get(page, 0) + 1


def _presence_close(page: str = "") -> None:
    """A stream ended. Whether that reads as a closed window (the short
    fuse) or a suspended one (the long one) is decided HERE, at the moment
    the count reaches zero, by whether the page that just went is one that
    said goodbye.

    It used to be one flag that only a NEW stream cleared, so with two
    windows open, closing one left its goodbye standing; when the survivor
    later went quiet — a suspended tab, a sleeping laptop — the server took
    the two-minute fuse and exited under a window that was still there.
    Clearing the flag whenever a stream ends with others still open fixes
    the order in which the goodbye arrives first, but not the other one,
    and the other one is likelier: this close runs on the event loop the
    moment the socket drops, while the goodbye is a separate request. A
    goodbye landing after its own stream has gone looks exactly like one
    from the survivor — unless both name their page, which is what the
    page id connection.js sends on each is for."""
    PRESENCE.streams -= 1
    if page:
        left = PRESENCE.pages.get(page, 0) - 1
        if left > 0:
            PRESENCE.pages[page] = left
        else:
            PRESENCE.pages.pop(page, None)
    if PRESENCE.streams == 0:
        PRESENCE.last_zero = time.monotonic()
        if page:
            PRESENCE.said_goodbye = page in PRESENCE.farewells
            PRESENCE.last_gone = page
    else:
        # A window remains, so no goodbye heard so far was the last one's.
        PRESENCE.said_goodbye = False
    if page and page not in PRESENCE.pages:
        PRESENCE.farewells.discard(page)


def _presence_page(page: str) -> str:
    # A label the client makes up per page load; only ever compared, so a
    # long one is cut rather than refused.
    return (page or "")[:64]


@app.get("/api/presence")
async def api_presence(page: str = ""):
    """The connection every page holds open so the server knows a browser
    is attached. EventSource on the client, a comment-ping stream here —
    no data ever flows, the CONNECTION is the message. Disconnect is
    noticed at the next ping (≤15s), which is well inside the idle grace.
    `page` names the page load, so its goodbye can be matched to it.

    One thing does flow: a `case` event naming the case open here, when the
    stream opens and whenever it changes. That is how a window learns that
    another window switched this server to a different case, before it
    asks for anything (the case guard refuses it then, too); and how one
    that reconnects to a server restarted on another case finds out."""
    page = _presence_page(page)

    async def stream():
        _presence_open(page)
        wake = asyncio.Event()
        PRESENCE.wakers.add(wake)
        PRESENCE.loop = asyncio.get_running_loop()
        said = object()   # nothing said about the case yet
        try:
            while not PRESENCE.closing:
                wake.clear()
                if _case_token() != said:
                    now = await run_in_threadpool(_open_case_brief)   # reads the case registry
                    said = now["token"] if now else None
                    yield f"event: case\ndata: {json.dumps(now)}\n\n"
                else:
                    yield ": ping\n\n"
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(wake.wait(), 15)
            # Said, not just dropped: a page that only sees its stream end
            # tells the analyst the connection was lost. Non-empty data, or
            # EventSource never dispatches the event. A restart names the
            # run that is going, so the page can tell when the next answers.
            if _RESTART["requested"]:
                yield f"event: restart\ndata: {BOOT_ID}\n\n"
            else:
                yield "event: shutdown\ndata: shutdown\n\n"
        finally:
            PRESENCE.wakers.discard(wake)
            _presence_close(page)
    return StreamingResponse(stream(), media_type="text/event-stream")


def _announce_case() -> None:
    """Wake every presence stream to say which case is open now. Called by
    each route that swaps STORE, from a worker thread, so the waking is
    handed to the loop the streams wait on."""
    loop = PRESENCE.loop
    if loop is not None:
        with contextlib.suppress(RuntimeError):   # that loop has closed
            loop.call_soon_threadsafe(_wake_presence_streams)


def _wake_presence_streams() -> None:
    for wake in PRESENCE.wakers:
        wake.set()


def _end_presence_streams() -> None:
    """End every presence stream, because the server is going down.

    uvicorn's graceful shutdown waits for every open connection to finish
    its response BEFORE it runs the lifespan's shutdown half, and a
    presence stream's response never finishes — that is its whole job. So
    Shut down answered {"ok": true}, the page said "Winnow is off", and the
    process ran on, case lock held, until the analyst closed the last
    window: the very window that pressed the button holds a stream. Ctrl+C
    and SIGTERM waited the same way. Runs on the event loop, from
    _Server.shutdown in main(), before uvicorn starts waiting."""
    PRESENCE.closing = True
    for wake in list(PRESENCE.wakers):
        wake.set()


@app.get("/api/presence/others")
async def api_presence_others(page: str = ""):
    """How many OTHER windows are using this server — what Shut down
    names before it asks, since stopping the server stops those too.
    `page` is the asking window's id (connection.js); a stream that came
    with no id (an older client) counts as a window of its own. `async`
    for the same reason as the goodbye: presence is read on the loop."""
    page = _presence_page(page)
    unnamed = max(PRESENCE.streams - sum(PRESENCE.pages.values()), 0)
    return {"others": sum(1 for p in PRESENCE.pages if p != page) + unnamed}


@app.post("/api/goodbye")
async def api_goodbye(page: str = ""):
    """A page reporting that it is closing (connection.js sends this on
    pagehide with keepalive, so it survives the unload). Without it the
    server cannot tell a closed window from a suspended one and has to
    assume the analyst may come back — see SUSPENDED_EXIT_S.

    `async` so it runs on the event loop with the stream hooks above: the
    presence record is only ever touched from one thread. A goodbye whose
    page is still streaming is remembered until that stream closes (which
    decides); one whose page already went counts only if that page was the
    last to go. One naming no page — a client that predates the page id —
    is taken as the last window's, which is what this always assumed."""
    page = _presence_page(page)
    if not page:
        PRESENCE.said_goodbye = True
    elif page in PRESENCE.pages:
        PRESENCE.farewells.add(page)
    elif PRESENCE.streams == 0 and PRESENCE.last_gone == page:
        PRESENCE.said_goodbye = True
    return {"ok": True}


# ------------------------------------------------------------- across cases
#
# One writable case, N read-only readers (winnow/multicase.py). These
# routes never write to another case and never take its lock, so they work
# while another Winnow has it open — which is the normal state when an
# analyst is working a set of hosts.

class MultiCaseBody(BaseModel):
    paths: list[str] = []          # case files; empty means every registered case
    values: list[str] | None = None
    sql: str | None = None
    start: str = ""
    end: str = ""
    limit: int = 5000


def _multicase_paths(body: MultiCaseBody) -> tuple[list[str], dict[str, str]]:
    """The cases to read, and their registry names. Restricted to the
    REGISTERED cases: these routes take a path from the browser, and the
    case list is the analyst's own statement of what they work on."""
    known = {c["path"]: (c.get("name") or os.path.basename(c["path"])) for c in WS.cases.list()}
    if body.paths:
        unknown = [p for p in body.paths if p not in known]
        if unknown:
            raise HTTPException(400, f"Not a registered case: {unknown[0]}")
        paths = list(body.paths)
    else:
        paths = list(known)
    # The open case reads from its own Store, not from a second connection.
    here = STORE.path if STORE is not None and not STORE.closed else None
    paths = [p for p in paths if p != here]
    return paths, known


@app.get("/api/multicase/cases")
def api_multicase_cases():
    """Registered cases this session can read, with the open one marked."""
    here = STORE.path if STORE is not None and not STORE.closed else None
    out = []
    for c in WS.cases.list():
        out.append({"path": c["path"], "name": c.get("name") or os.path.basename(c["path"]),
                    "group": c.get("group") or "", "is_open": c["path"] == here,
                    "exists": os.path.isfile(c["path"])})
    return {"cases": out, "attach_budget": multicase.ATTACH_BUDGET}


@app.post("/api/multicase/sweep")
async def api_multicase_sweep(body: MultiCaseBody):
    """A: where else did these values land. Defaults to this case's
    watchlist, which is the question an analyst already has written down."""
    paths, names = _multicase_paths(body)
    values = [v for v in (body.values or []) if str(v).strip()]
    if not values:
        if STORE is None or STORE.closed:
            raise HTTPException(400, "Give some values, or open a case with a watchlist")
        values = [i["value"] for i in await run_in_threadpool(STORE.list_indicators)]
    if not values:
        raise HTTPException(400, "No values to look for — add some IOCs to the watchlist first")
    try:
        cases = await run_in_threadpool(
            multicase.sweep_values, paths, values, names=names, limit_per_case=min(body.limit, 500))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"values": values, "cases": cases,
            "total_hits": sum(len(c["hits"]) for c in cases)}


@app.post("/api/multicase/sql")
async def api_multicase_sql(body: MultiCaseBody):
    """B: one read-only SELECT across several cases, attached as c1, c2…"""
    paths, names = _multicase_paths(body)
    try:
        return await run_in_threadpool(
            multicase.query_across, paths, body.sql or "", limit=body.limit, names=names)
    except (ValueError, multicase.NotACaseFile) as e:
        # Analyst-actionable: a forbidden statement, too many cases, an
        # empty query. The 400-vs-500 split the rest of the app keeps.
        raise HTTPException(400, str(e))
    except sqlite3.Error as e:
        raise HTTPException(400, f"SQL error: {e}")


@app.post("/api/multicase/schema")
async def api_multicase_schema(body: MultiCaseBody):
    paths, names = _multicase_paths(body)
    try:
        return {"schema": await run_in_threadpool(multicase.schema_across, paths, names)}
    except (ValueError, multicase.NotACaseFile) as e:
        raise HTTPException(400, str(e))


@app.post("/api/multicase/timeline")
async def api_multicase_timeline(body: MultiCaseBody):
    """C: several cases on one timeline. Read-only — acting on a row means
    opening it in the case that owns it."""
    paths, names = _multicase_paths(body)
    return await run_in_threadpool(
        multicase.timeline_across, paths, start=body.start, end=body.end,
        limit=min(body.limit, 20000), names=names)


@app.get("/api/version")
def api_version():
    """What this install is. Cheap and unauthenticated on purpose: an
    analyst writing up a case needs to be able to state the tool version
    without going digging.

    `source` distinguishes a release from a develop-branch sync. It
    matters because version.py on develop still reads as the last
    released number while the code around it has moved on — so a beta
    tester who reported only "0.1.0" would be describing a build nobody
    can reproduce."""
    src = updater.installed_source()
    # `pid` says WHICH Winnow answered: main() opens its window only once
    # the server on its port is itself (browser.open_when_ready). `boot`
    # says which run of it, which a restart changes and the pid may not.
    return {"version": version.VERSION, "source": src,
            "is_release": src == "release", "pid": os.getpid(),
            "boot": BOOT_ID, "can_restart": _restart_blocker() is None}


@app.post("/api/updates/check")
def api_updates_check(body: UpdateCheck | None = None):
    """Ask GitHub whether there's a newer release. ONLY ever runs because
    the analyst clicked Check — Winnow has no background poll and nothing
    at startup. The box may be airgapped, and a forensic tool that phones
    home unasked is its own problem; the error path says how to update
    offline instead.

    With `dev`, the develop tip instead (updater.check_branch): a branch
    has no version to compare, so that answer has no `available`."""
    try:
        if body and body.dev:
            return updater.check_branch(updater.DEV_BRANCH)
        return updater.check_for_update(current=version.VERSION)
    except updater.UpdateError as e:
        raise HTTPException(400, str(e))


@app.post("/api/updates/apply")
def api_updates_apply(body: UpdateApply):
    """Download and install the latest release, backing up first.

    The server keeps running the OLD code afterwards — Python already
    imported it — so the response tells the UI to prompt for a restart
    rather than pretending the new version is live."""
    if not body.confirm:
        raise HTTPException(400, "Refusing to update without confirm=true")
    try:
        if body.dev:
            # `update.py --dev -y`: whatever develop's tip is now, recorded
            # in the manifest as develop@<sha> so /api/version can say
            # which build this is — version.py on develop doesn't.
            tip = updater.check_branch(updater.DEV_BRANCH)
            archive = updater.download(
                tip["url"], Path(tempfile.gettempdir()) / f"winnow-{tip['branch']}-{tip['short']}.zip")
            res = updater.apply_update(archive, updater.HERE, source=f"{tip['branch']}@{tip['sha']}")
            return {**res, "branch": tip["branch"], "short": tip["short"], "restart_required": True}
        info = updater.check_for_update(current=version.VERSION)
        if not info["available"]:
            raise HTTPException(400, f"Already on the latest release ({info['latest']})")
        archive = updater.download(info["url"], Path(tempfile.gettempdir()))
        res = updater.apply_update(archive, updater.HERE)
        return {**res, "restart_required": True}
    except updater.UpdateError as e:
        raise HTTPException(400, str(e))


@app.post("/api/updates/rollback")
def api_updates_rollback():
    try:
        return {**updater.rollback(updater.HERE), "restart_required": True}
    except updater.UpdateError as e:
        raise HTTPException(400, str(e))


@app.post("/api/shutdown")
def api_shutdown():
    """The UI's off switch. Winnow is a local single-analyst tool whose
    server usually lives in a forgotten terminal (or was started by a
    shortcut with no terminal at all) — "close the browser tab" leaving the
    process running forever is how a case file stays locked all weekend.
    Nothing to save: every write already went to the case file. A SQL
    pane query in flight is stopped by the signal this sends (see
    _stop_pane_queries) — uvicorn would otherwise wait on it for ever —
    and so is every open window's presence stream (_end_presence_streams),
    which otherwise kept the server up until the last window closed."""
    _trigger_shutdown()
    return {"ok": True}


@app.post("/api/restart")
def api_restart():
    """Stop this server and start it again, so the program files an update
    just installed are the ones running (Settings → Updates). Answers
    first, with this run's `boot`, which the page waits to see change;
    then the same graceful shutdown as /api/shutdown, then _relaunch.

    Refused (400) when it couldn't come back: a server main() didn't start
    has nothing to start again with, and installed files that don't start
    (a package the new version needs and this Python lacks) would leave the
    analyst with no server at all. The page warns about work still running
    before it asks, as Shut down does; open windows need no warning, since
    each one reloads on its own."""
    why = _restart_blocker() or _new_version_problem()
    if why:
        raise HTTPException(400, why)
    with _RESTART_LOCK:
        if _RESTART["requested"] or _SHUTDOWN_ONCE.locked():
            raise HTTPException(409, "Winnow is already shutting down.")
        # A second handle on the listener, taken before uvicorn closes its
        # own: the socket stays open, and listening, until the next process
        # takes it over.
        _RESTART["listener"] = _LISTENER.dup() if _LISTENER is not None else None
        _RESTART["requested"] = True
    _trigger_shutdown()
    return {"ok": True, "boot": BOOT_ID}


@app.post("/api/case/open")
def api_case_open(body: CaseOpen):
    with _CASE_SWITCH:
        return _case_open(body)


def _case_open(body: CaseOpen):
    global STORE
    if not os.path.isfile(body.path):
        raise HTTPException(400, f"No case file at {body.path}")
    # An existing file that is not a case must not be opened AS one:
    # Store.__init__ runs META_SCHEMA against whatever it is handed, so
    # pointing this at a browser history database or a mounted piece of
    # evidence would add tables to it in place. is_winnow_case_file has
    # existed for the double-click handler since before this route did; it
    # is the same question. A path that does not exist yet is a new case
    # and goes through /api/cases, which is where creation belongs.
    if not is_winnow_case_file(body.path):
        raise HTTPException(
            400, f"{body.path} is not a Winnow case file — opening it would write into it")
    # Re-opening the case that's already open is a no-op, not a reopen. Two
    # reasons, and the second is the load-bearing one: the client's own
    # state reset in openCase() is what that request is really for, and the
    # open-before-close ordering below would otherwise make this process
    # probe its *own* case lock and refuse itself.
    # `not STORE.closed` matters: STORE outlives close() on both the case-
    # switch path and the legacy-preset migration, and reopening a case
    # whose Store has already been closed is a real reopen, not a no-op.
    if STORE is not None and not STORE.closed and _same_case_path(STORE.path, body.path):
        rec = WS.cases.find_by_path(body.path) or WS.cases.create(
            body.path, name=os.path.splitext(os.path.basename(body.path))[0]
        )
        WS.cases.touch_opened(rec["id"])
        # The store swap is what this skips, not the plugin reload: the
        # client tears its plugin tabs down on this request and refetches
        # the list on the understanding that the server reloaded for the
        # case it just opened (openCase in home.js). Skipping it here left
        # a registry that disagreed with the case disagreeing however often
        # the analyst re-opened it.
        _reload_plugins()
        return {"sources": STORE.list_sources(), "name": rec["name"], "temp": _is_temp_case(STORE.path),
                "case_token": _case_token()}
    if not body.force:
        holder = probe_case_lock(body.path)
        if holder:
            # 409 with a structured detail the frontend turns into the
            # "open anyway / don't open" prompt. Advisory: re-POST with
            # force=true is the way through, and nothing here can refuse it.
            raise HTTPException(409, {
                "error": "case_in_use",
                "message": describe_case_lock(holder),
                "holder": holder,
            })
    # Open the new store BEFORE closing/replacing the old one. The old
    # order (close, then open) left a window where STORE pointed at a
    # closed connection — any request landing in it (or, if the open
    # failed, until the next successful open) died with "Cannot operate
    # on a closed database". With several browsers pointed at one server
    # (--host 0.0.0.0), one client switching cases while another browses
    # makes that window a matter of when, not if. Requests already in
    # flight against the old store when it closes are inherently
    # unsalvageable — those get a clean 409 from the
    # closed-database exception handler below instead of a 500 traceback.
    old = STORE
    try:
        STORE = _open_store(body.path)
    except Exception as e:
        raise HTTPException(400, f"Could not open case: {e}")
    if old is not None:
        try:
            old.close()
        except Exception:
            pass  # already closed / mid-request — nothing useful to do
    legacy_presets = STORE.pop_legacy_presets()
    if legacy_presets:
        WS.filters.import_all({"filters": legacy_presets}, merge=True)
    rec = WS.cases.find_by_path(body.path) or WS.cases.create(
        body.path, name=os.path.splitext(os.path.basename(body.path))[0]
    )
    WS.cases.touch_opened(rec["id"])
    # The instance registry is how an association-launch decides whether this
    # server is reusable; a case opening here is what makes it not-idle.
    with contextlib.suppress(Exception):
        instances.set_case(body.path)
    # The effective plugin set is per-case now (case_settings overrides), so
    # a case switch is a policy change: reload so an "on in this case" tab
    # exists the moment the case does, and an "off in this case" plugin's
    # code is unloaded rather than merely unlisted.
    _reload_plugins()
    _announce_case()
    return {"sources": STORE.list_sources(), "name": rec["name"], "temp": _is_temp_case(STORE.path),
            "case_token": _case_token()}


class CopySourcesBody(BaseModel):
    target_path: str
    source_ids: list[int]


@app.post("/api/case/copy_sources")
def api_case_copy_sources(body: CopySourcesBody):
    """Copy sources from the open case into another case file — the "save
    these quick-look tables into my real case" flow. A target open in
    another Winnow is refused with the holder named (409, same contract as
    opening a locked case)."""
    busy = _busy_reason()
    if busy:
        # A source mid-ingest (or mid-copy) has an accurate-but-growing
        # row_count; the ATTACH copy would snapshot whatever happened to
        # be committed and file it in the target as a complete table. A
        # scan's hits and auto-tags land in the same rows. The message
        # names whichever it is — see _busy_reason.
        raise HTTPException(409, f"{busy} — copy again when it finishes")
    try:
        return store().copy_sources_to(body.target_path, body.source_ids)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        # Both refusals that clear up on their own (the other Winnow closes
        # it, the running copy lands) are 409s; the rest are the request.
        code = 409 if ("another Winnow" in str(e) or "Already copying" in str(e)) else 400
        raise HTTPException(code, str(e))


@app.post("/api/case/quicklook/new")
def api_quicklook_new(request: Request):
    """Create a fresh, empty quick-look case file and return its path — the
    home screen's drag-and-drop into no particular case (drop the files,
    then open this path and import). Loopback-only, like the association
    open: it writes a file. The temp case stays out of the registry until
    the analyst saves it, same as an association-opened one."""
    if not _is_loopback(request):
        raise HTTPException(403, "Quick-look cases are only created from this machine")
    temp = _new_temp_case_path()
    _open_store(temp).close()   # materialise an empty case file with the schema
    return {"path": temp}


class AssocOpenBody(BaseModel):
    files: list[str]


@app.post("/api/assoc/open")
def api_assoc_open(request: Request, body: AssocOpenBody):
    with _CASE_SWITCH:
        return _assoc_open(request, body)


def _assoc_open(request: Request, body: AssocOpenBody):
    """A file-association launch landing on an already-running server.

    Loopback-only: it creates cases and ingests files by path, both
    write-shaped powers that stay local. Three states, three answers:
    no case open — create a fresh quick-look case and ingest into it; a
    QUICK-LOOK case open — add to it (five files double-clicked together
    arrive as five launcher invocations, and they belong in one case); a
    real case open — 409, the launcher spawns its own instance instead,
    because switching this server's case would yank every window the
    analyst has open."""
    global STORE
    if not _is_loopback(request):
        raise HTTPException(403, "Association opens are only accepted from this machine")
    files = [os.path.abspath(f) for f in body.files]
    missing = [f for f in files if not os.path.isfile(f)]
    if missing:
        raise HTTPException(400, f"No file at {missing[0]}")

    if STORE is not None and not STORE.closed and not _is_temp_case(STORE.path):
        raise HTTPException(409, "A case is open here — spawn a fresh instance instead")
    if STORE is None or STORE.closed:
        temp = _new_temp_case_path()
        STORE = _open_store(temp)
        with contextlib.suppress(Exception):
            instances.set_case(temp)
        _reload_plugins()
        _announce_case()

    started, skipped = [], []
    for f in files:
        try:
            started.append(_assoc_ingest(f))
        except Exception as e:  # noqa: BLE001 — a corrupt .db raises
            # sqlite3.DatabaseError and a truncated .xlsx BadZipFile, not
            # ValueError; one unreadable file must skip, not 500 the open.
            skipped.append({"file": os.path.basename(f), "reason": str(e)})
    # `connected` tells the LAUNCHER whether anyone is actually looking at
    # this server (live presence streams). A hand-off to a window the
    # analyst closed used to show nothing at all — the launcher uses this
    # to decide whether the association still owes them a window.
    return {"case": STORE.path, "temp": True, "started": started, "skipped": skipped,
            "connected": PRESENCE.streams > 0}


def _assoc_ingest(path: str) -> dict:
    """Queue one associated file into the open case, headless — nobody is
    standing at an import modal. SQLite files and workbooks normally get a
    picker; a quick-look takes EVERYTHING (all tables, all sheets), which
    is what "just show me the file" means."""
    # Plugin formats first, matching the import modal's own precedence
    # (importer.js queues a file under its plugin format when one claims
    # it) — without this, a double-clicked file of a plugin-registered
    # type fell through to the CSV sniffer and ingested as garbage. This
    # is also what makes plugin file ASSOCIATIONS real: registering a
    # plugin's extension (Settings → File associations) hands the file to
    # this path, which must then actually use the plugin's parser.
    # An IIS log is the exception: recognised by its name, it is a built-in
    # reader's even when a plugin claims .log (esxi_logs does) — the import
    # queue's own rule (pluginFormatFor). So is a key=value log, recognised
    # by its first line (the queue asks /api/ingest/recognise first too),
    # a wtmp/btmp/utmp file, by its name or its records, and a body file,
    # by its name or its first line. A secure log or auth.log is NOT one of
    # them: its name ranks below a plugin's claim (secureread.py), so with
    # esxi_logs on it is the plugin's here as it is in the queue. Nor is a
    # multi-line log, for the same reason (looks_like_multiline).
    kind = _ingest_kind_for_path(path)
    if kind == "archive":
        # An archive holds many files and the analyst picks from them;
        # there is nobody at a dialog here. (A gzipped SINGLE file is not
        # one: it imports as the file inside it, like any other.)
        raise ValueError("this is an archive — open it from Case → Import files…, "
                         "which expands it and lets you choose what to import")
    # Routed by the name INSIDE a gzipped file, as every other router is:
    # hostd.0.gz is the esxi_logs plugin's, as hostd.0 would be.
    fmt = (None if kind in ("iis", "kv", "utmp", "bodyfile")
           else PLUGINS.format_for_filename(os.path.basename(gzipped.routing_name(path))))
    if fmt is not None:
        # Synchronous, like every plugin ingest (no background job): the
        # source exists by the time this returns, so there is no job_id
        # for the caller to poll — the page's normal source load sees it.
        rec = _ingest_via_plugin(path, fmt.id, None, {}, True)
        return {"file": os.path.basename(path), "kind": f"plugin:{fmt.id}",
                "source_id": rec["id"], "rows": rec.get("row_count", 0)}
    opts = {"build_fts": True}
    if kind == "sqlite":
        # A table this SQLite can't read (preview marks it `error`) is not
        # one to queue — the rest of the file still imports.
        tables = [t for t in store().preview_sqlite_tables(path)["tables"] if not t.get("error")]
        if not tables:
            raise ValueError("no readable tables in this SQLite file")
        opts["tables"] = [{"table": t["name"],
                           "timestamp_columns": t["likely_timestamp_columns"]} for t in tables]
    elif kind == "xlsx":
        sheets = store().preview_xlsx_sheets(path)["tables"]
        keep = [t for t in sheets if t["row_count"] > 0]
        if not keep:
            raise ValueError("no data sheets in this workbook")
        opts["tables"] = [{"table": t["name"]} for t in keep]
    elif kind == "multiline":
        opts["patterns"] = _start_patterns()
    job = store().start_ingest_job(kind, path, options=opts)
    return {"file": os.path.basename(path), "job_id": job["job_id"], "kind": kind}


# ------------------------------------------------- association registration
#
# Settings → File associations (and the one-time after-import offer) talk
# to these. All loopback-only: they change per-user OS state, which a
# hostile page in another tab has no business touching — same reasoning
# as /api/assoc/open. The catalogue is winnow/assoc.py's builtins plus
# whatever extensions the currently loaded plugins claim, so a new ingest
# plugin shows up in the panel with no code change here.

_ASSOC_ASKED_KEY = "assoc_asked_exts"
# Extensions the make-it-the-default launch prompt has covered. Separate
# from asked_exts (the after-import HANDLER offer): this one gates the
# one-shot default question a launch raises when the catalogue grows a
# new extension — a Winnow update adding a type, or a newly installed
# plugin. Any answer records here; only genuinely new extensions re-raise
# the prompt.
_ASSOC_PROMPTED_KEY = "assoc_prompted_exts"


def _mark_prompted(exts: list[str]) -> None:
    done = set(WS.machine_prefs.get(_ASSOC_PROMPTED_KEY) or [])
    done.update(e.lower() for e in exts)
    WS.machine_prefs.set(_ASSOC_PROMPTED_KEY, sorted(done))
# Start the association-launched server with the console-less interpreter
# (pythonw.exe) so double-clicking a file doesn't also open a terminal
# window. On by default (see _assoc_background); the hidden flavour hides
# the server log too, which matters the day an association won't open,
# so the Appearance toggle turns it off. Windows-only in effect; Linux
# .desktop entries already run with Terminal=false.
_ASSOC_BACKGROUND_KEY = "assoc_background"


def _assoc_background() -> bool:
    # ON unless turned off: a console window riding along with every
    # double-clicked file is the wrong default experience, and the
    # Appearance toggle (with the server-log caveat spelled out there)
    # is where the analyst who needs the console goes to get it back.
    val = WS.machine_prefs.get(_ASSOC_BACKGROUND_KEY)
    return True if val is None else bool(val)


class AssocExtsBody(BaseModel):
    exts: list[str]


def _assoc_catalogue() -> list[dict]:
    return file_assoc.supported_types(PLUGINS.list_formats())


def _assoc_pick(exts: list[str], catalogue: list[dict]) -> list[dict]:
    by_ext = {t["ext"]: t for t in catalogue}
    picked = []
    for e in exts:
        e = e.lower()
        if not e.startswith("."):
            e = "." + e
        t = by_ext.get(e)
        if t is None:
            raise HTTPException(400, f"Winnow has no importer for {e}")
        picked.append(t)
    return picked


def _assoc_adapter(request: Request):
    if not _is_loopback(request):
        raise HTTPException(403, "association changes are loopback-only")
    a = file_assoc.adapter(background=_assoc_background())
    if a is None:
        raise HTTPException(400, "file associations aren't supported on this platform")
    return a


def _mark_asked(exts: list[str]) -> None:
    asked = set(WS.machine_prefs.get(_ASSOC_ASKED_KEY) or [])
    asked.update(e.lower() for e in exts)
    WS.machine_prefs.set(_ASSOC_ASKED_KEY, sorted(asked))


@app.get("/api/assoc/types")
def api_assoc_types(request: Request):
    if not _is_loopback(request):
        raise HTTPException(403, "association status is loopback-only")
    catalogue = _assoc_catalogue()
    a = file_assoc.adapter()
    st = a.status(catalogue) if a else {}
    asked = set(WS.machine_prefs.get(_ASSOC_ASKED_KEY) or [])
    prompted = set(WS.machine_prefs.get(_ASSOC_PROMPTED_KEY) or [])
    return {"platform": file_assoc.platform_name(),
            "background": _assoc_background(),
            # The exact command the OS is told to run — surfaced so the
            # panel's manual-setup help can show THIS install's paths
            # rather than a placeholder the analyst has to reconstruct.
            "command": " ".join(file_assoc.launch_command(_assoc_background())),
            "types": [{**t, **st.get(t["ext"], {"registered": False, "default": False}),
                       "asked": t["ext"] in asked,
                       "prompted": t["ext"] in prompted} for t in catalogue]}


@app.post("/api/assoc/register")
def api_assoc_register(request: Request, body: AssocExtsBody):
    a = _assoc_adapter(request)
    catalogue = _assoc_catalogue()
    try:
        a.register(_assoc_pick(body.exts, catalogue), catalogue)
    except ValueError as e:   # a malformed mimeapps.list, with the fix named
        raise HTTPException(400, str(e))
    _mark_asked(body.exts)   # an explicit yes is also an answer
    return {"ok": True}


@app.post("/api/assoc/unregister")
def api_assoc_unregister(request: Request, body: AssocExtsBody):
    a = _assoc_adapter(request)
    catalogue = _assoc_catalogue()
    try:
        a.unregister(_assoc_pick(body.exts, catalogue), catalogue)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/assoc/default")
def api_assoc_default(request: Request, body: AssocExtsBody):
    a = _assoc_adapter(request)
    catalogue = _assoc_catalogue()
    picked = _assoc_pick(body.exts, catalogue)
    refused = [t["ext"] for t in picked if not t["default_ok"]]
    if refused:
        # Handler-only types have real owners (Excel, editors, DB tools);
        # the catalogue is the policy and the API enforces it — the UI
        # not offering the button is not enough.
        raise HTTPException(400, f"{', '.join(refused)} can only be a handler, not the default")
    try:
        result = a.make_default(picked, catalogue) or {}
    except ValueError as e:
        raise HTTPException(400, str(e))
    _mark_asked(body.exts)
    _mark_prompted(body.exts)   # an explicit default IS the answer
    return {"ok": True, **result}


class AssocBackgroundBody(BaseModel):
    enabled: bool


@app.post("/api/assoc/background")
def api_assoc_background(request: Request, body: AssocBackgroundBody):
    """Toggle console-less association launches. Applies immediately: the
    ProgId's open command is the ONE registry value every registered
    extension shares, so rewriting it here beats making the analyst
    un-register and re-register every type to pick the change up."""
    if not _is_loopback(request):
        raise HTTPException(403, "loopback-only")
    # False must be STORED, not dropped — with the default now on,
    # deleting the key would silently turn the setting back on.
    WS.machine_prefs.set(_ASSOC_BACKGROUND_KEY, bool(body.enabled))
    a = file_assoc.adapter(background=bool(body.enabled))
    applied = bool(a and getattr(a, "refresh_command", None) and a.refresh_command())
    return {"ok": True, "background": bool(body.enabled), "applied": applied}


@app.post("/api/assoc/prompted")
def api_assoc_prompted(request: Request, body: AssocExtsBody):
    # Any answer to the launch prompt — including "not now" — is final for
    # these extensions; only NEW extensions raise the prompt again.
    if not _is_loopback(request):
        raise HTTPException(403, "loopback-only")
    _assoc_pick(body.exts, _assoc_catalogue())
    _mark_prompted(body.exts)
    return {"ok": True}


@app.post("/api/assoc/asked")
def api_assoc_asked(request: Request, body: AssocExtsBody):
    # "No" is an answer to remember too — the offer fires once per type.
    if not _is_loopback(request):
        raise HTTPException(403, "loopback-only")
    _assoc_pick(body.exts, _assoc_catalogue())
    _mark_asked(body.exts)
    return {"ok": True}


class CaseSaveAsBody(BaseModel):
    name: str
    # What + New case asks for, so saving a quick look is the same dialog.
    # No path keeps the old shape: the name, slugged, in the cases folder.
    path: str | None = None
    group: str = ""
    notes: str = ""


@app.post("/api/case/save_as")
def api_case_save_as(request: Request, body: CaseSaveAsBody):
    with _CASE_SWITCH:
        return _case_save_as(request, body)


def _move_case_file(src: str, dest: str) -> None:
    """Rename, or copy-then-delete when `dest` is on another drive or mount
    (a case saved to D:\\Cases from a Winnow on C:), which a rename can't
    cross. A copy that fails leaves no half-written file at `dest`."""
    try:
        os.replace(src, dest)
        return
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    try:
        shutil.copy2(src, dest)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(dest)
        raise
    with contextlib.suppress(OSError):
        os.remove(src)


def _case_save_as(request: Request, body: CaseSaveAsBody):
    """Promote the open quick-look case to a real one: move the file out of
    quicklook/, register it on the home screen under the given name.

    The close→rename→reopen dance is not optional: Windows refuses to
    rename a file with open handles, so the store must genuinely release
    it first. The window where STORE is closed is the same one every case
    switch already has — in-flight requests get the same 409."""
    global STORE
    if STORE is None or STORE.closed:
        raise HTTPException(400, "No case is open")
    if not _is_temp_case(STORE.path):
        raise HTTPException(400, "Only a quick-look case can be saved this way — "
                                 "this one already has a home")
    busy = _busy_reason()
    if busy:
        # This route closes the store, and closing cancels every kind of
        # background work: a cancelled ingest DROPS its partial source
        # (the cancel contract) and so does a cancelled copy, so "save
        # while the file is still importing" would quietly produce an
        # empty saved case. Natural timing, too: double-click a big file,
        # banner appears, analyst clicks Save immediately. The message
        # names what is actually running — see _busy_reason.
        raise HTTPException(409, f"{busy} — save again when it finishes")
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "Give the case a name")
    if body.path and body.path.strip():
        dest = os.path.abspath(os.path.expanduser(body.path.strip()))
        if _is_temp_case(dest):
            # Saved into quicklook/, it would still be a quick look: off
            # the home screen, and the startup sweep's to delete.
            raise HTTPException(400, "That folder holds quick looks — pick another one for the case")
        if os.path.exists(dest):
            raise HTTPException(400, f"Something is already at {dest} — pick another path")
        parent = os.path.dirname(dest)
        _refuse_remote_mkdir(request, parent)
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as e:
            raise HTTPException(400, f"Could not create the folder: {e}")
    else:
        slug = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip() or "case"
        dest = os.path.join(_cases_dir(), f"{slug}{CASE_SUFFIX}")
        if os.path.exists(dest):
            raise HTTPException(400, f"A case file named {os.path.basename(dest)} already exists")

    old_path = STORE.path
    still_reading = ("Something is still reading this case (a download or a search) "
                     "— save again when it finishes")
    # Only the case file moves, and its -wal is deleted below, so every
    # write must be in the file itself first. A download or a search-all
    # still reading an older snapshot can stop that; then nothing moves.
    if not STORE.close(fold_wal=True):
        STORE = _open_store(old_path)
        raise HTTPException(409, still_reading)
    try:
        _move_case_file(old_path, dest)
    except OSError as e:
        STORE = _open_store(old_path)   # failed move leaves everything as it was
        if getattr(e, "winerror", None) == 32:
            # ERROR_SHARING_VIOLATION. Windows won't rename a file that any
            # handle still has open, and the reader a streaming download
            # holds outlives the store's close.
            raise HTTPException(409, still_reading)
        raise HTTPException(400, f"Could not move the case file: {e}")
    for suffix in ("-wal", "-shm", ".winnow-lock"):
        with contextlib.suppress(OSError):
            os.remove(old_path + suffix)
    STORE = _open_store(dest)
    group = (body.group or "").strip()
    rec = WS.cases.create(dest, name=name, group=group, notes=body.notes or "")
    if (rec.get("name"), rec.get("group") or "") != (name, group):
        # create() hands back a record already listed under this path (one
        # whose file was deleted outside Winnow) as it was; the dialog's
        # name and group are what the analyst just typed.
        rec = WS.cases.update(rec["id"], name=name, group=group)
    _file_in_group(rec)
    WS.cases.touch_opened(rec["id"])
    with contextlib.suppress(Exception):
        instances.set_case(dest)
    _announce_case()
    # The case moved, so its token did too: this page carries on in it.
    return {"path": dest, "name": name, "temp": False, "case_token": _case_token()}


@app.post("/api/case/discard")
def api_case_discard():
    with _CASE_SWITCH:
        return _case_discard()


def _case_discard():
    """Throw a quick-look case away. Refused for real cases — deleting
    those goes through the home screen, where it says what it is doing."""
    if STORE is None or STORE.closed:
        raise HTTPException(400, "No case is open")
    if not _is_temp_case(STORE.path):
        raise HTTPException(400, "Only a quick-look case can be discarded — "
                                 "delete a real case from the home screen")
    path = STORE.path
    _close_case()
    _remove_case_file(path)
    return {"ok": True, "case_token": None}


def _close_case() -> None:
    """Close the open case and leave none open: what discarding a quick
    look and deleting the open case's file both do before the file goes.
    The caller holds _CASE_SWITCH."""
    global STORE
    old, STORE = STORE, None
    with contextlib.suppress(Exception):
        old.close()
    with contextlib.suppress(Exception):
        instances.set_case(None)
    # No case is open now, so the machine defaults decide again: a plugin
    # switched on only for that case must not stay imported and routed on
    # the home screen (the case switch in api_case_open, for the same
    # reason).
    _reload_plugins()
    _announce_case()


@app.post("/api/case/compact")
def api_case_compact():
    """VACUUM the open case file. Long-running and explicitly analyst-
    triggered — see Store.compact for why it isn't automatic."""
    try:
        return store().compact()
    except ValueError as e:
        raise HTTPException(400, str(e))  # not enough free disk


# Entries per list (dirs and files each) in browse_dir's files mode. A
# named constant returned in the response ("limit"), so the frontend renders
# the number it was actually given instead of hardcoding a copy that lies
# the day this changes. Same pattern as store.MAX_SCAN_RESULTS.
BROWSE_LIST_CAP = 2000


def _is_loopback(request: Request) -> bool:
    """Whether the TCP peer is this machine. request.client comes from the
    socket's peer address (uvicorn), never from anything the client sends,
    so it can't be header-spoofed. "testclient" is Starlette's TestClient
    peer name — never a real IP, so allowing it can't admit a network
    peer."""
    host = request.client.host if request.client else ""
    return host in ("127.0.0.1", "::1", "testclient")


def _refuse_remote_mkdir(request: Request, path: str) -> None:
    """403 when a peer that isn't this machine would make `path` exist.

    browse_dir/new's rule, applied to the two routes that create folders
    as a side effect: a new case's parent (POST /api/cases) and the cases
    folder setting (POST /api/prefs). Refusing only the route NAMED "new
    folder" left a LAN peer free to makedirs anywhere the server user can
    through either of the others. A folder that already exists is not a
    write, so a peer can still file a case into one."""
    if not os.path.isdir(path) and not _is_loopback(request):
        raise HTTPException(403, "Creating folders is only allowed from this machine")


# ---------------------------------------------------------------- user env
# WINNOW_* environment variables — where a plugin's token lives, instead of
# the case file or a Winnow setting. Names and where each came from are all
# the API ever returns; a value goes in through POST and never comes back
# out, not even to the loopback client. See winnow/userenv.py.

class EnvVarBody(BaseModel):
    name: str
    value: str


def _env_listing(st) -> dict:
    return {"prefix": userenv.PREFIX, "location": st.location(), "vars": userenv.list_vars(st)}


@app.get("/api/env")
def api_env_list(request: Request):
    if not _is_loopback(request):
        raise HTTPException(403, "environment variables are loopback-only")
    return _env_listing(userenv.store())


@app.post("/api/env")
def api_env_set(request: Request, body: EnvVarBody):
    if not _is_loopback(request):
        raise HTTPException(403, "environment variables are loopback-only")
    st = userenv.store()
    try:
        name = userenv.set_var(body.name, body.value, st)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(500, f"could not save: {e}")
    return {"ok": True, "name": name, **_env_listing(st)}   # the refreshed list, so the panel needn't re-fetch


@app.delete("/api/env/{name}")
def api_env_delete(request: Request, name: str):
    if not _is_loopback(request):
        raise HTTPException(403, "environment variables are loopback-only")
    st = userenv.store()
    try:
        userenv.delete_var(name, st)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(500, f"could not save: {e}")
    return {"ok": True, **_env_listing(st)}


class MakeDirBody(BaseModel):
    parent: str
    name: str


@app.post("/api/browse_dir/new")
def api_browse_dir_new(request: Request, body: MakeDirBody):
    """Create one directory inside `parent` — the folder picker's "New
    folder", so an analyst filing a case somewhere that doesn't exist yet
    doesn't have to leave and come back.

    LOOPBACK ONLY, unlike the folder listing beside it. Listing answers any
    peer the analyst chose to bind (the no-auth model is theirs to accept),
    but this WRITES, and "read a directory name" and "create a directory
    anywhere the server user can" are not the same risk.

    `name` is one path segment, checked rather than trusted: no separators,
    no `..`, nothing that resolves outside `parent`. The analyst can
    already type any path they like into the case-path box — this is a
    convenience over the same ground, not a new reach."""
    if not _is_loopback(request):
        raise HTTPException(403, "Creating folders is only allowed from this machine")
    name = (body.name or "").strip().strip(".")
    if not name:
        raise HTTPException(400, "Give the folder a name")
    if os.sep in name or (os.altsep and os.altsep in name) or name in (".", ".."):
        raise HTTPException(400, "A folder name can't contain a path separator")
    parent = os.path.abspath(os.path.expanduser(body.parent or ""))
    if not os.path.isdir(parent):
        raise HTTPException(400, f"No folder at {parent}")
    target = os.path.abspath(os.path.join(parent, name))
    # Belt and braces over the name check: whatever the string did, the
    # result has to sit directly inside the folder being browsed.
    if os.path.dirname(target) != parent:
        raise HTTPException(400, "That name would create a folder somewhere else")
    if os.path.exists(target):
        raise HTTPException(400, f"{name!r} already exists here")
    try:
        os.mkdir(target)
    except (OSError, ValueError) as e:   # ValueError: an embedded NUL in the name
        raise HTTPException(400, f"Could not create it: {e}")
    return {"path": target, "name": name}


@app.get("/api/browse_dir")
def api_browse_dir(request: Request, path: str = "", files: bool = False,
                   sort: str = "name", dir: str = "asc"):
    """One directory level — backs the "Browse..." folder picker in the
    new-case modal and, with files=true, the import modal's "Add from this
    machine…" file picker (the fast path: a picked path imports in place
    with no upload copy). A regular browser file/folder input can't hand
    back a real filesystem path (sandboxed for security), and this is a
    local, single-analyst tool with no auth already (see CLAUDE.md) — the
    plain-text case-path field already lets the analyst create a case file
    anywhere on disk they can type a path to, so this is a more convenient
    way to reach the same place, not a new capability. GET, like every
    other read-only route, so no CSRF header is required, but that's fine:
    a cross-origin page can still fire the request, it just can't read the
    response (no CORS headers on it), same as every other GET here.

    files=true is loopback-only. Folder listing has always answered any
    peer the analyst chose to bind (--host 0.0.0.0 is on them, per the
    no-auth model), but a disk-wide filename+size enumeration is a bigger
    gift to a LAN scanner than a dir-name listing, and gating it costs a
    same-machine analyst nothing.

    Files come back with sizes and are NOT filtered — not by extension
    (what's importable is the frontend's call: its extension lists plus
    loaded plugin formats, which this route can't know) and not by dot
    prefix (on a mounted *nix image, .bash_history and .ssh/ are exactly
    the evidence the picker exists to reach; hiding them reads as "my
    file is missing"). The folder picker keeps its cosmetic dot filter —
    choosing where a case file goes is not evidence work. Both lists are
    capped: a listing is for picking, not enumerating a million-entry dir,
    and the cap bounds the work (heapq over the scandir iterator), not
    just the payload.

    A path that names a FILE (files mode) answers {"picked": {name, size},
    "path": <its dir>} instead of 400 — the typed-path box hands its text
    straight here, and os.path resolving it server-side is what makes a
    pasted Windows path or a file past the listing cap work at all."""
    if files and not _is_loopback(request):
        raise HTTPException(403, "The file picker is available from this machine only")
    base = os.path.abspath(os.path.expanduser(path)) if path else str(Path.home())
    if files and os.path.isfile(base):
        st = os.stat(base)
        return {"path": os.path.dirname(base), "parent": None,
                "picked": {"name": os.path.basename(base), "size": st.st_size}}
    if not os.path.isdir(base):
        raise HTTPException(400, f"Not a directory: {base}")
    dirs: list[str] = []
    file_entries: list[dict] = []
    truncated = False
    try:
        with os.scandir(base) as it:
            all_dirs, all_files = [], []
            for e in it:
                if e.is_dir():
                    # files mode lists dot-dirs too (see docstring); the
                    # folder picker keeps its cosmetic filter.
                    if files or not e.name.startswith("."):
                        all_dirs.append(e.name)
                elif files and e.is_file():
                    all_files.append(e)
        if files:
            truncated = len(all_dirs) > BROWSE_LIST_CAP or len(all_files) > BROWSE_LIST_CAP
            dirs = heapq.nsmallest(BROWSE_LIST_CAP, all_dirs, key=str.lower)
            # The cap is taken in the order the picker is showing. Sorting
            # a name-capped 2000 by size or mtime client-side would show
            # "the newest of the alphabetically-first 2000", which is not
            # what "Modified ↓" promises on a 5000-file folder.
            stats = []
            for e in all_files:
                try:
                    st = e.stat()
                except OSError:
                    continue
                stats.append((e.name, st.st_size, int(st.st_mtime)))
            key = {"size": lambda t: (t[1], t[0].lower()), "mtime": lambda t: (t[2], t[0].lower())}.get(
                sort, lambda t: t[0].lower())
            pick = heapq.nlargest if dir == "desc" else heapq.nsmallest
            for name, size, mtime in pick(BROWSE_LIST_CAP, stats, key=key):
                # mtime so the picker can sort by it — collections are
                # often "the newest files from the tool run".
                file_entries.append({"name": name, "size": size, "mtime": mtime})
        else:
            dirs = sorted(all_dirs, key=str.lower)
    except PermissionError:
        dirs = []
    parent = os.path.dirname(base)
    out = {"path": base, "parent": parent if parent != base else None, "dirs": dirs}
    if files:
        out["files"] = file_entries
        out["truncated"] = truncated
        out["limit"] = BROWSE_LIST_CAP
    return out


class PrefsBody(BaseModel):
    cases_dir: str | None = None


@app.get("/api/elevation")
def api_elevation(request: Request):
    """Whether this window will refuse files dragged in from File Explorer
    because Winnow is running as administrator (winnow/elevation.py). Only
    a browser on this machine is affected: one on another computer runs
    with its own rights, whatever the server's."""
    return {"drops_blocked": _is_loopback(request) and elevation.this_process()}


@app.get("/api/prefs")
def api_prefs():
    # A quick-look opened on a brand-new install would otherwise get the
    # first-run setup prompt stacked on top of the file the analyst just
    # double-clicked — the exact friction the association exists to remove.
    # Nothing is being filed anywhere yet; the cases-dir question can wait
    # until Save-as-a-case, or until they launch Winnow itself.
    quicklook = STORE is not None and _is_temp_case(STORE.path)
    return {"cases_dir": WS.machine_prefs.get("cases_dir"),
            "default_cases_dir": _default_cases_dir(),
            # first run of this INSTANCE: nothing configured and no cases yet
            "first_run": (WS.machine_prefs.get("cases_dir") is None
                          and not WS.cases.list() and not quicklook)}


@app.post("/api/prefs")
def api_prefs_set(request: Request, body: PrefsBody):
    if body.cases_dir is not None:
        # A relative folder is relative to the install, not to the
        # directory the server happened to be started from: "Use the
        # default" sent 'cases', and `python /opt/winnow/server.py` run
        # from a home directory filed every case under ~/cases.
        path = os.path.abspath(os.path.join(paths.INSTALL_ROOT,
                                            os.path.expanduser(body.cases_dir.strip())))
        _refuse_remote_mkdir(request, path)
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as e:
            raise HTTPException(400, f"Can't use that folder: {e}")
        WS.machine_prefs.set("cases_dir", path)
    return api_prefs()


@app.get("/api/cases")
def api_cases_list():
    out = []
    here = STORE.path if STORE is not None and not STORE.closed else None
    for c in WS.cases.list():
        rec = dict(c)
        # The case this server has open — still open on the home screen,
        # which only changes what the window shows. Deleting it closes it
        # first, and the dialog says so.
        rec["open"] = here is not None and _same_case_path(here, c["path"])
        if os.path.isfile(c["path"]):
            rec["exists"] = True
            # A -wal/-shm pair left beside a case nobody has open (a killed
            # Winnow, or an older build's look at it) is folded in and
            # removed here, by SQLite itself — see fold_leftover_wal.
            with contextlib.suppress(Exception):
                fold_leftover_wal(c["path"])
            try:
                # sqlite_peek_uri, not sqlite_ro_uri: this runs for every
                # case on the home screen, and a plain mode=ro look left a
                # -wal/-shm pair beside each one that nothing removed.
                ro = sqlite3.connect(paths.sqlite_peek_uri(c["path"]), uri=True)
                try:
                    row = ro.execute("SELECT count(*), COALESCE(sum(row_count),0) FROM sources").fetchone()
                    rec["source_count"], rec["row_count"] = row[0], row[1]
                    # The list's Tagged column: rows with any tag, not tag
                    # assignments (a row tagged twice is one finding), the
                    # Tables manager's count summed over the case. Walks
                    # row_tags' primary key in order — ~0.1 s per million
                    # tagged rows, and most cases tag thousands.
                    rec["tagged_row_count"] = ro.execute(
                        "SELECT count(*) FROM (SELECT DISTINCT source_id, rid FROM row_tags)").fetchone()[0]
                finally:
                    ro.close()
            except sqlite3.Error as e:
                rec["error"] = str(e)
        else:
            rec["exists"] = False
        out.append(rec)
    return out


@app.post("/api/cases")
def api_cases_create(request: Request, body: CaseCreate):
    # Registering a path puts it in every case picker — the home screen,
    # "Copy into this case", multi-case — and each of those opens it.
    # An existing file has to be a case already; same check /api/case/open
    # makes, for the same reason.
    if os.path.exists(body.path) and not is_winnow_case_file(body.path):
        raise HTTPException(
            400, f"{body.path} is not a Winnow case file — to import it as evidence, "
                 "open a case and import it there")
    if not os.path.isfile(body.path):
        if body.must_exist:
            # Opening a path that names nothing used to create an empty
            # case there and open that, so a typo or a case on a share
            # that wasn't mounted looked like a case with no tables.
            raise HTTPException(400, f"No case file at {body.path} — to start a new case, "
                                     "use + New case")
        parent = os.path.dirname(os.path.abspath(body.path))
        if parent:
            # Outside the try below: its refusal is already the 403 it
            # means, not a "could not create" 400.
            _refuse_remote_mkdir(request, parent)
        try:
            # Inside the try with the open: a parent that is a FILE, or one
            # this account can't create, is the path's problem (a 400 that
            # says so), not a 500.
            if parent:
                os.makedirs(parent, exist_ok=True)
            _open_store(body.path).close()
        except Exception as e:
            raise HTTPException(400, f"Could not create case file: {e}")
    return _file_in_group(WS.cases.create(body.path, body.name, body.group, body.notes))


@app.put("/api/cases/{case_id}")
def api_cases_update(case_id: int, body: CaseUpdate):
    try:
        return _file_in_group(WS.cases.update(case_id, name=body.name, group=body.group, notes=body.notes))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.delete("/api/cases/{case_id}")
def api_cases_delete(case_id: int, delete_file: bool = False, path: str | None = None):
    # _CASE_SWITCH: deleting the open case's file closes it (a swap to no
    # case), and between the close and the unlink no other window may open
    # it again.
    with _CASE_SWITCH:
        return _cases_delete(case_id, delete_file, path)


def _cases_delete(case_id: int, delete_file: bool, path: str | None):
    """`path` is the file the client means — the one its list showed under
    this id. An id is only a pointer into the registry as it was when that
    list was painted; registry ids are never reused now, but a home screen
    painted before this server started can still hold one that meant
    something else. Deleting a FILE on the strength of a bare id is the one
    step here that cannot be taken back, so when the client says which file
    it means and the id now names another, nothing is touched at all."""
    rec = WS.cases.get(case_id)
    if path is not None and rec is not None and not _same_case_path(path, rec["path"]):
        raise HTTPException(409, "That case list is out of date — it has changed since this window "
                                 "showed it. Nothing was removed; reload the case list and try again.")
    closed = False
    if delete_file:
        if rec and os.path.isfile(rec["path"]):
            # The case this server has open is closed first. Going back to
            # the case list leaves the case open (the home screen only
            # changes what the window shows), and nothing there closes one,
            # so refusing it — as this used to, "Close this case before
            # deleting its file" — meant the case an analyst had just come
            # from could not be deleted until they opened another case and
            # came back. Everything in it is already committed, and it is
            # about to be deleted; every other window on it is told the
            # case has gone (_announce_case).
            if STORE is not None and not STORE.closed and _same_case_path(STORE.path, rec["path"]):
                _close_case()
                closed = True
            # Open in ANOTHER Winnow is a refusal, and stays one after the
            # close above — which has to come first: this server's own flock
            # reads as a holder to the probe until its Store lets go.
            # Unlinking a case a live Winnow has open leaves it writing into
            # an inode nobody can find again (or, on Windows, fails half way
            # through), and the other analyst learns about it when their
            # work is gone.
            holder = probe_case_lock(rec["path"])
            if holder:
                raise HTTPException(409, {
                    "error": "case_in_use",
                    "message": (f"It is open in another Winnow ({describe_case_lock(holder)}) "
                                "— close it there first"),
                    "holder": holder,
                })
            # Registering a case is just recording a path, and nothing
            # checked what was at the end of it — so "forget this case, and
            # delete the file" was an unlink of anything the analyst's
            # account could reach. Deleting a case file requires it to be
            # one; the registry entry goes either way — before the refusal,
            # which says so.
            if not is_winnow_case_file(rec["path"]):
                WS.cases.delete(case_id)
                raise HTTPException(
                    400, f"{rec['path']} is not a Winnow case file — removed from the "
                         "list, but not deleted from disk")
            _remove_case_file(rec["path"])
            # Removal is best-effort file by file, and on Windows a file
            # anything still holds open can't be removed at all — now a
            # likelier thing to meet, with the case closed a moment ago.
            # Taking it off the list anyway hid a case whose file was
            # still on disk behind a "deleted".
            if os.path.exists(rec["path"]):
                raise HTTPException(409, f"Could not delete {rec['path']} — something still has it "
                                         "open. It is still on the case list; try again in a moment.")
    WS.cases.delete(case_id)
    # The window that asked carries on with no case, as after a discard.
    return {"ok": True, "case_token": None} if closed else {"ok": True}


@app.get("/api/sources")
def api_sources():
    # JSONResponse as on the other large payloads (see api_rows): a case
    # can hold thousands of tables, and this is read again as each import
    # lands. jsonable_encoder was most of a second of it at 1,000.
    return JSONResponse(store().list_sources())


def _check_import_folder(folder_id: int | None) -> None:
    """Refuse an import into a table folder this case doesn't have, before
    any of it runs: a stale id (deleted in another window, or from another
    case) found out after the rows are in would leave the table somewhere
    the analyst didn't ask for, with nothing on screen to say so."""
    if folder_id is not None and not store().folder_exists(folder_id):
        raise HTTPException(400, "That table folder no longer exists — choose another")


def _file_imported(rec: dict, folder_id: int | None) -> dict:
    """File a synchronous import's table in the folder it asked for — the
    job routes' tables are filed by the job (Store.file_imported_sources)."""
    if folder_id is not None:
        rec["folder_id"] = store().file_imported_sources([rec["id"]], folder_id=folder_id)
    return rec


@app.post("/api/ingest/path")
def api_ingest_path(body: IngestPath):
    if not os.path.isfile(body.path):
        raise HTTPException(400, f"No file at {body.path}")
    _check_import_folder(body.folder_id)
    try:
        return _file_imported(store().ingest_csv(
            body.path, name=body.name, delimiter=body.delimiter, build_fts=body.build_fts,
            has_header=body.has_header, column_types=body.column_types,
        ), body.folder_id)
    except Exception as e:  # surface the real parser error to the UI
        raise HTTPException(400, str(e))


@app.post("/api/ingest/json/path")
def api_ingest_json_path(body: IngestJsonPath):
    """JSON sibling of api_ingest_path — same by-server-path ingest, for a
    file ingest_json can already read directly (it's always taken a plain
    filesystem path, even from the upload route's tempfile). Both exist for
    directory import (see api_ingest_dir_scan): the browser and server are
    the same machine there, so there's no reason to round-trip a file
    that's already on disk through a multipart upload."""
    if not os.path.isfile(body.path):
        raise HTTPException(400, f"No file at {body.path}")
    _check_import_folder(body.folder_id)
    try:
        return _file_imported(store().ingest_json(
            body.path, name=body.name, flatten_mode=body.flatten_mode,
            flatten_depth=body.flatten_depth, build_fts=body.build_fts,
        ), body.folder_id)
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/ingest/dir/scan")
def api_ingest_dir_scan(body: DirectoryScan):
    """Preview for directory import — matches files under body.root against
    extension + include/exclude patterns without ingesting anything. See
    Store.scan_import_directory for the matching rules. Cheap enough (pure
    os.walk + fnmatch) to call on every pattern edit in the import modal,
    not just once behind an explicit button."""
    if not os.path.isdir(body.root):
        raise HTTPException(400, f"Not a directory: {body.root}")
    return store().scan_import_directory(
        body.root, recursive=body.recursive, extensions=body.extensions,
        include_patterns=body.include_patterns, exclude_patterns=body.exclude_patterns,
        filename_patterns=body.filename_patterns, start_patterns=_start_patterns(),
    )


@app.get("/api/import_profiles")
def api_import_profiles_list():
    return WS.import_profiles.list()


@app.post("/api/import_profiles")
def api_import_profiles_save(body: ImportProfileWrite):
    try:
        check_delimiter(body.text_delimiter or None)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return WS.import_profiles.upsert(
        body.id, body.name, body.extensions, body.include_patterns,
        body.exclude_patterns, body.recursive,
        text_delimiter=body.text_delimiter or None, text_has_header=body.text_has_header,
    )


@app.delete("/api/import_profiles/{profile_id}")
def api_import_profiles_delete(profile_id: int):
    WS.import_profiles.delete(profile_id)
    return {"ok": True}


def _ingest_spooled(ingest, tmp: str, *args, **kwargs) -> dict:
    """One synchronous upload's import, for the threadpool: `ingest` (a
    Store ingest_* reader) on the spool _upload_spool made, then the
    uploaded file's name recorded as where the table came from instead of
    the spool, which the route deletes on return — the rule the job
    route's tables follow too (Store.record_upload_path). In `finally`, so
    rows an import kept before an error say so as well."""
    try:
        rec = ingest(tmp, *args, **kwargs)
    finally:
        with contextlib.suppress(sqlite3.Error):
            store().record_upload_path(tmp, os.path.basename(tmp))
    rec["path"] = os.path.basename(tmp)
    return rec


@app.post("/api/ingest/upload")
async def api_ingest_upload(
    file: UploadFile = File(...),
    build_fts: bool = Form(True),
    delimiter: str | None = Form(None),
    has_header: bool = Form(True),
    column_types: str | None = Form(None),  # JSON-encoded list[str], since multipart forms are flat
    folder_id: int | None = Form(None),     # the table folder to file it in; None = top level
):
    _check_import_folder(folder_id)
    spool_dir, tmp = _upload_spool(file.filename, "upload.csv")
    try:
        with open(tmp, "wb") as out:
            while chunk := await file.read(4 << 20):
                out.write(chunk)
        types = json.loads(column_types) if column_types else None
        # In a worker thread, never on the event loop: a 130MB CSV takes
        # seconds to minutes, and every one of them froze the whole server
        # (measured: /api/version took 2.4s mid-ingest). Sync `def` routes
        # get this from FastAPI for free; an `async def` route — which this
        # has to be, for `await file.read()` — must ask for it.
        rec = await run_in_threadpool(
            _ingest_spooled, store().ingest_csv,
            tmp, name=os.path.basename(tmp), build_fts=build_fts, delimiter=delimiter or None,
            has_header=has_header, column_types=types,
        )
        return await run_in_threadpool(_file_imported, rec, folder_id)
    except Exception as e:
        raise HTTPException(400, str(e))
    finally:
        # The rows are in the case file the moment ingest returns; the spool
        # was leaking its full size in the OS tempdir on every upload.
        _remove_spool(spool_dir, tmp)


PREVIEW_SAMPLE_BYTES = 512 * 1024


def _decode_preview_bytes(raw: bytes, path: str | None = None,
                          complete: bool | None = None) -> tuple[str, str]:
    # Decided and decoded exactly as the real ingest will (store.
    # decode_text_sample — UTF-16 by BOM, Windows-1252 when it isn't UTF-8)
    # so the preview an analyst approves is the table they actually get:
    # PowerShell's UTF-16LE exports previewed as NUL-riddled noise, and
    # Excel's cp1252 CSVs as "Jos\ufffd". A sample shorter than the cap is
    # the whole file. Returns (text, encoding label). `path`, when the file
    # is on this disk, lets the decision see as much as the import will —
    # left out for a gzipped file, whose sample came from inside it while
    # sniff_text_encoding would read the compressed bytes. `complete`
    # overrides the "shorter than the cap" rule for the same reason: a
    # decompressed head stops where the stream does, not where the cap is.
    return decode_text_sample(raw, encoding=sniff_text_encoding(path) if path else None,
                              complete=len(raw) < PREVIEW_SAMPLE_BYTES if complete is None else complete)


def _start_patterns() -> list[str]:
    """The analyst's saved timestamp patterns, which start an entry of a
    multi-line log as the layouts Winnow knows do (multiline.Starts). Read
    here because the store does not read workspace/."""
    return [r["pattern"] for r in WS.timestamp_formats.list()]


def _iis_preview_format(log_format: str | None, name: str) -> str:
    """The IIS format a preview reads with: the one the analyst picked in
    the preview, else the one the file's name says."""
    fmt = log_format or iisread.log_format(name)
    if fmt is None:
        raise ValueError("Not named like an IIS log (u_ex…, nc…, in….log)")
    if fmt not in iisread.FORMATS:
        raise ValueError(f"Unknown IIS log format {fmt!r}")
    return fmt


@app.post("/api/ingest/preview")
async def api_ingest_preview(
    file: UploadFile = File(...),
    delimiter: str | None = Form(None),
    has_header: bool = Form(True),
    kind: str = Form("csv"),   # "text": the raw-text importer's line-per-row preview; "iis", "kv", "utmp", "bodyfile", "secure", "multiline"
    log_format: str | None = Form(None),   # iis: w3c, ncsa or native; None reads the file's name
    size: int | None = Form(None),   # utmp: the whole file's size, since only its head is sent
    year: int | None = Form(None),   # secure, multiline: the year of the first line, when the analyst set one
    modified: float | None = Form(None),   # secure, multiline: the file's modified time (epoch seconds), which a head can't carry
    start_format: str | None = Form(None),   # multiline: see IngestJobPath
    start_pattern: str | None = Form(None),
    date_order: str | None = Form(None),
):
    raw = await file.read(PREVIEW_SAMPLE_BYTES)  # bounded sample — full parse happens at real ingest time
    # A gzipped upload arrives compressed (the browser sends the head of
    # the .gz as it sends the head of any other file), so the sample is
    # inflated here — what the import will read is what is inside it.
    # `complete` then means "the stream ended inside the head", not "the
    # head is shorter than the cap", and the size a .gz's head can't
    # carry is unknown (its trailer is at the other end of the file).
    gz = gzipped.is_gzip_bytes(raw)
    complete = len(raw) < PREVIEW_SAMPLE_BYTES
    if gz:
        raw, complete = await run_in_threadpool(gzipped.inflate_head, raw, PREVIEW_SAMPLE_BYTES)
        size = len(raw) if complete else None
    if kind == "utmp":
        # Binary records, not text: nothing to decode, and the layout is
        # read off the bytes (utmpread.detect).
        try:
            return await run_in_threadpool(utmpread.preview, raw, size,
                                           gzipped.routing_name(file.filename or "this file"))
        except Exception as e:
            raise HTTPException(400, str(e))
    text, encoding = decode_text_sample(raw, complete=complete)
    try:
        if kind == "text":
            return {**await run_in_threadpool(store().preview_text_lines, text), "encoding": encoding}
        if kind == "iis":
            fmt = _iis_preview_format(log_format, gzipped.routing_name(file.filename or ""))
            return {**await run_in_threadpool(
                store().preview_iis_text, text, fmt, complete=complete),
                "encoding": encoding}
        if kind == "kv":
            return {**await run_in_threadpool(
                store().preview_kv_text, text, complete=complete),
                "encoding": encoding}
        if kind == "bodyfile":
            return {**await run_in_threadpool(
                store().preview_bodyfile_text, text, complete=complete),
                "encoding": encoding}
        if kind == "secure":
            return {**await run_in_threadpool(
                functools.partial(store().preview_secure_text, text, complete=complete,
                                  year=year, modified=modified)),
                "encoding": encoding}
        if kind == "multiline":
            return {**await run_in_threadpool(
                functools.partial(store().preview_multiline_text, text, complete=complete,
                                  start_format=start_format or None, start_pattern=start_pattern or None,
                                  patterns=_start_patterns(), year=year, modified=modified,
                                  date_order=date_order or None)),
                "encoding": encoding}
        # The uploaded file's own name goes through: the delimiter is read
        # from the extension first (Store._sniff), and a preview that
        # sniffed without it would show a different table from the one the
        # import then builds.
        return {**await run_in_threadpool(
            store().preview_csv_text, text, delimiter=delimiter or None,
            has_header=has_header, name=gzipped.routing_name(file.filename or "")), "encoding": encoding}
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/ingest/sqlite/preview")
async def api_ingest_sqlite_preview(file: UploadFile = File(...)):
    # Unlike the CSV preview (an in-memory byte sample — a delimited text
    # file can be sniffed from its first chunk), sqlite3 needs a real file
    # path, and a table's row count/likely-timestamp-columns aren't
    # knowable from a truncated prefix — so the *whole* file is written out
    # temporarily, then removed once preview_sqlite_tables is done with it.
    # Chromium DBs are small enough (single-digit to low-hundreds of MB)
    # that this round trip is cheap relative to the actual import.
    fd, tmp = tempfile.mkstemp(suffix=".sqlite")
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := await file.read(4 << 20):
                out.write(chunk)
        return await run_in_threadpool(store().preview_sqlite_tables, tmp)
    except Exception as e:
        raise HTTPException(400, str(e))
    finally:
        os.remove(tmp)


@app.post("/api/ingest/sqlite/upload")
async def api_ingest_sqlite_upload(
    file: UploadFile = File(...),
    table: str = Form(...),
    name: str | None = Form(None),
    build_fts: bool = Form(True),
    timestamp_columns: str | None = Form(None),  # JSON-encoded list[str]
):
    spool_dir, tmp = _upload_spool(file.filename, "upload.sqlite")
    try:
        with open(tmp, "wb") as out:
            while chunk := await file.read(4 << 20):
                out.write(chunk)
        ts_cols = json.loads(timestamp_columns) if timestamp_columns else None
        return await run_in_threadpool(
            _ingest_spooled, store().ingest_sqlite_table,  # threadpool: see api_ingest_upload
            tmp, table, name=name, build_fts=build_fts, timestamp_columns=ts_cols,
        )
    except Exception as e:
        raise HTTPException(400, str(e))
    finally:
        _remove_spool(spool_dir, tmp)


@app.post("/api/ingest/xlsx/preview")
async def api_ingest_xlsx_preview(file: UploadFile = File(...)):
    # Same shape as the SQLite preview, for the same reason: a zip's
    # central directory lives at the END of the file, so a workbook can't
    # be sniffed from a truncated prefix — spool the whole file, list its
    # sheets, remove the spool.
    suffix = Path(file.filename or "upload.xlsx").suffix or ".xlsx"
    fd, tmp = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := await file.read(4 << 20):
                out.write(chunk)
        # openpyxl opening a large workbook is seconds of CPU.
        return await run_in_threadpool(store().preview_xlsx_sheets, tmp)
    except Exception as e:
        raise HTTPException(400, str(e))
    finally:
        os.remove(tmp)


@app.post("/api/ingest/json/preview")
async def api_ingest_json_preview(
    file: UploadFile = File(...),
    flatten_mode: str = Form("none"),
    flatten_depth: int = Form(0),
):
    # Like the SQLite preview (and unlike CSV's byte-sample one): a .json
    # document can't be safely truncated mid-structure, so the whole file
    # is written out temporarily and removed once the preview is done.
    suffix = Path(file.filename or "upload.json").suffix or ".json"
    fd, tmp = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := await file.read(4 << 20):
                out.write(chunk)
        return await run_in_threadpool(
            store().preview_json_file, tmp, flatten_mode=flatten_mode, flatten_depth=flatten_depth)
    except Exception as e:
        raise HTTPException(400, str(e))
    finally:
        os.remove(tmp)


@app.post("/api/ingest/json/upload")
async def api_ingest_json_upload(
    file: UploadFile = File(...),
    name: str | None = Form(None),
    flatten_mode: str = Form("none"),
    flatten_depth: int = Form(0),
    build_fts: bool = Form(True),
):
    spool_dir, tmp = _upload_spool(file.filename, "upload.json")
    try:
        with open(tmp, "wb") as out:
            while chunk := await file.read(4 << 20):
                out.write(chunk)
        return await run_in_threadpool(
            _ingest_spooled, store().ingest_json,  # threadpool: see api_ingest_upload
            tmp, name=name or os.path.basename(tmp), flatten_mode=flatten_mode,
            flatten_depth=flatten_depth, build_fts=build_fts,
        )
    except Exception as e:
        raise HTTPException(400, str(e))
    finally:
        _remove_spool(spool_dir, tmp)


_JSON_INGEST_EXTS = {".json", ".jsonl", ".ndjson"}


def _ingest_kind_for_path(path: str) -> str:
    """The built-in importer for a filename. Anything no built-in claims
    is raw text (Store.ingest_text) — a log with a rotated, vendor-specific
    or missing extension is still a log. Plugin formats are consulted
    before this by the callers that honour them (_assoc_ingest, the
    import queue); it used to fall through to csv, which is how a
    hostd.log got a sniffed delimiter and its first line as a header.
    An IIS log is recognised by its whole name (iisread.log_format) —
    its .log says nothing. A key=value log (FortiGate's) has no name of
    its own, so a file that would be raw text, or a .txt, is asked what
    its first line is (looks_like_kv_log) — never one an extension or a
    name gives to another reader. Linux login records are recognized by
    name (wtmp, btmp.1 — utmpread.log_kind) and, renamed, by their records
    (looks_like_utmp), asked about the same files as a key=value log. A
    body file likewise, by name (bodyfile, bodyfile.txt, *.body —
    bodyread.name_says) and otherwise by its first line
    (looks_like_bodyfile). A Linux authentication log by name only
    (secure, auth.log and their rotations — secureread.name_says); the
    callers that honour plugins ask them first, since that name ranks
    below a plugin's claim. Last, and below it too, a file that would
    still be raw text, or a .txt, is asked whether its entries run over
    several lines (looks_like_multiline).

    A **gzipped single file** is the reader its inner name asks for —
    events.json.gz is json, u_ex240501.log.gz an IIS log — because that
    is what is in it (winnow/gzipped.py decompresses it for the reader,
    and the content probes below read inside it too). A tarball, named
    .tar.gz or .tgz or found by looking (gzipped.holds_tar: a support
    bundle someone renamed), is "archive": many files, not one, and
    archive.py's expansion is the way in."""
    # The name routes, the file is what gets probed: `named` drops a
    # .gz so the name gates read events.json, while every looks_like_*
    # below still reads the file at `path` (and inside it, if gzipped).
    inner = gzipped.inner_name(path)
    if gzipped.holds_tar(path) or (inner is None and archive.looks_like_archive(path)):
        return "archive"
    named = inner or path
    if iisread.log_format(named):
        return "iis"
    if utmpread.log_kind(named):
        return "utmp"
    if bodyread.name_says(named):
        return "bodyfile"
    if secureread.name_says(named):
        return "secure"
    suffix = Path(named).suffix.lower()
    if suffix in SQLITE_IMPORT_EXTENSIONS:
        return "sqlite"
    if suffix in XLSX_IMPORT_EXTENSIONS:
        return "xlsx"
    if suffix in PLASO_IMPORT_EXTENSIONS:
        return "plaso"
    if suffix in _JSON_INGEST_EXTS:
        return "json"
    kind = "csv" if suffix in DEFAULT_IMPORT_EXTENSIONS else "text"
    if kind == "text" or suffix == ".txt":
        if looks_like_kv_log(path):
            return "kv"
        if looks_like_bodyfile(path):
            return "bodyfile"
        if looks_like_utmp(path):
            return "utmp"
        if looks_like_multiline(path, _start_patterns()):
            return "multiline"
    return kind


class ArchiveExpandBody(BaseModel):
    path: str


@app.post("/api/ingest/archive/expand")
def api_ingest_archive_expand(body: ArchiveExpandBody):
    """Expand a zip/tar/tgz/gz evidence archive (support bundle, UAC
    collection) — recursively, nested archives included — into a fresh
    directory beside it. The response's root feeds the directory-import
    modal; nothing is ingested here."""
    if not os.path.isfile(body.path):
        raise HTTPException(400, f"No file at {body.path}")
    try:
        return _log_archive_report(os.path.basename(body.path), archive.expand_archive(body.path))
    except archive.ArchiveError as e:
        raise HTTPException(400, str(e))


def _log_archive_report(name: str, rep: dict) -> dict:
    # The toast that shows these is gone in seconds; members that were
    # skipped (damaged, unwritable, refused) or renamed (their name was
    # taken) are a fact about the evidence, so the log keeps them.
    for sk in rep.get("skipped", []):
        wlog.record("warn", f"Archive {name}: skipped {sk['path']} — {sk['reason']}")
    for rn in rep.get("renamed", []):
        wlog.record("warn", f"Archive {name}: {rn['path']} extracted as {rn['as']} (that name was taken)")
    return rep


def _upload_spool(filename: str | None, fallback: str) -> tuple[str, str]:
    """(directory, path) to spool one upload to: a private directory
    (mkdtemp — 0700, unique) holding the file under the name the browser
    sent. Two things depend on the name being the real one — the archive
    extraction is named after it, and a plugin parser can read meaning
    from it (esxi_logs takes the log type from the file name; $MFT and $J
    are recognised by name) — and the private directory is what makes
    using it safe: the archive route used to rename its spool to
    <tempdir>/<that name>, overwriting and then deleting whatever file of
    that name was already in the shared temp folder. Undo it with
    _remove_spool."""
    base = os.path.basename((filename or "").replace("\\", "/")).strip()
    if base in ("", ".", ".."):
        base = fallback
    spool_dir = tempfile.mkdtemp(prefix="winnow-upload-")
    return spool_dir, os.path.join(spool_dir, base)


def _remove_spool(spool_dir: str, path: str) -> None:
    """Undo _upload_spool: the one file, then its private directory. Not
    rmtree: the upload routes are async, and a tree walk is blocking work
    the event loop must not do (tests/test_event_loop_blocking.py). Nothing
    else is ever written into the directory, so an unlink, the same one the
    routes always did, and an rmdir are the whole job."""
    for remove, target in ((os.remove, path), (os.rmdir, spool_dir)):
        try:
            remove(target)
        except OSError:
            pass


@app.post("/api/ingest/archive/upload")
async def api_ingest_archive_upload(file: UploadFile = File(...)):
    """Upload-then-expand: the archive spools to a private tempdir,
    expands into a directory beside the CASE file (the one durable,
    analyst-visible place an upload has), and the spool is removed either
    way."""
    spool_dir, tmp = _upload_spool(file.filename, "archive.zip")
    try:
        with open(tmp, "wb") as out:
            while chunk := await file.read(4 << 20):
                out.write(chunk)
        dest_root = os.path.dirname(os.path.abspath(store().path))
        try:
            return _log_archive_report(os.path.basename(tmp), await run_in_threadpool(
                archive.expand_archive, tmp, dest_root=dest_root))
        except archive.ArchiveError as e:
            raise HTTPException(400, str(e))
    finally:
        _remove_spool(spool_dir, tmp)


class PreviewPath(BaseModel):
    """Path-based twin of the three upload previews, for files picked with
    the server-disk browser — the whole point of that flow is not copying
    the file, and the configure step shouldn't undo it. kind=None
    auto-detects by extension."""
    path: str
    kind: str | None = None
    # csv
    delimiter: str | None = None
    has_header: bool = True
    # iis: w3c, ncsa or native; None reads the file's name
    log_format: str | None = None
    # secure, multiline: the year of the first line, when the analyst set one
    year: int | None = None
    # multiline: see IngestJobPath
    start_format: str | None = None
    start_pattern: str | None = None
    date_order: str | None = None
    # json
    flatten_mode: str = "none"
    flatten_depth: int = 0


@app.post("/api/ingest/preview/path")
def api_ingest_preview_path(body: PreviewPath):
    if not os.path.isfile(body.path):
        raise HTTPException(400, f"No file at {body.path}")
    kind = body.kind or _ingest_kind_for_path(body.path)
    # A gzipped single file is previewed as the file inside it: a bounded
    # DECOMPRESSED head (gzipped.head_and_end), named by the inner name
    # (the delimiter is read from the extension, an IIS log's format from
    # the whole name), and the date of what gzip compressed, which is what
    # a secure log's year-less stamps are dated from. The kinds below that
    # need a real file go through Store, which decompresses a copy.
    named = gzipped.routing_name(body.path)
    try:
        if kind == "utmp":
            return store().preview_utmp_file(body.path)
        if kind in ("csv", "text", "iis", "kv", "bodyfile", "secure", "multiline"):
            # Same bounded sample the upload preview reads — never the file.
            raw, complete = gzipped.head_and_end(body.path, PREVIEW_SAMPLE_BYTES)
            # The encoding is decided from the sample for a gzipped file:
            # sniff_text_encoding would read the compressed bytes.
            text, encoding = _decode_preview_bytes(raw, None if named != body.path else body.path,
                                                   complete=complete)
            if kind == "text":
                return {**store().preview_text_lines(text), "encoding": encoding}
            if kind == "iis":
                fmt = _iis_preview_format(body.log_format, named)
                return {**store().preview_iis_text(text, fmt, complete=complete),
                        "encoding": encoding}
            if kind == "kv":
                return {**store().preview_kv_text(text, complete=complete),
                        "encoding": encoding}
            if kind == "bodyfile":
                return {**store().preview_bodyfile_text(text, complete=complete),
                        "encoding": encoding}
            if kind == "secure":
                return {**store().preview_secure_text(text, complete=complete, year=body.year,
                                                      modified=gzipped.mtime(body.path)),
                        "encoding": encoding}
            if kind == "multiline":
                return {**store().preview_multiline_text(
                    text, complete=complete, start_format=body.start_format, start_pattern=body.start_pattern,
                    patterns=_start_patterns(), year=body.year, modified=gzipped.mtime(body.path),
                    date_order=body.date_order), "encoding": encoding}
            return {**store().preview_csv_text(text, delimiter=body.delimiter or None,
                                               has_header=body.has_header, name=named),
                    "encoding": encoding}
        if kind == "json":
            return store().preview_json_file(body.path, flatten_mode=body.flatten_mode,
                                             flatten_depth=body.flatten_depth)
        if kind == "xlsx":
            return store().preview_xlsx_sheets(body.path)
        return store().preview_sqlite_tables(body.path)
    except Exception as e:
        raise HTTPException(400, str(e))


class RecognisePaths(BaseModel):
    paths: list[str]


@app.post("/api/ingest/recognise")
def api_ingest_recognise(body: RecognisePaths):
    """What each file's content says it is, for the readers recognized by
    content rather than name: "kv" for a key=value log
    (looks_like_kv_log), "bodyfile" for a body file under another name
    (looks_like_bodyfile), "utmp" for Linux login records under another
    name (looks_like_utmp), "archive" for a tarball a .gz name doesn't
    own up to (gzipped.holds_tar — bundle.gz), "multiline" for a log whose
    entries run over several lines (looks_like_multiline), else null.
    "multiline" is the one answer a plugin's claim outranks, which is the
    caller's to see to: it says how a file is laid out, not what wrote it.
    The import queue
    asks this as it queues files added by path, the ones a name would
    leave as raw text, so the queue says how a FortiGate log, an fls
    listing or a renamed wtmp will be read before it imports — the browser
    reads an upload's first bytes itself, but for the last question, which
    it sends them here for (/api/ingest/recognise/heads). Reads the first
    8 KB of each (of what is INSIDE a gzipped one), and up to 256 KB of one
    that nothing else recognized; a path that isn't a regular file is
    null."""
    if len(body.paths) > BROWSE_LIST_CAP:
        raise HTTPException(400, f"At most {BROWSE_LIST_CAP} files at once")
    patterns = _start_patterns()

    def kind_of(p: str) -> str | None:
        if not os.path.isfile(p):
            return None
        if gzipped.holds_tar(p):
            return "archive"
        if looks_like_kv_log(p):
            return "kv"
        if looks_like_bodyfile(p):
            return "bodyfile"
        if looks_like_utmp(p):
            return "utmp"
        return "multiline" if looks_like_multiline(p, patterns) else None
    return {"kinds": [kind_of(p) for p in body.paths]}


# Lines in one pasted list of paths: every one is a stat, asked again each
# time the list is edited, and a row in the Import window's queue. The
# folder scan stops at the same number (store.MAX_SCAN_RESULTS).
PATH_LIST_CAP = 5000


class PathList(BaseModel):
    text: str   # one path per line, as pasted


@app.post("/api/ingest/paths/check")
def api_ingest_paths_check(request: Request, body: PathList):
    """What a pasted list of paths names — the Import window's "Paste a
    list of paths…". {files: [{path, name, size}], problems: [{line, text,
    reason}], repeated}; see winnow/pathlist.py for how a line is read.
    Nothing is imported or opened: the files go in the import queue, which
    asks /api/ingest/recognise about them as it does for any path.

    Loopback-only, as browse_dir's files mode is and for its reason: it
    says which files exist, and how big they are, anywhere on the disk."""
    if not _is_loopback(request):
        raise HTTPException(403, "Adding files by path is available from this machine only")
    named = sum(1 for line in body.text.split("\n") if line.strip())
    if named > PATH_LIST_CAP:
        raise HTTPException(400, f"At most {PATH_LIST_CAP:,} paths at once; this list has {named:,}")
    return pathlist.read(body.text)


# More than the import queue sends in one request (importer.js HEADS_PER_ASK).
RECOGNISE_HEADS_CAP = 64


@app.post("/api/ingest/recognise/heads")
async def api_ingest_recognise_heads(files: list[UploadFile] = File(...)):
    """Which of these uploads is a multi-line log ("multiline", else null),
    from the start of each: the queue sends the first 256 KB of a file the
    browser picked (multiline.PROBE_BYTES) that it would otherwise read as
    plain text. The other content probes are a regex on the first line and
    have a twin in merge.js; this one is a catalog of timestamp layouts and
    the analyst's saved ones, which is not worth writing twice."""
    if len(files) > RECOGNISE_HEADS_CAP:
        raise HTTPException(400, f"At most {RECOGNISE_HEADS_CAP} files at once")
    patterns = _start_patterns()

    def kind_of(raw: bytes, name: str) -> str | None:
        complete = len(raw) < multiline.PROBE_BYTES
        if gzipped.is_gzip_bytes(raw):
            raw, complete = gzipped.inflate_head(raw, multiline.PROBE_BYTES)
        text, _ = decode_text_sample(raw, complete=complete)
        first_line = Path(gzipped.routing_name(name)).suffix.lower() == ".txt"
        return "multiline" if multiline.looks_like(text, patterns, first_line=first_line, complete=complete) else None
    out = []
    for f in files:
        raw = await f.read(multiline.PROBE_BYTES)
        out.append(await run_in_threadpool(kind_of, raw, f.filename or ""))
    return {"kinds": out}


class IngestJobPath(BaseModel):
    """Start a background ingest job for a file already on the server's
    disk — the directory-import loop and the import modal's server-disk
    picker, both of which exist because browser and server are the same
    machine here and round-tripping a file that's already on disk through
    a multipart upload copies it for nothing. kind=None auto-detects by
    extension; sqlite additionally needs `tables` (which tables to pull
    out is a real choice — see preview_sqlite_tables)."""
    path: str
    kind: str | None = None
    name: str | None = None
    build_fts: bool = True
    # csv options
    delimiter: str | None = None
    has_header: bool = True
    # csv: one type per column, in order, None for a column the analyst
    # left to the import. iis, kv: {column name: type}, since the preview
    # sees only the start of a log a later #Fields: line (or key) adds to
    column_types: list[str | None] | dict[str, str] | None = None
    # iis: w3c, ncsa or native; None reads the file's name
    log_format: str | None = None
    # secure, multiline: the year of the first line; None works it out from the file's modified time
    year: int | None = None
    # multiline: what an entry starts with. A layout's id (multiline.SHAPES)
    # or a pattern in the letters a custom timestamp format is written in;
    # neither, and any layout or saved pattern does
    start_format: str | None = None
    start_pattern: str | None = None
    # multiline: mdy, dmy or ymd for a date like 03/04/24; None settles it from the file
    date_order: str | None = None
    # json options
    flatten_mode: str = "none"
    flatten_depth: int = 0
    # sqlite options
    tables: list[dict] | None = None  # [{table, name?, timestamp_columns?}]
    # directory import: the file's on-disk subfolder, reproduced as a sidebar
    # folder the new table is filed under ("" / None leaves it ungrouped)
    folder_path: str | None = None
    # the table folder the analyst chose to put the new tables in (an id
    # from GET /api/folders; None = the top level). A directory import's
    # folder_path is reproduced beneath it.
    folder_id: int | None = None


def _ingest_job_options(kind: str, *, build_fts: bool, delimiter=None, has_header=True,
                        column_types=None, log_format=None, flatten_mode="none",
                        flatten_depth=0, tables=None, folder_path=None, folder_id=None,
                        year=None, start_format=None, start_pattern=None, date_order=None) -> dict:
    # folder_id and folder_path ride along on every kind — the job worker
    # files each new source under them when the ingest completes
    # (Store.file_imported_sources). The routes check folder_id first
    # (_check_import_folder).
    base = {"folder_path": folder_path} if folder_path else {}
    if folder_id is not None:
        base["folder_id"] = folder_id
    if kind == "csv":
        # Refused here, as a 400 the import window shows, rather than as a
        # job that starts and fails on its first line.
        check_delimiter(delimiter)
        return {**base, "build_fts": build_fts, "delimiter": delimiter,
                "has_header": has_header, "column_types": column_types}
    if kind == "json":
        return {**base, "build_fts": build_fts, "flatten_mode": flatten_mode,
                "flatten_depth": flatten_depth}
    if kind == "iis":
        return {**base, "build_fts": build_fts, "log_format": log_format,
                "column_types": column_types}
    if kind == "kv":
        return {**base, "build_fts": build_fts, "column_types": column_types}
    if kind in ("secure", "multiline"):
        # Refused here, as a 400 the import window shows, as a delimiter is.
        if year is not None and not 1970 <= year <= 2100:
            raise ValueError("The year of the first line must be between 1970 and 2100")
        if kind == "secure":
            return {**base, "build_fts": build_fts, "year": year}
        multiline.check_options(start_format, start_pattern, date_order)
        return {**base, "build_fts": build_fts, "year": year, "start_format": start_format,
                "start_pattern": start_pattern, "date_order": date_order, "patterns": _start_patterns()}
    if kind in ("plaso", "text", "utmp", "bodyfile"):
        return {**base, "build_fts": build_fts}   # one file, one table, no options
    return {**base, "build_fts": build_fts, "tables": tables or []}


def _start_path_job(body: IngestJobPath) -> dict:
    """One file on the server's own disk, queued. HTTPException for a file
    that can't be, in words the import windows show as they are. The table
    folder (folder_id) is the caller's to check."""
    if not os.path.isfile(body.path):
        raise HTTPException(400, f"No file at {body.path}")
    kind = body.kind or _ingest_kind_for_path(body.path)
    if kind == "archive":
        # A tarball or zip: many files, so there is a step the analyst
        # has to take (which of them to import) that this route can't
        # answer for them. Named rather than failed on its first line: a
        # .gz that holds a tar is the one way to land here by accident.
        raise HTTPException(400, f"{os.path.basename(body.path)} is an archive, not one file — "
                                 "import it as an archive and it expands, then choose from what it held")
    if kind == "sqlite" and not body.tables:
        raise HTTPException(400, "A sqlite import needs its tables picked first")
    if kind == "xlsx" and not body.tables:
        raise HTTPException(400, "An Excel import needs its sheets picked first")
    try:
        return store().start_ingest_job(
            kind, body.path, name=body.name,
            options=_ingest_job_options(
                kind, build_fts=body.build_fts, delimiter=body.delimiter,
                has_header=body.has_header, column_types=body.column_types,
                log_format=body.log_format, year=body.year,
                start_format=body.start_format, start_pattern=body.start_pattern, date_order=body.date_order,
                flatten_mode=body.flatten_mode, flatten_depth=body.flatten_depth,
                tables=body.tables, folder_path=body.folder_path, folder_id=body.folder_id,
            ),
        )
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/ingest/jobs/path")
def api_ingest_job_path(body: IngestJobPath):
    _check_import_folder(body.folder_id)
    return _start_path_job(body)


class IngestJobPaths(BaseModel):
    files: list[IngestJobPath]
    folder_id: int | None = None   # for every file, over any of its own


@app.post("/api/ingest/jobs/paths")
def api_ingest_job_paths(body: IngestJobPaths):
    """jobs/path for many files in one request, for a folder import: a
    request a file held its window open while thousands were queued one by
    one. A file that can't be queued is in `failed` with the reason, and
    the rest go ahead."""
    _check_import_folder(body.folder_id)
    queued, failed = [], []
    for f in body.files:
        f.folder_id = body.folder_id
        try:
            queued.append(_start_path_job(f)["job_id"])
        except HTTPException as e:
            failed.append({"path": f.path, "error": e.detail})
    return {"queued": queued, "failed": failed}


@app.post("/api/ingest/jobs/upload")
async def api_ingest_job_upload(
    file: UploadFile = File(...),
    kind: str = Form("csv"),
    name: str | None = Form(None),
    build_fts: bool = Form(True),
    delimiter: str | None = Form(None),
    has_header: bool = Form(True),
    column_types: str | None = Form(None),   # JSON — a list (csv) or {column: type} (iis, kv); forms are flat
    log_format: str | None = Form(None),     # iis: w3c, ncsa or native; None reads the file's name
    flatten_mode: str = Form("none"),
    flatten_depth: int = Form(0),
    tables: str | None = Form(None),         # sqlite: JSON [{table, name?, timestamp_columns?}]
    folder_id: int | None = Form(None),      # the table folder to file the tables in; None = top level
    year: int | None = Form(None),           # secure, multiline: the year of the first line; None reads the file's date
    start_format: str | None = Form(None),   # multiline: see IngestJobPath
    start_pattern: str | None = Form(None),
    date_order: str | None = Form(None),
    modified: float | None = Form(None),     # the picked file's modified time (epoch seconds): see below
):
    """Upload-then-job: the HTTP transfer *is* this request (the browser
    gets transfer progress from its own XHR events), and the moment the
    spool completes a background ingest job takes over — the response
    carries the job record, not the finished source. delete_after cleans
    the spool whichever way the job ends.

    Spooled under the uploaded file's own name (_upload_spool), because
    the name a SQLite table or a workbook sheet gets is built from it —
    `History.urls`, `Book1.Sheet1`, as a path import names them; a
    mkstemp spool made those `tmp3z2vauq7.urls`. And every table records
    that name, not the spool's path, as where it came from
    (recorded_path): the spool is deleted when the job ends.

    `modified` is the browser's lastModified for the picked file, put on
    the spool so it keeps the original's date rather than the upload's: a
    secure log's year (and a multi-line log's, when its stamps have none)
    is worked out from it (secureread.first_year), as it
    is for a file imported in place."""
    # Before the spool copy rather than after it: a folder deleted in
    # another window is refused without writing a second copy of the file.
    _check_import_folder(folder_id)
    spool_dir, tmp = _upload_spool(file.filename, f"upload.{kind}")
    try:
        with open(tmp, "wb") as out:
            while chunk := await file.read(4 << 20):
                out.write(chunk)
        if modified is not None and modified > 0:
            with contextlib.suppress(OSError, OverflowError, ValueError):
                os.utime(tmp, (modified, modified))
        table_list = json.loads(tables) if tables else None
        types = json.loads(column_types) if column_types else None
        return await run_in_threadpool(
            store().start_ingest_job,  # threadpool: see api_ingest_upload
            kind, tmp, name=name or os.path.basename(tmp), delete_after=True,
            spool_dir=spool_dir, recorded_path=os.path.basename(tmp),
            options=_ingest_job_options(
                kind, build_fts=build_fts, delimiter=delimiter or None,
                has_header=has_header, column_types=types, log_format=log_format or None,
                flatten_mode=flatten_mode, flatten_depth=flatten_depth,
                tables=table_list, folder_id=folder_id, year=year,
                start_format=start_format or None, start_pattern=start_pattern or None,
                date_order=date_order or None,
            ),
        )
    except Exception as e:
        _remove_spool(spool_dir, tmp)
        raise HTTPException(400, str(e))


@app.get("/api/ingest/jobs")
def api_ingest_jobs(after: int = 0):
    # JSONResponse as on the other large payloads (see api_rows): a folder
    # import can have thousands of files waiting, and this is polled.
    return JSONResponse({"jobs": store().list_ingest_jobs(after)})


class IngestJobIds(BaseModel):
    job_ids: list[int]


@app.post("/api/ingest/jobs/cancel")
def api_ingest_jobs_cancel(body: IngestJobIds):
    """Cancel several at once: the jobs panel's queued row, which can stand
    for thousands. One that has already ended is passed over."""
    return {"cancelled": store().cancel_ingest_jobs(body.job_ids)}


@app.post("/api/ingest/jobs/{job_id}/cancel")
def api_ingest_job_cancel(job_id: int):
    return {"cancelled": store().cancel_ingest_job(job_id)}


@app.get("/api/plugins")
def api_plugins():
    """Everything the frontend needs to surface plugins: every installed
    plugin (enabled or not, loaded or failed-with-why), every registered
    ingest format (extensions/patterns/options — what routes a dropped or
    scanned file to a plugin parser), and where plugins load from so
    Settings → Plugins can say which folder installs land in.
    Case-independent; the toggle/install routes below return this same
    shape so the panel re-renders from whichever response it just got."""
    overrides = _case_plugin_overrides()
    plugins = PLUGINS.describe()
    for p in plugins:
        # `enabled` stays the effective state (it's what gates tabs/formats
        # and what the registry actually loaded); these two say WHY, so the
        # panel's scope dropdown can show provenance instead of guessing.
        p["machine_enabled"] = WS.plugin_prefs.machine_enabled(
            p["fs_name"], default_on=not p.get("bundled"))
        p["case_override"] = overrides.get(p["fs_name"])
    return {
        "api_version": plugin_api.PLUGIN_API_VERSION,
        "dirs": [str(d) for d in PLUGIN_DIRS],
        "case_open": STORE is not None and not STORE.closed,
        "plugins": plugins,
        "formats": PLUGINS.list_formats(),
        "tabs": PLUGINS.list_tabs(),
        "row_actions": PLUGINS.list_row_actions(),
        "dashboards": PLUGINS.list_dashboards(),
        "panels": PLUGINS.list_panels(),
        "page_panels": PLUGINS.list_page_panels(),
    }


@app.get("/plugin_assets/{fs_name}/{asset_path:path}")
def api_plugin_asset(fs_name: str, asset_path: str):
    """Serves a plugin folder's own files (its tab's ES module, CSS, any
    helper modules it import()s) — how a plugin ships UI without touching
    static/. Only enabled folder plugins are served: a disabled plugin's
    UI shouldn't keep loading any more than its Python should, and the
    resolved-path containment check means a crafted ../ path can't read
    outside the plugin's folder."""
    rec = next((p for p in PLUGINS.describe() if p["fs_name"] == fs_name and p["enabled"]), None)
    if rec is None:
        raise HTTPException(404, "No such plugin")
    root = Path(rec["path"]).resolve()
    if not root.is_dir():
        raise HTTPException(404, "Not a folder plugin")
    target = (root / asset_path).resolve()
    if root not in target.parents or not target.is_file():
        raise HTTPException(404, "No such asset")
    return FileResponse(target)


# Plugin handlers get their own slice of the worker pool. run_in_threadpool
# uses anyio's DEFAULT limiter — the same one every sync route shares — so
# enough simultaneous slow plugin calls (an LLM that takes 30s, twelve tabs
# open) would fill it and stall the app anyway, which is the very thing
# moving them off the event loop was meant to prevent. A limiter of their
# own bounds plugins without touching what core routes can use.
PLUGIN_THREADS = anyio.CapacityLimiter(8)


async def _run_plugin_handler(handler, req):
    """Run a plugin's handler off the event loop, under the plugin limiter."""
    return await anyio.to_thread.run_sync(functools.partial(handler, req),
                                          limiter=PLUGIN_THREADS)


@app.api_route("/api/plugin/{fs_name}/{route:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def api_plugin_dispatch(fs_name: str, route: str, request: Request):
    """One dispatcher for every plugin-registered backend route (see
    plugin_api.PluginAPI.register_api) rather than mounting real FastAPI
    routes per plugin: routes come and go with Settings → Plugins toggles,
    and looking the handler up at request time in the live registry makes
    a reload instantly authoritative — no stale route objects to tear out
    of the app. The CSRF middleware already gates non-GET /api/* calls.
    Handlers get a plain PluginRequest and return JSON-able data;
    ValueError is the analyst-actionable 400 (same split api_view uses),
    anything else surfaces as the 500 it is."""
    entry = PLUGINS.get_api(fs_name, route)
    if entry is None:
        raise HTTPException(404, f"No plugin route {fs_name}/{route}")
    if request.method not in entry["methods"]:
        raise HTTPException(405, f"{request.method} not allowed on {fs_name}/{route}")
    body = None
    raw = await request.body()
    if raw:
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            raise HTTPException(400, "Request body must be JSON")
    req = plugin_api.PluginRequest(
        request.method, route, dict(request.query_params), body, STORE,
        storage=WS.PluginData(fs_name), plugin=fs_name,
        loopback=_is_loopback(request),
    )
    try:
        # In a worker thread, NOT on the event loop. A plugin handler is
        # ordinary blocking Python — an LLM call, a lookup against a remote
        # service — and calling it here directly froze the whole server for
        # its duration: the grid, the presence stream, every other request.
        # Row actions already went through the threadpool (their route is a
        # plain `def`); this is the one that didn't.
        return JSONResponse(await _run_plugin_handler(entry["handler"], req))
    except ValueError as e:
        raise HTTPException(400, str(e))


class RowActionBody(BaseModel):
    """The row menu's selection: (source_id, rid) pairs — a merged view's
    rows carry their member source ids, a plain table's carry its own —
    plus the right-clicked cell, when the click landed on one."""
    source_id: int
    pairs: list[list[int]]
    column: str | None = None
    value: str | None = None


def _resolve_row_action_rows(pairs: list[tuple[int, int]]) -> list[dict]:
    """(source_id, rid) pairs -> full cells, grouped per real source. Reads
    go through run_sql (the read-only path), so a big selection never
    touches the writer lock."""
    st = store()
    by_source: dict[int, list[int]] = {}
    for sid, rid in pairs:
        by_source.setdefault(sid, []).append(rid)
    rows = []
    for sid, rids in by_source.items():
        try:
            src = st.get_source(sid)
        except KeyError:
            raise HTTPException(400, f"No table {sid}")
        cols = [c["name"] for c in src["columns"] if not c.get("derived")]
        sel = ", ".join(q(c) for c in cols)
        marks = ",".join(str(int(r)) for r in rids)
        res = st.run_sql(f"SELECT rid, {sel} FROM {q(src['table_name'])} WHERE rid IN ({marks})",
                         limit=len(rids))
        for r in res["rows"]:
            rows.append({"rid": r[0], "source_id": sid, "cells": dict(zip(cols, r[1:]))})
    return rows


@app.post("/api/plugins/row_action/{fs_name}/{action_id}")
async def api_plugin_row_action(fs_name: str, action_id: str, body: RowActionBody, request: Request):
    """Resolve the selected rows to full cells and hand them to the
    plugin's handler (see PluginAPI.register_row_action). Rows are read
    per real source through run_sql — the read-only path — so a slow
    handler never touches the writer lock; the per-action max_rows cap is
    enforced here, not trusted from the client."""
    action = PLUGINS.get_row_action(fs_name, action_id)
    if action is None:
        raise HTTPException(404, f"No row action {fs_name}/{action_id}")
    pairs = [(int(a), int(b)) for a, b in body.pairs][: action["max_rows"] + 1]
    if len(pairs) > action["max_rows"]:
        raise HTTPException(400, f"{action['label']} takes at most {action['max_rows']} rows")
    # Resolving the selection is up to max_rows SQL reads; off the loop like
    # everything else on this route (it became async so the handler could
    # run under the plugin limiter — which would have moved this work ONTO
    # the loop if it stayed inline).
    rows = await run_in_threadpool(_resolve_row_action_rows, pairs)
    req = plugin_api.PluginRequest(
        "POST", f"row_action/{action_id}", {},
        {"source_id": body.source_id, "column": body.column, "value": body.value, "rows": rows},
        STORE, storage=WS.PluginData(fs_name), plugin=fs_name,
        loopback=_is_loopback(request))
    try:
        out = await _run_plugin_handler(action["handler"], req)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return JSONResponse(out if out is not None else {"ok": True})


class PluginToggle(BaseModel):
    fs_name: str   # the plugins/ entry's file/folder name — the identity that exists without importing
    enabled: bool | None = None          # legacy body: on/off everywhere
    scope: str | None = None             # on_all | off_all | on_case | off_case | follow_case


@app.post("/api/plugins/toggle")
def api_plugins_toggle(body: PluginToggle):
    """Settings → Plugins checkbox. Persists to workspace/plugins.json and
    reloads the registry immediately — a disabled plugin's code is not
    merely unrouted, it is never imported on any later load (see
    PluginRegistry.load), which is the whole value of an off switch on
    something that runs with the app's privileges."""
    rec = next((p for p in PLUGINS.describe() if p["fs_name"] == body.fs_name), None)
    if rec is None:
        raise HTTPException(404, f"No installed plugin named {body.fs_name}")
    if rec.get("bundled") and body.fs_name in RETIRED_BUNDLED_EXAMPLES:
        # Nothing to persist: _reload_plugins would ignore the pref or the
        # override, and the dropdown would then show a state that is not.
        raise HTTPException(400, RETIRED_BUNDLED_EXAMPLES[body.fs_name])
    scope = body.scope
    if scope is None:
        if body.enabled is None:
            raise HTTPException(400, "Send scope (on_all/off_all/on_case/off_case) or the legacy enabled flag")
        scope = "on_all" if body.enabled else "off_all"
    if scope not in ("on_all", "off_all", "on_case", "off_case", "follow_case"):
        raise HTTPException(400, f"Unknown scope {scope!r}")
    default_on = not rec.get("bundled")
    if scope in ("on_all", "off_all"):
        # The "everywhere" scopes also clear this case's override — picking
        # them is a statement about every case, and a leftover override
        # silently exempting the open one would make the dropdown a liar.
        WS.plugin_prefs.set_machine_enabled(body.fs_name, scope == "on_all", default_on)
        if STORE is not None and not STORE.closed:
            overrides = _case_plugin_overrides()
            if body.fs_name in overrides:
                del overrides[body.fs_name]
                STORE.set_case_setting("plugin_overrides", json.dumps(overrides) if overrides else None)
    else:
        if STORE is None or STORE.closed:
            raise HTTPException(400, "Open a case first — per-case scopes live in the case file")
        overrides = _case_plugin_overrides()
        if scope == "follow_case":
            # Drop this case's override and go back to following the
            # machine setting, whatever it is. The only other way to
            # reach that state was to re-pick an "everywhere" scope,
            # which clears the override as a side effect — fine when the
            # machine setting you want is the one already set, and a
            # silent rewrite of every other case's behaviour when it
            # isn't. Removing an override should not be able to do that.
            overrides.pop(body.fs_name, None)
        else:
            overrides[body.fs_name] = scope == "on_case"
        STORE.set_case_setting("plugin_overrides", json.dumps(overrides) if overrides else None)
    _reload_plugins()
    return api_plugins()


class PluginBundleBody(BaseModel):
    name: str
    plugins: list[str] = []
    dashboard: list | None = None   # profile: an optional dashboard layout
    dashboards: list | None = None  # profile: extra named boards [{name, widgets}]
    variables: list | None = None   # profile: variable DEFINITIONS the case should carry
    description: str | None = None  # profile: what this profile is for, shown in the list
    watchlist: list | None = None   # profile: the starter indicators it seeds
    # Lineage: which shipped profile this is a copy of, and the version it
    # was copied at. Written by "Copy to edit" and carried through every
    # later edit, so the manager can offer the diff when the shipped one
    # moves on. Named from_profile rather than the plain `from` the plan
    # asked for — `from` is a Python keyword and cannot be a field name.
    from_profile: str | None = None
    from_version: int | None = None


@app.get("/api/plugin_bundles")
def api_plugin_bundles():
    return WS.plugin_bundles.list()


@app.post("/api/plugin_bundles")
def api_plugin_bundles_save(body: PluginBundleBody):
    try:
        return WS.plugin_bundles.save(
            body.name, body.plugins, dashboard=body.dashboard, variables=body.variables,
            dashboards=body.dashboards, description=body.description, watchlist=body.watchlist,
            from_profile=body.from_profile, from_version=body.from_version)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/plugin_bundles/{bundle_id}")
def api_plugin_bundles_delete(bundle_id: int):
    WS.plugin_bundles.delete(bundle_id)
    return {"ok": True}


@app.get("/api/plugin_bundles/{bundle_id}/export")
def api_plugin_bundles_export(bundle_id: int):
    """One profile as a file, the way saved filters already export — same
    {"format": ..., <payload>} envelope, one profile instead of every
    filter, because a profile is the unit an analyst hands to a
    colleague."""
    try:
        data = WS.plugin_bundles.export_one(bundle_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", data["profile"]["name"]).strip("-") or "profile"
    return JSONResponse(
        data,
        headers=_attachment(f"winnow-profile-{slug}.json"),
    )


@app.post("/api/plugin_bundles/import")
async def api_plugin_bundles_import(file: UploadFile = File(...)):
    """The other half. A malformed file, an unreadable one and one
    carrying a key this version does not understand are all 400s with the
    reason in them — an import that half-worked would leave a profile
    that looks complete and is not."""
    try:
        data = json.loads(await file.read())
    except Exception as e:
        raise HTTPException(400, f"Not a valid profile file: {e}")
    try:
        return WS.plugin_bundles.import_one(data)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/plugin_bundles/{bundle_id}/diff")
def api_plugin_bundles_diff(bundle_id: int):
    """What the shipped profile a copy came from has that the copy does
    not. 404 for a profile with no lineage — there is no question to
    answer, rather than an empty one."""
    try:
        diff = WS.plugin_bundles.upstream_diff(bundle_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    if diff is None:
        raise HTTPException(404, "That profile is not a copy of a shipped one")
    return diff


@app.post("/api/plugin_bundles/{bundle_id}/take_update")
def api_plugin_bundles_take_update(bundle_id: int):
    """Replace a copy's contents with the shipped profile's. Always a
    button (see PluginBundles.take_upstream) — nothing here runs on its
    own, and applying a profile never takes an update either."""
    try:
        return WS.plugin_bundles.take_upstream(bundle_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


# The four independently skippable parts of an apply, in the order the
# sheet lists them. A profile apply used to be all four, silently: every
# installed plugin got an explicit override, boards were replaced BY
# NAME, indicators were seeded and a scan started. Each is now something
# an analyst can decline — take the board, leave my plugins alone — and
# the names below are the contract between the sheet and this route.
APPLY_PARTS = ("plugins", "boards", "watchlist", "variables")


def _profile_board_origin(name: str) -> str:
    """What `origin` a board applied by this profile carries.

    It is what makes "you have edited this board" answerable: any hand
    edit clears origin (Store.set_dashboard_widgets), so a board still
    stamped with this profile is the profile's own untouched copy and
    replacing it discards nothing. A board applied before this stamp
    existed reads as edited, which errs toward warning — the direction
    the plugin-board add already errs in."""
    return f"profile:{name}"


@app.get("/api/plugin_bundles/{bundle_id}/plan")
def api_plugin_bundles_plan(bundle_id: int):
    """What applying this profile to the OPEN CASE would actually change,
    counted against the case rather than described in general.

    Read-only, and the numbers the apply sheet prints: which plugins go
    on and which go off, which board is replaced and whether it has been
    edited since, which indicators are new and how many tables seeding
    them would scan, which variables will be asked for. Nothing here
    writes — that is the whole point of the sheet."""
    if STORE is None or STORE.closed:
        raise HTTPException(400, "Open a case first — a profile applies per case")
    try:
        bundle = WS.plugin_bundles.get(bundle_id)
    except KeyError as e:
        raise HTTPException(404, str(e))

    wanted = set(bundle["plugins"])
    installed = PLUGINS.describe()
    known = {p["fs_name"] for p in installed}
    on_now = {p["fs_name"] for p in installed if p.get("enabled")}
    plugins = {
        "turn_on": sorted((wanted & known) - on_now),
        "already_on": sorted(wanted & on_now),
        "turn_off": sorted(on_now - wanted),
        "stay_off": len(known - wanted - on_now),
        "missing": sorted(wanted - known),   # named by the profile, not installed here
        # How many explicit case overrides the write lands. Applying does
        # not only move the plugins that differ: it writes an override for
        # EVERY installed plugin, which is what makes the case's set the
        # profile's regardless of what the machine's defaults later become.
        # So the sheet has something to show — and something to leave
        # tickable — on a case that already matches the profile exactly.
        "pins": len(known),
    }

    def _board(name, widgets):
        existing = STORE.find_dashboard_by_name(name)
        live = sum(1 for w in widgets if isinstance(w, dict) and w.get("live"))
        out = {"name": name, "widgets": len(widgets), "live": live, "replaces": None}
        if existing:
            out["replaces"] = {"widget_count": existing["widget_count"],
                               "edited": existing.get("origin") != _profile_board_origin(bundle["name"])}
        return out

    boards = []
    if bundle.get("dashboard"):
        boards.append(_board(bundle["name"], bundle["dashboard"]))
    for board in bundle.get("dashboards") or []:
        bname = str(board.get("name") or "").strip()
        if bname and board.get("widgets"):
            boards.append(_board(bname, board["widgets"]))

    have = {i["value"] for i in STORE.list_indicators()}
    wl_new, wl_have = [], []
    for ind in bundle.get("watchlist") or []:
        val = str(ind.get("value") or "").strip()
        if not val:
            continue
        (wl_have if val in have else wl_new).append(val)

    values = {v["name"]: v["value"] for v in STORE.list_variables()}
    variables = []
    for d in bundle.get("variables") or []:
        vname = str(d.get("name") or "").strip()
        # Exactly what the apply will accept. Store.seed_variables skips a
        # name outside VARIABLE_NAME_RE, and a profile that arrived as a
        # file has had no name checked anywhere (the builder's guard is
        # client-side), so listing one here would promise a variable that
        # is never created and never asked for.
        if not Store.VARIABLE_NAME_RE.match(vname):
            continue
        # A declared DEFAULT is not a value this case holds, but apply
        # creates the row with it, so a required variable carrying one is
        # never prompted for. The sheet needs both facts to say which of
        # the two happens rather than promising a prompt that never comes.
        variables.append({"name": vname, "label": d.get("label") or "",
                          "required": bool(d.get("required")),
                          "set": bool(values.get(vname)),
                          "default": str(d.get("default") or "")})

    return {"name": bundle["name"], "shipped": bool(bundle.get("shipped")),
            "plugins": plugins, "boards": boards,
            "watchlist": {"new": wl_new, "existing": wl_have,
                          "scan_tables": len(STORE.watchlist_scan_sources()) if wl_new else 0},
            "variables": variables}


class BundleApplyBody(BaseModel):
    """Which parts of the profile to apply, from APPLY_PARTS.

    None means all four — what apply meant before the sheet existed, and
    what the new-case dialog's Profile select and any script calling
    this route still send."""
    parts: list[str] | None = None


@app.post("/api/plugin_bundles/{bundle_id}/apply")
def api_plugin_bundles_apply(bundle_id: int, body: BundleApplyBody | None = None):
    """Apply a profile to the open case, part by part.

    With every part on (the default): the case's per-plugin overrides
    become exactly this bundle — every installed plugin gets an explicit
    on/off override, so the case's plugin set is the bundle regardless of
    machine defaults, in one registry reload — its boards are upserted by
    name, its indicators seeded and scanned, and its variable definitions
    seeded. Each of those is skippable independently, because they are
    four different decisions that only ever arrived as one."""
    if STORE is None or STORE.closed:
        raise HTTPException(400, "Open a case first — per-case scopes live in the case file")
    try:
        bundle = WS.plugin_bundles.get(bundle_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    parts = list(APPLY_PARTS) if (body is None or body.parts is None) else list(body.parts)
    unknown = [p for p in parts if p not in APPLY_PARTS]
    if unknown:
        raise HTTPException(400, f"Not a part of a profile: {', '.join(unknown)}")
    wanted = set(bundle["plugins"])
    known = {p["fs_name"] for p in PLUGINS.describe()}
    if "plugins" in parts:
        overrides = _case_plugin_overrides()
        for fs_name in known:
            overrides[fs_name] = fs_name in wanted
        STORE.set_case_setting("plugin_overrides", json.dumps(overrides))
        _reload_plugins()
    # A profile's dashboard becomes a NAMED dashboard on apply, keyed by the
    # profile name (a second apply refreshes it rather than duplicating).
    # Applying a plain plugin bundle (no dashboard) leaves the case's own
    # dashboards untouched.
    boards_applied = []
    dashboard_applied = False
    if "boards" in parts:
        origin = _profile_board_origin(bundle["name"])
        if bundle.get("dashboard"):
            STORE.upsert_dashboard_by_name(bundle["name"], bundle["dashboard"], origin=origin)
            dashboard_applied = True
        # Extra named boards a profile carries land under their own names,
        # same upsert-by-name rule and the same stamp. No SHIPPED profile
        # has one — the KAPE host overview, which is what this was written
        # for, is part of the triage board now — but Save-as-profile writes
        # whatever boards it was given.
        for board in bundle.get("dashboards") or []:
            bname = str(board.get("name") or "").strip()
            if bname and board.get("widgets"):
                STORE.upsert_dashboard_by_name(bname, board["widgets"], origin=origin)
                boards_applied.append(bname)
    # A profile can seed a starter watchlist: add its indicators (dedup by
    # value) and scan the case, so the IOC rollups have data immediately.
    seeded = 0
    if "watchlist" in parts and bundle.get("watchlist"):
        have = {i["value"] for i in STORE.list_indicators()}
        for ind in bundle["watchlist"]:
            val = (ind.get("value") or "").strip()
            if val and val not in have:
                # No auto-tag, whatever the profile says: a profile is a
                # cross-case template, and a tag id means something only
                # in the case that numbered it — the rule
                # import_watchlist_from_case follows for the same reason.
                STORE.add_indicator(val, ind.get("kind", "other"), ind.get("note"))
                have.add(val)
                seeded += 1
        if seeded:
            with contextlib.suppress(Exception):
                STORE.scan_all()
    # A profile's variable definitions seed rows (values never overwritten);
    # the required ones still empty come back so the UI can ask for them.
    variables_missing = STORE.seed_variables(bundle.get("variables") or []) if "variables" in parts else []
    # Which profiles this case has had applied, and when. In the case file
    # because it is a fact about the investigation, not about the machine:
    # the analyst who receives the .db should be able to see that it was
    # opened as a KAPE triage. It is also the only honest way for the
    # manager to badge a profile "applied" — a board of the same name
    # could have been built by hand.
    if parts:
        try:
            seen = json.loads(STORE.get_case_settings().get("profiles_applied") or "{}")
            if not isinstance(seen, dict):
                seen = {}
        except (TypeError, ValueError):
            seen = {}
        seen[bundle["name"]] = time.strftime("%Y-%m-%dT%H:%M:%S")
        STORE.set_case_setting("profiles_applied", json.dumps(seen))
    return {"applied": bundle["name"],
            "parts": parts,
            "variables_missing": variables_missing,
            "enabled": sorted(wanted & known),
            "missing": sorted(wanted - known),  # in the bundle, not installed here
            "dashboard_applied": dashboard_applied,
            "dashboards_applied": boards_applied,
            "watchlist_seeded": seeded,
            "plugins": api_plugins()}


@app.post("/api/plugins/install")
async def api_plugins_install(
    request: Request,
    files: list[UploadFile] = File(...),
    paths: str | None = Form(None),  # JSON list of relative paths aligned with files — folder installs; omitted for a single .py
    overwrite: bool = Form(False),
):
    """Install a plugin picked from the local disk (Settings → Plugins):
    the browser uploads a single .py file, or a whole folder via a
    webkitdirectory picker (every file inside, with its path relative to
    the picked folder), and this copies it into PLUGIN_DIRS[0] and reloads.
    The same consent model as dropping the file in plugins/ by hand — the
    analyst explicitly picked it — with the copying done for them.

    Every relative path is validated before anything is written: rejects
    absolute paths and any '..' component, so an upload can't write
    outside the plugins directory, and a folder install may only create
    one top-level entry (the plugin folder itself). __pycache__/*.pyc
    ride-alongs from a picked folder are dropped rather than copied.

    A plugin that installs but then fails to load (syntax error, bad
    register()) is still a *successful install* — the files are kept, the
    response carries the load error, and the panel shows it exactly as it
    would any other broken plugin; deleting or fixing it is the analyst's
    call, same as a hand-copied broken plugin."""
    # Loopback only, like /api/browse_dir/new and for a stronger reason:
    # this route writes .py into the plugin directory and then imports it.
    # Every other gate here is a header a same-origin page can set.
    if not _is_loopback(request):
        raise HTTPException(403, "Plugin installation is local-only")
    try:
        rel_paths = json.loads(paths) if paths else [f.filename or "" for f in files]
    except json.JSONDecodeError:
        raise HTTPException(400, "paths must be a JSON list")
    if len(rel_paths) != len(files):
        raise HTTPException(400, "paths and files must align")

    keep: list[tuple[Path, UploadFile]] = []  # (relative path, upload)
    root = PLUGIN_DIRS[0].resolve()
    for rel, f in zip(rel_paths, files):
        parts = _plugin_upload_parts(rel)
        # Belt and braces over the segment check, the way browse_dir/new
        # does it: whatever the string did, the file has to land inside
        # plugins/ (a symlink already in there pointing out included).
        if parts is None or root not in (root / Path(*parts)).resolve().parents:
            raise HTTPException(400, f"Unsafe path in upload: {rel!r}")
        p = Path(*parts)
        if "__pycache__" in p.parts or p.suffix == ".pyc":
            continue
        keep.append((p, f))
    if not keep:
        raise HTTPException(400, "Nothing installable in the upload")

    if all(len(p.parts) == 1 for p, _ in keep):
        if len(keep) != 1 or keep[0][0].suffix != ".py":
            raise HTTPException(400, "A single-file plugin must be exactly one .py file")
        fs_name = keep[0][0].stem
        dest = PLUGIN_DIRS[0] / keep[0][0].name
    else:
        tops = {p.parts[0] for p, _ in keep}
        if len(tops) != 1:
            raise HTTPException(400, "A folder install must contain one top-level folder")
        fs_name = tops.pop()
        if not any(p.parts == (fs_name, "__init__.py") for p, _ in keep):
            raise HTTPException(400, f"Not a plugin package: no {fs_name}/__init__.py in the folder")
        dest = PLUGIN_DIRS[0] / fs_name
    # What an overwrite would delete must itself be an entry directly in
    # plugins/ — never the folder, never something a link points at.
    if dest.resolve().parent != root:
        raise HTTPException(400, f"Unsafe plugin name: {fs_name!r}")

    # Taken means the NAME, not the path: foo.py and foo/ are the same
    # plugin to the loader, which loads whichever sorts first (the folder)
    # and ignores the other. Checking only `dest` installed foo.py beside an
    # existing foo/, reported "Installed foo", and the new file never ran.
    other = (PLUGIN_DIRS[0] / fs_name) if dest.suffix == ".py" else (PLUGIN_DIRS[0] / f"{fs_name}.py")
    other_is_plugin = (other.is_file() if other.suffix == ".py"
                       else (other / "__init__.py").is_file())
    taken = [d for d in (dest, other)
             if (d.exists() and (d is dest or other_is_plugin))
             and d.resolve().parent == root]
    if taken and not overwrite:
        # 409, not 400: the request is fine, the name is simply taken —
        # the frontend confirms and retries with overwrite=true.
        raise HTTPException(409, f"A plugin named {fs_name} is already installed")
    for d in taken if overwrite else ():
        await run_in_threadpool(_remove_plugin_dest, d)

    PLUGIN_DIRS[0].mkdir(parents=True, exist_ok=True)
    for p, f in keep:
        out_path = PLUGIN_DIRS[0] / p
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "wb") as out:
            while chunk := await f.read(4 << 20):
                out.write(chunk)

    # Installing something states intent to use it — clear any stale
    # disabled mark left by an earlier install under the same name.
    WS.plugin_prefs.set_enabled(fs_name, True)
    # A reload IMPORTS every enabled plugin, i.e. runs arbitrary module-level
    # Python. On the loop that is the plugin-dispatch defect again, just at
    # install time. (The other _reload_plugins() callers are sync `def`
    # routes, which FastAPI already threadpools.)
    await run_in_threadpool(_reload_plugins)
    rec = next((p for p in PLUGINS.describe() if p["fs_name"] == fs_name), None)
    return {"installed": fs_name, "error": rec["error"] if rec else None, **api_plugins()}


def _plugin_upload_parts(rel) -> tuple[str, ...] | None:
    """The path segments of one uploaded plugin file, or None if it is not
    a plain relative path on EVERY platform Winnow runs on.

    The check used to be `Path(...).is_absolute()` plus "no '..'", which is
    POSIX's idea of safe. On Windows a rooted-but-driveless path
    (`\\Windows\\Tasks\\x.py`) and a drive-relative one (`C:__init__.py`) are
    neither absolute nor dotted, so both passed, and `plugins / p` then
    pointed outside plugins/ — with overwrite on, the destination was
    rmtree'd first, and a drive-relative fs_name could make that a drive.
    So every Windows form is refused wherever this runs: a drive, a root,
    and a colon in any segment (drive-relative paths and NTFS alternate
    streams — never part of a real plugin's file name)."""
    if not isinstance(rel, str) or not rel:
        return None
    win = PureWindowsPath(rel)
    if win.drive or win.root:
        return None
    parts = tuple(x for x in rel.replace("\\", "/").split("/") if x not in ("", "."))
    if not parts or rel.replace("\\", "/").startswith("/"):
        return None
    if any(x == ".." or ":" in x for x in parts):
        return None
    return parts


def _remove_plugin_dest(dest: Path) -> None:
    """Delete an installed plugin before overwriting it. A named function
    rather than a lambda at the call site so it is clear — to a reader and
    to tests/test_event_loop_blocking.py — that the deletion happens in a
    worker thread, not on the loop."""
    shutil.rmtree(dest) if dest.is_dir() else dest.unlink()


def _ingest_via_plugin(path: str, format_id: str, name: str | None,
                       options: dict, build_fts: bool, recorded_path: str | None = None) -> dict:
    """Shared by the path and upload plugin-ingest routes: resolve the
    format, run its parse, feed the result through Store.ingest_rows. The
    parse call itself runs outside Store.lock (it's pure file reading —
    only the row batches inside ingest_rows ever hold the lock), so a slow
    multi-GB parse doesn't freeze other requests any more than a big CSV
    import does.

    `recorded_path` is what the table says it came from, when that is not
    `path`: an upload is parsed (and hashed) from a spool that is deleted
    the moment this returns, and the name the browser sent is the only
    honest answer to "which file was this"."""
    fmt = PLUGINS.get_format(format_id)  # KeyError -> 400 at the route
    opts = fmt.resolve_options(options)
    # A gzipped single file (hostd.0.gz) is parsed from a decompressed
    # copy, under the name inside it — a plugin parser takes a path and
    # reads meaning from its name (esxi_logs takes the log type from it).
    # The table records the .gz, as it records an upload's own name.
    with gzipped.decompressed(path, recorded_path or path) as real:
        result = fmt.parse(real, opts)
        if not isinstance(result, dict) or "columns" not in result or "rows" not in result:
            raise ValueError(f"Plugin format {format_id} returned no columns/rows")
        rec = store().ingest_rows(
            result["columns"], result["rows"],
            name=name or result.get("name") or os.path.basename(path),
            path=real, build_fts=build_fts,
            column_types=result.get("column_types"),
        )
    if recorded_path is None and real != path:
        recorded_path = os.path.abspath(path)
    if recorded_path is not None:
        store().set_source_path(rec["id"], recorded_path)
        rec["path"] = recorded_path
    return rec


@app.post("/api/ingest/plugin/path")
def api_ingest_plugin_path(body: IngestPluginPath):
    """Plugin sibling of api_ingest_path / api_ingest_json_path — same
    by-server-path ingest for directory import and scripted use, with the
    parsing done by a plugin-registered format instead of a built-in."""
    if not os.path.isfile(body.path):
        raise HTTPException(400, f"No file at {body.path}")
    _check_import_folder(body.folder_id)
    try:
        rec = _ingest_via_plugin(body.path, body.format_id, body.name, body.options, body.build_fts)
        # Filed in the chosen table folder and, for a directory import,
        # under the folder mirroring its on-disk path beneath that — and
        # then brought in closed, as the job path does (a folder import
        # shouldn't open a tab per file).
        if body.folder_id is not None or body.folder_path:
            rec["folder_id"] = store().file_imported_sources(
                [rec["id"]], folder_id=body.folder_id, folder_path=body.folder_path)
        if body.folder_path:
            store().set_tab_open(rec["id"], False)
        return rec
    except Exception as e:  # surface the real parser error to the UI, same as the other ingest routes
        raise HTTPException(400, str(e))


@app.post("/api/ingest/plugin/upload")
async def api_ingest_plugin_upload(
    file: UploadFile = File(...),
    format_id: str = Form(...),
    name: str | None = Form(None),
    options: str | None = Form(None),  # JSON-encoded dict, since multipart forms are flat
    build_fts: bool = Form(True),
    folder_id: int | None = Form(None),  # the table folder to file it in; None = top level
):
    # Spooled under the upload's own name (see _upload_spool — a parser
    # may read meaning from it) and removed whichever way the import ends:
    # it used to stay, a full copy of every uploaded $MFT in the temp
    # folder, with the table's path pointing at it.
    _check_import_folder(folder_id)
    spool_dir, tmp = _upload_spool(file.filename, "upload.bin")
    try:
        with open(tmp, "wb") as out:
            while chunk := await file.read(4 << 20):
                out.write(chunk)
        opts = json.loads(options) if options else {}
        # A plugin parser is arbitrary Python — MFT parsing, an archive
        # walk — and ran on the loop until now, the same defect the plugin
        # ROUTE dispatcher had.
        rec = await run_in_threadpool(
            _ingest_via_plugin, tmp, format_id, name or file.filename, opts, build_fts,
            os.path.basename(tmp))
        return await run_in_threadpool(_file_imported, rec, folder_id)
    except Exception as e:
        raise HTTPException(400, str(e))
    finally:
        _remove_spool(spool_dir, tmp)


@app.delete("/api/source/{source_id}")
def api_drop_source(source_id: int):
    try:
        store().drop_source(source_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        # 409, not 400: the request is well-formed and will succeed once
        # the merge above it is gone. The message names which one.
        raise HTTPException(409, str(e))
    return {"ok": True}


class TabOpenReq(BaseModel):
    open: bool


@app.post("/api/source/{source_id}/open")
def api_set_tab_open(source_id: int, body: TabOpenReq):
    """Toggles whether a source (or, via a negative id, a merge) has a
    visible tab — this is the 'close tab' action now; it never touches the
    underlying data. Hard delete is a separate, explicit action
    (DELETE /api/source/{id} / DELETE /api/merges/{id})."""
    store().set_tab_open(source_id, body.open)
    return {"ok": True}


class TabsOpenReq(BaseModel):
    source_ids: list[int]


@app.post("/api/tabs/open")
def api_open_tabs(body: TabsOpenReq):
    """Open tabs for several tables at once — the sidebar's "open all" and
    "open all with tags", and the Tables manager's "Open all tagged",
    which used to be a POST per table. Answers with how many tabs it
    actually opened (ones already open don't count); an id that names no
    table is a 400, not a tab for nothing."""
    try:
        return {"opened": store().open_tabs(body.source_ids)}
    except KeyError as e:
        raise HTTPException(400, str(e).strip("'"))


@app.post("/api/tabs/close_all")
def api_close_all_tabs():
    """Close every open tab at once (the tables stay in the case)."""
    store().close_all_tabs()
    return {"ok": True}


class NicknameReq(BaseModel):
    nickname: str | None = None


@app.post("/api/source/{source_id}/nickname")
def api_set_source_nickname(source_id: int, body: NicknameReq):
    """Sets (or, with an empty value, clears) a source's display nickname;
    on a merge (negative id) it renames the merge. Returns the refreshed
    source record."""
    try:
        return store().set_source_nickname(source_id, body.nickname)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


# ------------------------------------------------------------------ folders
#
# Sidebar folders an analyst sorts tables into (and a directory import
# reproduces from disk). Organizational metadata in the case file — see
# Store's folder methods and META_SCHEMA. All behind the CSRF header gate
# like every other mutating route.

class FolderCreate(BaseModel):
    name: str
    parent_id: int | None = None


class FolderRename(BaseModel):
    name: str


class FolderMove(BaseModel):
    parent_id: int | None = None   # None = top level
    pos: int | None = None


class FolderReorder(BaseModel):
    parent_id: int | None = None
    ordered_ids: list[int]


class SourceFolderReq(BaseModel):
    folder_id: int | None = None   # None = back to the root (ungrouped)
    pos: int | None = None


@app.get("/api/folders")
def api_folders_list():
    return store().list_folders()


@app.post("/api/folders")
def api_folders_create(body: FolderCreate):
    try:
        return store().create_folder(body.name, body.parent_id)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/folders/reorder")
def api_folders_reorder(body: FolderReorder):
    store().reorder_folders(body.parent_id, body.ordered_ids)
    return {"ok": True}


@app.post("/api/folders/{folder_id}/rename")
def api_folder_rename(folder_id: int, body: FolderRename):
    try:
        store().rename_folder(folder_id, body.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


@app.post("/api/folders/{folder_id}/move")
def api_folder_move(folder_id: int, body: FolderMove):
    try:
        store().move_folder(folder_id, body.parent_id, body.pos)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


@app.delete("/api/folders/{folder_id}")
def api_folder_delete(folder_id: int):
    try:
        store().delete_folder(folder_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


@app.post("/api/source/{source_id}/folder")
def api_set_source_folder(source_id: int, body: SourceFolderReq):
    """Put a table (real source or, via a negative id, a merge) in a folder,
    or with folder_id=null back at the root. Organizational only — never
    touches the source's data."""
    try:
        store().set_source_folder(source_id, body.folder_id, body.pos)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


class MergeCreate(BaseModel):
    name: str
    source_ids: list[int]
    # 'all' keeps every member's columns (empty where a member lacks one),
    # 'shared' only those every member has — see Store._merge_columns.
    col_mode: str = "all"
    source_column: bool = False


class MergeUpdate(BaseModel):
    name: str | None = None
    source_ids: list[int] | None = None
    col_mode: str | None = None
    source_column: bool | None = None


@app.get("/api/merges")
def api_merges_list():
    return store().list_merges()


@app.post("/api/merges")
def api_merges_create(body: MergeCreate):
    try:
        return store().create_merge(body.name, body.source_ids, body.col_mode, body.source_column)
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))


class MergePreview(BaseModel):
    source_ids: list[int]
    col_mode: str = "all"
    source_column: bool = False


@app.post("/api/merges/preview")
def api_merges_preview(body: MergePreview):
    """The merge builder's live preview: columns, who has them, a few rows."""
    try:
        return store().merge_preview(body.source_ids, body.col_mode, body.source_column)
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))


@app.put("/api/merges/{merge_id}")
def api_merges_update(merge_id: int, body: MergeUpdate):
    st = store()
    try:
        st._merge_row(merge_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    try:
        return st.update_merge(merge_id, body.name, body.source_ids, body.col_mode, body.source_column)
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))


@app.delete("/api/merges/{merge_id}")
def api_merges_delete(merge_id: int):
    store().delete_merge(merge_id)
    return {"ok": True}


@app.post("/api/view")
def api_view(spec: ViewSpec):
    try:
        return store().build_view(spec.source_id, spec.model_dump())
    except (ValueError, KeyError) as e:
        # Only the analyst-fixable failures are 400s: a bad filter fragment,
        # an unknown column, a source that's gone. Anything else is a defect
        # in here and should surface as a 500 — blanket-catching Exception
        # made a genuine SQL bug show up in the UI as "Filter error: ...",
        # blaming the analyst's filter for something they can't fix and
        # burying the traceback.
        raise HTTPException(400, str(e))


@app.post("/api/view/start")
def api_view_start(spec: ViewSpec, wait_ms: int | None = None):
    """The same build as /api/view, run in the background as a *held*
    view (Store.start_view_job): the grid keeps its rows until the client
    adopts the result. Waits up to `wait_ms` (Store default 250, clamped
    to Store.VIEW_JOB_INLINE_WAIT_MAX_MS — the wait parks one of the
    shared threadpool workers, and the client never sends the parameter)
    so a fast search answers with `status: "done"` and its view inline;
    otherwise `running`, and the client polls /api/view/job. A build
    error lands in the record (`error`, `error_status` 400 for the
    analyst-fixable kind), never as this route's status."""
    return store().start_view_job(spec.source_id, spec.model_dump(), wait_ms=wait_ms)


@app.get("/api/view/job")
def api_view_job(job_id: int):
    """404 when the job is gone — superseded by a newer build for the same
    source, or from a case since closed. The poller stops on it."""
    job = store().get_view_job(job_id)
    if job is None:
        raise HTTPException(404, "No such view job")
    return job


@app.post("/api/view/job/cancel")
def api_view_job_cancel(job_id: int):
    """Cancel a running background build, or discard a finished one's
    still-pending view. A miss is `cancelled: false`, not an error."""
    return {"cancelled": store().cancel_view_job(job_id)}


class ViewAdopt(BaseModel):
    view_id: str


@app.post("/api/view/adopt")
def api_view_adopt(body: ViewAdopt):
    """Install a held view as its source's live one (Store.adopt_view);
    returns the same payload /api/view does. 409 with "expired" in the
    detail when the view is gone — a newer build evicted it — which the
    client answers by running the search again. (The closed-case 409 from
    closed_database_handler deliberately does NOT say "expired".)"""
    try:
        return store().adopt_view(body.view_id)
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.post("/api/view/sql")
def api_view_sql(spec: ViewSpec):
    """The spec rendered as standalone SQL for the SQL pane — same
    400-on-analyst-fixable split as api_view."""
    try:
        return {"sql": store().spec_sql(spec.source_id, spec.model_dump())}
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))


class FindTimestampReq(BaseModel):
    view_id: str
    value: str
    column: str | None = None


@app.post("/api/view/find_ts")
def api_view_find_ts(body: FindTimestampReq):
    try:
        res = store().find_nearest_timestamp(body.view_id, body.value, body.column)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(409, str(e))  # view expired — same contract as /api/rows
    if res is None:
        raise HTTPException(404, "No row in this view has a usable timestamp")
    return res


class TagTimeBoundsReq(BaseModel):
    source_id: int
    tag_ids: list[int] = []
    column: str | None = None


@app.post("/api/tag_time_bounds")
def api_tag_time_bounds(body: TagTimeBoundsReq):
    try:
        return store().tag_time_bounds(body.source_id, body.tag_ids, body.column)
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.delete("/api/view/{view_id}")
def api_view_close(view_id: str):
    store().close_view(view_id)
    return {"ok": True}


class CancelOp(BaseModel):
    token: str


@app.post("/api/cancel_op")
def api_cancel_op(body: CancelOp):
    """Interrupts the in-flight cancellable operation (view/timeline build,
    group summary, SQL pane query) started with this client-generated
    token. A miss — the operation already finished, or never started — is
    a no-op, reported as cancelled: false."""
    return {"cancelled": store().cancel_op(body.token)}


@app.get("/api/group_summary")
def api_group_summary(view_id: str, column: str, order: str = "count", direction: str | None = None,
                       limit: int = 1000, path: str = "", op_token: str | None = None,
                       bucket_datetime: bool = True):
    # `path` (the outer levels already fixed by nested grouping) is a
    # JSON-encoded list — GET query params don't carry structured data,
    # and this stays a GET (not POST) so it keeps the same cacheable,
    # side-effect-free shape as every other view-summary read. Checked
    # here, since a query string is anything anyone typed: one that isn't
    # JSON, or isn't a list of levels, is the request's fault (it used to
    # surface as a 500 from json.loads or from deep inside the store).
    try:
        path_list = json.loads(path) if path else None
    except ValueError:
        raise HTTPException(400, "path must be a JSON list of group levels")
    if path_list is not None and not (
            isinstance(path_list, list) and all(isinstance(p, dict) for p in path_list)):
        raise HTTPException(400, "path must be a JSON list of group levels")
    try:
        return JSONResponse(store().group_summary(view_id, column, order=order, direction=direction,
                                                  limit=min(limit, 5000), path=path_list,
                                                  op_token=op_token, bucket_datetime=bucket_datetime))
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.get("/api/distinct_values")
def api_distinct_values(view_id: str, column: str, op_token: str | None = None):
    """One column's distinct non-empty values over the current view, sorted
    — "Copy unique values" when nothing narrower than the view is picked
    (Store.distinct_values). Its own route rather than group_summary with a
    bigger limit: that one's 5,000 cap is sized for a group strip, and this
    list is meant to be complete or refused (`truncated`), with no counts
    to carry along."""
    try:
        return JSONResponse(store().distinct_values(view_id, column, op_token=op_token))
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.get("/api/histogram")
def api_histogram(view_id: str, column: str, max_buckets: int = 160, op_token: str | None = None,
                  stack: str | None = None, split_column: str | None = None,
                  split_values: str | None = None):
    """Time buckets of a datetime column over the CURRENT view — what the
    histogram strip between the toolbar and the grid draws
    (static/js/histogram.js). A side-effect-free view-summary read like
    group_summary, so a GET; max_buckets is clamped to what a canvas can
    usefully show.

    The errors split the way the strip keys on them. An expired view is
    the 409 every view read returns — a rebuild is under way and its own
    view change refetches. A column the table does not have (a derived
    column just removed, say) or one that is not a datetime is a 400 the
    strip shows as text. Both arrive as a KeyError, and they are told
    apart by TYPE: time_histogram raises ViewExpired for the handle and a
    plain KeyError carrying the column NAME for the column. Not by looking
    for "expired" in the message, which is what this route used to do —
    column names are user data (invariant #5), so a table with a column
    called `expired_at` got the 409 and the strip sat waiting for a view
    change that would fix nothing."""
    try:
        # `stack=tags` adds a per-bucket split by tag beside the plain
        # counts; `stack=value` / `stack=groups` one by the values
        # `split_values` (a JSON list) names in `split_column`. Anything
        # else is ignored rather than refused, so an old client and a new
        # server agree on the chart they already share.
        values = None
        if stack in ("value", "groups"):
            try:
                values = json.loads(split_values or "[]")
            except ValueError:
                values = None
            if not isinstance(values, list):
                raise HTTPException(400, "split_values must be a JSON list")
        return JSONResponse(store().time_histogram(
            view_id, column, max_buckets=max(20, min(max_buckets, 400)), op_token=op_token,
            stack=stack if stack in ("tags", "value", "groups") else None,
            split_column=split_column, split_values=values))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except ViewExpired as e:
        raise HTTPException(409, str(e))
    except KeyError as e:
        name = e.args[0] if e.args else column
        raise HTTPException(400, f"No column named {name!r} on this table")


class GroupExpand(BaseModel):
    view_id: str
    column: str
    value: Any = None
    path: list[dict] = []


@app.post("/api/group_expand")
def api_group_expand(body: GroupExpand):
    try:
        return store().expand_group(body.view_id, body.column, body.value, path=body.path or None)
    except KeyError as e:
        raise HTTPException(409, str(e))


class WhereValidate(BaseModel):
    source_id: int
    fragment: str


@app.post("/api/filter/validate")
def api_filter_validate(body: WhereValidate):
    try:
        store().validate_where_fragment(body.source_id, body.fragment)
        return {"ok": True}
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    except KeyError as e:
        # The table, not the fragment: there is nothing to validate against.
        raise HTTPException(404, str(e))


@app.get("/api/rows")
def api_rows(view_id: str, start: int = 0, count: int = 200):
    try:
        # Defense-in-depth ceiling against a malformed/huge count, not tied
        # to app.js's own PAGE (5000) except that it must stay comfortably
        # above it — a cap below PAGE would silently truncate every page
        # fetch, since ensurePage() trusts the response to have PAGE rows.
        #
        # Wrapped in JSONResponse here (and on the other hot, large-payload
        # reads below): returning a Response makes FastAPI skip
        # jsonable_encoder's per-value walk over every cell of every row —
        # pure overhead for payloads that are already plain
        # str/int/None — and go straight to json.dumps. This endpoint is
        # hit on every scroll, so the saving is felt continuously. Now a
        # step further: the page arrives already encoded, its cells
        # written by SQLite (Store.fetch_rows_json), the same bytes.
        return Response(store().fetch_rows_json(view_id, start, min(count, 10000)),
                        media_type="application/json")
    except ValueError as e:
        # Store._require_columns: the table is still importing (or an
        # import was killed mid-way). The analyst's tab says so rather
        # than reporting a server fault.
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.get("/api/tag_positions")
def api_tag_positions(view_id: str, height: int | None = Query(None, ge=1, le=100_000)):
    try:
        return JSONResponse(store().tag_positions(view_id, height=height))
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.get("/api/row_position")
def api_row_position(view_id: str, source_id: int, rid: int):
    try:
        return {"pos": store().find_position(view_id, source_id, rid)}
    except KeyError as e:
        raise HTTPException(409, str(e))


class ViewKeysBody(BaseModel):
    view_id: str
    positions: list[int] = []


class ViewPositionsBody(BaseModel):
    view_id: str
    keys: list = []   # [[source_id, rid], ...]


@app.post("/api/view/keys")
def api_view_keys(body: ViewKeysBody):
    """A selection's row ids, asked for before the view is rebuilt (see
    Store.view_keys / view.js rebuildView)."""
    try:
        return {"keys": store().view_keys(body.view_id, body.positions)}
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.post("/api/view/positions")
def api_view_positions(body: ViewPositionsBody):
    try:
        return store().view_positions(body.view_id, body.keys)
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.get("/api/column_values")
def api_column_values(source_id: int, column: str, limit: int = 200):
    try:
        return JSONResponse(store().column_values(source_id, column, min(limit, 2000)))
    except KeyError:
        raise HTTPException(404, "No such column")


class ColumnValuesBody(BaseModel):
    source_id: int
    column: str
    limit: int = 200
    spec: ViewSpec | None = None


@app.post("/api/column_values")
def api_column_values_in_spec(body: ColumnValuesBody):
    """The same list as the GET, counted over the rows `spec` leaves rather
    than the whole table (Store._column_values_in_spec): the value picker's
    list for a column that already has picks, sent its view's spec less
    them. A POST because a spec — the filter tree, the search terms — is
    structured and can be long, which a query string is neither. 400 for
    what the analyst can fix (a bad regex, a filter fragment), as
    /api/view answers it; 404 for a column the table doesn't have."""
    spec = body.spec.model_dump() if body.spec is not None else None
    try:
        return JSONResponse(store().column_values(body.source_id, body.column, min(body.limit, 2000), spec=spec))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError:
        raise HTTPException(404, "No such column")


@app.get("/api/column_indexes")
def api_column_indexes(source_id: int):
    """The auto-created filter indexes on a source (see
    Store._ensure_column_index_building) — nothing else surfaces them, and
    they cost real disk."""
    try:
        return store().list_column_indexes(source_id)
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.delete("/api/column_indexes")
def api_column_index_drop(source_id: int, column: str):
    try:
        store().drop_column_index(source_id, column)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


@app.get("/api/search_index")
def api_search_index():
    """Whether searches on this machine can use a search index at all, and
    the SQLite that decides it — the Tables manager says so rather than
    showing "not indexed" on every table forever."""
    return {"supported": Store.search_index_supported(), "sqlite": sqlite3.sqlite_version}


@app.post("/api/source/{source_id}/search_index")
def api_search_index_start(source_id: int):
    try:
        return store().start_search_index(source_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/column_maxlen")
def api_column_maxlen(source_id: int, columns: list[str] | None = Query(None),
                      reformatted: list[str] | None = Query(None)):
    try:
        return store().column_max_lengths(source_id, columns, reformatted)
    except ValueError as e:   # still importing (Store._require_columns)
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/tags")
def api_tags(source_id: int | None = None):
    out = {"tags": store().list_tags()}
    if source_id is not None:
        out.update(store().tag_counts(source_id))
    return out


@app.get("/api/tag_counts")
def api_tag_counts(view_id: str):
    """Tag counts scoped to one view — what the ribbon shows once a filter
    or search is on. 409 on an expired view, same contract as every other
    view-keyed read."""
    try:
        return store().tag_counts_in_view(view_id)
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.get("/api/tag_view_coverage")
def api_tag_view_coverage(view_id: str, tag_id: int):
    """How many rows this view has and how many of them already carry one
    tag — what the whole-view tag hotkey asks before it decides whether it
    is tagging or untagging, and what its confirm quotes. Same 409 on an
    expired view as every other view-keyed read."""
    try:
        return store().tag_coverage_in_view(view_id, tag_id)
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.post("/api/tags")
def api_tag_upsert(body: TagDef):
    return store().upsert_tag(body.id, body.name, body.color, body.hotkey)


@app.delete("/api/tags/{tag_id}")
def api_tag_delete(tag_id: int):
    store().delete_tag(tag_id)
    return {"ok": True}


class DefaultTagsWrite(BaseModel):
    tags: list[dict]


@app.get("/api/settings/default_tags")
def api_default_tags_get():
    return WS.tags.get()


@app.post("/api/settings/default_tags")
def api_default_tags_save(body: DefaultTagsWrite):
    return WS.tags.save(body.tags)


class AppSettingsWrite(BaseModel):
    default_ts_format: str | None = None
    remote_session: bool | None = None
    appearance: dict | None = None


@app.get("/api/settings/app")
def api_app_settings_get():
    return WS.app_settings.get()


@app.post("/api/settings/app")
def api_app_settings_save(body: AppSettingsWrite):
    try:
        return WS.app_settings.save(body.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(400, str(e))


class CaseSettingWrite(BaseModel):
    ts_format: str | None = None
    # Shows the "Add to dashboard" entries in the column-header menu, the
    # row menu and the Filters ▾ dropdown. Off, those menus stay short —
    # most analysts read boards someone else built and never author one.
    dashboard_creator: bool | None = None


@app.get("/api/case_settings")
def api_case_settings_get():
    return store().get_case_settings()


@app.post("/api/case_settings")
def api_case_settings_save(body: CaseSettingWrite):
    """Writes only the keys the body actually carried, so a client saving
    one setting can't blank another. A blank ts_format clears the case
    override (the case falls back to the system-wide default); a false
    dashboard_creator clears that key rather than storing "0", since
    absent already means off and set_case_setting deletes on None."""
    sent = body.model_fields_set
    if "ts_format" in sent:
        if body.ts_format is not None and body.ts_format not in WS.AppSettings.TS_FORMATS | {""}:
            raise HTTPException(400, f"Unknown timestamp format: {body.ts_format}")
        store().set_case_setting("ts_format", body.ts_format)
    if "dashboard_creator" in sent:
        store().set_case_setting("dashboard_creator", "1" if body.dashboard_creator else None)
    return store().get_case_settings()


# ------------------------------------------------------------ case variables

class CaseVariableWrite(BaseModel):
    name: str
    value: str | None = None
    description: str | None = None
    required: bool | None = None


@app.get("/api/case/variables")
def api_case_variables():
    return store().list_variables()


@app.post("/api/case/variables")
def api_case_variable_set(body: CaseVariableWrite):
    try:
        return store().set_variable(body.name, body.value, body.description, body.required)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/case/variables/{name}")
def api_case_variable_delete(name: str):
    store().delete_variable(name)
    return {"ok": True}


class CaseNotesWrite(BaseModel):
    body: str = ""


@app.get("/api/case/notes")
def api_case_notes_get():
    return store().get_case_notes()


@app.post("/api/case/notes")
def api_case_notes_save(body: CaseNotesWrite):
    return store().set_case_notes(body.body)


class IndicatorBody(BaseModel):
    value: str
    kind: str = "other"
    note: str | None = None
    auto_tag_id: int | None = None


class WatchlistImportBody(BaseModel):
    text: str = ""
    kind: str = "other"
    auto_tag_id: int | None = None


@app.get("/api/watchlist")
def api_watchlist_list():
    return store().list_indicators()


@app.post("/api/watchlist")
def api_watchlist_add(body: IndicatorBody):
    try:
        return store().add_indicator(body.value, body.kind, body.note, body.auto_tag_id)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/watchlist/import")
def api_watchlist_import(body: WatchlistImportBody):
    """One indicator per line; blanks and #-comments dropped; optional
    'value,kind' per line overrides the body default. The Watchlist's own
    Export… CSV is recognised by its header row and read back with each
    row's kind and note (Store.parse_indicator_list). Deduped against
    what's already in the list."""
    have = {i["value"] for i in store().list_indicators()}
    added_ids: list[int] = []
    try:
        entries = Store.parse_indicator_list(body.text, body.kind)
    except ValueError as e:
        raise HTTPException(400, str(e))
    for ind in entries:
        value = ind["value"]
        if value in have:
            continue
        try:
            added_ids.append(store().add_indicator(value, ind["kind"], ind["note"], body.auto_tag_id)["id"])
        except ValueError as e:   # an auto-tag that isn't a tag here fails the first line, before any write
            raise HTTPException(400, str(e))
        have.add(value)
    # `added_ids` is what the client scans for — the new entries only,
    # not the whole list again.
    return {"added": len(added_ids), "added_ids": added_ids, "indicators": store().list_indicators()}


@app.delete("/api/watchlist/{wid}")
def api_watchlist_delete(wid: int):
    store().delete_indicator(wid)
    return {"ok": True}


@app.post("/api/watchlist/scan")
def api_watchlist_scan(source_id: int | None = None, watchlist_id: int | None = None):
    """Synchronous scan — one source or every one, every indicator or
    one. Kept for profile apply (which scans inline while it seeds a
    watchlist) and scripts; the UI runs the job routes below."""
    wids = None if watchlist_id is None else [watchlist_id]
    return store().scan_source(source_id, wids) if source_id is not None else store().scan_all(wids)


class WatchlistScanStart(BaseModel):
    source_ids: list[int] | None = None     # None = every table
    watchlist_ids: list[int] | None = None  # None = every indicator
    # A finished (or still running) search-all job whose answers this scan
    # may reuse — see Store.seed_watchlist_from_search_all. An id naming no
    # live job is not an error: the scan simply reads every table, which is
    # what it did before there was a handoff at all.
    from_search_all: int | None = None


@app.post("/api/watchlist/scan/start")
def api_watchlist_scan_start(body: WatchlistScanStart | None = None):
    """The scan the UI runs: on a Store thread, answered at once with
    the job's snapshot (Store.start_watchlist_scan_job) — progress and
    per-indicator/per-table totals land in the record as each table
    finishes. One live scan per case; starting another stops the
    running one. Poll /api/watchlist/scan/job.

    `from_search_all` hands the scan a search-all job id: the sweep asked
    every table the same question, so the pairs it proved clean are
    recorded and the tables it answered whole are left out of this scan's
    scope. The job's `seeded` says how much."""
    body = body or WatchlistScanStart()
    return store().start_watchlist_scan_job(body.source_ids, body.watchlist_ids,
                                            body.from_search_all)


@app.get("/api/watchlist/scan/job")
def api_watchlist_scan_job(job_id: int):
    """404 when the job is gone — superseded by a newer scan, or from a
    case since closed. The poller stops on it."""
    job = store().get_watchlist_scan_job(job_id)
    if job is None:
        raise HTTPException(404, "No such scan job")
    return job


@app.post("/api/watchlist/scan/cancel")
def api_watchlist_scan_cancel(job_id: int):
    """Stop a running scan at its next (indicator, source) unit. A miss
    is `cancelled: false`, not an error."""
    return {"cancelled": store().cancel_watchlist_scan_job(job_id)}


@app.get("/api/watchlist/hits")
def api_watchlist_hits(watchlist_id: int):
    return store().indicator_hits(watchlist_id)


@app.get("/api/watchlist/overview")
def api_watchlist_overview():
    """What the tab opens on: every indicator (with how much of the case it
    has actually been scanned against), the table count that fraction is
    out of, and the overlap picture — which indicators flag identical or
    contained row sets, and how many DISTINCT rows the per-indicator counts
    add up to. `/api/watchlist` still answers the plain list; this is the
    one the page reads, because a summary built from counts alone
    double-counts a row two indicators both match."""
    return store().watchlist_overview()


@app.get("/api/watchlist/latest")
def api_watchlist_latest(limit: int | None = None):
    """The newest flagged rows across every indicator, one entry per row
    with the indicators that matched it. Uses the analyst's timeline
    templates for "when" and "what the row is" (the same resolution
    /api/timeline does), so the pane speaks the artefact's vocabulary
    rather than column indexes."""
    return store().latest_hits(_resolve_timeline_configs(), limit)


class WatchlistMergeBody(BaseModel):
    keep_id: int
    drop_id: int


@app.post("/api/watchlist/merge")
def api_watchlist_merge(body: WatchlistMergeBody):
    """Fold a redundant indicator into the one that already covers its
    rows. 400 when it does not cover them all — the message names how many
    would be lost."""
    try:
        return store().merge_indicators(body.keep_id, body.drop_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/watchlist/cases")
def api_watchlist_cases():
    """Recent cases that have indicators to offer — the picker behind the
    watchlist's "From a case…". Each candidate's count is read from the
    file read-only (same one-shot connect /api/cases uses for source
    counts); the open case and missing files are excluded outright."""
    current = os.path.abspath(store().path)
    out = []
    for c in WS.cases.list():
        if os.path.abspath(c["path"]) == current or not os.path.isfile(c["path"]):
            continue
        try:
            ro = sqlite3.connect(paths.sqlite_peek_uri(c["path"]), uri=True)
            row = ro.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='watchlist'").fetchone()
            n = ro.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0] if row[0] else 0
            ro.close()
        except sqlite3.Error:
            continue
        if n:
            out.append({"id": c["id"], "name": c["name"], "path": c["path"], "indicator_count": n})
    return out


class WatchlistImportCaseBody(BaseModel):
    case_id: int


@app.post("/api/watchlist/import_case")
def api_watchlist_import_case(body: WatchlistImportCaseBody):
    rec = WS.cases.get(body.case_id)
    if rec is None or not os.path.isfile(rec["path"]):
        raise HTTPException(400, "No such case on this machine")
    before = {i["id"] for i in store().list_indicators()}
    try:
        res = store().import_watchlist_from_case(rec["path"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    indicators = store().list_indicators()
    # The new entries' ids, for the client to scan for just those.
    return {**res, "added_ids": [i["id"] for i in indicators if i["id"] not in before],
            "indicators": indicators}


@app.get("/api/watchlist/badge")
def api_watchlist_badge():
    """The tab-badge poll: total hits across every indicator vs the count
    the analyst last looked at (case_settings, so 'seen' travels with the
    case rather than resetting per browser)."""
    st = store()
    total = sum(i["hit_count"] for i in st.list_indicators())
    try:
        seen = int(st.get_case_settings().get("watchlist_seen_hits", "0"))
    except (TypeError, ValueError):
        seen = 0
    return {"total_hits": total, "seen": seen}


class WatchlistSeenBody(BaseModel):
    count: int = 0


@app.post("/api/watchlist/seen")
def api_watchlist_seen(body: WatchlistSeenBody):
    store().set_case_setting("watchlist_seen_hits", str(max(0, int(body.count))))
    return {"ok": True}


class EntityPivotBody(BaseModel):
    value: str
    limit: int = 60


@app.post("/api/entity/pivot")
def api_entity_pivot(body: EntityPivotBody):
    try:
        return store().entity_pivot(body.value, body.limit)
    except ValueError as e:
        raise HTTPException(400, str(e))


class DashboardCreate(BaseModel):
    name: str
    widgets: list | None = None


class DashboardUpdate(BaseModel):
    name: str | None = None
    widgets: list | None = None
    pinned: bool | None = None


class DashboardReorder(BaseModel):
    ordered_ids: list[int]


class WidgetPreviewBody(BaseModel):
    source: str
    query: dict = {}
    # A `signals` widget (source "cells") asks several questions at once —
    # one per cell, each with its own drill. They ride in the body rather
    # than in `query` because each cell has its own source, and the
    # editor's Preview runs an unsaved draft that is not on any board yet.
    cells: list | None = None
    # Which card on which board this run is for. Both present and the
    # result is cached under that widget, so the next open of the board
    # paints it instead of re-running the query. Absent — the editor
    # previewing a draft, a plugin calling the route — and nothing is
    # cached, which is what "Preview" has to mean to be worth pressing.
    dashboard_id: int | None = None
    widget_id: str | None = None


class DashboardRefreshBody(BaseModel):
    widget_id: str | None = None


@app.get("/api/dashboards")
def api_dashboards_list():
    return store().list_dashboards()


@app.post("/api/dashboards")
def api_dashboards_create(body: DashboardCreate):
    try:
        return store().create_dashboard(body.name, body.widgets or [])
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/dashboards/reorder")
def api_dashboards_reorder(body: DashboardReorder):
    store().reorder_dashboards(body.ordered_ids)
    return {"ok": True}


@app.get("/api/dashboards/{dashboard_id}")
def api_dashboard_widgets_get(dashboard_id: int):
    """A board's widget definitions AND what each one last returned.

    One request, because the alternative is what this replaces: the client
    painting an empty grid and then issuing one query per card on every
    open. `cache` is keyed by widget id and carries `ran_at` so the board
    can say how old each number is; a result whose widget has changed
    since is simply absent, and that card runs."""
    st = store()
    try:
        widgets = st.get_dashboard(dashboard_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"widgets": widgets, "cache": st.get_dashboard_cache(dashboard_id, widgets)}


@app.post("/api/dashboards/{dashboard_id}")
def api_dashboard_update(dashboard_id: int, body: DashboardUpdate):
    """Returns the stored widgets when widgets were sent, because the
    store mints an id for any widget that arrived without one — a card the
    analyst just added has no cached result to find until the client knows
    what that card is called."""
    stored = None
    try:
        if body.name is not None:
            store().rename_dashboard(dashboard_id, body.name)
        if body.widgets is not None:
            stored = store().set_dashboard_widgets(dashboard_id, body.widgets)
        if body.pinned is not None:
            store().set_dashboard_pinned(dashboard_id, body.pinned)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"ok": True} if stored is None else {"ok": True, "widgets": stored}


@app.post("/api/dashboards/{dashboard_id}/refresh")
def api_dashboard_refresh(dashboard_id: int, body: DashboardRefreshBody):
    """Re-run a board's widgets now and cache what they return — the whole
    board, or the one named by `widget_id`.

    A plain `def` on the threadpool, like every other Store route: one
    worker runs the board rather than the event loop
    (tests/test_event_loop_blocking.py)."""
    try:
        return store().refresh_dashboard(dashboard_id, body.widget_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/dashboards/{dashboard_id}")
def api_dashboard_delete(dashboard_id: int):
    store().delete_dashboard(dashboard_id)
    return {"ok": True}


# Machine-wide dashboard library (workspace/dashboards.json) — boards kept
# across cases, added to the open case one at a time.
class LibraryDashboardWrite(BaseModel):
    name: str
    widgets: list


class PluginBoardAddBody(BaseModel):
    name: str | None = None
    replace: bool = False


class LibraryAddBody(BaseModel):
    name: str | None = None


@app.get("/api/dashboard_library")
def api_dashboard_library_list():
    return [{"id": b["id"], "name": b["name"], "widget_count": len(b.get("widgets") or [])}
            for b in WS.dashboard_library.list()]


@app.get("/api/dashboard_library/{board_id}")
def api_dashboard_library_get(board_id: int):
    """One library board's widgets — what the profile builder embeds when
    an analyst picks a saved board for a profile."""
    try:
        b = WS.dashboard_library.get(board_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"id": b["id"], "name": b["name"], "widgets": b.get("widgets") or []}


@app.post("/api/dashboard_library")
def api_dashboard_library_save(body: LibraryDashboardWrite):
    try:
        rec = WS.dashboard_library.save(body.name, body.widgets)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"id": rec["id"], "name": rec["name"], "widget_count": len(rec["widgets"])}


@app.delete("/api/dashboard_library/{board_id}")
def api_dashboard_library_delete(board_id: int):
    WS.dashboard_library.delete(board_id)
    return {"ok": True}


@app.post("/api/dashboard_library/{board_id}/add")
def api_dashboard_library_add(board_id: int, body: LibraryAddBody):
    """Copy a library board into the open case (create-or-replace by
    name, so adding it twice refreshes rather than duplicates)."""
    try:
        b = WS.dashboard_library.get(board_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return store().upsert_dashboard_by_name((body.name or b["name"]).strip() or b["name"], b["widgets"])


@app.post("/api/plugin_dashboards/{fs_name}/{local_id}/add")
def api_plugin_dashboard_add(fs_name: str, local_id: str, body: PluginBoardAddBody):
    """Copy an offered board into the open case. Offered, never applied: a
    plugin does not get to put a board in a case by loading.

    Nor by colliding. The library's add replaces by name, which is right
    there — the analyst named that board and asked for it back. Here the
    name comes from the PLUGIN, so a board the analyst built by hand can
    share it by coincidence, and replacing it would discard their widgets
    with no undo. A name already in use is a 409 carrying the existing
    board, and the UI asks; `replace=true` is the answer to that question,
    never the default.

    Unless the board already there is this plugin board's own earlier copy,
    which `origin` identifies. Then there is nothing of the analyst's to
    discard and no question to ask: adding again refreshes it, which is
    what the plugin guide promises adding again does."""
    b = PLUGINS.get_dashboard(fs_name, local_id)
    if not b:
        raise HTTPException(404, f"No dashboard {local_id} from {fs_name}")
    name = (body.name or b["label"]).strip() or b["label"]
    origin = f"plugin:{fs_name}:{local_id}"
    existing = store().find_dashboard_by_name(name)
    if existing and not body.replace and existing.get("origin") != origin:
        raise HTTPException(409, {"error": "name_taken", "name": name,
                                  "dashboard_id": existing["id"],
                                  "widget_count": existing["widget_count"]})
    return store().upsert_dashboard_by_name(name, b["widgets"], origin=origin)


@app.post("/api/dashboard/widget/preview")
def api_dashboard_widget_preview(body: WidgetPreviewBody):
    st = store()
    t0 = time.time()
    try:
        out = st.dashboard_widget_preview(body.source, body.query, cells=body.cells)
    except MissingTable as e:
        # Structured, not just a sentence: the board folds a card whose
        # artefact is not in the case into its empty-cards strip and offers
        # to import one, and it cannot tell that apart from "the query ran
        # and matched nothing" by reading the message. `message` is the
        # same string every existing catch prints (core.js unwraps it).
        raise HTTPException(400, {"message": str(e), "missing_table": e.table})
    except ValueError as e:
        raise HTTPException(400, str(e))
    except sqlite3.Error as e:
        # A widget's SQL is the analyst's (or a profile's) text — a typo or
        # a column the table doesn't have is theirs to fix, which is the
        # 400 /api/sql gives the same query. The closed-case error keeps
        # its own 409 handler.
        if isinstance(e, sqlite3.ProgrammingError) and "closed database" in str(e).lower():
            raise
        raise HTTPException(400, str(e))
    elapsed = int((time.time() - t0) * 1000)
    out["elapsed_ms"] = elapsed
    if body.dashboard_id is not None and body.widget_id:
        # Caching is best-effort on purpose: the analyst asked for a
        # number, and they have it. A board that has been deleted or a
        # widget that has moved on since the request went out is a reason
        # not to store the result, not a reason to fail the request — and
        # so is anything else, which is why this catches Exception rather
        # than a list. A narrower list said "best-effort" and meant "unless
        # I forgot one": a widget whose result would not encode turned a
        # 200 into a 500 on the way to the filing cabinet.
        try:
            stamp = st.cache_widget_result(body.dashboard_id, body.widget_id, out, elapsed)
        except Exception:
            stamp = None
        if stamp:
            out["ran_at"] = stamp["ran_at"]
    return out


class ResolveBody(BaseModel):
    table: str | None = None
    sql: str | None = None


@app.post("/api/dashboard/resolve")
def api_dashboard_resolve(body: ResolveBody):
    """Where a widget's data lives in THIS case. `table` (src_N or a
    {{evtx}}-style placeholder) comes back as the source id the drilldown
    opens; `sql` comes back with its placeholders substituted, for opening
    a widget's query in the SQL pane. 400 when the case has no such table,
    with the same wording the widget shows as its empty state."""
    out = {}
    try:
        if body.table:
            ids = store().resolve_table_sources(body.table)
            out["source_id"] = ids[0]
            out["source_ids"] = ids   # more than one for {{all:…}}: the client asks which
        if body.sql:
            out["sql"] = store()._resolve_table_placeholders(body.sql)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return out


@app.get("/api/header_sets")
def api_header_sets():
    """The shipped header sets and the {{shorthand}} names that stand for
    them — what the widget editor lists as columns for a portable table
    it can't read from the case."""
    from winnow import defaults
    from winnow.store import Store
    sets = [{"name": n, "columns": cols} for n, cols in defaults.headers()["nicknames"]]
    return {"shorthands": dict(Store._TABLE_SHORTHANDS), "sets": sets}


# ------------------------------------------------------------ derived columns


class DerivedCreate(BaseModel):
    source_id: int
    name: str
    input_column: str
    op_id: str
    params: dict = {}


class DerivedProbe(BaseModel):
    source_id: int
    column: str
    op_id: str | None = None
    params: dict = {}
    # Optional: sample the rows this view holds rather than the head of
    # the file. Absent means the whole table, which is what every caller
    # got before the preview could be scoped.
    view_id: str | None = None


class RederiveWrite(BaseModel):
    params: dict = {}
    # The table the column was re-derived FROM. A merge's id here means
    # every member's definition of the column (Store._derived_scope);
    # absent is the definition alone, as before.
    source_id: int | None = None


class DerivedRename(BaseModel):
    name: str
    # The table it was renamed from, as on rederive: a merge's id renames
    # every member's definition of the column.
    source_id: int | None = None


class DerivedBatchItem(BaseModel):
    name: str
    input_column: str
    op_id: str
    params: dict = {}


class DerivedBatchCreate(BaseModel):
    source_id: int
    columns: list[DerivedBatchItem]


class StructProbe(BaseModel):
    source_id: int
    column: str


@app.get("/api/derived/ops")
def api_derived_ops():
    return store().list_derived_ops()


@app.get("/api/derived")
def api_derived_list(source_id: int):
    return store().list_derived_columns(source_id)


@app.post("/api/derived")
def api_derived_create(body: DerivedCreate):
    try:
        return store().add_derived_column(
            body.source_id, body.name, body.input_column, body.op_id, body.params
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.delete("/api/derived/{def_id}")
def api_derived_delete(def_id: int, source_id: int | None = None):
    """`source_id` is the table it was removed from, as on rederive: a
    merge's id removes the column from every member that carries it."""
    try:
        store().remove_derived_column(def_id, source_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


@app.post("/api/derived/{def_id}/rederive")
def api_derived_rederive(def_id: int, body: RederiveWrite):
    try:
        return store().rederive_column(def_id, body.params, body.source_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.post("/api/derived/{def_id}/rename")
def api_derived_rename(def_id: int, body: DerivedRename):
    try:
        return store().rename_derived_column(def_id, body.name, body.source_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.post("/api/derived/batch")
def api_derived_create_batch(body: DerivedBatchCreate):
    """Several derived columns at once, backfilled in one pass — what
    flattening a JSON/XML column into its fields turns into."""
    try:
        return store().add_derived_columns(
            body.source_id, [c.model_dump() for c in body.columns]
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.post("/api/derived/paths")
def api_derived_paths(body: StructProbe):
    """The fields inside a JSON/XML column, with per-field coverage across
    a sample — the picker behind "flatten this into columns"."""
    try:
        return store().detect_struct_paths(body.source_id, body.column)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.post("/api/derived/detect")
def api_derived_detect(body: DerivedProbe):
    try:
        return store().detect_timestamp_format(body.source_id, body.column,
                                               custom_formats=WS.timestamp_formats.list())
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.post("/api/derived/date_time")
def api_derived_date_time(body: DerivedProbe):
    """When the column holds only dates or only times of day: the column
    with the other half, or null. What the dialog offers to combine."""
    try:
        return store().suggest_date_time(body.source_id, body.column)
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/derived/suggestions")
def api_derived_suggestions(source_id: int):
    try:
        return store().detect_source_suggestions(source_id, custom_formats=WS.timestamp_formats.list())
    except KeyError as e:
        raise HTTPException(404, str(e))


# ---------------------------------------------- custom timestamp formats
#
# The analyst's own parsing patterns (workspace.TimestampFormats): listed
# in the derived-column dialog's Format list and in Settings → Timestamps,
# and tried by the two detection routes above. Each record goes out with
# what the pattern reads — an example value for one fixed moment — or
# what is wrong with it, so neither screen has to compile a pattern.

class TimestampFormatWrite(BaseModel):
    name: str
    pattern: str


class TimestampPatternTry(BaseModel):
    pattern: str
    values: list[str] = []
    utc_offset: str | None = None


def _timestamp_format_view(rec: dict) -> dict:
    try:
        return {**rec, "example": timeparse.compile_pattern(rec["pattern"]).example(), "error": None}
    except timeparse.PatternError as e:
        return {**rec, "example": None, "error": str(e)}


@app.get("/api/timestamp_formats")
def api_timestamp_formats_list():
    return [_timestamp_format_view(r) for r in WS.timestamp_formats.list()]


@app.post("/api/timestamp_formats")
def api_timestamp_formats_create(body: TimestampFormatWrite):
    try:
        return _timestamp_format_view(WS.timestamp_formats.create(body.name, body.pattern))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/timestamp_formats/{format_id}")
def api_timestamp_formats_update(format_id: int, body: TimestampFormatWrite):
    try:
        return _timestamp_format_view(WS.timestamp_formats.update(format_id, body.name, body.pattern))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError:
        raise HTTPException(404, f"No timestamp format {format_id}")


@app.delete("/api/timestamp_formats/{format_id}")
def api_timestamp_formats_delete(format_id: int):
    try:
        WS.timestamp_formats.delete(format_id)
    except KeyError:
        raise HTTPException(404, f"No timestamp format {format_id}")
    return {"ok": True}


@app.post("/api/timestamp_formats/try")
def api_timestamp_formats_try(body: TimestampPatternTry):
    """A pattern against values typed in by hand — Settings' "Try it"
    box, where there is no table to sample. What the pattern means (its
    example) comes back with each value's reading; a pattern that does not
    compile is a 400 carrying timeparse's message. Needs no case open."""
    params = {"pattern": body.pattern, "utc_offset": body.utc_offset}
    try:
        params = timeparse.validate_params("custom_pattern", params)
    except ValueError as e:
        raise HTTPException(400, str(e))
    cp = timeparse.compile_pattern(params["pattern"])
    op = timeparse.OPERATIONS["custom_pattern"]
    return {
        "example": cp.example(),
        "results": [{"input": v, "output": timeparse.parse_or_none(op, v, params, {})}
                    for v in body.values[:50]],
    }


@app.post("/api/derived/preview")
def api_derived_preview(body: DerivedProbe):
    if not body.op_id:
        raise HTTPException(400, "op_id is required")
    try:
        return store().preview_derived(body.source_id, body.column, body.op_id, body.params,
                                       view_id=body.view_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except ViewExpired as e:
        # An expired view is a 409 the client retries against the table; a
        # 404 would read as "no such column" and send the analyst looking
        # for the wrong thing. The split is on the exception TYPE, not on
        # the message: the other KeyError this call raises carries a column
        # NAME, which is user data (invariant #5), so a table with a column
        # called `expired_at` used to answer "that view was rebuilt" to a
        # request whose real problem was the column.
        raise HTTPException(409, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


class RegexGroupsProbe(BaseModel):
    source_id: int
    column: str
    pattern: str


@app.post("/api/derived/regex_groups")
def api_derived_regex_groups(body: RegexGroupsProbe):
    """The (?P<name>…) groups a pattern declares, with sample values each
    would pull out of this column — what the derive modal's "a column per
    named group" offer is built from. A pattern that will not compile is a
    400 with the compiler's own message, same as every other params error;
    a column that is not there is a 404, same as the preview above."""
    try:
        return store().preview_regex_groups(body.source_id, body.column, body.pattern)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/derived/{def_id}/unparsed_filter")
def api_derived_unparsed_filter(def_id: int, source_id: int | None = None):
    """The advanced-filter fragment for "show me the rows that didn't
    parse" — built server-side so the UI never has to quote a column name
    into SQL itself. `source_id` is the table it will filter (the column's
    own, or a merge over it), as on the remove and re-derive routes."""
    try:
        return {"sql": store().unparsed_where_fragment(def_id, source_id)}
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        # On a merge whose tables don't all have the column: which table
        # to open instead.
        raise HTTPException(400, str(e))


@app.get("/api/row_tags/undo")
def api_row_tags_undo_peek():
    """What Ctrl+Z would reverse, for the menu label and its enabled state."""
    return store().undo_peek()


@app.post("/api/row_tags/undo")
def api_row_tags_undo():
    try:
        return store().undo_last_tag_change()
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/row_tags")
def api_row_tags(body: TagWrite):
    if body.pairs:
        # source_id, when sent, is the merge the selection was made in: the
        # counts that come back are that merge's, every member of it.
        try:
            return store().set_tags_pairs(body.pairs, body.tag_id, body.on, body.source_id or None)
        except KeyError as e:
            raise HTTPException(404, f"No such table: {e}")
    return store().set_tags(body.source_id, body.rids, body.tag_id, body.on)


class TagViewWrite(BaseModel):
    view_id: str
    tag_id: int
    on: bool = True
    # [[source_id, rid], ...] — rows to leave alone (select-all minus a
    # few). Typed as PAIRS so a malformed entry is refused at the door with
    # a 422, rather than unpacked deep in the store into a 500.
    exclude: list[tuple[int, int]] = []


@app.post("/api/row_tags/view")
def api_row_tags_view(body: TagViewWrite):
    try:
        return store().tag_view(body.view_id, body.tag_id, body.on, body.exclude)
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.post("/api/note")
def api_note(body: NoteWrite):
    store().set_note(body.source_id, body.rid, body.note)
    return {"ok": True}


# Read-only, and deliberately whole-case rather than per source: the Notes
# page lists the rows annotated anywhere in the case, which is the one
# question the detail pane can't answer.
@app.get("/api/row_notes")
def api_row_notes(limit: int = 500):
    return store().list_row_notes(limit)


@app.post("/api/layout")
def api_layout_save(body: LayoutWrite):
    store().save_layout(body.source_id, body.payload)
    return {"ok": True}


@app.get("/api/layout")
def api_layout_get(source_id: int):
    return store().get_layout(source_id) or {}


class NicknameWrite(BaseModel):
    col_names: list[str]
    nickname: str


@app.get("/api/header_nicknames")
def api_header_nicknames_list():
    return WS.header_nicknames.list()


@app.post("/api/header_nicknames")
def api_header_nicknames_save(body: NicknameWrite):
    return WS.header_nicknames.save(body.col_names, body.nickname)


@app.delete("/api/header_nicknames/{nickname_id}")
def api_header_nicknames_delete(nickname_id: int):
    WS.header_nicknames.delete(nickname_id)
    return {"ok": True}


class TimelineTemplateWrite(BaseModel):
    col_names: list[str]
    type_label: str
    timestamp_column: str | None = None
    body_columns: list[str] = []


@app.get("/api/timeline_templates")
def api_timeline_templates_list():
    return WS.timeline_templates.list()


@app.post("/api/timeline_templates")
def api_timeline_templates_save(body: TimelineTemplateWrite):
    return WS.timeline_templates.save(body.col_names, body.type_label, body.timestamp_column, body.body_columns)


@app.delete("/api/timeline_templates/{template_id}")
def api_timeline_templates_delete(template_id: int):
    WS.timeline_templates.delete(template_id)
    return {"ok": True}


def _resolve_timeline_configs() -> dict[int, dict]:
    """Matches every real source currently in the case against workspace.
    timeline_templates by header set (order/case-independent, same
    convention every header-set-keyed workspace store uses), returning
    only the sources that actually matched — build_timeline already
    supplies its own per-source defaults for anything missing here.

    The header set is the file's OWN columns, derived ones left out —
    the key Configure tables… saves under (timeline.js). Matching on every
    column meant the first derived column added to a table changed its
    key, and the Timeline and the Watchlist's latest hits silently fell
    back to the defaults. A derived column can still BE the configured
    timestamp: build_timeline/latest_hits resolve that name against all
    of the source's columns. A template keyed on the full column list is
    still honoured when nothing matches the base set, so nothing that
    matched before stops matching."""
    templates = WS.timeline_templates.list()
    by_key = {tuple(t["col_names"]): t for t in templates}
    configs: dict[int, dict] = {}
    for src in store().list_sources():
        base = tuple(sorted(c["name"].strip().lower() for c in src["columns"] if not c.get("derived")))
        tmpl = by_key.get(base) or by_key.get(
            tuple(sorted(c["name"].strip().lower() for c in src["columns"])))
        if tmpl:
            configs[src["id"]] = {
                "timestamp_column": tmpl.get("timestamp_column"),
                "body_columns": tmpl.get("body_columns"),
                "type_label": tmpl.get("type_label"),
            }
    return configs


class TimelineBuild(BaseModel):
    tag_ids: list[int] = []
    op_token: str | None = None
    time_range: dict | None = None           # {start, end}, the timeframe filter (both inclusive, either optional)
    exclude_sources: list[int] = []          # tables switched off on the strip
    context: list[str] | None = None         # [start, end) of the rows around a finding
    fold: bool = False                       # a run of repeats on one line
    unfold: list[list[int]] = []             # runs left open, by their first [source_id, rid]


@app.post("/api/timeline")
def api_timeline_build(body: TimelineBuild):
    try:
        return store().build_timeline(_resolve_timeline_configs(), body.tag_ids or None,
                                      op_token=body.op_token, time_range=body.time_range,
                                      exclude_sources=body.exclude_sources or None,
                                      context=body.context, fold=body.fold, unfold=body.unfold)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/timeline_rows")
def api_timeline_rows(view_id: str, start: int = 0, count: int = 200):
    try:
        return JSONResponse(store().fetch_timeline_rows(view_id, start, count))
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.get("/api/timeline_row")
def api_timeline_row(source_id: int, rid: int):
    """A Timeline line's row in full, tags and note included, for the
    Timeline's detail pane (Store.timeline_row). A table that has gone
    answers 404 through the KeyError handler; so does a rid it never had
    (RecordGone)."""
    return store().timeline_row(source_id, rid)


@app.get("/api/timeline_overview")
def api_timeline_overview(view_id: str, by: str = "tags", buckets: int = Store.TIMELINE_OVERVIEW_BARS):
    """The Timeline's lines over time, split by first tag or by table, for
    the overview strip above the list (Store.timeline_overview)."""
    try:
        return store().timeline_overview(view_id, by, max(1, min(buckets, 2000)))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.get("/api/timeline_position")
def api_timeline_position(view_id: str, source_id: int, rid: int, ts: str | None = None):
    """Where a Timeline line is after a rebuild (Store.timeline_position),
    so the tab can put the analyst back on the line they had selected."""
    try:
        return store().timeline_position(view_id, source_id, rid, ts)
    except KeyError as e:
        raise HTTPException(409, str(e))


class TimelinePreview(BaseModel):
    """What Configure tables… has on screen for a header set, not yet
    saved — the same three fields a timeline template holds."""
    source_id: int
    timestamp_column: str | None = None
    body_columns: list[str] = []
    type_label: str | None = None
    limit: int | None = None


@app.post("/api/timeline/preview")
def api_timeline_preview(body: TimelinePreview):
    """A few rows of one table rendered the Timeline's way under unsaved
    settings (Store.timeline_preview). Writes nothing; a POST because the
    settings are a body, like /api/derived/preview. A merge or a table
    still importing is the request's fault (400); a table that is gone is
    gone_table_handler's 404, and any other KeyError stays the 500 it
    would be."""
    cfg = {"timestamp_column": body.timestamp_column, "body_columns": body.body_columns,
           "type_label": body.type_label}
    try:
        return store().timeline_preview(body.source_id, cfg, limit=body.limit)
    except ValueError as e:
        raise HTTPException(400, str(e))


class SavedFilterCreate(BaseModel):
    name: str
    col_names: list[str]
    payload: dict


class SavedFilterUpdate(BaseModel):
    """Every field optional — a rename sends just `name`, the Filter
    builder's "Update" button sends just `payload`. See
    workspace.SavedFilters.update for why col_names is rarely sent."""
    name: str | None = None
    col_names: list[str] | None = None
    payload: dict | None = None


@app.get("/api/saved_filters")
def api_saved_filters_list():
    return WS.filters.list()


@app.post("/api/saved_filters")
def api_saved_filters_create(body: SavedFilterCreate):
    return WS.filters.create(body.name, body.col_names, body.payload)


@app.put("/api/saved_filters/{filter_id}")
def api_saved_filters_update(filter_id: int, body: SavedFilterUpdate):
    try:
        return WS.filters.update(
            filter_id, name=body.name, col_names=body.col_names, payload=body.payload,
        )
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.delete("/api/saved_filters/{filter_id}")
def api_saved_filters_delete(filter_id: int):
    WS.filters.delete(filter_id)
    return {"ok": True}


class SavedFilterReorder(BaseModel):
    ids: list[int]  # every id sharing one header set, in the new desired order


@app.post("/api/saved_filters/reorder")
def api_saved_filters_reorder(body: SavedFilterReorder):
    return WS.filters.reorder(body.ids)


@app.get("/api/saved_filters/export")
def api_saved_filters_export():
    data = WS.filters.export_all()
    return JSONResponse(
        data,
        headers=_attachment("winnow-filters.json"),
    )


def _filters_file_problem(data: Any) -> str | None:
    """The shape import_all reads, checked first: a filters file is often
    another analyst's, and valid JSON of the wrong shape used to die
    inside the importer as a 500."""
    if not isinstance(data, dict):
        return "it should be a JSON object"
    filters = data.get("filters", [])
    if not isinstance(filters, list):
        return "'filters' should be a list"
    for i, f in enumerate(filters):
        if not isinstance(f, dict):
            return f"filters[{i}] should be an object"
        cols = f.get("col_names", [])
        if not isinstance(cols, list) or not all(isinstance(c, str) for c in cols):
            return f"filters[{i}].col_names should be a list of column names"
        if not isinstance(f.get("name", ""), str) or not isinstance(f.get("payload", {}), dict):
            return f"filters[{i}] has a name or payload of the wrong type"
    return None


@app.post("/api/saved_filters/import")
async def api_saved_filters_import(file: UploadFile = File(...), merge: bool = Form(True)):
    try:
        data = json.loads(await file.read())
    except Exception as e:
        raise HTTPException(400, f"Not a valid filters file: {e}")
    problem = _filters_file_problem(data)
    if problem:
        raise HTTPException(400, f"Not a valid filters file: {problem}")
    added = WS.filters.import_all(data, merge=merge)
    return {"added": added}


class ColumnLayoutSave(BaseModel):
    col_names: list[str]
    order: list[str]
    columns: dict


@app.get("/api/column_layouts/find")
def api_column_layout_find(col_names: list[str] = Query(default=[])):
    """Looks up the saved default layout for a header set — the frontend
    calls this on opening a brand-new source (one with no per-source
    /api/layout of its own yet) to seed order/visibility from whatever the
    analyst last saved for that same set of column names."""
    rec = WS.column_layouts.find(col_names)
    return rec or {}


@app.post("/api/column_layouts")
def api_column_layout_save(body: ColumnLayoutSave):
    return WS.column_layouts.save(body.col_names, body.order, body.columns)


@app.get("/api/session/{source_id}")
def api_session_export(source_id: int):
    try:
        data = store().export_session(source_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    name = os.path.splitext(data["source"]["name"])[0]
    return JSONResponse(
        data,
        headers=_attachment(f"{name}.tls.json"),
    )


@app.post("/api/session/{source_id}")
async def api_session_import(source_id: int, file: UploadFile = File(...), merge: bool = Form(True)):
    try:
        session = json.loads(await file.read())
    except Exception as e:
        raise HTTPException(400, f"Not a valid session file: {e}")
    problem = session_document_problem(session)
    if problem:
        raise HTTPException(400, f"Not a valid session file: {problem}")
    try:
        return await run_in_threadpool(store().import_session, source_id, session, merge=merge)
    except KeyError as e:   # no such table to import onto
        raise HTTPException(404, str(e))
    except ValueError as e:   # refused before writing: tag names it can't match (_session_tag_doubts)
        raise HTTPException(400, str(e))


@app.get("/api/case_session")
def api_case_session_export():
    data = store().export_case_session()
    return JSONResponse(
        data,
        headers=_attachment("case-session.winnow_case.json"),
    )


@app.post("/api/case_session")
async def api_case_session_import(file: UploadFile = File(...), merge: bool = Form(True)):
    try:
        session = json.loads(await file.read())
    except Exception as e:
        raise HTTPException(400, f"Not a valid session file: {e}")
    problem = case_session_document_problem(session)
    if problem:
        raise HTTPException(400, f"Not a valid session file: {problem}")
    try:
        return await run_in_threadpool(store().import_case_session, session, merge=merge)
    except ValueError as e:   # refused before writing: tag names it can't match (_session_tag_doubts)
        raise HTTPException(400, str(e))


class SessionSaveReq(BaseModel):
    name: str


class CaseSessionSave(BaseModel):
    name: str


class CaseSessionRename(BaseModel):
    name: str


class CaseSessionAdopt(BaseModel):
    """A session file received from another analyst. Recording it and
    applying it are separate calls on purpose — taking someone's work into
    your case is a decision, not a side effect of opening their file."""
    name: str
    session: dict


@app.get("/api/case_sessions")
def api_case_sessions_list():
    """Sessions stored IN the case file. These travel with the .db; the
    older /api/sessions writes files beside it."""
    return {"sessions": store().list_sessions()}


@app.post("/api/case_sessions")
def api_case_sessions_save(body: CaseSessionSave):
    try:
        return store().save_session(body.name)
    except ValueError as e:
        raise HTTPException(400, str(e))


# {name:path} on every route that names a session in the URL: the client
# sends encodeURIComponent(name), but the path is percent-DECODED before
# routing, so a "/" in the name ("before 12/05", "host1/day2") arrives as
# two segments and a plain {name} never matched — the session saved and
# then could not be loaded, renamed, downloaded or deleted. The converter
# is greedy, so a name that itself ends in "/load" still resolves.
@app.post("/api/case_sessions/{name:path}/load")
def api_case_sessions_load(name: str, merge: bool = True):
    try:
        return store().load_session(name, merge=merge)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        # Refused before anything was written — a tag name more than one
        # tag carries, in a session from outside this case
        # (Store._session_tag_doubts). The analyst's to fix, so not a 500.
        raise HTTPException(400, str(e))


@app.post("/api/case_sessions/adopt")
def api_case_sessions_adopt(body: CaseSessionAdopt):
    # Checked whole before it is recorded: a stored session that can never
    # load is worse than one refused at the door.
    problem = case_session_document_problem(body.session)
    if problem:
        raise HTTPException(400, f"Not a valid session file: {problem}")
    try:
        return store().adopt_session(body.name, body.session)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/case_sessions/{name:path}/rename")
def api_case_sessions_rename(name: str, body: CaseSessionRename):
    try:
        return store().rename_session(name, body.name)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/case_sessions/{name:path}")
def api_case_sessions_delete(name: str):
    store().delete_session(name)
    return {"ok": True}


@app.get("/api/case_sessions/{name:path}/download")
def api_case_sessions_download(name: str):
    """The hand-off: a stored session as a file, for sending to another
    analyst. The only reason a session file exists now."""
    try:
        data = store().get_session(name)
    except KeyError as e:
        raise HTTPException(404, str(e))
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_") or "session"
    return JSONResponse(data, headers=_attachment(f"{safe}.winnow_case.json"))


class NewSessionReq(BaseModel):
    """save_as is optional but strongly encouraged by the UI — clearing
    without saving is the one irreversible move here."""
    save_as: str | None = None


@app.post("/api/case_sessions/new")
def api_case_sessions_new(body: NewSessionReq):
    """Start a fresh pass: save the current work (if named) and clear the
    live tags and notes. Layouts, derived columns and SQL tabs stay."""
    try:
        return store().start_new_session(body.save_as)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/case_sessions/diff")
def api_case_sessions_diff(left: str, right: str):
    """What changed between two sessions — the QC review. Either side may
    be the live case (`__live__`)."""
    try:
        return JSONResponse(store().diff_sessions(left, right))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/sessions")
def api_sessions_list():
    return store().list_named_sessions()


@app.post("/api/sessions")
def api_sessions_save(body: SessionSaveReq):
    return store().save_named_session(body.name)


@app.post("/api/sessions/{name}/load")
def api_sessions_load(name: str, merge: bool = True):
    try:
        return store().load_named_session(name, merge=merge)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:   # refused before writing: tag names it can't match (_session_tag_doubts)
        raise HTTPException(400, str(e))


@app.delete("/api/sessions/{name}")
def api_sessions_delete(name: str):
    store().delete_named_session(name)
    return {"ok": True}


class SqlToTable(BaseModel):
    sql: str
    name: str
    force: bool = False


async def _client_gone(request: Request) -> None:
    """Returns once the request's client has hung up. Only for a route that
    has read its whole body (any route with a pydantic body has): from
    then on the one message the ASGI receive channel can deliver is
    http.disconnect — or, once the response is out, the same message."""
    while (await request.receive())["type"] != "http.disconnect":
        await asyncio.sleep(0.25)   # a server that says something else: don't spin


async def _run_pane_query(request: Request, op_token: str | None, run, *args, **kwargs):
    """Run a SQL pane query — `run` is a bound Store.run_sql,
    run_sql_result or sql_to_table — on a worker thread, and interrupt it
    if the client hangs up first.

    The pane runs whatever the analyst typed, and some of it never ends. A
    closed window, a reload or a curl --max-time left the query spinning
    at 100% CPU for the life of the process — and, being an in-flight
    request, holding the idle shutdown off too. A sync route never notices
    its client leave (nothing it does reads the socket), so these routes
    are async: they wait on the work and on the receive channel together,
    and a hang-up becomes cancel_op on the run's token. A token is made up
    when the client sent none, so a run nobody can cancel by hand can still
    be stopped by its client going."""
    token = op_token or f"pane-{os.urandom(8).hex()}"
    work = asyncio.ensure_future(run_in_threadpool(run, *args, op_token=token, **kwargs))
    gone = asyncio.ensure_future(_client_gone(request))
    try:
        await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
        if not work.done():
            # On the Store that is running it, not whatever store() is by now.
            await run_in_threadpool(run.__self__.cancel_op, token)
        return await work
    finally:
        gone.cancel()


@app.post("/api/sql/to_table")
async def api_sql_to_table(body: SqlToTable, request: Request):
    """Land a pane query's result as a new source. Soft 500k cap: over it
    the response asks for confirmation ({needs_confirm, rows}); resend
    with force=true to proceed. Stopped if the client hangs up (see
    _run_pane_query) — 499 rather than 400 when it is."""
    try:
        res = await _run_pane_query(request, None, store().sql_to_table,
                                    body.sql, body.name, force=body.force)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except sqlite3.Error as e:
        raise HTTPException(400, str(e))
    return res


class SaveViewAsTable(BaseModel):
    view_id: str
    name: str
    keys: list[list[int]] | None = None   # explicit [[source_id, rid], ...] picks; None = the whole view
    exclude: list[list[int]] = []         # rows to leave out — a select-all with a few unchecked
    spec: dict | None = None              # the filters/sort/search that produced the view; provenance only
    # Off by default: the Timeline and the whole-case tagged export list
    # every source's tagged rows, a subset's included, so a seeded copy
    # would show each finding twice. Scripts that want a tagged copy send
    # true; the UI never does.
    copy_tags: bool = False
    force: bool = False
    op_token: str | None = None           # client-generated cancel handle — see Store.cancel_op


@app.post("/api/view/save_as_table")
def api_view_save_as_table(body: SaveViewAsTable):
    """Copy a view — or a pick of its rows — into a new table of the case
    (Store.save_view_as_source). Same soft cap as /api/sql/to_table:
    over it the response asks for confirmation ({needs_confirm, rows});
    resend with force=true. 400 while a derived column of the parent is
    still building (its values would copy as blanks); 409 on an expired
    view, the contract every view read has; a cancel via op_token — or
    the case closing under the copy — is the 499 OpCancelled maps to."""
    try:
        return store().save_view_as_source(
            body.view_id, body.name, keys=body.keys, exclude=body.exclude, spec=body.spec,
            copy_tags=body.copy_tags, force=body.force, op_token=body.op_token)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(409, str(e))


@app.get("/api/export")
def api_export(view_id: str, tagged_only: bool = False, filename: str = "",
               fmt: str = Query("csv", alias="format"), about: str = "", columns: str = ""):
    """The current view as a file, in any of VIEW_EXPORT_FORMATS (CSV when
    the client names none, which is every caller from before there was a
    choice). Everything but xlsx streams: the download starts at once and
    grows as rows are written. A workbook can't be sent before it is
    finished, so xlsx is written to a temp file the response streams and
    then deletes (export_all_xlsx's shape). `about` is the dialog's line
    saying what narrows the view; only the HTML page prints it.

    `columns`, when given, is a JSON list of the file's columns in order
    as the dialog chose them — "w:line"/"w:table"/"w:tags"/"w:note" for
    Winnow's own, "c:<name>" for the table's (Store._export_plan). Absent
    is the layout's, as it always was. A list that names a column the
    table doesn't have is a 400 rather than a file quietly missing it."""
    if fmt not in VIEW_EXPORT_FORMATS:
        raise HTTPException(400, f"Unknown export format {fmt!r}: one of {', '.join(VIEW_EXPORT_FORMATS)}")
    label, media_type, ext = VIEW_EXPORT_FORMATS[fmt]
    picked = None
    if columns:
        try:
            picked = json.loads(columns)
        except ValueError:
            picked = None
        if not isinstance(picked, list):
            raise HTTPException(400, "columns must be a JSON list of column names")
    filename = filename or f"timeline-export.{ext}"
    what = f"{label} {'tagged rows of ' if tagged_only else ''}view {view_id}"
    if picked is not None:
        what += f" ({len(picked)} column{'' if len(picked) == 1 else 's'})"
    if fmt == "xlsx":
        return _export_view_xlsx(view_id, tagged_only, filename, what, media_type, picked)
    stats = {"rows": 0}
    try:
        gen = store().export_view(view_id, fmt, tagged_only, about=about, stats=stats, columns=picked)
    except KeyError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))

    def logged():
        # Counted as it streams: the row count isn't known up front, and
        # an aborted download (browser closed) is worth a line too. A
        # failure mid-stream can't reach the catch-all handler (headers
        # are already out), so it is recorded here or nowhere.
        nbytes, t0 = 0, time.time()
        wlog.record("info", f"Export started: {what} → {filename}")
        try:
            for chunk in gen:
                nbytes += len(chunk.encode("utf-8")) if isinstance(chunk, str) else len(chunk)
                yield chunk
        except GeneratorExit:
            wlog.record("warn", f"Export aborted: {what} after {stats['rows']:,} rows, {nbytes:,} bytes")
            raise
        except Exception as e:  # noqa: BLE001 — the download is already truncated; say why
            wlog.record("error", f"Export failed: {what} after {stats['rows']:,} rows — {type(e).__name__}: {e}")
            raise
        wlog.record("info", f"Export finished: {what} — {stats['rows']:,} rows, {nbytes:,} bytes "
                            f"in {time.time() - t0:.1f}s")

    return StreamingResponse(
        logged(),
        media_type=media_type,
        headers=_attachment(filename),
    )


def _export_view_xlsx(view_id: str, tagged_only: bool, filename: str, what: str, media_type: str,
                      columns: list | None = None):
    """The view as a workbook (api_export's xlsx): written whole to a temp
    file first, then sent and deleted. Runs in the threadpool with the
    route, so a big one doesn't block the app — the dialog says it can
    take a while, since nothing downloads until it is done."""
    from starlette.background import BackgroundTask
    t0 = time.time()
    wlog.record("info", f"Export started: {what} → {filename}")
    fd, path = tempfile.mkstemp(suffix=".xlsx", prefix="winnow-export-")
    os.close(fd)
    try:
        stats = store().export_view_xlsx(view_id, path, tagged_only, columns=columns)
    except KeyError as e:
        wlog.record("warn", f"Export failed: {what} — {e.args[0] if e.args else 'view expired'}")
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise HTTPException(409, str(e))
    except ValueError as e:
        wlog.record("warn", f"Export failed: {what} — {e}")
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise HTTPException(400, str(e))
    except BaseException:
        wlog.record("error", f"Export failed: {what}")
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise
    wlog.record("info", f"Export finished: {what} — {stats['rows']:,} rows on "
                        f"{stats['sheets']} sheet{'s' if stats['sheets'] != 1 else ''}, "
                        f"{os.path.getsize(path):,} bytes in {time.time() - t0:.1f}s")
    return FileResponse(path, media_type=media_type, headers=_attachment(filename),
                        background=BackgroundTask(os.unlink, path))


@app.get("/api/export/tagged_xlsx")
def api_export_tagged_xlsx(filename: str = "tagged-export.xlsx"):
    t0 = time.time()
    wlog.record("info", f"Export started: tagged rows from all tables (.xlsx) → {filename}")
    buf = store().export_tagged_xlsx()
    wlog.record("info", f"Export finished: tagged rows from all tables (.xlsx) — "
                        f"{buf.getbuffer().nbytes:,} bytes in {time.time() - t0:.1f}s")
    # In 1 MB reads, never the BytesIO itself: StreamingResponse iterates a
    # file object by LINES, and a zip has a newline byte every couple of
    # hundred bytes, so a 217 MB workbook went out as 856,000 chunks, each
    # its own trip through the threadpool — 109 s to send what takes 0.2 s
    # in megabyte reads.
    return StreamingResponse(
        iter(lambda: buf.read(1 << 20), b""),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=_attachment(filename),
    )


@app.get("/api/export/all_xlsx/plan")
def api_export_all_xlsx_plan():
    return store().export_all_xlsx_plan()


@app.get("/api/export/all_xlsx")
def api_export_all_xlsx(filename: str = "all-tables.xlsx"):
    """Every table, every row, to a temp file the response streams and
    then deletes. A temp FILE rather than BytesIO because the workbook is
    the size of the case; mkstemp's descriptor is closed before openpyxl
    opens the path, which Windows insists on. Runs in the threadpool (a
    plain def), so a multi-minute export doesn't block the app — there is
    no progress bar for it yet, and the plan route is how the UI warns
    about a big one first."""
    from starlette.background import BackgroundTask
    t0 = time.time()
    wlog.record("info", f"Export started: all tables (.xlsx) → {filename}")
    fd, path = tempfile.mkstemp(suffix=".xlsx", prefix="winnow-export-")
    os.close(fd)
    try:
        stats = store().export_all_xlsx(path)
    except BaseException:
        wlog.record("error", "Export failed: all tables (.xlsx)")
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise
    wlog.record("info", f"Export finished: all tables (.xlsx) — {stats['rows']:,} rows on "
                        f"{stats['sheets']} sheet{'s' if stats['sheets'] != 1 else ''}, "
                        f"{os.path.getsize(path):,} bytes in {time.time() - t0:.1f}s")
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=_attachment(filename),
        background=BackgroundTask(os.unlink, path),
    )


class SearchAllReq(BaseModel):
    query: str = ""
    terms: list[dict] = []  # advanced mode: [{term, connector: "AND"|"OR", exclude: bool}]
    # None = every real table in the case, which is what the sweep has
    # always done. A list scopes it; a merge id in that list expands to the
    # merge's members (Store.resolve_search_all_scope).
    source_ids: list[int] | None = None


@app.post("/api/search_all")
def api_search_all(body: SearchAllReq):
    """Synchronous whole-sweep search. Kept for scripted/one-shot use; the
    UI goes through the job routes below so it can show partial results and
    let the analyst close the modal mid-sweep.

    The scope is resolved on its own line, and only that line is inside the
    try: a KeyError is the caller naming a table this case doesn't have,
    and an `except KeyError` wrapped around the whole sweep would turn any
    dict-key defect inside the scan into a 400 blaming the request for
    something the analyst can't fix (api_view's old bare `except
    Exception`, which docs/notes/server.md records)."""
    st = store()
    try:
        scope = st.resolve_search_all_scope(body.source_ids)["source_ids"]
    except KeyError as e:
        raise HTTPException(400, e.args[0])
    return st.search_all_sources(body.query, body.terms, scope)


@app.post("/api/search_all/start")
def api_search_all_start(body: SearchAllReq):
    """400 (not a job that quietly scans nothing) when the scope names a
    source this case doesn't have — an empty result set reads as "no
    matches", which would be an answer rather than the error it is. The
    scope resolve is the only thing here that can raise KeyError, and it
    runs before the thread starts (Store.start_search_all_job)."""
    try:
        return store().start_search_all_job(body.query, body.terms, body.source_ids)
    except KeyError as e:
        raise HTTPException(400, e.args[0])


@app.get("/api/search_all/job")
def api_search_all_job(job_id: int | None = None):
    """404 (not an empty result) when the requested job is gone — either
    superseded by a newer one or from a case that's since been closed. The
    poller treats that as "stop polling" rather than "no matches"."""
    job = store().get_search_all_job(job_id)
    if job is None:
        raise HTTPException(404, "No such search job")
    return job


@app.post("/api/search_all/cancel")
def api_search_all_cancel(job_id: int | None = None):
    return {"cancelled": store().cancel_search_all_job(job_id)}


@app.post("/api/sql")
async def api_sql(body: SqlQuery, request: Request):
    """A query's rows inline, capped — winnow.api.sql and dashboards; the
    SQL pane's own Run is /api/sql/run. Stoppable three ways, because the
    SQL is whatever was typed: cancel_op on its op_token (→ 499), the
    client hanging up (_run_pane_query), and shutdown
    (Store.stop_pane_queries)."""
    try:
        res = await _run_pane_query(request, body.op_token, store().run_sql, body.sql, body.limit)
    except OpCancelled:
        raise
    except Exception as e:
        raise HTTPException(400, str(e))
    # Encoded here, at the JSON boundary, not in Store.run_sql: plugins
    # call run_sql server-side and are owed the values SQLite returned.
    res["rows"] = [[pane_cell_json(v) for v in row] for row in res["rows"]]
    # Straight to json.dumps, as api_rows does — FastAPI's per-cell
    # jsonable_encoder walk is most of the time on a big answer.
    return JSONResponse(res)


@app.post("/api/sql/run")
async def api_sql_run(body: SqlRun, request: Request):
    """The SQL pane's Run: every row, held server-side (Store.run_sql_result,
    winnow/sqlresults.py). Answers with the result's id, row count, column
    widths and its first rows; the rest is paged through the routes
    below. A Stop before the first row is the 499 OpCancelled maps to; a
    Stop after it keeps the rows so far and says `stopped`. Async for the
    same reason /api/sql is: a client that hangs up stops the query
    (_run_pane_query)."""
    try:
        res = await _run_pane_query(request, body.op_token, store().run_sql_result,
                                    body.sql, release=body.release)
    except OpCancelled:
        raise
    except (ValueError, sqlite3.Error) as e:
        raise HTTPException(400, str(e))
    return JSONResponse(res)


@app.get("/api/sql/run/progress")
def api_sql_run_progress(token: str):
    return store().sql_run_progress(token)


def _sql_result_call(fn, *args, **kwargs):
    """The held-result routes' one error contract: a result that is gone
    is 404 (the pane says to run the query again), a bad column or row
    reference is 400, a copy too big for a clipboard is 413."""
    try:
        return fn(*args, **kwargs)
    except ResultExpired as e:
        raise HTTPException(404, str(e))
    except TooBig as e:
        raise HTTPException(413, str(e))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))


@app.get("/api/sql/result/{result_id}/rows")
def api_sql_result_rows(result_id: str, start: int = 0, count: int = 500,
                        sort: int | None = None, order: str = "asc"):
    return JSONResponse(_sql_result_call(store().sql_results.page, result_id, start, count, sort, order))


class SqlRowRef(BaseModel):
    """Which result columns name a real row (the pane's sqlRowRef): the
    rid column, plus the source_id column or the one source."""
    rid_col: int
    sid_col: int | None = None
    sid: int | None = None


@app.get("/api/sql/result/{result_id}/keys")
def api_sql_result_keys(result_id: str, start: int, count: int, rid_col: int,
                        sid_col: int | None = None, sid: int | None = None,
                        sort: int | None = None, order: str = "asc"):
    ref = {"rid_col": rid_col, "sid_col": sid_col, "sid": sid}
    return {"keys": _sql_result_call(store().sql_results.keys, result_id, start, count, ref, sort, order)}


@app.get("/api/sql/result/{result_id}/tags")
def api_sql_result_tags(result_id: str, rid_col: int, sid_col: int | None = None, sid: int | None = None):
    st = store()
    ref = {"rid_col": rid_col, "sid_col": sid_col, "sid": sid}
    return _sql_result_call(st.sql_results.tags, result_id, ref, st.path)


class SqlResultPick(BaseModel):
    sort: int | None = None
    order: str = "asc"
    keys: list[list[int]] | None = None   # the selection; None = every row
    ref: SqlRowRef | None = None
    format: str = "tsv"                   # "tsv" for the clipboard, "rows" for winnow.sqlPage.selectedRows


@app.post("/api/sql/result/{result_id}/pick")
def api_sql_result_pick(result_id: str, body: SqlResultPick):
    return JSONResponse(_sql_result_call(
        store().sql_results.pick, result_id, body.sort, body.order, body.keys,
        body.ref.model_dump() if body.ref else None, as_text=body.format != "rows"))


class SqlResultRelease(BaseModel):
    ids: list[str]


@app.post("/api/sql/result/release")
def api_sql_result_release(body: SqlResultRelease):
    return {"released": store().sql_results.release(body.ids)}


@app.get("/api/sql/result/{result_id}/export.csv")
def api_sql_result_csv(result_id: str, sort: int | None = None, order: str = "asc",
                       filename: str = "query-results.csv"):
    """Every row of a held result, in the order the pane shows it,
    streamed off the scratch table — never assembled in memory, by the
    server or the tab."""
    st = store()
    gen = _sql_result_call(st.sql_result_csv, result_id, sort, order)
    what = f"SQL result {result_id} (.csv)"

    def logged():
        n, t0 = 0, time.time()
        wlog.record("info", f"Export started: {what} \u2192 {filename}")
        try:
            for chunk in gen:
                n += chunk.count("\n")
                yield chunk
        except GeneratorExit:
            wlog.record("warn", f"Export aborted: {what} after {n:,} lines")
            raise
        except Exception as e:  # noqa: BLE001 — the download is already truncated; say why
            wlog.record("error", f"Export failed: {what} after {n:,} lines — {type(e).__name__}: {e}")
            raise
        wlog.record("info", f"Export finished: {what} — {max(n - 1, 0):,} rows in {time.time() - t0:.1f}s")

    return StreamingResponse(logged(), media_type="text/csv",
                             headers=_attachment(filename or "query-results.csv"))


@app.get("/api/sql/result/{result_id}/export.xlsx")
def api_sql_result_xlsx(result_id: str, sort: int | None = None, order: str = "asc",
                        filename: str = "query-results.xlsx", sheet: str = "Query"):
    """A held result as a workbook, in displayed order, continuing onto
    "Query (2)"… past one worksheet. Built into a temp file the response
    streams and then deletes (export_all_xlsx's shape): the rows come off
    the scratch table, so a million of them are never in memory at once —
    it used to be the browser posting them all up, which crashed the tab."""
    from starlette.background import BackgroundTask
    st = store()
    t0 = time.time()
    what = f"SQL result {result_id} (.xlsx)"
    wlog.record("info", f"Export started: {what} \u2192 {filename}")
    fd, path = tempfile.mkstemp(suffix=".xlsx", prefix="winnow-export-")
    os.close(fd)
    try:
        stats = _sql_result_call(st.sql_result_xlsx, result_id, path, sort, order, sheet)
    except BaseException:
        wlog.record("error", f"Export failed: {what}")
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise
    wlog.record("info", f"Export finished: {what} — {stats['rows']:,} rows on {stats['sheets']} "
                        f"sheet{'s' if stats['sheets'] != 1 else ''}, {os.path.getsize(path):,} bytes "
                        f"in {time.time() - t0:.1f}s")
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=_attachment(filename or "query-results.xlsx"),
        background=BackgroundTask(os.unlink, path),
    )


class SqlTabCreate(BaseModel):
    name: str
    sql: str = ""


class SqlTabUpdate(BaseModel):
    name: str | None = None
    sql: str | None = None


class SqlTabReorder(BaseModel):
    ids: list[int]


@app.get("/api/sql_tabs")
def api_sql_tabs_list():
    return store().list_sql_tabs()


@app.post("/api/sql_tabs")
def api_sql_tabs_create(body: SqlTabCreate):
    return store().create_sql_tab(body.name, body.sql)


@app.put("/api/sql_tabs/{tab_id}")
def api_sql_tabs_update(tab_id: int, body: SqlTabUpdate):
    try:
        return store().update_sql_tab(tab_id, name=body.name, sql=body.sql)
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.delete("/api/sql_tabs/{tab_id}")
def api_sql_tabs_delete(tab_id: int):
    store().delete_sql_tab(tab_id)
    return {"ok": True}


@app.post("/api/sql_tabs/reorder")
def api_sql_tabs_reorder(body: SqlTabReorder):
    return store().reorder_sql_tabs(body.ids)


class SqlHistoryRecord(BaseModel):
    """One settled run of the SQL pane, as runSql saw it land."""
    sql: str
    tab_name: str | None = None
    row_count: int | None = None
    elapsed_ms: int | None = None
    stopped: str | None = None    # the result's own `stopped`: 'cancelled' | 'disk'
    error: str | None = None


@app.get("/api/sql_history")
def api_sql_history_list():
    return store().list_sql_history()


@app.post("/api/sql_history")
def api_sql_history_record(body: SqlHistoryRecord):
    """Recorded by the pane after a run rather than by /api/sql/run as it
    answers: the run's response is what the analyst is waiting on, and this
    write takes the writer lock (Store.record_sql_history). Null for a
    blank query, which is not recorded."""
    return store().record_sql_history(
        body.sql, tab_name=body.tab_name, row_count=body.row_count,
        elapsed_ms=body.elapsed_ms, stopped=body.stopped, error=body.error)


@app.delete("/api/sql_history/{entry_id}")
def api_sql_history_delete(entry_id: int):
    store().delete_sql_history(entry_id)
    return {"ok": True}


@app.delete("/api/sql_history")
def api_sql_history_clear():
    return {"cleared": store().clear_sql_history()}


# A mount key is 'tab:'/'panel:'/'page:' plus the mount id (plugins.js
# mountKey), and the mount id carries the plugin's DISPLAY name, which can
# hold anything an author typed — a slash included. That is why the key
# travels as a parameter rather than a path segment: "First/Last" in a path
# is two segments by the time uvicorn has unquoted it.
# fullmatch, not match: `$` also matches just before a trailing newline, so
# "tab:x.y\n" would pass and become a second row under a key no mount ever
# reads back.
_PLUGIN_STATE_KEY_RE = re.compile(r"(tab|panel|page):[^\x00-\x1f]{1,180}")


def _plugin_state_key(key: str) -> str:
    if not _PLUGIN_STATE_KEY_RE.fullmatch(key or ""):
        raise HTTPException(400, "A plugin state key is 'tab:'/'panel:'/'page:' plus the mount id")
    return key


class PluginStateWrite(BaseModel):
    key: str
    payload: Any = None      # null clears the row — winnow.tabState.clear()


@app.get("/api/plugin_state")
def api_plugin_state_get(key: str):
    """What a plugin mount saved in THIS case, or nulls if it never has.
    Nothing here is trusted on the way back in: the payload describes what
    the analyst had, and the plugin validates it against the case as it
    stands now (a table may be gone, a column dropped, an id reused)."""
    rec = store().get_plugin_ui_state(_plugin_state_key(key))
    return rec or {"mount_key": key, "payload": None, "saved_at": None}


@app.post("/api/plugin_state")
def api_plugin_state_set(body: PluginStateWrite):
    """Replace (or, with a null payload, clear) a mount's saved state.
    Over the size cap is a 400 with the number in it — a plugin saving rows
    instead of a spec should hear about it in the console, not silently
    grow the case file."""
    key = _plugin_state_key(body.key)
    if body.payload is None:
        store().clear_plugin_ui_state(key)
        return {"mount_key": key, "payload": None, "saved_at": None}
    try:
        return store().set_plugin_ui_state(key, body.payload)
    except (TypeError, ValueError) as e:
        raise HTTPException(400, str(e))


@app.get("/")
def index():
    """The app shell, with Remote session mode already on <html> when this
    machine has it on. The page otherwise learns the setting from a fetch
    in boot(), which lands after the launch animation has started — so the
    one thing that animates hardest ran on exactly the remote displays the
    mode exists to spare, and the mode's CSS switch-off came in a beat
    after the first paint."""
    page = (HERE / "static" / "index.html").read_text(encoding="utf-8")
    if WS.app_settings.get().get("remote_session"):
        page = page.replace("<html ", '<html class="remote" ', 1)
    return HTMLResponse(page)


app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


def _assoc_post(port: int, route: str, payload: dict, timeout: float = 30.0) -> dict | None:
    """POST to a sibling instance; None means it declined or died — the
    launcher just falls through to the next option."""
    import urllib.request
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{route}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Timeline-Lite-Client": "1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 — any failure means "this instance won't take it"
        return None


def _recent_temp_instance(alive: list[dict], max_age_s: float = 120.0) -> dict | None:
    """A just-started quick-look instance — where the rest of a multi-file
    double-click belongs. Windows delivers one launcher process per
    selected file, so five files selected together arrive as five
    invocations within a second or two; without this they would open five
    windows on five cases."""
    now = time.time()
    for i in alive:
        case = i.get("case_path") or ""
        if not case or not _is_temp_case(case):
            continue
        try:
            started = time.mktime(time.strptime(i["started_at"], "%Y-%m-%dT%H:%M:%S"))
        except (KeyError, ValueError):
            continue
        if now - started <= max_age_s:
            return i
    return None


def _run_assoc(files: list[str], no_browser: bool = False) -> int | None:
    """The file-association launch. Returns an exit code when the work was
    handed to an existing instance, or None when this process should carry
    on and BECOME the server (main() falls through with the right args).

    Order of preference: a case file opens as a case wherever possible; a
    fresh quick-look joins a seconds-old one (multi-select), else lands on
    an idle instance, else this process spawns. A busy instance is never
    touched — its windows belong to whatever the analyst is doing there."""
    files = [os.path.abspath(f) for f in files]
    for f in files:
        if not os.path.isfile(f):
            print(f"No file at {f}", file=sys.stderr)
            return 2
    alive = instances.running()

    if len(files) == 1 and is_winnow_case_file(files[0]):
        case = files[0]
        for i in alive:   # already open somewhere — just show that window
            if i.get("case_path") and os.path.abspath(i["case_path"]) == case:
                if not no_browser:
                    browser.open_when_ready(f"http://127.0.0.1:{i['port']}", "127.0.0.1", i["port"])
                return 0
        idle = instances.find_idle()
        if idle and _assoc_post(idle["port"], "/api/case/open", {"path": case}) is not None:
            if not no_browser:
                browser.open_when_ready(f"http://127.0.0.1:{idle['port']}", "127.0.0.1", idle["port"])
            return 0
        return None   # become the server, opening this case

    recent = _recent_temp_instance(alive)
    if recent:
        resp = _assoc_post(recent["port"], "/api/assoc/open", {"files": files})
        if resp is not None:
            # "Its window is already up" is only TRUE for the multi-select
            # burst (five files → five launcher invocations inside a couple
            # of seconds, the first one's window still opening). A join
            # minutes later — new file, same still-alive quick-look — used
            # to show nothing: the analyst double-clicked and no window
            # appeared. Age says whether the burst excuse applies; the
            # server's own presence count says whether anyone is looking.
            try:
                started = time.mktime(time.strptime(recent["started_at"], "%Y-%m-%dT%H:%M:%S"))
                age = time.time() - started
            except (KeyError, ValueError):
                age = 0.0
            if not no_browser and age > 10 and not resp.get("connected"):
                browser.open_when_ready(f"http://127.0.0.1:{recent['port']}", "127.0.0.1", recent["port"])
            return 0
    idle = instances.find_idle()
    if idle and _assoc_post(idle["port"], "/api/assoc/open", {"files": files}) is not None:
        if not no_browser:
            browser.open_when_ready(f"http://127.0.0.1:{idle['port']}", "127.0.0.1", idle["port"])
        return 0
    return None   # become the server


DEFAULT_PORT = 8777
# How many ports past DEFAULT_PORT a second Winnow tries before it takes
# whatever the OS hands out. Nearby and in order, so a second copy started
# the same way lands on the same port each time and keeps its browser
# storage (which is per port) from one run to the next.
PORT_FALLBACK_SPAN = 20


def _listener(host: str, port: int) -> socket.socket:
    """A socket bound to `host`:`port` (0: any free port) for uvicorn to
    serve on. Bound, not listening: until uvicorn starts serving, a
    connection is refused rather than left hanging.

    Bound here rather than by uvicorn because the port has to be this
    process's BEFORE a window is opened on it. uvicorn binds as it starts
    serving, which is after main() has opened the case and started the
    browser thread, and that thread only waited for the port to answer. A
    second Winnow started while the first held 8777 opened its window on
    8777 — the FIRST Winnow — and then failed to bind and exited, with no
    console to say so: the analyst was working in the other case without
    knowing it.

    No SO_REUSEADDR on Windows, where it would let a second socket bind a
    port that is in use; SO_EXCLUSIVEADDRUSE instead, so nothing else can
    bind a more specific address under this one. Elsewhere SO_REUSEADDR is
    what asyncio sets too: it only lets a restart past the old process's
    TIME_WAIT, never two listeners."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    infos.sort(key=lambda i: i[0] != socket.AF_INET)   # "localhost": 127.0.0.1, as before
    family, kind, proto, _, addr = infos[0]
    sock = socket.socket(family, kind, proto)
    try:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind(addr)
    except BaseException:
        sock.close()
        raise
    return sock


def _claim_port(host: str, port: int | None) -> socket.socket:
    """The listener main() serves on. An explicit `port` is that port or an
    OSError: a script that asked for one port must not be answered on
    another. With none, DEFAULT_PORT, else the next free one after it, else
    any — the second Winnow on a machine is a normal thing to start."""
    if port is not None:
        return _listener(host, port)
    tried: OSError | None = None
    for p in (*range(DEFAULT_PORT, DEFAULT_PORT + PORT_FALLBACK_SPAN + 1), 0):
        try:
            return _listener(host, p)
        except socket.gaierror:
            raise                # the host, not the port: no other port will do better
        except OSError as e:     # in use, or reserved (Windows' excluded port ranges)
            tried = e
    raise tried


def _ensure_console_streams() -> None:
    """Give sys.stdout/sys.stderr somewhere to go when the process has no
    console.

    Windows' pythonw.exe — which is what a file association registered in
    background mode launches (assoc.launch_command) — starts a process
    with no console at all, and CPython sets sys.stdout and sys.stderr to
    None rather than to a stream that discards. `print()` tolerates that;
    uvicorn does not. `uvicorn.run` configures logging before it binds,
    and its default formatter asks `sys.stdout.isatty()`, so the server
    died with an AttributeError on the line before it would have started
    listening.

    What the analyst saw was nothing: double-click a file, no window, no
    error — the browser thread was waiting out its fifteen seconds on a
    port that was never going to open, and there was no console for the
    traceback to land in either. "Launching by association never opens
    the browser" is that crash, seen from outside.

    Rebinding both to os.devnull is deliberately the whole fix. The
    alternative — handing uvicorn a log config that does not touch stdout
    — would leave every other stdout consumer (this module's own prints,
    any plugin's) one None-dereference away from the same silent death.

    The second half is the same death by a different route: a stream
    that cannot spell what startup prints. The null stream was opened in
    the locale encoding — cp1252 on a typical Windows box — and startup
    prints "Plugin disabled: … (toggle in Settings → Plugins)" for each
    bundled example, all off by default; `→` is not in cp1252, so a
    double-click died before binding again, just as silently. The null
    stream is UTF-8 with errors="replace" now (it discards everything;
    only "never raise" matters). A REAL stream in the locale encoding —
    `python server.py > winnow.log`, or PYTHONIOENCODING=cp1252 — keeps
    its encoding, since whatever reads it expects that, but stops being
    strict: what it cannot spell comes out as a backslash escape, which
    is what Python's own stderr already does. log.record writes to
    stderr, so it is covered by both halves.
    """
    devnull = None
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None:
            if getattr(stream, "errors", None) == "strict":
                # Not every stream has reconfigure (a test's StringIO, a
                # host's own wrapper); one that can't be told is left as
                # it was rather than replaced.
                with contextlib.suppress(AttributeError, ValueError, OSError):
                    stream.reconfigure(errors="backslashreplace")
            continue
        if devnull is None:
            # Line-buffered text, like a console would be. Never closed:
            # it has to outlive main() — uvicorn logs through it until the
            # process exits, and the OS reclaims it then.
            devnull = open(os.devnull, "w", encoding="utf-8",  # noqa: SIM115
                           errors="replace", buffering=1)
        setattr(sys, name, devnull)


def _load_startup_plugins() -> None:
    """main()'s one plugin load (the import-time load is skipped under
    `python server.py`), and the console summary of what it loaded — after
    the startup case is open, so the summary describes what this server
    will actually run rather than the machine defaults."""
    _reload_plugins()
    for p in PLUGINS.describe():
        if p["bundled"] and p["fs_name"] in RETIRED_BUNDLED_EXAMPLES:
            # Stamped with its reason by _reload_plugins; not a failure.
            print(f"Plugin retired: {p['name']} ({p['path']}): {p['error']}")
        elif p["error"]:
            record_log("error", f"Plugin FAILED: {p['name']} ({p['path']}): {p['error']}")
        elif not p["enabled"]:
            print(f"Plugin disabled: {p['name']} (toggle in Settings → Plugins)")
        else:
            # Formats *and* tabs — a tab-only plugin reporting "no formats"
            # reads like a failed load when it's a perfectly good plugin.
            what = ", ".join(p["formats"] + p["tabs"]) or "registered nothing"
            print(f"Plugin loaded: {p['name']}" + (f" v{p['version']}" if p["version"] else "") + f" ({what})")


def main() -> None:
    global STORE
    # Before anything that might log or print: with no console there is
    # no stdout, and the crash that causes is invisible by construction.
    _ensure_console_streams()
    # And a console that is there but has stopped taking output (one click
    # in a QuickEdit window does it) must stall only the thread that writes
    # to it, never a request or the event loop: winnow/console.py.
    console.install()
    # A restart's listener (_adopt_listener) is this process's alone.
    handed_listener = os.environ.pop(_LISTENER_ENV, None)
    # What a restart starts again with (_relaunch): the environment as this
    # process was launched, taken before the stored values below join it.
    # Handed on, those would read as real exports in the next process and
    # win over the store from then on.
    launch_env = dict(os.environ)
    # Stored WINNOW_* variables (tokens plugins read) join the process
    # environment here, not at import — `import server` in a test must
    # never read the developer's real store. A real export wins.
    userenv.load_into_environ()
    ap = argparse.ArgumentParser(description="Winnow")
    ap.add_argument("--case", default=None, help="SQLite case file (created if missing). Omit to land on the home screen.")
    ap.add_argument("--open", dest="open_files", nargs="*", default=[], help="CSVs to ingest at startup")
    ap.add_argument("--folder", metavar="NAME", default=None,
                    help="Put the --open tables in this table folder, created if the case has none by "
                         "that name; a / nests (\"WS01/EventLogs\")")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                    help="Extra Host header value to accept (a reverse proxy's "
                         "name, say). Repeatable. IP literals and loopback "
                         "names are always accepted; see ALLOWED_HOSTS.")
    ap.add_argument("--force", action="store_true",
                    help="Open --case even if another Winnow already has it open")
    ap.add_argument("--port", type=int, default=None,
                    help=f"Port to listen on. Default {DEFAULT_PORT}, or the next free one "
                         "when another Winnow has it; a port given here is used or refused")
    ap.add_argument("--no-fts", action="store_true", help="Skip full-text index (faster import)")
    ap.add_argument("--assoc", nargs="+", metavar="FILE",
                    help="opened via a file association: reuse a running Winnow when "
                         "that is safe, otherwise become one on a free port, and land "
                         "data files in a temporary quick-look case")
    ap.add_argument("--no-idle-shutdown", action="store_true",
                    help="keep running even with no browser connected — for driving "
                         "the API from scripts")
    ap.add_argument("--no-browser", action="store_true",
                    help="don't open a window at all")
    ap.add_argument("--browser-tab", action="store_true",
                    help="open an ordinary browser tab instead of an app window "
                         "(the pre-app-mode behaviour)")
    ap.add_argument("--browser-profile", metavar="DIR", default=None,
                    help="give the app window its own browser profile directory. "
                         "Isolates Winnow from your extensions and gives it a "
                         "separate taskbar entry — but appearance, keybindings and "
                         "panel sizes live in that profile's localStorage, so the "
                         "first run with a new one starts from defaults")
    ap.add_argument("--plugins-dir", action="append", default=[], metavar="DIR",
                    help="Extra plugin directory (plugins/ next to server.py and $WINNOW_PLUGINS_DIR are always scanned; repeatable)")
    args = ap.parse_args()

    if args.plugins_dir:
        global PLUGIN_DIRS
        PLUGIN_DIRS = _plugin_dirs(args.plugins_dir)

    # The bound address is by definition one this server answers to, as is
    # anything the operator named explicitly.
    ALLOWED_HOSTS.update({args.host.lower(), *(h.lower() for h in args.allow_host)})

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(
            f"WARNING: binding to {args.host} instead of loopback. Winnow has no "
            "login and no access control — anyone who can reach this address on the "
            "network can open, import into, or query any case this server has access to. "
            "Only do this on a trusted, isolated network.",
            file=sys.stderr,
        )

    if elevation.this_process():
        print(
            "WARNING: Winnow is running as administrator. Windows doesn't let File "
            "Explorer drag files into a program running as administrator, so dragging "
            "files onto Winnow's window may not work. Start Winnow from a normal, "
            "non-administrator window to drag files in; Case > Import... works either way.",
            file=sys.stderr,
        )

    if args.assoc:
        handed_off = _run_assoc(args.assoc, no_browser=args.no_browser)
        if handed_off is not None:
            time.sleep(1.5)   # let the sibling's window launch before we vanish
            sys.exit(handed_off)
        # Nobody could take it — this process becomes the server, on its own
        # port so it can never collide with a Winnow already listening.
        args.port = 0
        if len(args.assoc) == 1 and is_winnow_case_file(args.assoc[0]):
            args.case = args.assoc[0]
        else:
            args.case = _new_temp_case_path()
            # NOT via --open: that startup loop is ingest_csv only, and an
            # associated file may be a workbook or a SQLite db. These go
            # through the kind-aware quick-look ingest after the store opens.
            args.assoc_ingest = list(args.assoc)

    # The port before the case: a Winnow that can't serve must not open a
    # case, import into it, or open a window — least of all on the port
    # another Winnow already has (see _listener).
    try:
        listener = (_adopt_listener(handed_listener, args.host, args.port) if handed_listener
                    else _claim_port(args.host, args.port))
    except OSError as e:
        print(f"ERROR: Winnow can't listen on {args.host}:{args.port or DEFAULT_PORT}: {e}\n"
              "  Another program (often another Winnow) has that port. "
              "Leave out --port and Winnow picks a free one.",
              file=sys.stderr)
        sys.exit(3)
    asked = args.port
    args.port = listener.getsockname()[1]
    if asked is None and args.port != DEFAULT_PORT:
        print(f"Port {DEFAULT_PORT} is in use (another Winnow?), so this one is on {args.port}.",
              flush=True)

    case_path = args.case or (f"case{CASE_SUFFIX}" if args.open_files else None)
    url = f"http://{args.host}:{args.port}"
    if case_path:
        # Same rule as /api/case/open, said here rather than as
        # _open_store's traceback: an existing file that is not a case is
        # not created over — the schema would land in it.
        if os.path.exists(case_path) and not is_winnow_case_file(case_path):
            print(
                f"ERROR: {os.path.abspath(case_path)} is not a Winnow case file — opening it "
                "as one would write Winnow's tables into it.\n"
                "  To import it as evidence, open a case and import it; "
                "for a new case, give a path that does not exist yet.",
                file=sys.stderr,
            )
            sys.exit(1)
        # Refuse rather than warn: this entrypoint is scriptable, a warning
        # scrolls past, and opening a case twice is the failure the lock
        # exists to catch. --force is the deliberate way through, and a
        # holder that has actually died reads as free (stale heartbeat).
        holder = probe_case_lock(case_path) if not args.force else None
        if holder:
            print(
                f"ERROR: {os.path.abspath(case_path)} is already open in another Winnow.\n"
                f"  {describe_case_lock(holder)}\n"
                "  Opening one case in two servers has no cache invalidation between them, "
                "and on a network share WAL locking doesn't work at all.\n"
                "  Pass --force to open it anyway.",
                file=sys.stderr,
            )
            sys.exit(1)
        STORE = _open_store(case_path)
        legacy_presets = STORE.pop_legacy_presets()
        if legacy_presets:
            WS.filters.import_all({"filters": legacy_presets}, merge=True)
        if not _is_temp_case(case_path):
            # Quick-look cases stay OFF the home screen until the analyst
            # saves them — an unregistered temp case is the whole point.
            WS.cases.create(case_path, name=os.path.splitext(os.path.basename(case_path))[0])
            WS.cases.touch_opened(WS.cases.find_by_path(case_path)["id"])
        # After the open, so the case's own plugin settings apply from the
        # first request; before the quick-look imports below, which route a
        # file to a plugin's parser when one claims it.
        _load_startup_plugins()
        for f in getattr(args, "assoc_ingest", []):
            try:
                job = _assoc_ingest(f)
                print(f"Quick-look import queued: {job['file']} ({job['kind']})", flush=True)
            except Exception as e:  # noqa: BLE001 — same reasoning as the
                # /api/assoc/open loop: a corrupt double-clicked file must
                # not crash the server the analyst is waiting on.
                print(f"Skipped {os.path.basename(f)}: {e}", flush=True)
        for f in args.open_files:
            print(f"Importing {f} ...", flush=True)
            rec = STORE.ingest_csv(f, build_fts=not args.no_fts)
            print(f"  {rec['row_count']:,} rows in {rec['elapsed_sec']}s ({rec['rows_per_sec']:,}/s)")
            if args.folder and STORE.file_imported_sources([rec["id"]], folder_path=args.folder) is not None:
                print(f"  in table folder {args.folder}")
            if rec.get("ragged_rows"):
                print(f"  {rec['ragged_rows']:,} row(s) had the wrong column count and were padded/trimmed to fit")
            if rec.get("suspect_quote_rows"):
                print(f"  {rec['suspect_quote_rows']:,} row(s) contain very long multi-line fields — "
                      "check for a stray quote if the row count looks low")
            if rec.get("encoding") == "cp1252":
                print("  not UTF-8 — read as Windows-1252")
            elif rec.get("cp1252_bytes"):
                print(f"  {rec['cp1252_bytes']:,} byte(s) not valid UTF-8 — read as Windows-1252")
        print(f"Winnow on {url}  (case: {os.path.abspath(case_path)})")
    else:
        _load_startup_plugins()
        print(f"Winnow on {url}  (home screen — no case open)")
    if not args.no_browser:
        # Opened from a thread that waits for the port, rather than before
        # uvicorn.run() as this used to be — that raced, and an app window
        # landing on a connection error has no address bar to retry from.
        browser.open_when_ready(url, args.host, args.port,
                                app_mode=not args.browser_tab,
                                profile_dir=args.browser_profile,
                                expect_pid=os.getpid())

    if args.no_idle_shutdown:
        PRESENCE.enabled = False

    # Registered before uvicorn blocks, not in the lifespan: the lifespan
    # doesn't know the port (uvicorn owns it by then), and a launcher that
    # probes an entry a moment before bind completes gets a failed probe and
    # moves on — running() treats the file as a hint, the port as the truth,
    # and leaves an entry this young in place (instances.STARTUP_GRACE_S).
    with contextlib.suppress(Exception):
        instances.register(args.port, case_path if case_path else None)

    import uvicorn

    class _Server(uvicorn.Server):
        def handle_exit(self, sig, frame):
            _stop_pane_queries()
            super().handle_exit(sig, frame)

        async def shutdown(self, sockets=None):
            # First, while nothing is waiting yet: an open window's presence
            # stream would otherwise hold the wait below for as long as the
            # window stays open (_end_presence_streams).
            _end_presence_streams()
            await super().shutdown(sockets=sockets)

    # What POST /api/restart needs to start this server again (_relaunch).
    global _LAUNCH, _LISTENER
    _LAUNCH = {"args": args, "env": launch_env, "cwd": os.getcwd()}
    _LISTENER = listener

    # uvicorn.run, less the reload/workers branches Winnow never takes, so
    # that the signal handler and shutdown above are the ones uvicorn runs.
    server = _Server(uvicorn.Config(app, host=args.host, port=args.port, log_level="warning"))
    with contextlib.suppress(KeyboardInterrupt):
        server.run(sockets=[listener])
    if not server.started:
        sys.exit(3)   # uvicorn.run's STARTUP_FAILURE: startup raised (the port is already ours)
    if _RESTART["requested"]:
        sys.exit(_relaunch())


def _stop_pane_queries() -> None:
    """Interrupt the open case's running SQL pane queries — from uvicorn's
    signal handler, which is where Shut down (_trigger_shutdown), Ctrl+C and
    SIGTERM all arrive.

    Here rather than in the lifespan's Store.close(), which does the same
    but never got the chance: uvicorn's graceful shutdown waits for every
    in-flight request BEFORE it runs the lifespan's shutdown half, a pane
    query that never ends is an in-flight request that never ends, and
    the process cannot exit while a worker thread is inside sqlite3_step.
    So Shut down answered {"ok": true} and the server ran on at 100% CPU,
    case lock held, until someone killed it.

    On a thread of its own: a signal handler runs on the main thread
    between two bytecodes — possibly inside Store.close() (a second
    Ctrl+C during shutdown) holding the lock stop_pane_queries takes."""
    s = STORE
    if s is not None:
        threading.Thread(target=s.stop_pane_queries, name="winnow-stop-queries",
                         daemon=True).start()


if __name__ == "__main__":
    main()

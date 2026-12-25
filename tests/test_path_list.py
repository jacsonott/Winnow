"""A pasted list of paths, one per line (winnow/pathlist.py, POST
/api/ingest/paths/check): the Import window's "Paste a list of paths…".
Each line is read the way whatever wrote it writes a path, and one that
can't be imported says why instead of dropping out of the list."""

from __future__ import annotations

import os

import pytest

from winnow import pathlist

posix_only = pytest.mark.skipif(os.name == "nt", reason="names Windows can't hold")


@pytest.fixture
def evidence(tmp_path):
    root = tmp_path / "evidence"
    (root / "IIS logs").mkdir(parents=True)
    (root / "a.csv").write_bytes(b"A,B\n1,2\n")
    (root / "IIS logs" / "u_ex260314.log").write_bytes(b"#Fields: date\n")
    return root


def _paths(res):
    return [f["path"] for f in res["files"]]


def _reasons(res):
    return [(p["line"], p["reason"]) for p in res["problems"]]


def test_each_line_is_a_file_in_the_lists_order(evidence):
    log, a = str(evidence / "IIS logs" / "u_ex260314.log"), str(evidence / "a.csv")
    res = pathlist.read(f"{log}\n\n  {a}  \n   \n")
    assert res["files"] == [{"path": log, "name": "u_ex260314.log", "size": 14},
                            {"path": a, "name": "a.csv", "size": 8}]
    assert res["problems"] == [] and res["repeated"] == 0


@pytest.mark.parametrize("written", ['"{}"', "'{}'", '  "{}"  ', "\ufeff{}", "\u202a{}", '\ufeff"{}"', "{}\r"])
def test_a_path_is_read_as_other_programs_write_it(evidence, written):
    """File Explorer's Copy as path quotes it, an editor puts a byte order
    mark ahead of the first one, the Security tab's Object name a
    left-to-right mark, and a CRLF list leaves a CR on each."""
    log = str(evidence / "IIS logs" / "u_ex260314.log")
    res = pathlist.read(written.format(log))
    assert _paths(res) == [log], res


def test_a_home_relative_path_is_expanded(evidence, monkeypatch):
    monkeypatch.setenv("HOME", str(evidence))
    monkeypatch.setenv("USERPROFILE", str(evidence))
    res = pathlist.read(os.path.join("~", "a.csv"))
    assert _paths(res) == [os.path.join(str(evidence), "a.csv")]


def test_a_line_that_cant_be_added_says_which_and_why(evidence):
    a = str(evidence / "a.csv")
    res = pathlist.read("\n".join([
        a,
        str(evidence / "gone.csv"),
        "",
        str(evidence / "IIS logs"),
        "a.csv",                              # the server's own folder isn't the analyst's
        os.path.join(a, "below-a-file.csv"),
        a + "\0",
        f'"{evidence / "gone too.csv"}"',     # the reason is the path's, not the quotes'
    ]))
    assert _paths(res) == [a]
    assert _reasons(res) == [
        (2, "no file there"), (4, "a folder, not a file"), (5, "not a full path"),
        (6, "no file there"), (7, "not a valid path"), (8, "no file there")]
    assert res["problems"][0]["text"] == str(evidence / "gone.csv")


def test_a_file_named_twice_is_added_once(evidence):
    a = str(evidence / "a.csv")
    res = pathlist.read("\n".join([a, f'"{a}"', os.path.join(str(evidence), "IIS logs", "..", "a.csv")]))
    assert _paths(res) == [a]
    assert res["repeated"] == 2 and res["problems"] == []


@posix_only
def test_a_name_is_taken_literally_before_it_is_tidied(tmp_path):
    """A trailing space, or a character str.splitlines() breaks at, can be
    part of a name: the file with that name is the one the line means."""
    for name in ("a.csv", "a.csv ", "b\x85c\u2028d.csv"):
        (tmp_path / name).write_text(name)
    res = pathlist.read("\n".join(str(tmp_path / n) for n in ("a.csv ", "a.csv", "b\x85c\u2028d.csv")))
    assert [f["name"] for f in res["files"]] == ["a.csv ", "a.csv", "b\x85c\u2028d.csv"]


@posix_only
def test_a_fifo_is_refused_without_being_opened(tmp_path):
    """Opening one waits for a writer, which on a mounted image never comes."""
    fifo = tmp_path / "pipe.csv"
    os.mkfifo(fifo)
    assert _reasons(pathlist.read(str(fifo))) == [(1, "not a regular file")]


@posix_only
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                    reason="root reads everything")
def test_an_unreadable_file_says_so(evidence):
    os.chmod(evidence / "a.csv", 0)
    assert _reasons(pathlist.read(str(evidence / "a.csv"))) == [(1, "no permission to read it")]


def test_the_route_answers_for_the_list(client, evidence):
    a, gone = str(evidence / "a.csv"), str(evidence / "gone.csv")
    r = client.post("/api/ingest/paths/check", json={"text": f"{a}\n{gone}\n"})
    assert r.status_code == 200, r.text
    assert r.json() == {"files": [{"path": a, "name": "a.csv", "size": 8}],
                        "problems": [{"line": 2, "text": gone, "reason": "no file there"}], "repeated": 0}
    # Nothing is imported by asking.
    assert client.get("/api/sources").json() == [] and client.get("/api/ingest/jobs").json() == {"jobs": []}


def test_the_route_refuses_a_list_over_the_cap(client, monkeypatch):
    import server

    monkeypatch.setattr(server, "PATH_LIST_CAP", 3)
    assert client.post("/api/ingest/paths/check", json={"text": "/a\n\n/b\n\n/c\n"}).status_code == 200
    r = client.post("/api/ingest/paths/check", json={"text": "/a\n/b\n/c\n/d"})
    assert r.status_code == 400 and r.json()["detail"] == "At most 3 paths at once; this list has 4"


def test_the_route_is_loopback_only(client, evidence, monkeypatch):
    """It says which files exist, and their sizes, anywhere on the disk —
    browse_dir's files mode is gated for the same reason."""
    import server

    monkeypatch.setattr(server, "_is_loopback", lambda request: False)
    assert client.post("/api/ingest/paths/check", json={"text": str(evidence / "a.csv")}).status_code == 403

"""Import → Paste a list of paths…: files by their full paths, one per
line, between picking them one at a time and taking a whole folder. The
list ends in the Import window's queue as path items; what each line can
name is tests/test_path_list.py's."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui


@pytest.fixture
def files(tmp_path):
    (tmp_path / "ws 01").mkdir()
    (tmp_path / "ws 01" / "security.csv").write_text("When,User\n2026-03-14 08:00:00,carol\n")
    (tmp_path / "ws02").mkdir()
    (tmp_path / "ws02" / "security.csv").write_text("When,User\n2026-03-14 09:00:00,dave\n")
    (tmp_path / "fw.log").write_text('date=2026-03-14 time=08:00:00 devname="FGT" srcip=10.0.0.5\n')
    return tmp_path


@pytest.fixture
def import_window(page):
    page.evaluate("() => { __winnow.S.importQueue = []; __winnow.S.pathListText = ''; __winnow.openImportModal(); }")
    page.wait_for_selector("#modalBody .import-foot")
    yield page
    page.evaluate("() => { __winnow.closeModal(); __winnow.S.importQueue = []; __winnow.S.pathListText = ''; }")


def _paste(page, text, verdict):
    """Opens the dialog, types the list and waits for the answer to it."""
    page.locator("#modalBody .import-foot .btn", has_text="Paste a list of paths…").click()
    page.locator("#modalBody .path-list-text").fill(text)
    _verdict(page, verdict)


def _verdict(page, want):
    page.wait_for_function("""(want) => {
      const box = document.querySelector('#modalBody .path-list .side-preview');
      return box && box.getAttribute('aria-busy') === 'false'
        && box.querySelector('.side-preview-foot').textContent === want;
    }""", arg=want)


def _queue(page):
    return page.evaluate("() => __winnow.S.importQueue.map((i) => [i.path, i.name, i.kind])")


def test_a_list_of_paths_queues_every_file_in_place(import_window, files):
    page = import_window
    one, two, fw = files / "ws 01" / "security.csv", files / "ws02" / "security.csv", files / "fw.log"
    _paste(page, f'"{one}"\n{two}\n\n{fw}\n{two}\n', "3 files found · 1 repeat left out")
    page.locator("#modalBody .btn.primary", has_text="Add 3 files").click()

    # Back in the Import window, on the first of them, each routed as a
    # file picked from the disk is: the key=value log by its first line.
    page.wait_for_selector("#modalBody .import-foot")
    assert _queue(page) == [[str(one), "security.csv", "csv"], [str(two), "security.csv", "csv"],
                            [str(fw), "fw.log", "kv"]]
    page.wait_for_function("() => document.querySelector('#modalBody .import-file-name')?.textContent === 'security.csv'")
    assert "read in place" in page.locator("#modalBody .import-file-how").inner_text()
    assert page.locator("#modalBody .import-foot .btn.primary").inner_text() == "Import 3 files"
    # Nothing left over to offer again.
    page.locator("#modalBody .import-foot .btn", has_text="Paste a list of paths…").click()
    assert page.locator("#modalBody .path-list-text").input_value() == ""


def test_a_line_that_cant_be_added_is_listed_first_and_kept_to_fix(import_window, files):
    page = import_window
    one, two = files / "ws 01" / "security.csv", files / "ws02" / "security.csv"
    wrong = files / "ws02" / "securty.csv"
    _paste(page, f"{one}\n{wrong}\n{files / 'ws02'}\n", "1 file found · 2 lines can’t be added")
    rows = page.locator("#modalBody .path-list .import-file")
    assert [r.split("\n") for r in rows.all_inner_texts()][:2] == [
        [str(wrong), "line 2 · no file there"], [str(files / "ws02"), "line 3 · a folder, not a file"]]
    page.locator("#modalBody .btn.primary", has_text="Add 1 file").click()
    page.wait_for_selector("#modalBody .import-foot")
    assert [q[0] for q in _queue(page)] == [str(one)]

    # The two it couldn't add are what the box holds now. One fixed, and a
    # file already queued isn't queued again.
    page.locator("#modalBody .import-foot .btn", has_text="Paste a list of paths…").click()
    assert page.locator("#modalBody .path-list-text").input_value() == f"{wrong}\n{files / 'ws02'}"
    page.locator("#modalBody .path-list-text").fill(f"{one}\n{two}")
    _verdict(page, "2 files found")
    assert "already in the queue" in rows.first.inner_text()
    page.locator("#modalBody .btn.primary", has_text="Add 1 file").click()
    page.wait_for_selector("#modalBody .import-foot")
    assert [q[0] for q in _queue(page)] == [str(one), str(two)]


def test_cancel_goes_back_to_the_queue_and_keeps_the_list(import_window, files):
    page = import_window
    _paste(page, "nowhere.csv", "0 files found · 1 line can’t be added")
    assert page.locator("#modalBody .btn.primary").is_disabled()
    page.locator("#modalBody .btn", has_text="Cancel").click()
    page.wait_for_selector("#modalBody .import-foot")
    assert _queue(page) == []
    page.locator("#modalBody .import-foot .btn", has_text="Paste a list of paths…").click()
    assert page.locator("#modalBody .path-list-text").input_value() == "nowhere.csv"


def test_a_long_list_is_asked_about_in_parts(import_window, files, fake_route):
    """The recognise route refuses more than 2,000 files at once, and the
    refusal is swallowed: past that, every key=value log in the list would
    have come in as raw text with nothing said."""
    page = import_window
    asked = []

    def answer(route):
        paths = route.request.post_data_json["paths"]
        asked.append(len(paths))
        route.fulfill(status=200, json={"kinds": ["kv"] * len(paths)})
    with fake_route(page, "/api/ingest/recognise", answer):
        page.evaluate("""() => __winnow.queuePaths(
          Array.from({ length: 2500 }, (_, i) => ({ path: `/x/${i}.log`, name: `${i}.log`, size: 1 })))""")
        assert sum(asked) == 2500 and max(asked) <= 2000
    assert page.evaluate("() => __winnow.S.importQueue.every((i) => i.kind === 'kv')")


def test_closing_the_dialog_while_it_adds_keeps_the_files(import_window, files, until):
    """Working out what thousands of logs are can take a minute. The dialog
    says it is adding, and one closed meanwhile doesn't open itself again
    over whatever the analyst went on to."""
    page = import_window
    held = []
    page.route("**/api/ingest/recognise", lambda route: held.append(route))
    try:
        _paste(page, str(files / "fw.log"), "1 file found")
        page.locator("#modalBody .btn.primary", has_text="Add 1 file").click()
        until(page, lambda: held, "the recognise request")
        assert page.locator("#modalBody .btn.primary").inner_text() == "Adding…"
        page.locator("#modalClose").click()
        held[0].continue_()
        page.wait_for_function("() => __winnow.S.importQueue.length === 1")
        page.wait_for_function("() => /1 file added to the Import window/.test(document.getElementById('toast').textContent)")
        assert page.evaluate("() => document.getElementById('modal').hidden")
        assert _queue(page) == [[str(files / "fw.log"), "fw.log", "kv"]]
    finally:
        page.unroute("**/api/ingest/recognise")

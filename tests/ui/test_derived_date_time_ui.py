"""A date column and a time column made into one timestamp in the
browser, and columns joined as text.

It took three derived columns before (Row as JSON over the two, a regex,
a timestamp parse), so what these hold is how few steps it is now: the
dialog, opened on either column, says what the two are and one click has
every setting filled in."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui

HEADER = "Id,Date,Time,Domain,User\n"
# Day first, which only the later rows can say.
ROWS = [f'{i},{"05" if i < 40 else "25"}/03/2026,{8 + i % 10:02d}:22:01,{"CORP" if i % 2 else ""},amy\n'
        for i in range(60)]


@pytest.fixture
def split_table(page, imported, tmp_path):
    f = tmp_path / "badge_log.csv"
    f.write_text(HEADER + "".join(ROWS), encoding="utf-8")
    sid = imported({"path": str(f), "name": "badge_log.csv", "kind": "csv"})[0]
    page.evaluate("() => __winnow.loadSources()")
    page.evaluate("(id) => __winnow.openSource(id)", sid)
    page.wait_for_selector(".row")
    try:
        yield sid
    finally:
        page.evaluate("() => __winnow.closeModal()")
        page.evaluate("(id) => __winnow.api('/api/source/' + id, { method: 'DELETE' }).then(() => __winnow.loadSources())", sid)


def _open(page, column, format_detected):
    page.evaluate("(c) => __winnow.openDerivedColumnModal(c)", column)
    page.wait_for_selector("#modalBody select[data-role=format]")
    return format_detected()


def _param(page, name):
    return page.locator(f'#modalBody [data-param="{name}"]')


def _cells(page, sid, column, n):
    """The column's first n values as the grid shows them, once the
    backfill has filled them in."""
    page.wait_for_function(
        """([c, n]) => { const S = __winnow.S; const i = S.columns.findIndex((x) => x.name === c);
          if (i < 0 || S.columns[i].derived_status !== 'ready') return false;
          for (let p = 0; p < n; p++) { const r = S.rowsByPos.get(p); if (!r || r.cells[i] == null) return false; }
          return true; }""", arg=[column, n], timeout=15_000)
    return page.evaluate(
        """([c, n]) => { const S = __winnow.S; const i = S.columns.findIndex((x) => x.name === c);
          return Array.from({ length: n }, (_, p) => S.rowsByPos.get(p).cells[i]); }""", [column, n])


def test_the_dialog_offers_the_other_half_and_one_click_takes_it(page, split_table, format_detected,
                                                                  derive_preview):
    _open(page, "Date", format_detected)
    note = page.locator("#modalBody .derived-pair")
    assert "“Date” holds dates and “Time” holds times of day." in note.inner_text()
    note.locator("button", has_text="Combine them into one timestamp").click()
    preview = derive_preview()
    assert _param(page, "other_column").input_value() == "Time"
    assert _param(page, "date_order").input_value() == "day first"
    assert page.locator("#modalBody .derived-name").input_value() == "Date + Time"
    # Both values and what they make, so a wrong date order can be seen.
    assert preview.splitlines()[0].replace("\n", "").startswith("05/03/2026 + 08:22:01"), preview
    assert page.locator("#modalBody .derived-out").first.inner_text() == "2026-03-05 08:22:01"
    assert page.locator("#modalBody .derived-verdict").inner_text().startswith("All 60 ")

    page.click("#modalBody .btn:has-text('Add column')")
    page.wait_for_selector("#modal", state="hidden")
    assert _cells(page, split_table, "Date + Time", 3) == [
        "2026-03-05 08:22:01", "2026-03-05 09:22:01", "2026-03-05 10:22:01"]
    col = page.evaluate("() => __winnow.S.columns.find((c) => c.name === 'Date + Time')")
    assert col["type"] == "datetime", col
    assert page.locator('.hcell[data-col="Date + Time"] .hcell-derived').get_attribute("title").startswith(
        'Derived from "Date" and "Time"')

    # Re-derive opens on what it has, with the date order free to change.
    page.evaluate("() => __winnow.openDerivedColumnModal('Date', __winnow.S.columns.find((c) => c.name === 'Date + Time'))")
    page.wait_for_function("() => { const s = document.querySelector('#modalBody [data-param=date_order]');"
                           " return s && s.value === 'day first'; }")
    assert _param(page, "other_column").input_value() == "Time"


def test_from_the_time_column_the_name_still_leads_with_the_date(page, split_table, format_detected,
                                                                  derive_pick, derive_preview):
    _open(page, "Time", format_detected)
    derive_pick("Date and time columns")
    derive_preview()
    assert _param(page, "other_column").input_value() == "Date"
    assert page.locator("#modalBody .derived-name").input_value() == "Date + Time"
    assert page.locator("#modalBody .derived-out").first.inner_text() == "2026-03-05 08:22:01"


def test_a_column_that_is_neither_is_offered_nothing_and_picked_nothing(page, split_table, format_detected,
                                                                         derive_pick, derive_preview):
    _open(page, "User", format_detected)
    assert page.locator("#modalBody .derived-pair").inner_text() == ""
    derive_pick("Date and time columns")
    derive_preview()
    # No first column of the table standing in for an answer.
    assert _param(page, "other_column").input_value() == ""
    offered = _param(page, "other_column").evaluate("(s) => [...s.options].map((o) => o.value)")
    assert offered == ["", "Id", "Date", "Time", "Domain"]
    # The Parse column changed to one with another half brings it along.
    page.locator("#modalBody select[data-role=column]").select_option("Date")
    page.wait_for_function("() => document.querySelector('#modalBody [data-param=other_column]').value === 'Time'")


def test_the_import_notice_opens_the_dialog_ready_to_add(page, split_table, format_detected, derive_preview):
    page.evaluate("(id) => { __winnow.resetDerivedSuggestions(); return __winnow.offerTimestampColumns(id); }", split_table)
    toast = page.locator("#toast")
    assert '"Date" and "Time" in badge_log.csv are a date and its time' in toast.inner_text()
    toast.locator(".toast-action", has_text="Combine into a timestamp").click()
    page.wait_for_selector("#modalBody .derived-param")
    format_detected()
    derive_preview()
    assert page.locator('#modalBody .side-rail-item[aria-selected="true"]').inner_text() == "Date and time columns"
    assert _param(page, "other_column").input_value() == "Time"
    assert page.locator("#modalBody .derived-out").first.inner_text() == "2026-03-05 08:22:01"


def test_columns_join_with_the_separator_typed(page, split_table, format_detected, derive_pick, derive_preview):
    _open(page, "Domain", format_detected)
    derive_pick("Combine columns")
    page.locator("#modalBody .derived-columns select.fb-groupby-add").select_option("User")
    derive_preview()
    sep = _param(page, "separator")
    assert sep.input_value() == " "
    assert page.locator("#modalBody .derived-out").nth(1).inner_text() == "CORP amy"
    sep.fill("\\")
    derive_preview()
    outs = page.locator("#modalBody .derived-out").all_inner_texts()
    assert outs[:2] == ["amy", "CORP\\amy"], outs
    # Emptied, it is no separator, and stays so when the settings redraw.
    sep.fill("")
    derive_preview()
    assert page.locator("#modalBody .derived-out").nth(1).inner_text() == "CORPamy"

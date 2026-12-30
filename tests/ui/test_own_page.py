"""What a page that never opens leaves behind.

The nightly's Windows job failed four times on "timed out waiting for
.row" (#580) and kept nothing to say why: OwnPage saved its trace in
__exit__, which Python doesn't call when __enter__ is what raised."""

from __future__ import annotations

import sys

import pytest


def test_a_page_that_never_opens_keeps_its_trace_and_says_what_failed(own_page, monkeypatch, tmp_path, capsys):
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    # One lost module is enough to leave the page blank.
    broken = own_page(route=("**/static/js/histogram.js", lambda r: r.abort("failed")), ready_timeout=2_000)
    monkeypatch.setattr(sys.modules[type(broken).__module__], "TRACE_DIR", tmp_path / "traces")
    with pytest.raises(PlaywrightTimeout, match="wait_for_selector"):
        with broken:
            pytest.fail("the page opened without one of its modules")
    assert len(list((tmp_path / "traces").glob("*.zip"))) == 1
    said = capsys.readouterr().out
    assert "histogram.js" in said and "net::ERR_FAILED" in said

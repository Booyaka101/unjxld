"""The exposition format. Prometheus rejects a scrape outright if this drifts."""

from __future__ import annotations

import pytest

from unjxld import __version__
from unjxld.metrics import LEDGER_FILES, RUNG_TOTAL, Metrics


@pytest.fixture()
def metrics():
    return Metrics("0.8.0")


def series(body: str) -> dict[str, str]:
    return dict(
        line.split(" ", 1)
        for line in body.splitlines()
        if line and not line.startswith("#")
    )


def test_every_series_is_declared_before_it_is_used(metrics):
    body = metrics.render()
    declared = {line.split()[2] for line in body.splitlines() if line.startswith("# TYPE")}
    for name in series(body):
        assert name.split("{")[0] in declared


def test_labelled_members_start_at_zero_so_a_query_never_comes_back_empty(metrics):
    body = metrics.render()
    assert series(body)['unjxld_rung_total{rung="process-raw"}'] == "0"
    assert series(body)['unjxld_ledger_files{outcome="quarantined"}'] == "0"


def test_a_rung_win_lands_under_its_own_label(metrics):
    metrics.inc_rung("lossless")
    metrics.inc_rung("lossless")
    assert metrics.labels(RUNG_TOTAL)["lossless"] == 2
    assert series(metrics.render())['unjxld_rung_total{rung="lossless"}'] == "2"


def test_setting_a_labelled_series_clears_the_members_it_omits(metrics):
    metrics.set_labels(LEDGER_FILES, {"converted": 7, "quarantined": 1})
    metrics.set_labels(LEDGER_FILES, {"converted": 9})
    assert metrics.labels(LEDGER_FILES) == {
        "converted": 9, "passthrough": 0, "quarantined": 0, "failed": 0,
    }


def test_an_outcome_the_table_does_not_know_still_gets_exported(metrics):
    """Ledger outcomes come out of a database, so the render cannot assume the set is closed."""
    metrics.set_labels(LEDGER_FILES, {"deferred": 3})
    assert series(metrics.render())['unjxld_ledger_files{outcome="deferred"}'] == "3"


def test_build_info_carries_both_versions(metrics):
    line = f'unjxld_build_info{{version="{__version__}",dnglab_version="0.8.0"}}'
    assert series(metrics.render())[line] == "1"


def test_a_quoted_dnglab_version_cannot_break_the_line():
    body = Metrics('0.8.0 "dev"').render()
    assert r'dnglab_version="0.8.0 \"dev\""' in body


def test_whole_numbers_render_without_a_decimal_point(metrics):
    metrics.inc("unjxld_bytes_in_total", 66671237)
    assert series(metrics.render())["unjxld_bytes_in_total"] == "66671237"


def test_passthrough_help_mentions_auto_skipped_jxl(metrics):
    body = metrics.render()
    help_line = next(line for line in body.splitlines() if line.startswith("# HELP unjxld_passthrough_total "))
    assert "JPEG-XL" in help_line
    assert "auto-skipped" in help_line

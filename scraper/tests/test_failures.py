"""The "Data incomplete" warning: a scraper returned rows but lost most movies."""

import json
from datetime import date, timedelta

import run
from failures import mostly_failed_warning, sesiones_warning
from healthcheck import cinema_problem

REASON = 'Timeout 30000ms exceeded while waiting for event "response"\n=== logs ===\nmore'


class TestMostlyFailedWarning:
    def test_no_failures(self):
        assert mostly_failed_warning([], 20) is None
        assert mostly_failed_warning([], 0) is None

    def test_half_or_fewer_is_tolerated(self):
        assert mostly_failed_warning(["A: x"] * 10, 20) is None

    def test_more_than_half_warns_with_first_reason_on_one_line(self):
        warning = mostly_failed_warning([f"Carol: {REASON}"] * 11, 20)
        assert warning.startswith("11 of 20 movies failed to load")
        assert "Carol: Timeout 30000ms exceeded" in warning
        assert "\n" not in warning and "logs" not in warning


class TestSesionesWarning:
    def _entry(self, n, direct=True):
        return {"title": f"M{n}", "sesiones_url": f"/sesiones/{n}",
                "direct": [{"time": "20:00"}] if direct else []}

    def test_pages_with_sessions_are_fine(self):
        entries = [self._entry(n) for n in range(4)]
        cache = {e["sesiones_url"]: {("2026-12-22", "20:00"): "u"} for e in entries}
        assert sesiones_warning(entries, cache) is None

    def test_empty_pages_despite_sessions_today_warn(self):
        entries = [self._entry(n) for n in range(4)]
        warning = sesiones_warning(entries, {e["sesiones_url"]: {} for e in entries})
        assert warning.startswith("4 of 4 movies failed to load")

    def test_movies_without_sessions_today_are_not_judged(self):
        entries = [self._entry(n, direct=False) for n in range(4)]
        assert sesiones_warning(entries, {}) is None


def test_unpack_scrape_result():
    assert run.unpack_scrape_result([1]) == ([1], [], None)
    assert run.unpack_scrape_result(([1], ["d"])) == ([1], ["d"], None)
    assert run.unpack_scrape_result(([1], ["d"], "w")) == ([1], ["d"], "w")


def test_incomplete_cinema_reaches_notification_and_health_report(monkeypatch, tmp_path):
    """The December 2026 ABC failure: rows for today only, no exception."""
    def rows(days):
        return [{"title": "Carol", "language": "es", "time": "20:00", "url": "#",
                 "date": (date.today() + timedelta(days=i)).isoformat()} for i in range(days)]

    for name in ("babel", "lys", "mn4", "dor", "ocine", "yelmo", "kinepolis",
                 "elsaler", "granturia"):
        monkeypatch.setattr(run, f"scrape_{name}", lambda: rows(7))
    lost = "48 of 48 movies failed to load"
    monkeypatch.setattr(run, "scrape_park", lambda: (rows(1), [], lost))
    monkeypatch.setattr(run, "enrich_movie", lambda title: None)
    monkeypatch.setattr(run, "DATA_FILE", tmp_path / "showtimes.json")
    monkeypatch.setattr(run, "HEALTH_FILE", tmp_path / "health.json")

    warnings, summary = run.run()

    assert warnings == [f"Data incomplete — abc_park: {lost}"]
    assert "abc_park: 1" in summary           # today's rows are still published
    cinemas = json.loads((tmp_path / "health.json").read_text())["cinemas"]
    today = date.today().isoformat()
    assert cinema_problem(cinemas["abc_park"], today) == lost
    assert cinema_problem(cinemas["abc_elsaler"], today) is None

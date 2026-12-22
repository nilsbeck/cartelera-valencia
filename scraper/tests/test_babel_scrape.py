"""
babel.scrape() end to end against fake HTTP responses (no network).
"""

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).parent.parent))

import babel

SESIONES_URL = "https://www.reservaentradas.com/sesiones/valencia/cinesbabel/carol/1/"
ENTRADA_URL  = "https://www.reservaentradas.com/entrada/valencia/cinesbabel/carol/99/?step=2"

_MONTH_ABBR = {number: abbr for abbr, number in babel._MONTHS.items()}


def _response(url: str, status: int, body: str) -> requests.Response:
    r = requests.Response()
    r.status_code = status
    r.reason = "Forbidden" if status == 403 else "OK"
    r.url = url
    r.encoding = "utf-8"
    r._content = body.encode("utf-8")
    return r


@pytest.fixture
def show_date() -> date:
    return date.today() + timedelta(days=1)


@pytest.fixture
def fake_site(monkeypatch, show_date):
    """Behaves like the CDN: a client claiming to be a browser gets the 403
    challenge page, anyone else gets the real page."""
    pages = {
        f"{babel.BASE_URL}/cartelera/": f"""
            <div class="pelicula-post">
              <h2>Carol</h2>
              <div>Idioma: Inglés</div>
              <div>Subtítulos: Español</div>
              <table class="tabla-sesiones"><tr>
                <td>Vie {show_date.day} {_MONTH_ABBR[show_date.month]}</td>
                <td><a href="{SESIONES_URL}">18:00</a></td>
              </tr></table>
            </div>""",
        SESIONES_URL: f"""
            <ul><li><a href="#1">Vi {show_date:%d / %m}</a></li></ul>
            <div id="1"><a href="{ENTRADA_URL}">18:00</a></div>""",
    }

    def fake_get(url, headers=None, **kwargs):
        sent = requests.Session().headers.copy()
        sent.update(headers or {})
        if "Mozilla" in sent["User-Agent"]:
            return _response(url, 403, "Checking your browser before accessing")
        return _response(url, 200, pages[url])

    monkeypatch.setattr(babel.requests, "get", fake_get)


def test_scrape_does_not_trip_the_browser_check(fake_site, show_date):
    assert babel.scrape() == [{
        "title":    "Carol",
        "language": "vose",
        "date":     show_date.isoformat(),
        "time":     "18:00",
        "url":      ENTRADA_URL,
    }]

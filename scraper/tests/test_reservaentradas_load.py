"""Retry/diagnostic behaviour of the reservaentradas cinema-page loader (lys, mn4)."""
import pytest

import lys
import mn4


class _Resp:
    status = 200


class FakePage:
    """Fails wait_for_selector for the first `fail_times` loads."""

    def __init__(self, fail_times):
        self.fail_times = fail_times
        self.gotos = 0
        self.waits = []
        self.url = "https://www.reservaentradas.com/cine/valencia/x"

    def goto(self, url, **kw):
        self.gotos += 1
        return _Resp()

    def wait_for_selector(self, sel, timeout):
        if self.gotos <= self.fail_times:
            raise TimeoutError("no movie rows")

    def wait_for_timeout(self, ms):
        self.waits.append(ms)

    def title(self):
        return "CINES X - ReservaEntradas"

    def inner_text(self, sel):
        return "Mantenimiento   temporal"


@pytest.mark.parametrize("mod", [lys, mn4])
def test_succeeds_first_try(mod):
    page = FakePage(fail_times=0)
    assert mod._load_cinema_page(page) == ""
    assert page.gotos == 1 and page.waits == []


@pytest.mark.parametrize("mod", [lys, mn4])
def test_retries_then_succeeds(mod):
    page = FakePage(fail_times=2)
    assert mod._load_cinema_page(page) == ""
    assert page.gotos == 3


@pytest.mark.parametrize("mod", [lys, mn4])
def test_reports_last_attempt_when_never_ready(mod):
    page = FakePage(fail_times=99)
    msg = mod._load_cinema_page(page)
    assert page.gotos == mod._LOAD_ATTEMPTS
    assert f"attempt {mod._LOAD_ATTEMPTS}" in msg
    assert "status=200" in msg
    assert "CINES X - ReservaEntradas" in msg
    assert "Mantenimiento temporal" in msg

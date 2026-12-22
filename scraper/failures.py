"""
Detect scrapers that "work" but lost most of their data.

Several scrapers load one page or API call per movie. When those fail they
skip the movie or keep only today's sessions, so the cinema still returns
rows and nothing looks wrong: ABC lost every session after today that way
from 18 to 22 December 2026. These helpers turn it into a warning that run.py
puts in the notification and in data/health.json.
"""


def mostly_failed_warning(failures: "list[str]", total: int) -> "str | None":
    """Warning text if more than half of `total` movies failed, else None.

    `failures` holds one "title: reason" string per failed movie. A few
    failures are normal (one slow page), so they don't warn.
    """
    if len(failures) * 2 <= total:
        return None
    first = (failures[0].splitlines() or [""])[0][:200]
    return (f"{len(failures)} of {total} movies failed to load, "
            f"so sessions are missing — first: {first}")


def sesiones_warning(entries: "list[dict]", session_cache: dict) -> "str | None":
    """mostly_failed_warning() for the reservaentradas scrapers (lys, mn4).

    Only movies with sessions today on the cinema page are judged: their
    /sesiones/ page must list at least those, so an empty one means it failed.
    For the others an empty page can be legitimate.
    """
    judged = [e for e in entries if e["direct"]]
    failures = [f"{e['title']}: no sessions on its /sesiones/ page"
                for e in judged if not session_cache.get(e["sesiones_url"])]
    return mostly_failed_warning(failures, len(judged))

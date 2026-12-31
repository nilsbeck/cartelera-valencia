#!/usr/bin/env python3
"""
Cartelera Valencia — main scraper orchestrator
Run: python scraper/run.py
Writes: data/showtimes.json, posters/<slug>.jpg
"""

import json
import os
import re
import subprocess
import sys
import time
import hashlib
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path

# ── Cinema scrapers (one per file)
from babel     import scrape as scrape_babel
from lys       import scrape as scrape_lys
from mn4       import scrape as scrape_mn4
from cinema_abc import scrape_park, scrape_elsaler, scrape_granturia
from cinestudio_dor import scrape as scrape_dor
from ocine     import scrape as scrape_ocine, _dates_until_next_thursday
from yelmo     import scrape as scrape_yelmo
from kinepolis import scrape as scrape_kinepolis
from tmdb              import enrich_movie

# ── Paths
ROOT        = Path(__file__).parent.parent
DATA_FILE   = ROOT / "data" / "showtimes.json"
HEALTH_FILE = ROOT / "data" / "health.json"
POSTERS_DIR = ROOT / "posters"
POSTERS_DIR.mkdir(parents=True, exist_ok=True)
(ROOT / "data").mkdir(parents=True, exist_ok=True)

# ── Language normalization
LANG_MAP = {
    # → VO  (original audio, no subtitles)
    "vo": "VO", "v.o.": "VO", "original": "VO",
    # → VOSE  (original audio + Spanish subtitles)
    "vose": "VOSE", "v.o.s.e.": "VOSE", "vos": "VOSE", "v.o.s.": "VOSE",
    # → ES
    "castellano": "ES", "español": "ES", "esp": "ES",
    "doblada": "ES", "doblado": "ES", "es": "ES",
    # → VAL
    "valencià": "VAL", "valenciano": "VAL", "val": "VAL",
    "en valencià": "VAL",
}

def normalize_lang(raw: str) -> str:
    cleaned = raw.strip().lower()
    if cleaned in LANG_MAP:
        return LANG_MAP[cleaned]
    # Substring fallback for verbose labels like "2D INGLÉS SUBTITULADO EN ESPAÑOL (VOSE)"
    if "vose" in cleaned or "v.o.s.e" in cleaned:
        return "VOSE"
    if "valencià" in cleaned or "valenciano" in cleaned:
        return "VAL"
    if "v.o." in cleaned or "original" in cleaned:
        return "VO"
    if "castellano" in cleaned or "español" in cleaned or "doblad" in cleaned:
        return "ES"
    return "ES"


def normalize_title_key(title: str) -> str:
    """Produce a dedup key from a movie title.

    Strips year annotations like (1986), normalizes separators, and lowercases
    so that 'TOP GUN (1986) - 40 ANIVERSARIO' and 'Top Gun 40 Aniversario'
    produce the same key while distinct films (e.g. 'Top Gun' vs
    'Top Gun: Maverick') remain separate.
    """
    t = title.strip().lower()
    t = re.sub(r"\(\d{4}\)", "", t)       # remove year: (1986)
    t = re.sub(r"[:\-·,|]+", " ", t)     # separators → space
    t = re.sub(r"\s+", " ", t).strip()
    return t


def slugify(text: str) -> str:
    text = text.lower()
    text = re.sub(r"[àáâã]", "a", text)
    text = re.sub(r"[èéêë]", "e", text)
    text = re.sub(r"[ìíîï]", "i", text)
    text = re.sub(r"[òóôõ]", "o", text)
    text = re.sub(r"[ùúûü]", "u", text)
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def download_poster(url: str, slug: str) -> "str | None":
    """Download poster image, return relative path or None."""
    dest = POSTERS_DIR / f"{slug}.jpg"
    if dest.exists():
        return f"posters/{slug}.jpg"
    try:
        r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        dest.write_bytes(r.content)
        print(f"  ✓ poster {slug}.jpg")
        return f"posters/{slug}.jpg"
    except Exception as e:
        print(f"  ✗ poster download failed for {slug}: {e}")
        return None


def load_existing() -> dict:
    """Load existing JSON to allow incremental TMDB enrichment."""
    if DATA_FILE.exists():
        with open(DATA_FILE) as f:
            return json.load(f)
    return {"movies": []}


def has_tmdb_data(movie: dict) -> bool:
    return bool(movie.get("poster") or movie.get("rating") or movie.get("trailer_youtube_id"))


def build_movie_index(existing: dict) -> dict:
    """Index existing movies by normalized title for dedup, merging duplicates."""
    index = {}
    for m in existing.get("movies", []):
        key = normalize_title_key(m["title"])
        if key in index:
            # Prefer the entry that has TMDB data
            if has_tmdb_data(m) and not has_tmdb_data(index[key]):
                showtimes = merge_showtimes(m.get("showtimes", []), index[key].get("showtimes", []))
                index[key] = dict(m)
                index[key]["showtimes"] = showtimes
            else:
                index[key]["showtimes"] = merge_showtimes(
                    index[key].get("showtimes", []), m.get("showtimes", [])
                )
        else:
            index[key] = m
    return index


def merge_showtimes(existing: list, new: list) -> list:
    """Merge showtime lists, removing exact duplicates."""
    seen = {(s["cinema"], s["language"], s["date"], s["time"]) for s in existing}
    result = list(existing)
    for s in new:
        key = (s["cinema"], s["language"], s["date"], s["time"])
        if key not in seen:
            result.append(s)
            seen.add(key)
    return result


def movies_only_at_failed_cinemas(movie_index: dict, scraped_keys, failed: "set[str]",
                                  today: "date | None" = None) -> list[dict]:
    """Known movies nobody listed this run, but that a failed cinema was showing.

    The final list is built from this run's rows, so a movie showing only at a
    cinema whose scraper failed would vanish from the site although we still
    know its upcoming sessions. Keep those sessions, and only those: the other
    cinemas answered and no longer list the movie.
    """
    today_iso = (today or date.today()).isoformat()
    kept = []
    for key, movie in movie_index.items():
        if key in scraped_keys:
            continue
        showtimes = [s for s in movie.get("showtimes", [])
                     if s["cinema"] in failed and s["date"] >= today_iso]
        if showtimes:
            kept.append({**movie, "showtimes": showtimes})
    return kept


def unpack_scrape_result(raw) -> "tuple[list[dict], list[str], str | None]":
    """Scrapers return rows, (rows, diags) or (rows, diags, warning)."""
    if not isinstance(raw, tuple):
        raw = (raw,)
    rows = raw[0]
    diags = raw[1] if len(raw) > 1 else []
    warning = raw[2] if len(raw) > 2 else None
    return rows, diags, warning


def run():
    print("── Cartelera Valencia Scraper ──")
    existing = load_existing()
    movie_index = build_movie_index(existing)

    # Scrapers that run individually in parallel
    solo_scrapers = [
        ("babel",     scrape_babel),
        ("lys",       scrape_lys),
        ("mn4",       scrape_mn4),
        ("dor",       scrape_dor),
        ("ocine",     scrape_ocine),
        ("yelmo",     scrape_yelmo),
        ("kinepolis", scrape_kinepolis),
    ]
    # ABC cinemas share cinesabc.com — run them sequentially as one pool task
    abc_scrapers = [
        ("abc_park",      scrape_park),
        ("abc_elsaler",   scrape_elsaler),
        ("abc_granturia", scrape_granturia),
    ]

    # Raw showtimes: list of dicts with title, language (raw), cinema, date, time, url
    all_raw = []
    scraper_errors = []
    # Diagnostic strings returned by scrapers that support it (e.g. kinepolis).
    # Keyed by cinema_id; included in warning mail when the cinema has 0 results.
    cinema_diags: dict[str, list[str]] = {}
    # Cinemas that returned rows but lost most of their movies (failures.py).
    cinema_warnings: dict[str, str] = {}

    def _run(cinema_id: str, scrape_fn) -> list[tuple]:
        print(f"[{cinema_id}] Scraping…")
        try:
            rows, diags, warning = unpack_scrape_result(scrape_fn())
            for r in rows:
                r["cinema"]   = cinema_id
                r["language"] = normalize_lang(r.get("language", ""))
            print(f"[{cinema_id}] → {len(rows)} showtimes")
            return [(cinema_id, rows, None, diags, warning)]
        except Exception as e:
            print(f"[{cinema_id}] ✗ Failed: {e}")
            return [(cinema_id, [], e, [], None)]

    def _run_abc() -> list[tuple]:
        results = []
        for cinema_id, scrape_fn in abc_scrapers:
            results.extend(_run(cinema_id, scrape_fn))
        return results

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_run, cid, fn) for cid, fn in solo_scrapers]
        futures.append(pool.submit(_run_abc))
        for future in as_completed(futures):
            for cinema_id, rows, error, diags, warning in future.result():
                if error:
                    scraper_errors.append((cinema_id, error))
                else:
                    all_raw.extend(rows)
                    if diags:
                        cinema_diags[cinema_id] = diags
                    if warning:
                        cinema_warnings[cinema_id] = warning

    if scraper_errors:
        for cid, err in scraper_errors:
            print(f"  ⚠ Scraper failed: {cid}: {err}")

    # Health report for the GitHub "Scraper health" workflow. Written before
    # the slow TMDB step so a later crash still leaves an up-to-date report.
    health = build_health_report(all_raw, scraper_errors, cinema_diags,
                                 code_sha=current_code_sha(),
                                 cinema_warnings=cinema_warnings)
    with open(HEALTH_FILE, "w", encoding="utf-8") as f:
        json.dump(health, f, ensure_ascii=False, indent=2)
        f.write("\n")

    warnings = [f"Scraper failed — {cid}: {err}" for cid, err in scraper_errors]
    warnings += [f"Data incomplete — {cid}: {w}" for cid, w in sorted(cinema_warnings.items())]
    for w in validate_per_cinema_per_day(all_raw, scraper_errors):
        cinema = w.split(" ")[0]
        if cinema in cinema_diags:
            w = w + "\n    " + "\n    ".join(cinema_diags[cinema])
        warnings.append(w)

    # Group by normalized title; preserve casing of first occurrence
    by_title: dict[str, list] = {}
    title_canonical: dict[str, str] = {}
    for row in all_raw:
        t = row["title"].strip()
        key = normalize_title_key(t)
        if key not in title_canonical:
            title_canonical[key] = t
        by_title.setdefault(key, []).append(row)

    # Build final movie list
    final_movies = []
    for title_key, rows in by_title.items():
        canonical = title_canonical[title_key]
        existing_movie = movie_index.get(title_key)

        showtimes = [
            {
                "cinema":   r["cinema"],
                "language": r["language"],
                "date":     r["date"],
                "time":     r["time"],
                "url":      r.get("url", "#"),
            }
            for r in rows
        ]

        if existing_movie and has_tmdb_data(existing_movie):
            # Merge new showtimes into existing
            movie = dict(existing_movie)
            movie["showtimes"] = merge_showtimes(
                existing_movie.get("showtimes", []), showtimes
            )
        else:
            # New movie or existing without TMDB data — enrich via TMDB
            print(f"\n[TMDB] Looking up: {canonical}")
            tmdb = enrich_movie(canonical)
            slug = slugify(canonical)

            poster_path = existing_movie.get("poster") if existing_movie else None
            if tmdb and tmdb.get("poster_url") and not poster_path:
                poster_path = download_poster(tmdb["poster_url"], slug)
                time.sleep(0.3)  # be polite to TMDB

            movie = {
                "id":              tmdb["id"] if tmdb else (existing_movie["id"] if existing_movie else f"local-{slug}"),
                "title":           canonical,
                "title_local":     tmdb.get("title_local", canonical) if tmdb else canonical,
                "poster":          poster_path,
                "rating":          tmdb.get("rating")  if tmdb else None,
                "duration":        tmdb.get("duration") if tmdb else None,
                "genres":          tmdb.get("genres", []) if tmdb else [],
                "trailer_youtube_id": tmdb.get("trailer_youtube_id") if tmdb else None,
                "showtimes":       merge_showtimes(existing_movie.get("showtimes", []), showtimes) if existing_movie else showtimes,
            }

        final_movies.append(movie)

    final_movies.extend(movies_only_at_failed_cinemas(
        movie_index, by_title, {cid for cid, _ in scraper_errors}))

    # Sort by rating desc, unrated last
    final_movies.sort(
        key=lambda m: m.get("rating") or 0,
        reverse=True
    )

    output = {
        "updated_at": date.today().isoformat() + "T07:00:00Z",
        "movies":     final_movies,
    }

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    total_st = sum(len(m["showtimes"]) for m in final_movies)
    print(f"\n✓ {len(final_movies)} movies, {total_st} showtimes → {DATA_FILE}")

    # Build the summary the notifier sends out. Kept here (not in main)
    # so the per-cinema counts come from the same all_raw that drove the
    # validation logic — no risk of the body lying about coverage.
    cinema_counts: dict[str, int] = {}
    for row in all_raw:
        cinema_counts[row["cinema"]] = cinema_counts.get(row["cinema"], 0) + 1

    summary_lines = [
        f"Movies:    {len(final_movies)}",
        f"Showtimes: {total_st}",
        "",
        "Per cinema:",
    ]
    for cid in sorted(cinema_counts):
        summary_lines.append(f"  • {cid}: {cinema_counts[cid]}")
    summary = "\n".join(summary_lines)

    return warnings, summary


def expected_dates_by_cinema(today: "date | None" = None) -> dict[str, set[str]]:
    """ISO dates each cinema is expected to have showtimes for.

    Shared by validate_per_cinema_per_day (warnings) and
    build_health_report (data/health.json for the GitHub health check).
    """
    today = today or date.today()
    std_dates = {(today + timedelta(days=i)).isoformat() for i in range(7)}
    # Lys and MN4 multi-day data comes from reservaentradas.com /sesiones/
    # pages, which drop past sessions during the day. By late afternoon today
    # may legitimately be absent, so only require the next 6 days.
    future_only = std_dates - {today.isoformat()}

    # Ocine runs on a Friday→Thursday cycle; its window may be shorter than 7 days.
    ocine_dates = set(_dates_until_next_thursday(today))

    return {
        "babel":         std_dates,
        "lys":           future_only,
        "mn4":           future_only,
        "abc_park":      std_dates,
        "abc_elsaler":   std_dates,
        "abc_granturia": std_dates,
        "dor":           std_dates,
        "ocine":         ocine_dates,
        "yelmo":         std_dates,
        "kinepolis":     std_dates,
    }


def validate_per_cinema_per_day(
    all_raw: list[dict],
    scraper_errors: "list[tuple] | None" = None,
) -> list[str]:
    """Return warning strings for any cinema missing showtimes on an expected day.

    Cinemas that already appear in scraper_errors are skipped — the error
    entry there carries the actual failure reason and re-reporting them here
    would produce redundant, less informative warnings.
    """
    expected = expected_dates_by_cinema()
    already_reported = {cid for cid, _ in (scraper_errors or [])}
    covered_cinemas: set[str] = {row["cinema"] for row in all_raw}

    warnings = []
    for cinema in sorted(expected):
        if cinema in already_reported:
            continue  # error already surfaced with full details in scraper_errors
        if cinema not in covered_cinemas:
            warnings.append(f"{cinema} has no show dates at all")

    return warnings



def build_health_report(
    all_raw: list[dict],
    scraper_errors: "list[tuple] | None" = None,
    cinema_diags: "dict[str, list[str]] | None" = None,
    today: "date | None" = None,
    code_sha: "str | None" = None,
    cinema_warnings: "dict[str, str] | None" = None,
) -> dict:
    """Per-cinema result of THIS run, written to data/health.json.

    The Docker job commits it alongside showtimes.json, so the GitHub
    "Scraper health" workflow (scraper/healthcheck.py) can judge each
    scraper by what it returned from the home IP — GitHub runners are
    blocked by some cinema sites.

    "days" counts showtimes for today and the next six days, whatever the
    cinema's expected window; "expected_days"/"covered_days"/"missing_days"
    use the per-cinema windows from expected_dates_by_cinema(). "code_sha"
    is the commit the scrapers ran from, so the workflow can tell whether
    scraper code changed after the report was written. "warning" is set when
    the scraper returned rows but most of its movies failed (failures.py).
    """
    from datetime import datetime, timezone

    today = today or date.today()
    window = [(today + timedelta(days=i)).isoformat() for i in range(7)]
    errors = {cid: str(err) for cid, err in (scraper_errors or [])}
    diags = cinema_diags or {}
    rows_by_cinema: dict[str, list[dict]] = {}
    for row in all_raw:
        rows_by_cinema.setdefault(row["cinema"], []).append(row)

    cinemas = {}
    for cid, expected in sorted(expected_dates_by_cinema(today).items()):
        rows = rows_by_cinema.get(cid, [])
        per_day: dict[str, int] = {}
        for r in rows:
            per_day[r["date"]] = per_day.get(r["date"], 0) + 1
        covered = set(per_day) & expected
        cinemas[cid] = {
            "rows":          len(rows),
            "days":          {d: per_day.get(d, 0) for d in window},
            "expected_days": len(expected),
            "covered_days":  len(covered),
            "missing_days":  sorted(expected - covered),
            "error":         errors.get(cid),
            "warning":       (cinema_warnings or {}).get(cid),
            "diagnostics":   list(diags.get(cid, []))[:10],
        }
    return {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "date":         today.isoformat(),
        "code_sha":     code_sha,
        "cinemas":      cinemas,
    }


def current_code_sha() -> "str | None":
    """Commit of the checkout running this scrape (the Docker job runs a
    fresh clone of main), or None outside a git checkout."""
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = out.stdout.strip()
    return sha if out.returncode == 0 and len(sha) == 40 else None


if __name__ == "__main__":
    import traceback
    from notify import notify

    # Exit codes:
    #   0 = clean run, no warnings.
    #   1 = scrape produced warnings (a cinema returned 0 sessions for a day,
    #       one scraper raised, etc.) — data on disk is still valid and
    #       should be committed.
    #   2 = fatal: run() itself raised. Don't commit, the dataset may be
    #       partial or absent.
    try:
        warnings, summary = run()
    except Exception as exc:
        notify(
            title="Cartelera Valencia: ✗ FATAL",
            body=f"{exc}\n\n{traceback.format_exc()}",
            warning=True,
        )
        print(f"\n✗ FATAL: {exc}", file=sys.stderr)
        sys.exit(2)
    if warnings:
        body = summary + "\n\nWarnings:\n" + "\n".join(f"  • {w}" for w in warnings)
        notify(
            title=f"Cartelera Valencia: ⚠ {len(warnings)} warning(s)",
            body=body,
            warning=True,
        )
        print("\n⚠ Completed with warnings:", file=sys.stderr)
        for w in warnings:
            print(f"  {w}", file=sys.stderr)
        sys.exit(1)

    notify(
        title="Cartelera Valencia: ✓ clean run",
        body=summary,
        warning=False,
    )

#!/usr/bin/env python3
"""Refresh the profile art in assets/ from live GitHub numbers and Cairo time.

Regenerates exactly two files:

  assets/pixel-room.svg   the wall clock, the window (day or night) and the cat
  assets/pixel-hud.svg    contributions / repositories / stars / followers
  assets/pixel-about.svg  the followers and repositories on the About line
  assets/pixel-log.svg    the activity panel: totals, streaks and the year grid

The drawings stay the source of truth: the room is read from disk and only the
parts that move are rewritten, so the pixel art itself is never touched. The
stats bar is redrawn from the same glyph table and column positions it already
uses.

Standard library only, so it runs on any runner and on a plain Python 3:

    python3 scripts/render_profile.py                 # update assets/ in place
    python3 scripts/render_profile.py --dry-run       # print the numbers only
    python3 scripts/render_profile.py --now 2026-12-31T14:20:00  # force a moment
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

LOGIN = "MohameddTamerr"
CAIRO = ZoneInfo("Africa/Cairo")
ASSETS = Path(__file__).resolve().parent.parent / "assets"
ROOM = ASSETS / "pixel-room.svg"
HUD = ASSETS / "pixel-hud.svg"
ABOUT = ASSETS / "pixel-about.svg"
LOG = ASSETS / "pixel-log.svg"

# Day is real daylight in Cairo: the cat is up and the window shows the sun
# from sunrise to sunset, and sleeps the rest of the night.
CAIRO_LAT = 30.0444
CAIRO_LON = 31.2357

NIGHT_SKY = "#0b1b3a"
DAY_SKY = "#3f7fbd"
NIGHT_CLOUD = "#22355a"
DAY_CLOUD = "#c3d4ea"


# --------------------------------------------------------------------------
# when the sun is up in Cairo
# --------------------------------------------------------------------------

def sun_times(day: date) -> tuple[datetime, datetime]:
    """Sunrise and sunset in Cairo for one local date (NOAA/suncalc maths)."""
    n = day.toordinal() - date(2000, 1, 1).toordinal() + 0.0008
    mean_noon = n - CAIRO_LON / 360.0
    mean_anomaly = (357.5291 + 0.98560028 * mean_noon) % 360
    centre = (
        1.9148 * math.sin(math.radians(mean_anomaly))
        + 0.02 * math.sin(math.radians(2 * mean_anomaly))
        + 0.0003 * math.sin(math.radians(3 * mean_anomaly))
    )
    ecliptic_lon = (mean_anomaly + centre + 180 + 102.9372) % 360
    transit = (
        2451545.0
        + mean_noon
        + 0.0053 * math.sin(math.radians(mean_anomaly))
        - 0.0069 * math.sin(math.radians(2 * ecliptic_lon))
    )
    sin_decl = math.sin(math.radians(ecliptic_lon)) * math.sin(math.radians(23.4397))
    decl = math.asin(sin_decl)
    cos_omega = (
        math.sin(math.radians(-0.833))
        - math.sin(math.radians(CAIRO_LAT)) * sin_decl
    ) / (math.cos(math.radians(CAIRO_LAT)) * math.cos(decl))
    cos_omega = max(-1.0, min(1.0, cos_omega))
    omega = math.degrees(math.acos(cos_omega))
    return (
        _julian_to_cairo(transit - omega / 360.0),
        _julian_to_cairo(transit + omega / 360.0),
    )


def _julian_to_cairo(julian: float) -> datetime:
    return datetime.fromtimestamp((julian - 2440587.5) * 86400, timezone.utc).astimezone(CAIRO)


def is_daytime(now: datetime) -> bool:
    if now.tzinfo is None:
        now = now.replace(tzinfo=CAIRO)
    sunrise, sunset = sun_times(now.date())
    return sunrise <= now <= sunset


# --------------------------------------------------------------------------
# live numbers
# --------------------------------------------------------------------------

def _get(url: str, token: str | None, data: bytes | None = None) -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{LOGIN}-profile-art",
    }
    if token:
        headers["Authorization"] = f"bearer {token}"
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def _contributions_graphql(token: str) -> int:
    query = (
        "query($login:String!){user(login:$login){"
        "contributionsCollection{contributionCalendar{totalContributions}}}}"
    )
    body = json.dumps({"query": query, "variables": {"login": LOGIN}}).encode()
    out = _get("https://api.github.com/graphql", token, body)
    if out.get("errors"):
        raise RuntimeError(f"GraphQL error: {out['errors']}")
    return int(out["data"]["user"]["contributionsCollection"]["contributionCalendar"]["totalContributions"])


DAY_RE = re.compile(r'<td[^>]*data-date="(\d{4}-\d{2}-\d{2})"[^>]*data-level="(\d)"')
DAY_ID_RE = re.compile(r'<td[^>]*data-date="([\d-]+)"[^>]*id="([^"]+)"')
TIP_RE = re.compile(r'<tool-tip[^>]*for="([^"]+)"[^>]*>([^<]*)</tool-tip>')


def fetch_calendar() -> list[dict]:
    """Every day of the public contribution calendar: date, level and count."""
    req = urllib.request.Request(
        f"https://github.com/users/{LOGIN}/contributions",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        html = r.read().decode("utf-8", "replace")

    date_of_id = {m.group(2): m.group(1) for m in DAY_ID_RE.finditer(html)}
    count_of_id = {}
    for m in TIP_RE.finditer(html):
        hit = re.match(r"\s*([\d,]+)\s+contribution", m.group(2))
        if hit:
            count_of_id[m.group(1)] = int(hit.group(1).replace(",", ""))

    days = {}
    for m in DAY_RE.finditer(html):
        days[m.group(1)] = {"date": m.group(1), "level": int(m.group(2))}
    if not days:
        raise RuntimeError("contribution page had no day cells; refusing to write made-up numbers")
    for day_id, date in date_of_id.items():
        if date in days:
            days[date]["count"] = count_of_id.get(day_id, 0)
    for day in days.values():
        day.setdefault("count", 0)
    return sorted(days.values(), key=lambda d: d["date"])


def streaks(days: list[dict]) -> tuple[int, int]:
    """Longest run of days with a contribution, and the run ending today."""
    longest = run = 0
    for day in days:
        run = run + 1 if day["count"] else 0
        longest = max(longest, run)
    current = 0
    for day in reversed(days):
        if not day["count"]:
            break
        current += 1
    return longest, current


def fetch_stats(token: str | None) -> dict:
    user = _get(f"https://api.github.com/users/{LOGIN}", token)
    stars = 0
    page = 1
    while True:
        repos = _get(
            f"https://api.github.com/users/{LOGIN}/repos?per_page=100&page={page}&type=owner",
            token,
        )
        if not repos:
            break
        stars += sum(int(r.get("stargazers_count") or 0) for r in repos)
        if len(repos) < 100:
            break
        page += 1

    days = fetch_calendar()
    contributions = sum(d["count"] for d in days)
    if token:
        try:
            api_total = _contributions_graphql(token)
            if api_total != contributions:
                print(
                    f"note: API total {api_total} vs calendar total {contributions}; using the calendar",
                    file=sys.stderr,
                )
        except Exception as exc:  # noqa: BLE001 - the calendar already gave us the number
            print(f"GraphQL contributions failed ({exc}); using the calendar", file=sys.stderr)

    return {
        "contributions": contributions,
        "repositories": int(user["public_repos"]),
        "stars": stars,
        "followers": int(user["followers"]),
        "days": days,
    }


# --------------------------------------------------------------------------
# the stats bar: same 5x7 pixel digits, same columns, same labels
# --------------------------------------------------------------------------

CELL = 4          # one pixel of the font
ADVANCE = 24      # 20px glyph + 4px gap
TOP = 20.0        # y of the first pixel row
COLUMNS = (26.0, 237.5, 449.0, 660.5)
LABELS = ("CONTRIBUTIONS", "REPOSITORIES", "STARS", "FOLLOWERS")

GLYPHS = {
    "0": (".###.", "#...#", "#..##", "#.#.#", "##..#", "#...#", ".###."),
    "1": ("..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "2": (".###.", "#...#", "....#", "...#.", "..#..", ".#...", "#####"),
    "3": ("#####", "...#.", "..#..", "...#.", "....#", "#...#", ".###."),
    "4": ("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."),
    "5": ("#####", "#....", "####.", "....#", "....#", "#...#", ".###."),
    "6": ("..##.", ".#...", "#....", "####.", "#...#", "#...#", ".###."),
    "7": ("#####", "....#", "...#.", "..#..", "..#..", ".#...", ".#..."),
    "8": (".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": (".###.", "#...#", "#...#", ".####", "....#", "...#.", ".##.."),
}

LABEL_ATTRS = (
    'font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, \'DejaVu Sans Mono\', monospace" '
    'font-size="9.50" fill="#6f7d95" font-weight="700" letter-spacing="1.50" xml:space="preserve"'
)


def digit_rects(value: int, x0: float, top: float, cell: int, advance: int, height: str) -> str:
    """The pixel digits of a number, horizontal runs merged exactly like the art."""
    parts = []
    for i, ch in enumerate(str(value)):
        gx = x0 + i * advance
        for row, line in enumerate(GLYPHS[ch]):
            gy = top + row * cell
            run_start = None
            for col in range(len(line) + 1):
                on = col < len(line) and line[col] == "#"
                if on and run_start is None:
                    run_start = col
                elif not on and run_start is not None:
                    parts.append(
                        f'<rect x="{gx + run_start * cell:.1f}" y="{gy:.1f}" '
                        f'width="{(col - run_start) * cell:.1f}" height="{height}"/>'
                    )
                    run_start = None
    return "".join(parts)


def digits_group(value: int, x0: float) -> str:
    """One <g> of pixel digits for the stats bar."""
    return '<g fill="#e8eefc">' + digit_rects(value, x0, TOP, CELL, ADVANCE, "4") + "</g>"


def render_hud(stats: dict) -> str:
    values = (stats["contributions"], stats["repositories"], stats["stars"], stats["followers"])
    spoken = (
        f"Stats: {values[0]} contributions, {values[1]} repositories, "
        f"{values[2]} stars, {values[3]} followers"
    )
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="846" height="92" viewBox="0 0 846 92" '
        f'role="img" aria-label="{spoken}">',
        f"<title>{spoken}</title>",
        '<rect x="0.00" y="0.00" width="846.00" height="92.00" fill="#0b0f16"/>',
    ]
    for value, x, label in zip(values, COLUMNS, LABELS):
        lines.append(digits_group(value, x))
        lines.append(f'<text x="{x:.1f}" y="62.0" {LABEL_ATTRS}>{label}</text>')
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# the About line under the name
# --------------------------------------------------------------------------

ABOUT_LINE_RE = re.compile(
    r'(<text x="20\.0" y="134\.0"[^>]*>)([^<]*)(</text>)'
)


def patch_about(text: str, stats: dict) -> str:
    followers = stats["followers"]
    repos = stats["repositories"]
    line = (
        f"Cairo, Egypt  |  @mohameddtamerr  ·  {followers} "
        f"{'follower' if followers == 1 else 'followers'}  ·  {repos} "
        f"{'repository' if repos == 1 else 'repositories'}"
    )
    new, n = ABOUT_LINE_RE.subn(lambda m: m.group(1) + line + m.group(3), text)
    if n == 0:
        raise SystemExit("pixel-about.svg: could not find the About line; the art changed, refusing to guess")
    return new


# --------------------------------------------------------------------------
# the activity panel: totals, streaks and the year grid
# --------------------------------------------------------------------------

LOG_CELL = 2
LOG_ADVANCE = 12
LOG_X = 582.0
LOG_TOPS = (48.0, 78.0, 108.0)          # this year, longest streak, current streak
GRID_X, GRID_Y, GRID_STEP, GRID_SIZE = 22.0, 52.0, 6.7, 5
LEVEL_FILL = {
    0: "#141b28",
    1: "#1f4a33",
    2: "#2b7a4b",
    3: "#41b06a",
    4: "#5ee08a",
}
NUMBER_GROUP_RE = re.compile(r'<g fill="#5ee08a">((?:<rect[^>]*/>)*)</g>')
GRID_CELL_RE = re.compile(
    r'<rect x="[\d.]+" y="[\d.]+" width="5" height="5" fill="#[0-9a-fA-F]{6}"/>\n?'
)


def render_log(text: str, stats: dict) -> str:
    total = stats["contributions"]
    longest, current = streaks(stats["days"])
    spoken = f"Contribution activity: {total} contributions this year, longest streak {longest} days"

    text = re.sub(r'(<svg[^>]*aria-label=")[^"]*(")', lambda m: m.group(1) + spoken + m.group(2), text, count=1)
    text = re.sub(r"(<title>)[^<]*(</title>)", lambda m: m.group(1) + spoken + m.group(2), text, count=1)

    values = {LOG_TOPS[0]: total, LOG_TOPS[1]: longest, LOG_TOPS[2]: current}

    def swap_number(m):
        body = m.group(1)
        ys = [float(y) for y in re.findall(r'<rect x="[\d.]+" y="([\d.]+)"', body)]
        if not ys:
            return m.group(0)
        top = min(ys)
        if top not in values:
            return m.group(0)
        value = values[top]
        # keep the number clear of the unit word to its right: a three-digit
        # total would otherwise run into "contributions"
        right_limit = 604.0 if top == LOG_TOPS[0] else 600.0
        width = len(str(value)) * LOG_ADVANCE - 2
        x0 = min(LOG_X, right_limit - width)
        return '<g fill="#5ee08a">' + digit_rects(value, x0, top, LOG_CELL, LOG_ADVANCE, "2") + "</g>"

    text, numbers = NUMBER_GROUP_RE.subn(swap_number, text)
    if numbers < 3:
        raise SystemExit("pixel-log.svg: could not find the three numbers; refusing to guess")

    grid = build_grid(stats["days"])
    seen = {"done": False}

    def swap_grid(m):
        if seen["done"]:
            return ""
        seen["done"] = True
        return grid

    text, cells = GRID_CELL_RE.subn(swap_grid, text)
    if not seen["done"] or cells < 300:
        raise SystemExit("pixel-log.svg: could not find the year grid; refusing to guess")
    return text


def build_grid(days: list[dict]) -> str:
    """The 53-week grid, Sunday on the top row, the same cells in the same four colours."""
    first = date.fromisoformat(days[0]["date"])
    week_start = first - timedelta(days=(first.weekday() + 1) % 7)
    out = []
    for day in days:
        d = date.fromisoformat(day["date"])
        col = (d - week_start).days // 7
        row = (d.weekday() + 1) % 7
        x = GRID_X + col * GRID_STEP
        y = GRID_Y + row * GRID_STEP
        fill = LEVEL_FILL.get(day["level"], LEVEL_FILL[0])
        out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="5" height="5" fill="{fill}"/>\n')
    return "".join(out)


# --------------------------------------------------------------------------
# the room: clock hands, window, cat
# --------------------------------------------------------------------------

SKY_RE = re.compile(
    r'<rect x="48\.00" y="56\.00" width="200\.00" height="180\.00" fill="[^"]*"/>'
)
MOON = '<path d="M 214 84 a 15 15 0 1 0 0 30 a 11 11 0 1 1 0 -30 Z" fill="#eef3fb" opacity="0.95"/>'
SUN = '<circle cx="214" cy="99" r="15" fill="#ffe9a8" opacity="0.95"/>'
SKY_OBJECT_RE = re.compile(
    r'(<path d="M 214 84 a 15 15[^\n]*?/>|<circle cx="214" cy="99"[^\n]*?/>)'
)
# Twinkling stars and the cat's zzz are hidden in the day by flattening their
# own animation to zero, so the drawing itself is never deleted.
TWINKLE_RE = re.compile(r'<g opacity="[^"]*"><animate attributeName="opacity" values="[^"]*" dur="4\.2s"')
ZZZ_RE = re.compile(r'<g opacity="[^"]*"><animate attributeName="opacity" values="[^"]*" dur="3\.9s"')
ORIGINAL_CLOCK_RE = re.compile(
    r'<g><line x1="722" y1="82"[^\n]*</g>\n'
    r'<line x1="722" y1="82"[^\n]*\n'
    r'<circle cx="722" cy="82" r="2\.5" fill="#1d2331"/>'
)
CLOCK_RE = re.compile(
    r'<line x1="722\.0" y1="82\.0"[^\n]*\n'
    r'<line x1="722\.0" y1="82\.0"[^\n]*\n'
    r'<circle cx="722" cy="82" r="2\.5" fill="#1d2331"/>'
)
EYE_BLOCK_RE = re.compile(
    r'<rect x="704\.00" y="316\.00" width="4\.00" height="4\.00" fill="#1d2331"/>'
    r'(<rect x="705\.00" y="317\.00" width="2\.00" height="2\.00" fill="#e8eefc"/>)?'
    r'\n'
    r'<rect x="717\.00" y="316\.00" width="4\.00" height="4\.00" fill="#1d2331"/>'
    r'(<rect x="718\.00" y="317\.00" width="2\.00" height="2\.00" fill="#e8eefc"/>)?'
)
ASLEEP_EYES = (
    '<rect x="704.00" y="316.00" width="4.00" height="4.00" fill="#1d2331"/>\n'
    '<rect x="717.00" y="316.00" width="4.00" height="4.00" fill="#1d2331"/>'
)
AWAKE_EYES = (
    '<rect x="704.00" y="316.00" width="4.00" height="4.00" fill="#1d2331"/>'
    '<rect x="705.00" y="317.00" width="2.00" height="2.00" fill="#e8eefc"/>\n'
    '<rect x="717.00" y="316.00" width="4.00" height="4.00" fill="#1d2331"/>'
    '<rect x="718.00" y="317.00" width="2.00" height="2.00" fill="#e8eefc"/>'
)


def clock_hands(now: datetime) -> str:
    """The two hands, set to the real Cairo time of this run."""
    minute_angle = now.minute * 6 + now.second * 0.1
    hour_angle = (now.hour % 12) * 30 + now.minute * 0.5
    mx = 722 + 15 * math.sin(math.radians(minute_angle))
    my = 82 - 15 * math.cos(math.radians(minute_angle))
    hx = 722 + 12.8 * math.sin(math.radians(hour_angle))
    hy = 82 - 12.8 * math.cos(math.radians(hour_angle))
    return (
        f'<line x1="722.0" y1="82.0" x2="{mx:.1f}" y2="{my:.1f}" stroke="#1d2331" stroke-width="4"/>\n'
        f'<line x1="722.0" y1="82.0" x2="{hx:.1f}" y2="{hy:.1f}" stroke="#1d2331" stroke-width="4"/>\n'
        '<circle cx="722" cy="82" r="2.5" fill="#1d2331"/>'
    )


def patch_room(text: str, now: datetime, is_day: bool) -> str:
    def once(pattern, repl, label):
        nonlocal text
        new, n = pattern.subn(repl, text)
        if n == 0:
            raise SystemExit(
                f"pixel-room.svg: could not find {label}; the art changed, refusing to guess"
            )
        text = new
        return n

    once(
        SKY_RE,
        f'<rect x="48.00" y="56.00" width="200.00" height="180.00" fill="{DAY_SKY if is_day else NIGHT_SKY}"/>',
        "the window glass",
    )
    once(SKY_OBJECT_RE, SUN if is_day else MOON, "the moon")

    if CLOCK_RE.search(text) is None:
        once(ORIGINAL_CLOCK_RE, lambda m: clock_hands(now), "the clock hands")
    else:
        once(CLOCK_RE, lambda m: clock_hands(now), "the clock hands")

    once(TWINKLE_RE, lambda m: _twinkle(m.group(0), is_day), "the stars")
    once(ZZZ_RE, lambda m: _zzz(m.group(0), is_day), "the cat's zzz")
    if is_day:
        if NIGHT_CLOUD not in text and DAY_CLOUD not in text:
            raise SystemExit("pixel-room.svg: the cloud moved; refusing to guess")
        text = text.replace(NIGHT_CLOUD, DAY_CLOUD)
    else:
        if NIGHT_CLOUD not in text and DAY_CLOUD not in text:
            raise SystemExit("pixel-room.svg: the cloud moved; refusing to guess")
        text = text.replace(DAY_CLOUD, NIGHT_CLOUD)
    once(EYE_BLOCK_RE, AWAKE_EYES if is_day else ASLEEP_EYES, "the cat's eyes")
    return text


def _twinkle(tag: str, is_day: bool) -> str:
    if is_day:
        return '<g opacity="0"><animate attributeName="opacity" values="0;0;0" dur="4.2s"'
    return '<g opacity="0.5"><animate attributeName="opacity" values="0.25;1;0.25" dur="4.2s"'


def _zzz(tag: str, is_day: bool) -> str:
    if is_day:
        return '<g opacity="0"><animate attributeName="opacity" values="0;0;0" dur="3.9s"'
    return '<g opacity="0.2"><animate attributeName="opacity" values="0.1;0.85;0.1" dur="3.9s"'


# --------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--now", help="force a local Cairo moment, ISO like 2026-12-31T14:20:00")
    ap.add_argument("--dry-run", action="store_true", help="print the numbers, write nothing")
    ap.add_argument("--stats-file", help="read the numbers from a JSON file instead of GitHub")
    args = ap.parse_args()

    if args.now:
        now = datetime.fromisoformat(args.now)
        now = now.replace(tzinfo=CAIRO) if now.tzinfo is None else now.astimezone(CAIRO)
    else:
        now = datetime.now(CAIRO)

    if args.stats_file:
        stats = json.loads(Path(args.stats_file).read_text())
    else:
        stats = fetch_stats(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"))

    is_day = is_daytime(now)
    print(
        f"Cairo {now:%Y-%m-%d %H:%M} ({'day' if is_day else 'night'})  "
        f"contributions={stats['contributions']} repositories={stats['repositories']} "
        f"stars={stats['stars']} followers={stats['followers']}"
    )
    if args.dry_run:
        return 0

    room_text = patch_room(ROOM.read_text(encoding="utf-8"), now, is_day)
    ROOM.write_text(room_text, encoding="utf-8")
    HUD.write_text(render_hud(stats), encoding="utf-8")
    ABOUT.write_text(patch_about(ABOUT.read_text(encoding="utf-8"), stats), encoding="utf-8")
    LOG.write_text(render_log(LOG.read_text(encoding="utf-8"), stats), encoding="utf-8")
    print(f"wrote {ROOM.name}, {HUD.name}, {ABOUT.name} and {LOG.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

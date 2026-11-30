"""
dune-watch — tells you when tickets appear on BookMyShow.

Every run does four things, in this order:

  1. ASK      BookMyShow which shows exist            ask(), collect()
  2. FILTER   keep only the shows your rules want      pick_rule()
  3. COMPARE  with what we saw last time               compare()
  4. TELL     report what is new                       tell()

What to watch lives in config.toml. This file never needs editing for that.
"""

import json
import os
import re
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).parent
CONFIG = tomllib.loads((HERE / "config.toml").read_text(encoding="utf-8"))
STATE_FILE = HERE / "state.json"  # our memory between runs
MENU_FILE = HERE / "MENU.md"      # everything BookMyShow offers right now

SITE = "https://in.bookmyshow.com"
API = SITE + "/api/movies-data/v4/showtimes-by-event/primary-dynamic"
# BookMyShow's own details for a city: (region code, latitude, longitude, geohash)
CITIES = {"hyderabad": ("HYD", "17.385", "78.487", "tep")}
# BookMyShow describes how full a show is with a number. These are the meanings.
STATUS = {"0": "sold out", "1": "almost full", "2": "filling fast", "3": "available"}
INDIA_TIME = timezone(timedelta(hours=5, minutes=30))
# Seconds to wait between questions. Asking once a second made BookMyShow reply
# "429 Too Many Requests" on the 21st question, so it seems to allow about
# 20 a minute. Four seconds apart keeps us comfortably under that.
PAUSE = 4
# Questions BookMyShow would not answer this run. They get asked again next run.
SKIPPED = []


# ══════════════════════════════════════════════════════════════
# 1. ASK
# ══════════════════════════════════════════════════════════════

def ask(event_code, date):
    """One question to BookMyShow: which shows does this film have on this date?

    event_code is the film+format code (ET…), date looks like 20261219.
    Returns None if BookMyShow will not answer; the caller then skips that piece.
    """
    if SKIPPED:
        # BookMyShow already refused us once this run. Stop bothering it until next run.
        SKIPPED.append((event_code, date))
        return None
    city = CONFIG["city"]
    region, lat, lon, geohash = CITIES[city]
    question = urllib.parse.urlencode({
        "eventCode": event_code, "dateCode": date, "regionCode": region,
        "isDesktop": "true", "xLocationShared": "false",
        "memberId": "", "lsId": "", "subCode": "", "lat": lat, "lon": lon,
    })
    # The same details BookMyShow's own web page sends along with this question.
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": f"{SITE}/movies/{city}/buytickets/{event_code}/",
        "sec-ch-ua": '"Chromium";v="145", "Not:A-Brand";v="99"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"macOS"',
        "x-app-code": "WEB",
        "x-region-code": region,
        "x-region-slug": city,
        "x-geohash": geohash,
        "x-latitude": lat,
        "x-longitude": lon,
        "x-location-selection": "manual",
        "x-lsid": "",
    }
    request = urllib.request.Request(f"{API}?{question}", headers=headers)
    for attempt in (1, 2, 3):
        wait = 10
        try:
            with urllib.request.urlopen(request, timeout=25) as reply:
                answer = json.load(reply)["data"]
            print(f"  asked {event_code} for {date}", flush=True)
            time.sleep(PAUSE)
            return answer
        except urllib.error.HTTPError as problem:
            print(f"  attempt {attempt} failed for {event_code} on {date}: {problem}", flush=True)
            if problem.code == 429:
                # "Too many requests." Wait as long as BookMyShow asks, or a minute.
                asked_for = problem.headers.get("Retry-After", "")
                wait = min(int(asked_for), 120) if asked_for.isdigit() else 60
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as problem:
            print(f"  attempt {attempt} failed for {event_code} on {date}: {problem}", flush=True)
        if attempt < 3:
            time.sleep(wait)
    SKIPPED.append((event_code, date))
    return None


def read_formats(answer):
    """The language/format picker on the page: [(language, type, event code, web name), …]."""
    found = []
    picker = answer.get("bottomSheetData", {}).get("format-selector", {})
    for widget in picker.get("widgets", []):
        if widget.get("type") != "chip-list":
            continue
        for chip in widget.get("data", []):
            extra = chip.get("cta", {}).get("additionalData", {})
            if extra.get("eventCode"):
                found.append((widget.get("text", ""), chip.get("title", ""),
                              extra["eventCode"], extra.get("eventUrl", "")))
    return found


def read_dates(answer):
    """The strip of dates at the top of the page: every date BookMyShow has opened."""
    for widget in answer.get("topStickyWidgets", []):
        if widget.get("type") == "horizontal-block-list":
            return [day["id"] for day in widget.get("data", [])
                    if day.get("id") and day.get("styleId") != "date-disabled"]
    return []


def read_shows(answer, movie, language, kind, event_code, web_name):
    """Turn BookMyShow's deeply nested answer into a flat, simple list of shows."""
    shows = []
    for widget in answer.get("showtimeWidgets", []):
        if widget.get("type") != "groupList":
            continue
        for group in widget.get("data", []):
            for card in group.get("data", []):
                if card.get("type") != "venue-card":
                    continue
                venue = card.get("additionalData", {})
                chips = list(card.get("showtimes") or [])
                for section in card.get("showtimesSections") or []:
                    chips += section.get("showtimes") or []
                for chip in chips:
                    info = chip.get("additionalData", {})
                    date = info.get("showDateCode") or answer["additionalData"]["dateCode"]
                    clock = info.get("showTimeCode", "0000")
                    shows.append({
                        "id": "|".join([event_code, venue.get("venueCode", ""), date,
                                        info.get("sessionId", clock)]),
                        "movie": movie["name"],
                        "language": language,
                        "type": kind,
                        "theatre": venue.get("venueName", ""),
                        "screen": chip.get("screenAttr") or "",
                        "date": f"{date[:4]}-{date[4:6]}-{date[6:]}",
                        "time": chip.get("title", ""),
                        "time24": f"{clock[:2]}:{clock[2:]}",
                        "seats": [{"name": seat.get("priceDesc", ""),
                                   "price": float(seat.get("curPrice") or 0),
                                   "status": STATUS.get(seat.get("availStatus"), "unknown")}
                                  for seat in info.get("categories", [])],
                        "link": f"{SITE}/movies/{CONFIG['city']}/{web_name}/buytickets/{event_code}/{date}",
                    })
    return shows


def collect(movie):
    """Ask about every language, type and date we care about. Returns every show found."""
    first = CONFIG["from_date"].replace("-", "")
    last = CONFIG.get("to_date", "").replace("-", "") or "99999999"
    plain_name = re.sub(r"[^a-z0-9]+", "-", movie["name"].lower()).strip("-")

    start = ask(movie["code"], first)
    if start is None:
        return []
    formats = read_formats(start) or [("", "2D", movie["code"], plain_name)]
    shows = []
    for language, kind, event_code, web_name in formats:
        if language and CONFIG.get("languages") and language not in CONFIG["languages"]:
            continue
        answer = start if event_code == movie["code"] else ask(event_code, first)
        if answer is None:
            continue
        for date in read_dates(answer):
            if not first <= date <= last:
                continue
            if answer["additionalData"].get("dateCode") != date:
                fresh = ask(event_code, date)
                if fresh is None:
                    continue
                answer = fresh
            # BookMyShow sometimes answers about a different day than we asked. Skip those.
            if answer["additionalData"].get("dateCode") == date:
                shows += read_shows(answer, movie, language, kind, event_code, web_name or plain_name)
    return shows


# ══════════════════════════════════════════════════════════════
# 2. FILTER
# ══════════════════════════════════════════════════════════════

def contains(text, wanted):
    """True when the text contains every wanted word (capitals ignored). No words = always true."""
    words = [wanted] if isinstance(wanted, str) else wanted
    return all(word.lower() in text.lower() for word in words)


def pick_rule(show):
    """Find the first rule in config.toml this show passes.

    Returns (the rule's label, the seat classes that count), or None if no rule wants it.
    """
    for rule in CONFIG.get("rule", []):
        if not (contains(show["movie"], rule.get("movie", []))
                and contains(show["theatre"], rule.get("theatre", []))
                and contains(show["type"], rule.get("type", []))
                and contains(show["screen"], rule.get("screen", []))):
            continue
        if not rule.get("after", "00:00") <= show["time24"] <= rule.get("before", "99:99"):
            continue
        seats = [seat for seat in show["seats"]
                 if contains(seat["name"], rule.get("seat", []))
                 and seat["price"] <= rule.get("max_price", 10**9)]
        if seats:
            return rule["label"], seats
    return None


# ══════════════════════════════════════════════════════════════
# 3. COMPARE
# ══════════════════════════════════════════════════════════════

def compare(watched, memory):
    """What is bookable now that was not bookable last time we looked?"""
    news = []
    for show in watched:
        last_time = memory.get(show["id"])
        if show["open"] and last_time is None:
            news.append(("NEW SHOW", show))
        elif show["open"] and not last_time["open"]:
            news.append(("SEATS BACK", show))
    return news


# ══════════════════════════════════════════════════════════════
# 4. TELL
# ══════════════════════════════════════════════════════════════

def nice_date(date):
    return datetime.strptime(date, "%Y-%m-%d").strftime("%a %d %b")


def screen_name(show):
    """'2D · PCX Screen', or just 'HDR By Barco' when the screen label only repeats the type."""
    if show["screen"] and show["screen"].lower() != show["type"].lower():
        return f"{show['type']} · {show['screen']}"
    return show["type"]


def name_of(show):
    """Which show this is, without how full it is: film, theatre, day, time, screen."""
    return (f"{show['movie']} · {show['theatre']} · {nice_date(show['date'])} {show['time']} · "
            f"{screen_name(show)}")


def describe(show):
    """One readable line about a show, including how full each seat class is."""
    seats = ", ".join(f"{seat['name']} ₹{seat['price']:.0f} {seat['status']}" for seat in show["seats"])
    return f"{name_of(show)} · {seats}"


def build_messages(news):
    """Turn the news into Discord messages: one block per theatre, one line per day."""
    blocks = {}
    for kind, show in sorted(news, key=lambda item: (item[1]["movie"], item[1]["rule"], item[1]["theatre"])):
        heading = f"🎟️ **{show['movie']} · {show['rule']}**\n{show['theatre']} · {screen_name(show)}"
        seats = ", ".join(f"{seat['name']} ₹{seat['price']:.0f}" for seat in show["open"])
        back = ", seats back!" if kind == "SEATS BACK" else ""
        day = blocks.setdefault(heading, {}).setdefault((show["date"], show["link"]), [])
        day.append((show["time24"], f"{show['time']} ({seats}{back})"))
    # Discord refuses messages longer than 2000 characters, so pack the blocks into several,
    # keeping each theatre's block in one message whenever it fits.
    limit = 1900
    messages, current = [], CONFIG.get("ping", "")
    for heading, days in blocks.items():
        lines = [heading] + [
            f"• {nice_date(date)}: {', '.join(text for _, text in sorted(times))} · [book](<{link}>)"
            for (date, link), times in sorted(days.items())]
        if len(current) + len("\n".join(lines)) + 2 > limit and current.strip():
            messages.append(current)
            current = ""
        for line in lines:
            if len(current) + len(line) + 1 > limit:  # one block too big for one message
                messages.append(current)
                current = heading + " (continued)"
            current += ("\n" if current else "") + line
        current += "\n"
    if current.strip():
        messages.append(current.rstrip())
    return messages


def tell(news):
    """Send the news to Discord. With no webhook (a test run on a laptop), print it instead."""
    webhook = os.environ.get("DISCORD_WEBHOOK", "").strip()
    if not webhook and os.environ.get("GITHUB_ACTIONS"):
        raise SystemExit("The DISCORD_WEBHOOK secret is missing. Add it under the repo's "
                         "Settings → Secrets and variables → Actions.")
    if not news:
        print("\nNo news since last time.")
        return
    messages = build_messages(news)
    if not webhook:
        print(f"\n{len(news)} thing(s) to tell. No webhook here, so printing instead of sending:\n")
        print("\n-----\n".join(messages))
        return
    for message in messages:
        request = urllib.request.Request(
            webhook,
            data=json.dumps({"content": message}).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "User-Agent": "dune-watch (personal ticket alert)"},
        )
        try:
            urllib.request.urlopen(request, timeout=25).close()
        except urllib.error.URLError as problem:
            # Stop before saving memory, so the next run tries to send this news again.
            raise SystemExit(f"Discord did not accept the message: {problem}")
        time.sleep(1)  # Discord only allows a few messages per second
    print(f"\nSent {len(news)} thing(s) to Discord in {len(messages)} message(s).")


def write_menu(all_shows):
    """Write MENU.md: every option BookMyShow has right now, for filling in config.toml."""
    lines = ["# Menu: what BookMyShow has right now", "",
             f"{CONFIG['city'].title()}, from {CONFIG['from_date']}. Rewritten whenever something changes.", "",
             "Anything in this file can be typed into a rule in `config.toml`.", "",
             "## Movies", ""]
    lines += [f"- {movie['name']} (`{movie['code']}`): {'watching' if movie.get('watch', True) else 'not watching'}"
              for movie in CONFIG["movies"]]
    lines += ["", "## Dates open", "",
              ", ".join(nice_date(d) for d in sorted({s["date"] for s in all_shows})) or "none yet", "",
              "## Types (formats)", "",
              ", ".join(sorted({s["type"] for s in all_shows})) or "none yet", "",
              "## Theatres and screens", "",
              "| Movie | Theatre | Type | Screen | Seat classes | Dates | Shows |",
              "|---|---|---|---|---|---|---|"]
    groups = {}
    for show in all_shows:
        key = (show["movie"], show["theatre"], show["type"], show["screen"] or "(no label)")
        group = groups.setdefault(key, {"seats": set(), "dates": set(), "count": 0})
        group["seats"] |= {f"{seat['name']} ₹{seat['price']:.0f}" for seat in show["seats"]}
        group["dates"].add(show["date"])
        group["count"] += 1
    for (movie, theatre, kind, screen), group in sorted(groups.items()):
        dates = ", ".join(nice_date(d) for d in sorted(group["dates"]))
        lines.append(f"| {movie} | {theatre} | {kind} | {screen} | "
                     f"{', '.join(sorted(group['seats']))} | {dates} | {group['count']} |")
    MENU_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ══════════════════════════════════════════════════════════════
# The run itself
# ══════════════════════════════════════════════════════════════

def main():
    # 1. ASK
    all_shows = []
    for movie in CONFIG["movies"]:
        if movie.get("watch", True):
            print(f"Asking BookMyShow about {movie['name']} …", flush=True)
            all_shows += collect(movie)
    if SKIPPED and not all_shows:
        raise SystemExit("BookMyShow answered none of our questions. Memory left untouched.")
    if SKIPPED:
        # Carry on with what we did learn. A skipped piece can never cause a false alert:
        # we only announce shows we actually saw, and memory keeps everything it knew.
        print(f"::warning::BookMyShow did not answer {len(SKIPPED)} question(s) this run. "
              "They will be asked again next run.")
    else:
        write_menu(all_shows)  # only rewrite the menu from a complete picture

    # 2. FILTER
    watched = []
    for show in all_shows:
        picked = pick_rule(show)
        if picked:
            show["rule"], seats = picked
            show["open"] = [seat for seat in seats if seat["status"] != "sold out"]
            watched.append(show)
    print(f"\nBookMyShow lists {len(all_shows)} shows. Your rules want {len(watched)} of them:")
    for show in sorted(watched, key=lambda s: (s["rule"], s["date"], s["time24"])):
        print(f"  {'OPEN' if show['open'] else 'full'}  [{show['rule']}] {describe(show)}")

    # 3. COMPARE
    memory = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}
    news = compare(watched, memory)

    # 4. TELL
    tell(news)

    # Remember what we saw, for next time. Shows are never forgotten, so one that
    # briefly disappears and returns is not announced twice.
    for show in watched:
        memory[show["id"]] = {"what": f"[{show['rule']}] {name_of(show)}", "open": bool(show["open"])}
    STATE_FILE.write_text(json.dumps(memory, indent=1, ensure_ascii=False, sort_keys=True) + "\n",
                          encoding="utf-8")
    print(f"Checked at {datetime.now(INDIA_TIME).strftime('%d %b %Y, %I:%M %p')} India time.")


if __name__ == "__main__":
    main()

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
MENU_FILE = HERE / "MENU.md"      # everything BookMyShow has offered

SITE = "https://in.bookmyshow.com"
API = SITE + "/api/movies-data/v4/showtimes-by-event/primary-dynamic"
# BookMyShow's own details for a city: (region code, latitude, longitude, geohash)
CITIES = {"hyderabad": ("HYD", "17.385", "78.487", "tep")}
# BookMyShow describes how full a show is with a number. These are the meanings.
STATUS = {"0": "sold out", "1": "almost full", "2": "filling fast", "3": "available"}
INDIA_TIME = timezone(timedelta(hours=5, minutes=30))

# BookMyShow answers 20 questions from one computer, then replies "429 Too Many
# Requests" for several minutes, however slowly they are asked. So each run wants
# at most BUDGET answers, and the next run carries on where this one stopped.
BUDGET = 18
# BookMyShow also refuses some requests at random ("403 Forbidden") and accepts the
# very same request a moment later. We try again, but never send more than this
# many requests in one run, refused ones included.
MAX_REQUESTS = 20
PAUSE = 2      # seconds between questions, to be polite
PROBLEMS = []  # what went wrong while asking during this run, if anything


# ══════════════════════════════════════════════════════════════
# 1. ASK
# ══════════════════════════════════════════════════════════════

def ask(event_code, date):
    """One question to BookMyShow: which shows does this film have on this date?

    event_code is the film+format code (ET…), date looks like 20261219.
    Returns None if BookMyShow will not answer.
    """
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
    try:
        with urllib.request.urlopen(request, timeout=25) as reply:
            answer = json.load(reply)["data"]
        print(f"  asked {event_code} for {date}", flush=True)
        time.sleep(PAUSE)
        return answer
    except urllib.error.HTTPError as problem:
        print(f"  {event_code} for {date}: {problem}", flush=True)
        # 429 means "too many requests": the limit for this run is reached.
        # Anything else (usually 403) is a one-off refusal that may work next time.
        PROBLEMS.append("too many requests" if problem.code == 429 else "refused")
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as problem:
        print(f"  {event_code} for {date}: {problem}", flush=True)
        PROBLEMS.append("no answer")
    time.sleep(5)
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


def read_shows(answer, question, event_code):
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
                        "movie": question["movie"],
                        "language": question["language"],
                        "type": question["type"],
                        "theatre": venue.get("venueName", ""),
                        "screen": chip.get("screenAttr") or "",
                        "date": f"{date[:4]}-{date[4:6]}-{date[6:]}",
                        "time": chip.get("title", ""),
                        "time24": f"{clock[:2]}:{clock[2:]}",
                        "seats": [{"name": seat.get("priceDesc", ""),
                                   "price": float(seat.get("curPrice") or 0),
                                   "status": STATUS.get(seat.get("availStatus"), "unknown")}
                                  for seat in info.get("categories", [])],
                        "link": f"{SITE}/movies/{CONFIG['city']}/{question['web_name']}"
                                f"/buytickets/{event_code}/{date}",
                    })
    return shows


def collect(questions):
    """Ask up to BUDGET questions, taking turns so every question gets asked in the end.

    `questions` is kept in memory between runs. Each entry is one film + format + day
    we know about. Formats and days that turn up in the answers are added, so the
    list grows by itself as BookMyShow opens more.

    Returns (every show found in this run's answers, how many questions were answered).
    """
    today = datetime.now(INDIA_TIME).strftime("%Y%m%d")
    first = max(CONFIG["from_date"].replace("-", ""), today)  # never ask about days gone by
    last = CONFIG.get("to_date", "").replace("-", "") or "99999999"
    movies = {movie["name"]: movie for movie in CONFIG["movies"] if movie.get("watch", True)}
    languages = CONFIG.get("languages") or []

    # Drop questions that no longer apply: a film switched off, or a day outside the range.
    for key in list(questions):
        if questions[key]["movie"] not in movies or not first <= key.split("|")[1] <= last:
            del questions[key]
    # Every film needs one question to start from. Its answer reveals the others.
    for movie in movies.values():
        plain_name = re.sub(r"[^a-z0-9]+", "-", movie["name"].lower()).strip("-")
        questions.setdefault(f"{movie['code']}|{first}", {
            "movie": movie["name"], "language": "", "type": "2D", "web_name": plain_name})

    # Take turns. The questions sit in a fixed order, and each run starts where the
    # previous run stopped, going round and round. GitHub numbers its runs 1, 2, 3 …,
    # which tells us whose turn it is without having to save anything.
    order = sorted(questions)
    turn = int(os.environ.get("GITHUB_RUN_NUMBER") or time.time() // 300)
    start = (turn * BUDGET) % len(order) if order else 0
    queue = order[start:] + order[:start]

    shows, answered, requests, done, retried = [], 0, 0, set(), set()
    while queue and answered < BUDGET and requests < MAX_REQUESTS:
        key = queue.pop(0)
        if key in done or key not in questions:
            continue
        event_code, date = key.split("|")
        requests += 1
        answer = ask(event_code, date)
        if answer is None:
            if "too many requests" in PROBLEMS:
                break  # the limit is reached; nothing more to gain in this run
            if key not in retried:
                retried.add(key)
                queue.insert(0, key)  # try this question once more, then move on
            continue
        answered += 1
        done.add(key)
        question = questions[key]
        discovered = []

        # Learn which formats exist. Each format has its own code, so its own questions.
        for language, kind, code, web_name in read_formats(answer):
            wanted = not languages or not language or language in languages
            for other in [k for k in questions if k.startswith(code + "|")]:
                if wanted:
                    questions[other].update(language=language, type=kind, web_name=web_name)
                else:
                    del questions[other]
            if wanted and f"{code}|{first}" not in questions:
                questions[f"{code}|{first}"] = {"movie": question["movie"], "language": language,
                                                "type": kind, "web_name": web_name}
                discovered.append(f"{code}|{first}")
        if key not in questions:
            continue  # this format turned out to be in a language we are not watching

        # Learn which days this format has opened.
        open_days = [day for day in read_dates(answer) if first <= day <= last]
        for day in open_days:
            if f"{event_code}|{day}" not in questions:
                questions[f"{event_code}|{day}"] = dict(question)
                discovered.append(f"{event_code}|{day}")
        # A format or day we have never seen before is the most interesting thing
        # there is (it may be a new screen opening), so ask about it straight away.
        queue = discovered + queue

        # When the day we asked about has no shows, BookMyShow answers about another day.
        answered_day = answer.get("additionalData", {}).get("dateCode", "")
        if answered_day != date:
            if date not in open_days:
                del questions[key]
            if f"{event_code}|{answered_day}" not in questions:
                continue
            done.add(f"{event_code}|{answered_day}")  # this answer counts for that day instead
        shows += read_shows(answer, question, event_code)
    return shows, answered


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

def load_memory():
    """Read state.json: the shows we have seen, the questions we ask, and the menu."""
    memory = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}
    if memory and "shows" not in memory:
        memory = {"shows": memory}  # the first version of this file held only the shows
    for part in ("shows", "questions", "menu"):
        memory.setdefault(part, {})
    return memory


def compare(watched, remembered):
    """What is bookable now that was not bookable last time we looked?"""
    news = []
    for show in watched:
        last_time = remembered.get(show["id"])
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


def update_menu(menu, shows):
    """Add what this run saw to the menu we keep in memory, and drop days that have passed."""
    today = datetime.now(INDIA_TIME).strftime("%Y-%m-%d")
    for show in shows:
        key = " | ".join([show["movie"], show["theatre"], show["type"], show["screen"] or "(no label)"])
        row = menu.setdefault(key, {"seats": [], "dates": []})
        row["seats"] = sorted(set(row["seats"]) | {f"{seat['name']} ₹{seat['price']:.0f}" for seat in show["seats"]})
        row["dates"] = sorted(set(row["dates"]) | {show["date"]})
    for key in list(menu):
        menu[key]["dates"] = [date for date in menu[key]["dates"] if date >= today]
        if not menu[key]["dates"]:
            del menu[key]


def write_menu(menu):
    """Write MENU.md: every option BookMyShow has offered, for filling in config.toml."""
    rows = [key.split(" | ") + [value] for key, value in sorted(menu.items())]
    lines = ["# Menu: what BookMyShow has on offer", "",
             f"{CONFIG['city'].title()}, from {CONFIG['from_date']}. Rewritten whenever something changes.", "",
             "Anything in this file can be typed into a rule in `config.toml`.", "",
             "## Movies", ""]
    lines += [f"- {movie['name']} (`{movie['code']}`): {'watching' if movie.get('watch', True) else 'not watching'}"
              for movie in CONFIG["movies"]]
    lines += ["", "## Dates open", "",
              ", ".join(nice_date(d) for d in sorted({d for row in rows for d in row[4]["dates"]})) or "none yet", "",
              "## Types (formats)", "",
              ", ".join(sorted({row[2] for row in rows})) or "none yet", "",
              "## Theatres and screens", "",
              "| Movie | Theatre | Type | Screen | Seat classes | Dates |",
              "|---|---|---|---|---|---|"]
    for movie, theatre, kind, screen, value in rows:
        dates = ", ".join(nice_date(d) for d in value["dates"])
        lines.append(f"| {movie} | {theatre} | {kind} | {screen} | {', '.join(value['seats'])} | {dates} |")
    MENU_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ══════════════════════════════════════════════════════════════
# The run itself
# ══════════════════════════════════════════════════════════════

def main():
    memory = load_memory()

    # 1. ASK
    print("Asking BookMyShow …", flush=True)
    all_shows, answered = collect(memory["questions"])
    print(f"Got {answered} answer(s) out of the {len(memory['questions'])} questions we know. "
          "The next run carries on from where this one stopped.")
    if "too many requests" in PROBLEMS:
        # Not a failure: we simply carry on next run. A skipped question can never cause a
        # false alert, because we only announce shows we actually saw.
        print("::warning::BookMyShow said 'too many requests' after "
              f"{answered} question(s). Carrying on next run.")
    elif PROBLEMS and not answered:
        raise SystemExit("BookMyShow did not answer at all. Memory left untouched.")
    elif PROBLEMS:
        print(f"BookMyShow refused {len(PROBLEMS)} request(s) along the way. That happens; "
              "those questions come round again.")
    update_menu(memory["menu"], all_shows)
    write_menu(memory["menu"])

    # 2. FILTER
    watched = []
    for show in all_shows:
        picked = pick_rule(show)
        if picked:
            show["rule"], seats = picked
            show["open"] = [seat for seat in seats if seat["status"] != "sold out"]
            watched.append(show)
    print(f"\nThose answers list {len(all_shows)} shows. Your rules want {len(watched)} of them:")
    for show in sorted(watched, key=lambda s: (s["rule"], s["date"], s["time24"])):
        print(f"  {'OPEN' if show['open'] else 'full'}  [{show['rule']}] {describe(show)}")

    # 3. COMPARE
    news = compare(watched, memory["shows"])

    # 4. TELL
    tell(news)

    # Remember what we saw, for next time. Shows are never forgotten, so one that
    # briefly disappears and returns is not announced twice.
    for show in watched:
        memory["shows"][show["id"]] = {"what": f"[{show['rule']}] {name_of(show)}", "open": bool(show["open"])}
    STATE_FILE.write_text(json.dumps(memory, indent=1, ensure_ascii=False, sort_keys=True) + "\n",
                          encoding="utf-8")
    print(f"Checked at {datetime.now(INDIA_TIME).strftime('%d %b %Y, %I:%M %p')} India time.")


if __name__ == "__main__":
    main()

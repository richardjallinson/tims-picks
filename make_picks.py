#!/usr/bin/env python3
"""Asks Claude for one set of Tims Hockey Challenge picks a day and writes picks.json, which the
Tims Scanner app reads. Runs at 4 PM Toronto time on game days, from GitHub Actions.

Usage: make_picks.py [--dry-run]   (--dry-run prints the request and doesn't call Claude)
Needs ANTHROPIC_API_KEY. Does nothing if today's picks are already written."""
import concurrent.futures as cf, datetime, json, os, re, sys, time, unicodedata, urllib.error, urllib.request
from zoneinfo import ZoneInfo

GROUPS = "https://geekahedron.com/tools/hockey/data/today.json"
NHL = "https://api-web.nhle.com/v1/"
OUT = "picks.json"
MODEL = "claude-sonnet-5-6"
# The thorough setting (Claude Fable 5.2) applies up to and including this day. The owner asked for it
# on Dec 27, 2026 and went back to Sonnet on Dec 28, so the date is in the past and every day uses the
# cheaper everyday settings below. Set a later date to switch the thorough setting on again.
THOROUGH_UNTIL = "2026-12-27"
THOROUGH = {"model": "claude-fable-5-2", "searches": 12, "effort": "high"}
# US dollars per million tokens: input, cache write, cache read, output.
PRICES = {"claude-sonnet-5-6": (2, 2.5, 0.1, 10), "claude-fable-5-2": (8, 10, 0.2, 40)}
TORONTO = ZoneInfo("America/Toronto")
PICK_HOUR = 16      # 4 PM Toronto time, every game day (the owner's choice, Dec 27, 2026). Games that
                    # have started by then are left out; the picks are for the evening's games.
SEARCHES = 5        # web searches Claude may run for the day's picks. Each one adds to the cost.


def settings(day):
    """The model, search count and effort for that day's picks."""
    if day <= THOROUGH_UNTIL:
        return dict(THOROUGH)
    return {"model": MODEL, "searches": SEARCHES, "effort": "medium"}


# Daily Faceoff (the owner's choice, Dec 27, 2026): tonight's starting goalies and each team's lines.
# Claude reads the pages itself, like a visitor would; nothing from them is copied into picks.json
# beyond what Claude says in its own words.
FACEOFF = "https://www.dailyfaceoff.com/"
FETCHES = {True: 8, False: 3}      # pages Claude may read: on a thorough day, on an everyday one
SLUGS = {"ANA": "anaheim-ducks", "BOS": "boston-bruins", "BUF": "buffalo-sabres", "CGY": "calgary-flames",
         "CAR": "carolina-hurricanes", "CHI": "chicago-blackhawks", "COL": "colorado-avalanche",
         "CBJ": "columbus-blue-jackets", "DAL": "dallas-stars", "DET": "detroit-red-wings", "EDM": "edmonton-oilers",
         "FLA": "florida-panthers", "LAK": "los-angeles-kings", "MIN": "minnesota-wild", "MTL": "montreal-canadiens",
         "NSH": "nashville-predators", "NJD": "new-jersey-devils", "NYI": "new-york-islanders",
         "NYR": "new-york-rangers", "OTT": "ottawa-senators", "PHI": "philadelphia-flyers",
         "PIT": "pittsburgh-penguins", "SJS": "san-jose-sharks", "SEA": "seattle-kraken", "STL": "st-louis-blues",
         "TBL": "tampa-bay-lightning", "TOR": "toronto-maple-leafs", "UTA": "utah-mammoth",
         "VAN": "vancouver-canucks", "VGK": "vegas-golden-knights", "WSH": "washington-capitals",
         "WPG": "winnipeg-jets"}


def faceoff_text(groups, fetches):
    """The part of the prompt that sends Claude to Daily Faceoff first. The addresses must be written out,
    because Claude may only open a page whose address is already in the conversation."""
    teams = sorted({p["team"] for g in groups for p in g["players"] if p.get("team") in SLUGS})
    lines = "\n".join(f"{t}: {FACEOFF}teams/{SLUGS[t]}/line-combinations" for t in teams)
    return f"""
Before any search, open {FACEOFF}starting-goalies with the web fetch tool. It lists tonight's starting goalie for every team, each marked Confirmed, Likely or Unconfirmed; use it for the goalie each finalist will face, and say in a reason when a starter is not confirmed. Then open the line pages below for your finalists' teams, to see each one's line, power-play unit and anyone listed as injured. You may open {fetches} pages in total; they do not count as searches. If a page will not open, carry on with searches. Put what you learn in your own words.
Line pages:
{lines}
"""


class Failed(Exception):
    """Claude could not be asked, or declined."""


class NotYet(Exception):
    """Nothing is wrong, there is just nothing to pick from right now."""


def get(url):
    err = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "tims-picks", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception as e:
            err = e
            time.sleep(2 * (attempt + 1))
    raise err


def games_on(day):
    for d in get(NHL + "schedule/" + day)["gameWeek"]:
        if d["date"] == day:
            return d["games"]
    return []


def pick_hour(games):
    """The hour the day's picks are made, Toronto time."""
    return PICK_HOUR


def minutes(toi):
    m, _, s = (toi or "0:00").partition(":")
    return int(m) + int(s or 0) / 60


def player_line(item, opponent, back_to_back, against):
    """One player's numbers over the full season (every team he played for) and his last 5 games."""
    team = item["team"]
    opp = opponent.get(team)
    if not opp:
        return None
    d = {"id": item["pid"], "name": item["name"], "team": team, "opponent": opp,
         "ownBackToBack": team in back_to_back, "oppBackToBack": opp in back_to_back,
         "oppGoalsAgainstPerGame": against.get(opp)}
    try:
        log = get(f'{NHL}player/{item["pid"]}/game-log/now')["gameLog"]
    except Exception:
        return d
    if log:
        d.update(gp=len(log), goals=sum(g["goals"] for g in log), shots=sum(g.get("shots", 0) for g in log),
                 ppGoals=sum(g.get("powerPlayGoals", 0) for g in log),
                 toiMin=round(sum(minutes(g.get("toi")) for g in log) / len(log), 1),
                 last5Goals=sum(g["goals"] for g in log[:5]), last5Points=sum(g["points"] for g in log[:5]),
                 last5Shots=sum(g.get("shots", 0) for g in log[:5]))
        last = max(g["gameDate"] for g in log)
        if (max(log, key=lambda g: g["gameDate"]).get("teamAbbrev") or team) == team:   # not just traded
            d["lastGame"] = last
    return d


def team_days(team, day):
    """The dates of the team's finished games this season, before `day`."""
    try:
        games = get(f"{NHL}club-schedule-season/{team}/now")["games"]
    except Exception:
        return team, None
    return team, sorted((g["gameDate"], g["id"]) for g in games if g.get("gameType") == 2 and g["gameDate"] < day
                        and g.get("gameState") in ("OFF", "FINAL"))


def dressed(game):
    """The ids of everyone who played in that game, from its box score. None if it can't be read."""
    try:
        stats = get(f"{NHL}gamecenter/{game}/boxscore")["playerByGameStats"]
    except Exception:
        return None
    return {p["playerId"] for side in ("awayTeam", "homeTeam") for k in ("forwards", "defense") for p in stats[side].get(k, [])}


def mark_missed(groups, day):
    """Adds missedTeamGames to every player who sat out his team's most recent game or games. Free: NHL data only."""
    teams = sorted({p["team"] for g in groups for p in g["players"]})
    with cf.ThreadPoolExecutor(6) as ex:
        played = dict(ex.map(lambda t: team_days(t, day), teams))
    boxes = {}
    for g in groups:
        for p in g["players"]:
            days = played.get(p["team"])
            if days and p.get("lastGame"):
                after = [(d, game) for d, game in days if d > p["lastGame"]]
                # A player's log can be hours behind after a late game, so the box score of his team's
                # latest game has the last word on whether he played in it.
                if after:
                    game = after[-1][1]
                    if game not in boxes:
                        boxes[game] = dressed(game)
                    if boxes[game] is None or p["id"] in boxes[game]:
                        if boxes[game] is not None:
                            p["lastGame"] = after[-1][0]
                        continue
                    p["missedTeamGames"] = len(after)


def nice(date):
    d = datetime.date.fromisoformat(date)
    return f"{d:%b} {d.day}"


def out_lines(groups, unavailable=()):
    """One line for every player in today's groups who looks injured or out, whoever was picked."""
    lines = [f'{u["name"]} ({u["team"]}): marked unavailable in the Tims list.' for u in unavailable]
    for g in groups:
        for p in g["players"]:
            n = p.get("missedTeamGames")
            if n:
                games = "game" if n == 1 else f"{n} games"
                lines.append(f"{p['name']} ({p['team']}): has not played since {nice(p['lastGame'])}, missed his "
                             f"team's last {games}. Check before picking him.")
    return lines


def with_out_lines(text, lines):
    """Adds the lines to the Injury notes, skipping any player the notes already name."""
    head, sep, notes = text.rpartition("Injury notes:")
    if not sep:
        head, notes = text.rstrip() + "\n\n", ""
    kept = [l for l in notes.strip().splitlines() if l.strip() and not re.fullmatch(r"\W*none found\W*", l.strip(), re.I)]
    said = " ".join(kept).lower()
    extra = [l for l in lines if l.split(" (")[0].split()[-1].lower() not in said]
    body = kept + extra
    return head + "Injury notes:\n" + ("\n".join(body) if body else "None found")


UNAVAILABLE = []    # players the Tims list itself marks as unavailable today, filled by load()


def load(day):
    feed = get(GROUPS)
    if feed.get("date") != day:
        raise NotYet(f"Groups still show {feed.get('date')}, not {day}. Will try again later.")
    before = (datetime.date.fromisoformat(day) - datetime.timedelta(days=1)).isoformat()
    now = datetime.datetime.now(datetime.timezone.utc)
    opponent = {}
    for g in games_on(day):
        if datetime.datetime.fromisoformat(g["startTimeUTC"].replace("Z", "+00:00")) <= now:
            continue        # already started, too late to pick
        a, h = g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"]
        opponent[a], opponent[h] = h, a
    back = {g[s]["abbrev"] for g in games_on(before) for s in ("awayTeam", "homeTeam")}
    against = {s["teamAbbrev"]["default"]: round(s["goalAgainst"] / max(s["gamesPlayed"], 1), 2)
               for s in get(NHL + "standings/now")["standings"]}
    groups = []
    UNAVAILABLE[:] = [{"id": p.get("pid"), "name": p["name"], "team": p["team"]} for g in feed["groups"] for p in g["players"]
                      if p.get("team") in opponent and (p.get("available") is False or p.get("unavailable"))]
    with cf.ThreadPoolExecutor(6) as ex:
        for i, g in enumerate(feed["groups"]):
            items = [p for p in g["players"] if p.get("pid") and p.get("available") is not False and not p.get("unavailable")]
            lines = [x for x in ex.map(lambda p: player_line(p, opponent, back, against), items) if x]
            groups.append({"group": g.get("id", i + 1), "players": lines})
    groups.sort(key=lambda g: g["group"])
    if len(groups) != 3 or not all(g["players"] for g in groups):
        raise NotYet("Not every group has players left to pick. Will try again later.")
    try:
        mark_missed(groups, day)
    except Exception as e:      # the picks still go ahead without the warning
        print(f"Could not check who missed recent games: {e}")
    return groups


def goalies(groups):
    """The goalies each group player may face tonight: {opponent: [most starts first]}. A club whose numbers
    can't be read is left out, so the picks still go ahead."""
    def club(team):
        try:
            rows = get(f"{NHL}club-stats/{team}/now")["goalies"]
        except Exception:
            return team, None
        rows = sorted((g for g in rows if g.get("gamesStarted")), key=lambda g: -g["gamesStarted"])[:3]
        return team, [{"name": f'{g["firstName"]["default"]} {g["lastName"]["default"]}', "starts": g["gamesStarted"],
                       "savePct": round(g.get("savePercentage") or 0, 3),
                       "goalsAgainstAvg": round(g.get("goalsAgainstAverage") or 0, 2)} for g in rows]
    teams = sorted({p["opponent"] for g in groups for p in g["players"]})
    with cf.ThreadPoolExecutor(6) as ex:
        return {team: rows for team, rows in ex.map(club, teams) if rows}


def prompt_for(day, groups, nets=None, searches=SEARCHES, thorough=False, fetches=0):
    return f"""You help people with the Tim Hortons NHL Hockey Challenge: pick one player from each group; a pick wins if that player scores a goal tonight ({day}). For each group, choose the player most likely to score. First narrow each group to its best one or two from the numbers. Then check current news for injuries, scratches and line changes for those finalists, and skip anyone ruled out. You have {searches} web searches in total. Run them one at a time, never several at once, because a search that fails still uses one up. Cover the top choice in all three groups before looking up anyone else.{THOROUGH_TEXT if thorough else ""} Weigh goals per game most, then recent form, power-play role, ice time, the opponent's goals against and the goalie he is likely to face.{" The goalies listed are each opponent's, with the most starts first. The higher a goalie's save percentage next to the others listed, the less likely a goal against him. When you search, also note who is expected to start in goal for the finalists' opponents, and say so in the reason if it changed your choice." if nets else ""}

Data (NHL stats, full season):
{json.dumps(groups, ensure_ascii=False)}
{"Opposing goalies this season, by team:" + chr(10) + json.dumps(nets, ensure_ascii=False) + chr(10) if nets else ""}{faceoff_text(groups, fetches) if fetches else ""}
Answer in plain text, no markdown symbols. Format:
Pick #1: Name (TEAM) - reason
Pick #2: Name (TEAM) - reason
Pick #3: Name (TEAM) - reason
Each reason is two or three short sentences in everyday language: the main facts behind the choice (scoring, recent form, power play, opponent, any news you found), and why this player over the next best one in the group.
Injury notes: one short line per injury, scratch or pick you could not check, or "None found". Report every player in today's three groups you learn is injured, out or doubtful, not only your own picks, each on its own line starting with his full name and a colon. A player whose data has "missedTeamGames" sat out his team's most recent games (his last game is "lastGame"): treat him as likely out, do not pick him unless a search confirms he returns tonight, and give him a line here.
{LAST_LINE}
Start your answer directly with "Pick #1:" and don't mention your searches or tools."""


THOROUGH_TEXT = """ Be thorough today. Before you search, go through every player in every group in the data, not only the well-known names: goals and shots per game, last five games, power-play goals, ice time, rest, and the opponent's goals against and goalies. Keep the best two or three in each group as finalists. Then use the searches on those finalists and their opponents: tonight's projected lines and power-play units, injuries and scratches, the expected starting goalie, and whether the opponent is missing key defenders. Use all the searches you need, and change a pick when the news calls for it."""


LAST_LINE = """Then end with these four lines, each on its own line and exactly in this form. The app reads them, so use the names and team letters as they are written in the data, separate entries with semicolons, and write "none" when a line has nothing.
Out tonight: every player in the three groups you are confident will not play tonight (injured, scratched, suspended), for example "Out tonight: Evgeni Malkin (PIT); Sam Smith (TOR)". Leave out players who are only doubtful.
Back tonight: players whose data has "missedTeamGames" but who you found are confirmed to play tonight, in the same form.
Starters: tonight's expected starting goalie for each team you could find one for, with Confirmed, Likely or Unconfirmed, for example "Starters: DAL Jake Oettinger (Confirmed); MTL Jacob Fowler (Likely)".
Unchecked picks: exactly "Unchecked picks: none", or the numbers of the picks you could not confirm are playing tonight from a search, for example "Unchecked picks: 3"."""


def trailer(text, label):
    """Takes the last "<label>: ..." line out of the answer. Returns the answer without any such line, and
    that line's entries (split on semicolons; empty for "none" or when the line is missing)."""
    found = list(re.finditer(rf"^[ \t]*{label}\s*:([^\n]*)\n?", text, re.I | re.M))
    if not found:
        return text, []
    body = found[-1].group(1).strip().strip(".")
    for m in reversed(found):
        text = text[:m.start()] + text[m.end():]
    if re.fullmatch(r"none\W*", body, re.I):
        return text, []
    return text, [e.strip() for e in body.split(";") if e.strip()]


def plain(name):
    """Letters only, without accents or capitals, so "Stützle" and "Stutzle" are the same name."""
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", name.lower())


def find_players(entries, groups):
    """Matches "Name (TEAM)" entries to players in today's groups. Anything that doesn't match exactly one
    player is dropped, so a slip by Claude can't mark the wrong man."""
    everyone = [p for g in groups for p in g["players"]]
    out = []
    for e in entries:
        m = re.match(r"\s*([^()]+?)\s*(?:\(([A-Za-z]{2,3})\))?\W*$", e)
        if not m:
            continue
        hits = [p for p in everyone if plain(p["name"]) == plain(m.group(1)) and (not m.group(2) or p["team"] == m.group(2).upper())]
        if len(hits) == 1 and hits[0] not in out:
            out.append(hits[0])
    return out


def find_starters(entries, nets):
    """{"DAL": {"name", "status", "savePct", "starts"}} from "DAL Jake Oettinger (Confirmed)" entries. The save
    percentage comes from the NHL numbers when the name matches one of that team's goalies."""
    out = {}
    for e in entries:
        m = re.match(r"\s*([A-Za-z]{2,3})\s+([^()]+?)\s*\((confirmed|likely|unconfirmed)\)\W*$", e, re.I)
        if not m:
            continue
        team, name, status = m.group(1).upper(), m.group(2).strip(), m.group(3).capitalize()
        row = {"name": name, "status": status}
        last = plain(name.split()[-1])
        known = [g for g in (nets or {}).get(team, []) if plain(g["name"].split()[-1]) == last]
        if len(known) == 1:
            row.update(name=known[0]["name"], savePct=known[0]["savePct"], starts=known[0]["starts"])
        out[team] = row
    return out


def news(groups, nets, out_entries, back_entries, starter_entries, unavailable=()):
    """What the app needs to mark players out and to know tonight's goalies. Returns (out, back, starters)."""
    back = find_players(back_entries, groups)
    out, seen = [], set()
    def add(p, note):
        if p.get("id") and p["id"] not in seen:
            seen.add(p["id"])
            out.append({"id": p["id"], "name": p["name"], "team": p["team"], "note": note})
    for u in unavailable:
        add(u, "Marked unavailable in the Tims list")
    for p in find_players(out_entries, groups):
        add(p, "Not expected to play tonight")
    for g in groups:
        for p in g["players"]:
            n = p.get("missedTeamGames")
            if n and p not in back:
                games = "game" if n == 1 else f"{n} games"
                add(p, f"Has not played since {nice(p['lastGame'])}, missed his team's last {games}")
    return out, [p["id"] for p in back if p.get("id")], find_starters(starter_entries, nets)


def unchecked(text):
    """Splits off the last line. Returns the answer without it, and the picks (1 to 3) Claude could not check."""
    found = list(re.finditer(r"^[ \t]*Unchecked picks?\s*:[^\n]*\n?", text, re.I | re.M))
    if not found:
        return text.strip(), []
    numbers = sorted({int(n) for n in re.findall(r"[1-3]", found[-1].group().split(":", 1)[1])})
    for m in reversed(found):
        text = text[:m.start()] + text[m.end():]
    return text.strip(), numbers


def ask(messages, searches, model=MODEL, effort="medium", fetches=0):
    # cache_control: every search sends the whole conversation again, and cached text costs a twentieth as much.
    body = {"model": model, "fallbacks": "default", "max_tokens": 32000, "output_config": {"effort": effort},
            "cache_control": {"type": "ephemeral"},
            "tools": [{"type": "web_search_20260318", "name": "web_search", "max_uses": searches}], "messages": messages}
    if fetches:
        body["tools"].append({"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": fetches,
                              "allowed_domains": ["dailyfaceoff.com"], "max_content_tokens": 15000})
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(), headers={
        "x-api-key": os.environ["ANTHROPIC_API_KEY"].strip(), "anthropic-version": "2026-10-21",
        "anthropic-beta": "server-side-fallback-2026-07-01", "content-type": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=1500) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:500]
            if e.code not in (429, 500, 529) or attempt == 2:
                raise Failed(f"Claude request failed ({e.code}): {detail}")
            time.sleep(60)
        except OSError as e:        # the connection dropped or timed out
            if attempt == 2:
                raise Failed(f"Claude request failed: {e}")
            time.sleep(60)


def price(u, model=MODEL):
    """Rough cost in US dollars at the model's list prices, plus one cent per web search."""
    i, w, c, o = PRICES[model]
    tokens = ((u.get("input_tokens") or 0) * i + (u.get("cache_creation_input_tokens") or 0) * w
              + (u.get("cache_read_input_tokens") or 0) * c + (u.get("output_tokens") or 0) * o) / 1e6
    return tokens + 0.01 * ((u.get("server_tool_use") or {}).get("web_search_requests") or 0)


def answer_text(blocks):
    """What Claude wrote after its last search. Remarks made between searches are not part of the answer."""
    last = max((i for i, b in enumerate(blocks) if b["type"] != "text" and b["type"] != "thinking"), default=-1)
    after = "".join(b["text"] for b in blocks[last + 1:] if b["type"] == "text").strip()
    if re.search(r"Pick\s*#?\s*1\s*:", after):
        return after
    return "".join(b["text"] for b in blocks if b["type"] == "text").strip()


def claude(prompt, searches=SEARCHES, model=MODEL, effort="medium", fetches=0):
    messages = [{"role": "user", "content": prompt}]
    blocks = []     # everything Claude wrote and found, also from before a pause
    cost = 0.0
    print(f"Model: {model}, up to {searches} searches, effort {effort}")
    for _ in range(4):
        try:
            r = ask(messages, searches, model, effort, fetches)
        except Failed as e:
            # If the request itself is turned down while page reading is on, go on with searches alone.
            if not fetches or "(400)" not in str(e):
                raise
            print(f"Page reading was refused, so searches only: {e}")
            fetches = 0
            r = ask(messages, searches, model, effort, fetches)
        u = r.get("usage", {})
        cost += price(u, model)
        print("Tokens: " + ", ".join(f"{k} {u.get(k) or 0}" for k in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")))
        blocks += r["content"]
        if r.get("stop_reason") != "pause_turn":
            break
        messages.append({"role": "assistant", "content": r["content"]})
    print(f"Estimated cost: ${cost:.2f}")
    if r.get("stop_reason") == "refusal":
        raise Failed("Claude declined the request.")
    text = answer_text(blocks)
    sources, seen = [], set()
    results = [b for b in blocks if b["type"] == "web_search_tool_result"]
    failed = [b["content"].get("error_code", "?") for b in results if isinstance(b["content"], dict)]
    print(f"Searches: {len(results) - len(failed)} worked, {len(failed)} failed {failed if failed else ''}".rstrip())
    pages = [b["content"] for b in blocks if b["type"] == "web_fetch_tool_result"]
    opened = [p["url"] for p in pages if p.get("type") == "web_fetch_result" and p.get("url")]
    if fetches or pages:
        bad = [p.get("error_code", "?") for p in pages if p.get("type") != "web_fetch_result"]
        print(f"Pages read: {len(opened)} worked, {len(bad)} failed {bad if bad else ''}".rstrip())
    for u in opened:
        if u.startswith("https://") and u not in seen:
            seen.add(u)
            sources.append({"title": "Daily Faceoff: " + u.rstrip("/").split("/")[-2 if u.rstrip("/").endswith("line-combinations") else -1].replace("-", " "), "url": u})
    for b in results:
        if isinstance(b["content"], list):
            for s in b["content"]:
                u = s.get("url", "")
                if u.startswith("https://") and u not in seen:
                    seen.add(u)
                    sources.append({"title": s.get("title") or u, "url": u})
    return text, sources[:6]


def picked(text, groups):
    """True when the answer names a player from the right group for all three picks."""
    text = text.replace("*", "")
    for i, g in enumerate(groups):
        found = re.findall(rf"Pick\s*#?\s*{i + 1}\s*:\s*([^(\n]+)", text)
        if not found or not any(found[-1].strip().startswith(p["name"]) for p in g["players"]):
            return False
    return True


def main():
    dry = "--dry-run" in sys.argv
    now = datetime.datetime.now(TORONTO)
    day = now.date().isoformat()
    if not dry:
        try:
            if json.load(open(OUT))["date"] == day:
                print("Today's picks are already out.")
                return
        except (OSError, ValueError, KeyError):
            pass
        if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
            sys.exit("Add the ANTHROPIC_API_KEY secret first (Settings > Secrets and variables > Actions).")
        games = games_on(day)
        if not games:
            print("No NHL games today, so no picks.")
            return
        hour = pick_hour(games)
        wait = (now.replace(hour=hour, minute=0, second=0, microsecond=0) - now).total_seconds()
        # A run started by hand or by the daily timer (shortly before 4 PM) may wait for its time. GitHub's own
        # schedule fires often, so those runs only wait a short while.
        longest = 150 if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" else 45
        if wait > longest * 60:
            print("Too early; the next run does it.")
            return
        if wait > 0:
            print(f"Waiting {wait / 60:.0f} minutes for {hour}:00.", flush=True)
            time.sleep(wait)
    try:
        groups = load(day)
    except NotYet as e:
        print(e)
        return
    nets = goalies(groups)
    how = settings(day)
    thorough = how["model"] != MODEL
    prompt = prompt_for(day, groups, nets, how["searches"], thorough, FETCHES[thorough])
    if dry:
        print(how, "\n", prompt[:2600], "...\n", prompt[prompt.find("Before any search"):][:1500], "\n", [len(g["players"]) for g in groups], nets)
        return
    try:
        text, sources = claude(prompt, how["searches"], how["model"], how["effort"], FETCHES[thorough])
    except Failed as e:
        sys.exit(str(e))
    text, missed = unchecked(text)
    text, out_said = trailer(text, "Out tonight")
    text, back_said = trailer(text, "Back tonight")
    text, starters_said = trailer(text, "Starters")
    text = text.strip()
    if not picked(text, groups):
        sys.exit("Claude's answer didn't have three clear picks:\n" + text)
    if missed:
        print(f"Not checked: {missed}. The injury notes say so.")
    text = with_out_lines(text, out_lines(groups, UNAVAILABLE))
    try:        # extra facts for the app; the picks go out even if this part trips
        out, back, starters = news(groups, nets, out_said, back_said, starters_said, UNAVAILABLE)
    except Exception as e:
        print(f"Could not work out the out list and starters: {e}")
        out, back, starters = [], [], {}
    print(f"For the app: {len(out)} out, {len(back)} back, {len(starters)} starters")
    json.dump({"date": day, "text": text, "sources": sources, "out": out, "back": back, "starters": starters,
               "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")},
              open(OUT, "w"), ensure_ascii=False, indent=1)
    print(text)


if __name__ == "__main__":
    main()

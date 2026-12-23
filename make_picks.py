#!/usr/bin/env python3
"""Asks Claude for one set of Tims Hockey Challenge picks a day and writes picks.json, which the
Tims Scanner app reads. Runs at noon Toronto time from GitHub Actions.

Usage: make_picks.py [--dry-run]   (--dry-run prints the request and doesn't call Claude)
Needs ANTHROPIC_API_KEY. Does nothing if today's picks are already written."""
import concurrent.futures as cf, datetime, json, os, re, sys, time, urllib.error, urllib.request
from zoneinfo import ZoneInfo

GROUPS = "https://geekahedron.com/tools/hockey/data/today.json"
NHL = "https://api-web.nhle.com/v1/"
OUT = "picks.json"
MODEL = "claude-opus-5-6"
TORONTO = ZoneInfo("America/Toronto")
NOON = 12
SEARCHES = 12       # web searches Claude may run for the day's picks
RECHECK = 4         # extra searches when a pick is still unchecked after that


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


def minutes(toi):
    m, _, s = (toi or "0:00").partition(":")
    return int(m) + int(s or 0) / 60


def player_line(item, opponent, back_to_back, against):
    """One player's numbers over the full season (every team he played for) and his last 5 games."""
    team = item["team"]
    opp = opponent.get(team)
    if not opp:
        return None
    d = {"name": item["name"], "team": team, "opponent": opp,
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
    return d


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
    with cf.ThreadPoolExecutor(6) as ex:
        for i, g in enumerate(feed["groups"]):
            items = [p for p in g["players"] if p.get("pid") and p.get("available") is not False and not p.get("unavailable")]
            lines = [x for x in ex.map(lambda p: player_line(p, opponent, back, against), items) if x]
            groups.append({"group": g.get("id", i + 1), "players": lines})
    groups.sort(key=lambda g: g["group"])
    if len(groups) != 3 or not all(g["players"] for g in groups):
        raise NotYet("Not every group has players left to pick. Will try again later.")
    return groups


def prompt_for(day, groups):
    return f"""You help people with the Tim Hortons NHL Hockey Challenge: pick one player from each group; a pick wins if that player scores a goal tonight ({day}). For each group, choose the player most likely to score. First narrow each group to its best one or two from the numbers. Then check current news for injuries, scratches and line changes for those finalists, and skip anyone ruled out. You have {SEARCHES} web searches in total. Run them one at a time, never several at once, because a search that fails still uses one up. Cover the top choice in all three groups before looking up anyone else. Weigh goals per game most, then recent form, power-play role, ice time and the opponent's goals against.

Data (NHL stats, full season):
{json.dumps(groups, ensure_ascii=False)}

Answer in plain text, no markdown symbols. Format:
Pick #1: Name (TEAM) - reason
Pick #2: Name (TEAM) - reason
Pick #3: Name (TEAM) - reason
Each reason is two or three short sentences in everyday language: the main facts behind the choice (scoring, recent form, power play, opponent, any news you found), and why this player over the next best one in the group.
Injury notes: one short line per injury, scratch or pick you could not check, or "None found".
{LAST_LINE}
Start your answer directly with "Pick #1:" and don't mention your searches or tools."""


LAST_LINE = """Then end with one last line, exactly "Unchecked picks: none", or "Unchecked picks:" followed by the numbers of the picks you could not confirm are playing tonight from a search, for example "Unchecked picks: 3"."""


def unchecked(text):
    """Splits off the last line. Returns the answer without it, and the picks (1 to 3) Claude could not check."""
    found = list(re.finditer(r"^[ \t]*Unchecked picks?\s*:[^\n]*\n?", text, re.I | re.M))
    if not found:
        return text.strip(), []
    numbers = sorted({int(n) for n in re.findall(r"[1-3]", found[-1].group().split(":", 1)[1])})
    for m in reversed(found):
        text = text[:m.start()] + text[m.end():]
    return text.strip(), numbers


def recheck_prompt(day, text, numbers, groups):
    which = " and ".join(f"Pick #{n}" for n in numbers)
    data = [g for g in groups if g["group"] in numbers]
    return f"""Earlier today you made these picks for the Tim Hortons NHL Hockey Challenge (one player from each group; a pick wins if that player scores a goal tonight, {day}). You ran out of web searches before you could confirm that {which} is playing tonight:

{text}

Check current news (injuries, scratches, tonight's projected lineup) for {which} only. You have {RECHECK} web searches. Run them one at a time, never several at once. If that player is ruled out or doubtful, replace him with the next best player from his group in the data below, and say why in the reason.

Data for {which} (NHL stats, full season):
{json.dumps(data, ensure_ascii=False)}

Then write the complete answer again in plain text, no markdown symbols, in the same format: all three picks with their reasons, then Injury notes. Keep the picks you were not asked to check, and their reasons, word for word. Update the injury notes with what you found.
{LAST_LINE}
Start your answer directly with "Pick #1:" and don't mention your searches or tools."""


def ask(messages, searches):
    body = {"model": MODEL, "fallbacks": "default", "max_tokens": 16000, "output_config": {"effort": "medium"},
            "tools": [{"type": "web_search_20260318", "name": "web_search", "max_uses": searches}], "messages": messages}
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(), headers={
        "x-api-key": os.environ["ANTHROPIC_API_KEY"].strip(), "anthropic-version": "2026-10-21",
        "anthropic-beta": "server-side-fallback-2026-07-01", "content-type": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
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


def price(u):
    """Rough cost in US dollars at Claude Opus 5.6 list prices, plus one cent per web search."""
    tokens = (u.get("input_tokens", 0) * 4 + u.get("cache_creation_input_tokens", 0) * 5
              + u.get("cache_read_input_tokens", 0) * 0.2 + u.get("output_tokens", 0) * 20) / 1e6
    return tokens + 0.01 * (u.get("server_tool_use") or {}).get("web_search_requests", 0)


def answer_text(blocks):
    """What Claude wrote after its last search. Remarks made between searches are not part of the answer."""
    last = max((i for i, b in enumerate(blocks) if b["type"] != "text" and b["type"] != "thinking"), default=-1)
    after = "".join(b["text"] for b in blocks[last + 1:] if b["type"] == "text").strip()
    if re.search(r"Pick\s*#?\s*1\s*:", after):
        return after
    return "".join(b["text"] for b in blocks if b["type"] == "text").strip()


def claude(prompt, searches=SEARCHES):
    messages = [{"role": "user", "content": prompt}]
    blocks = []     # everything Claude wrote and found, also from before a pause
    cost = 0.0
    for _ in range(4):
        r = ask(messages, searches)
        cost += price(r.get("usage", {}))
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
        if not games_on(day):
            print("No NHL games today, so no picks.")
            return
        noon = now.replace(hour=NOON, minute=0, second=0, microsecond=0)
        wait = (noon - now).total_seconds()
        if wait > 45 * 60:
            print("Too early; the next run does it.")
            return
        if wait > 0:
            print(f"Waiting {wait / 60:.0f} minutes for noon.", flush=True)
            time.sleep(wait)
    try:
        groups = load(day)
    except NotYet as e:
        print(e)
        return
    prompt = prompt_for(day, groups)
    if dry:
        print(prompt[:1500], "...\n", [len(g["players"]) for g in groups])
        return
    try:
        text, sources = claude(prompt)
    except Failed as e:
        sys.exit(str(e))
    text, missed = unchecked(text)
    if not picked(text, groups):
        sys.exit("Claude's answer didn't have three clear picks:\n" + text)
    if missed:
        # One more try for a pick Claude could not check. If it goes wrong, the first answer stands.
        print(f"Not checked: {missed}. Asking Claude to check.", flush=True)
        try:
            again, more = claude(recheck_prompt(day, text, missed, groups), RECHECK)
            again, still = unchecked(again)
            if picked(again, groups):
                text = again
                sources = (sources + [s for s in more if s not in sources])[:6]
                print(f"Still not checked: {still}." if still else "All three picks checked.")
            else:
                print("The second answer didn't have three clear picks, so the first one stands.")
        except Failed as e:
            print(f"Couldn't check again ({e}), so the first answer stands.")
    json.dump({"date": day, "text": text, "sources": sources,
               "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")},
              open(OUT, "w"), ensure_ascii=False, indent=1)
    print(text)


main()

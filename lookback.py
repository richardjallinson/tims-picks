#!/usr/bin/env python3
"""Keeps every day's three groups and who scored, for the app's Look back page. No AI is called, so it's free.

history/days.json: {"days": {"2026-12-26": {"final": true, "groups": [[{"id", "name", "team", "goals"}, ...], ...]}}}

Until the day's first game starts the groups follow the helper site, because Tims redraws them. After that they
stay as they were. "goals" comes in once the player's game is over; it stays null when his game was called off."""
import datetime, json, os
import make_picks as mp

FILE = "history/days.json"
OVER, CALLED_OFF = ("FINAL", "OFF"), ("PPD", "CNCL", "SUSP")


def load():
    """The days so far. A file that can't be read stops the job, so it is never written over."""
    if not os.path.exists(FILE):
        return {}
    with open(FILE, encoding="utf-8") as f:
        return json.load(f)["days"]


def save(days):
    os.makedirs(os.path.dirname(FILE), exist_ok=True)
    lines = [f"{json.dumps(d)}: {json.dumps(days[d], ensure_ascii=False, separators=(',', ':'))}" for d in sorted(days)]
    with open(FILE, "w", encoding="utf-8") as f:
        f.write('{"days": {\n' + ",\n".join(lines) + "\n}}\n")


def start(g):
    return datetime.datetime.fromisoformat(g["startTimeUTC"].replace("Z", "+00:00"))


def capture(feed, day, games, now, old):
    """The day's groups from the helper site, or `old` when there is nothing newer to keep."""
    started = any(start(g) <= now for g in games)
    if feed.get("date") != day or (old and started):
        return old
    playing = {g[s]["abbrev"] for g in games for s in ("awayTeam", "homeTeam")}
    groups = [[], [], []]
    for i, g in enumerate(feed.get("groups") or []):
        n = int(g.get("id", i + 1)) - 1
        if n not in (0, 1, 2):
            continue
        for p in g["players"]:
            # Once games are on, the site marks players whose game has started as unavailable. They still belong here.
            gone = p.get("available") is False or p.get("unavailable")
            if p.get("pid") and p.get("team") in playing and (started or not gone):
                groups[n].append({"id": int(p["pid"]), "name": p["name"], "team": p["team"]})
    return {"final": False, "groups": groups} if all(groups) else old


def grade(entry, games):
    """Fills in the goals for every game that is over. The day is final once none are left to play."""
    over, off, goals = set(), set(), {}
    for g in games:
        teams = {g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"]}
        if g.get("gameScheduleState") in CALLED_OFF:
            off |= teams
        elif g.get("gameState") in OVER:
            over |= teams
            for x in g.get("goals") or []:
                if x["periodDescriptor"].get("periodType") != "SO":      # a shootout goal isn't his goal
                    goals[x["playerId"]] = goals.get(x["playerId"], 0) + 1
    for group in entry["groups"]:
        for p in group:
            p["goals"] = goals.get(p["id"], 0) if p["team"] in over else None
    entry["final"] = bool(games) and len(over | off) == len({g[s]["abbrev"] for g in games for s in ("awayTeam", "homeTeam")})


def scores(day):
    return [g for g in mp.get(f"{mp.NHL}score/{day}")["games"] if g.get("gameDate", day) == day]


def main():
    now = datetime.datetime.now(mp.TORONTO)
    day = now.date().isoformat()
    days = load()
    before = json.dumps(days, sort_keys=True)
    try:
        games = mp.games_on(day)
        entry = capture(mp.get(mp.GROUPS), day, games, now, days.get(day)) if games else None
        if entry:
            days[day] = entry
    except Exception as e:          # a site is down: the next run tries again
        print(f"Couldn't get today's groups: {e!r}")
    for d, entry in days.items():
        if not entry["final"]:
            try:
                grade(entry, scores(d))
            except Exception as e:
                print(f"Couldn't get the scores for {d}: {e!r}")
    for d in sorted(days)[-3:]:
        print(d, "final" if days[d]["final"] else "open", [f"{sum(bool(p.get('goals')) for p in g)} of {len(g)}" for g in days[d]["groups"]])
    if json.dumps(days, sort_keys=True) != before:
        save(days)


if __name__ == "__main__":
    main()

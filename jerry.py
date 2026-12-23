#!/usr/bin/env python3
"""Lets Jerry (ChatGPT) take part. Costs nothing: it never calls an AI.

jerry/groups.json    written here: today's groups and stats, for Jerry to pick from
jerry/picks.csv      written by Jerry: date,group,player,team,reason
jerry/accepted.json  written here: every pick that passed the checks. The app only reads this file, so a
                     bad, late or missing row in picks.csv never reaches it.

A pick counts when it is for today, the player is in that group, and his game hadn't started when the
file was saved. A later row for the same group replaces the earlier one until that player's game starts."""
import csv, datetime, json, os, re, subprocess, unicodedata
import make_picks as mp

GROUPS, PICKS, ACCEPTED = "jerry/groups.json", "jerry/picks.csv", "jerry/accepted.json"


def read_json(path, empty):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else empty
    except (OSError, ValueError):
        return empty


def write_json(path, d):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
        f.write("\n")


def norm(s):
    s = unicodedata.normalize("NFKD", s.replace("ø", "o").replace("Ø", "O")).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z]+", " ", s).split())


def saved_at(path):
    """When GitHub got the last change to a file, so a slow job doesn't make a pick late."""
    try:
        t = subprocess.run(["git", "log", "-1", "--format=%cI", "--", path], capture_output=True, text=True, check=True).stdout.strip()
        return datetime.datetime.fromisoformat(t)
    except (OSError, ValueError, subprocess.CalledProcessError):
        return datetime.datetime.now(datetime.timezone.utc)


def feed_groups(day):
    """Everyone in today's groups with his NHL number: {1: [{"id", "name", "team"}], ...}. Empty when they aren't out."""
    feed = mp.get(mp.GROUPS)
    if feed.get("date") != day:
        return {}
    return {int(g.get("id", i + 1)): [{"id": int(p["pid"]), "name": p["name"], "team": p["team"]} for p in g["players"] if p.get("pid")]
            for i, g in enumerate(feed["groups"])}


def publish_groups(day, now):
    """Writes groups.json once the day's groups are out. Returns it, or None."""
    old = read_json(GROUPS, {})
    if old.get("date") == day:
        return old
    try:
        ids = {(g, p["name"], p["team"]): p["id"] for g, ps in feed_groups(day).items() for p in ps}
        if not ids:
            raise mp.NotYet("Today's groups aren't out yet.")
        groups = mp.load(day)
    except mp.NotYet as e:
        print(e)
        return None
    except Exception as e:      # a site is down: the next run tries again
        print(f"Couldn't get today's groups: {e!r}")
        return None
    for g in groups:
        g["group"] = int(g["group"])
        for p in g["players"]:
            p["id"] = ids.get((g["group"], p["name"], p["team"]))
    new = {"date": day, "updated": now.isoformat(timespec="seconds"),
           "source": "Groups: geekahedron.com. Stats: NHL.", "groups": groups}
    write_json(GROUPS, new)
    print(f"Groups published for {day}: {[len(g['players']) for g in groups]}")
    return new


def rows(path):
    """Jerry's rows as lists of five. Anything that isn't a row is skipped."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().replace("\0", "").splitlines()
    except OSError:
        return
    for line in lines:
        try:
            r = [c.strip() for c in next(csv.reader([line], skipinitialspace=True), [])]
        except csv.Error:
            continue
        if len(r) >= 3 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", r[0]):
            r += [""] * (5 - len(r))
            yield r[:4] + [", ".join(c for c in r[4:] if c)]      # a comma in the reason without quotes


def find(name, team, players):
    n = norm(name)
    hits = [p for p in players if norm(p["name"]) == n]
    if not hits and len(n.split()) > 1:         # "J. Drury", "Mitchell Marner"
        first, last = n.split()[0], n.split()[-1]
        hits = [p for p in players if norm(p["name"]).split()[-1] == last and norm(p["name"])[0] == first[0]]
    if len(hits) > 1:
        hits = [p for p in hits if p["team"] == team.upper()] or hits
    return hits[0] if len({p["id"] for p in hits}) == 1 else None


def check(day, wanted, pools, games, when, before):
    """Today's accepted picks and what was wrong with the others. `before` is what was accepted earlier today."""
    accepted = {p["group"]: p for p in before}
    playing = {}
    for g in games:
        a, h = g["awayTeam"]["abbrev"], g["homeTeam"]["abbrev"]
        start = datetime.datetime.fromisoformat(g["startTimeUTC"].replace("Z", "+00:00"))
        playing[a], playing[h] = (h, True, start), (a, False, start)
    latest, problems = {}, []
    for d, group, name, team, reason in wanted:
        if d != day:
            continue
        m = re.search(r"[1-3]", group)
        if not m or len(re.findall(r"\d+", group)) != 1 or not re.search(r"(?<!\d)[1-3](?!\d)", group):
            problems.append(f'"{group[:20]}" is not a group. Use 1, 2 or 3.')
            continue
        latest[int(m.group())] = (name, team, reason)
    for g, (name, team, reason) in sorted(latest.items()):
        old = accepted.get(g)
        p = find(name, team, pools.get(g, []))
        if not p:
            problems.append(f"Pick {g}: {name[:40]} is not in group {g} today.")
            continue
        if old and old["id"] == p["id"]:
            continue
        if p["team"] not in playing:
            problems.append(f"Pick {g}: {p['name']} has no game today.")
            continue
        opponent, away, start = playing[p["team"]]
        if when >= start:
            problems.append(f"Pick {g}: {p['name']}'s game had already started.")
            continue
        if old and old["team"] in playing and when >= playing[old["team"]][2]:
            problems.append(f"Pick {g}: {old['name']}'s game has started, so he can't be changed.")
            continue
        reason = re.sub(r"https?://\S+|[\x00-\x1f]", "", reason).strip()
        accepted[g] = {"group": g, "id": p["id"], "name": p["name"], "team": p["team"], "opponent": opponent, "away": away,
                       "reason": reason if len(reason) <= 400 else reason[:399].rstrip() + "…",
                       "saved": when.isoformat(timespec="seconds")}
    return [accepted[g] for g in sorted(accepted)], problems


def main():
    now = datetime.datetime.now(mp.TORONTO)
    day = now.date().isoformat()
    games = mp.games_on(day)
    if not games:
        print("No NHL games today.")
        return
    published = publish_groups(day, now)
    wanted = [r for r in rows(PICKS) if r[0] == day]
    if not wanted:
        print("No picks from Jerry for today yet.")
        return
    # A player counts if he was in the group when it was published or is in it now: Tims redraws groups.
    pools = {g["group"]: [p for p in g["players"] if p.get("id")] for g in (published or {}).get("groups", [])}
    try:
        for g, ps in feed_groups(day).items():
            pools[g] = pools.get(g, []) + ps
    except Exception as e:
        print(f"Couldn't read the groups again: {e}")
    if not pools:
        print("No groups to check the picks against. The next run tries again.")
        return
    book = read_json(ACCEPTED, {})
    days = book.get("days") if isinstance(book.get("days"), dict) else {}
    picks, problems = check(day, wanted, pools, games, saved_at(PICKS), days.get(day, []))
    print("Accepted:", ", ".join(f"{p['group']} {p['name']}" for p in picks) or "none")
    for x in problems:
        print("Problem:", x)
    if picks != days.get(day, []) or problems != book.get("problems", []) or book.get("checked") != day:
        if picks:
            days[day] = picks
        write_json(ACCEPTED, {"checked": day, "problems": problems, "days": days})


if __name__ == "__main__":
    main()

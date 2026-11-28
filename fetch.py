# Builds the data for every card in config.json (or config.example.json) and prints one small JSON
# for the widget. Stdlib only. A card is one of:
#   {"title", "url" (+ optional "headers"), "fields": [{"label", "path", "format", "unit", "decimals"}]}
#   {"title", "command", "fields": [...]}            (output parsed as JSON, otherwise used as text)
#   {"type": "nba-player", "player": "Stephen Curry"} (a name or an ESPN athlete id)
# Top level: "lang" (en/mn) and "top", "left", "width" (pixels) for where the cards sit.
# To find a field's "path": python3 fetch.py --paths <url or command>
# Any card may also have "every" (seconds between fetches) and "link" (a page to open on click).
# Each card's last good result is kept in .cache.json: reused while "every" has not passed, and
# shown (marked stale) when the source is unreachable.
import concurrent.futures as cf, datetime as dt, json, os, subprocess, time, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
E = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
CACHE = os.path.join(HERE, ".player-ids.json")
RESULTS = os.path.join(HERE, ".cache.json")  # card config -> {"at": unix time, "card": last good result}  # name -> ESPN id

def get(url, headers=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **(headers or {})}), timeout=10) as r:
            return json.load(r)
    except Exception:
        return None

def player_id(query):
    """ESPN athlete id for a name (first NBA match of ESPN's search), cached so it is searched once."""
    query = query.strip()
    if query.isdigit(): return query
    try: cache = json.load(open(CACHE))
    except Exception: cache = {}
    key = query.lower()
    if key not in cache:
        d = get("https://site.web.api.espn.com/apis/search/v2?type=player&limit=10&query=" + urllib.parse.quote(query)) or {}
        hit = next((c for r in d.get("results", []) for c in r.get("contents", []) if c.get("defaultLeagueSlug") == "nba"), None)
        if not hit: return None
        cache[key] = hit["uid"].rsplit("a:", 1)[-1]
        try: json.dump(cache, open(CACHE, "w"))
        except Exception: pass
    return cache[key]

def games_log(A):
    d = get(f"{A}/gamelog")
    if not d: return None
    L = d.get("labels", [])
    out = []
    for st in d.get("seasonTypes", [])[:1]:
        for c in st.get("categories", []):
            for e in c.get("events", []):
                m = d["events"].get(e["eventId"], {})
                g = dict(zip(L, e["stats"]))
                out.append({"date": m.get("gameDate"), "at": m.get("atVs"), "opp": (m.get("opponent") or {}).get("abbreviation"),
                            "res": m.get("gameResult"), "score": m.get("score"),
                            **{k.lower(): g.get(k) for k in ("MIN", "PTS", "REB", "AST", "STL", "BLK", "TO", "FG", "3PT", "FT")}})
    out.sort(key=lambda x: x["date"] or "", reverse=True)
    return out  # whole season, newest first (~82 rows max)

def live_game(pid, team_id):
    """The player's line in the team's live game, or in one that ended < 12h ago. None when there is neither."""
    sched = get(f"{E}/teams/{team_id}/schedule")
    if not sched: return None
    now = dt.datetime.now(dt.timezone.utc)
    events = sched.get("events", [])
    live = [e for e in events if e["competitions"][0]["status"]["type"]["state"] == "in"]
    recent = [e for e in events if e["competitions"][0]["status"]["type"]["completed"]
              and now - dt.datetime.fromisoformat(e["date"].replace("Z", "+00:00")) < dt.timedelta(hours=12)]
    e = (live or recent[-1:] or [None])[0]
    d = e and get(f"{E}/summary?event={e['id']}")
    if not d: return None
    comp = d["header"]["competitions"][0]
    line = None
    for t in d.get("boxscore", {}).get("players", []):
        if t["team"]["id"] != team_id: continue
        block = t["statistics"][0]
        for a in block["athletes"]:
            if a["athlete"]["id"] == pid and a.get("stats"):
                line = dict(zip(block["labels"], a["stats"]))
    us = next((c for c in comp["competitors"] if c["team"]["id"] == team_id), None)
    them = next((c for c in comp["competitors"] if c is not us), None)
    if not (us and them): return None
    return {"state": comp["status"]["type"].get("state"), "detail": comp["status"]["type"].get("shortDetail"),
            "opp": them["team"]["abbreviation"], "home": us.get("homeAway") == "home",
            "us": us.get("score"), "them": them.get("score"), "line": line}

def nba_player(query):
    pid = player_id(query)
    if not pid: return {"error": "notFound", "query": query}
    A = f"https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{pid}"
    a = (get(A) or {}).get("athlete")
    if not a: return {"error": "unreachable"}  # the widget keeps this card's last data
    t = a.get("team") or {}
    inj = (a.get("injuries") or [None])[0]
    ov = get(f"{A}/overview")
    return {
        "player": {"name": a.get("displayName"), "short": a.get("lastName") or a.get("displayName"),
                   "jersey": a.get("jersey"), "pos": (a.get("position") or {}).get("abbreviation"),
                   "headshot": (a.get("headshot") or {}).get("href"), "team": t.get("abbreviation"),
                   "color": t.get("color"), "alt": t.get("alternateColor")},
        "games": games_log(A),
        "live": live_game(pid, t["id"]) if t.get("id") else None,
        "stats": ov.get("statistics") if ov else None,
        "injury": inj and {"status": inj.get("status"), "note": inj.get("shortComment")},
    }

def pluck(obj, path):
    """Value at a dotted path such as "bitcoin.usd" or "items.0.name"; "" is the whole value."""
    for part in filter(None, str(path or "").split(".")):
        obj = obj[int(part)] if isinstance(obj, list) else obj[part]
    return obj

def fields_card(c):
    if c.get("url"):
        raw = get(c["url"], c.get("headers"))
        if raw is None: return {"error": "unreachable"}
    else:
        out = subprocess.run(c["command"], shell=True, capture_output=True, text=True, timeout=20).stdout.strip()
        try: raw = json.loads(out)
        except ValueError: raw = out
    fields = []
    for f in c.get("fields") or [{}]:
        try: v = pluck(raw, f.get("path"))
        except (KeyError, IndexError, ValueError, TypeError): v = None
        if isinstance(v, (dict, list)): v = json.dumps(v, ensure_ascii=False)[:60]
        fields.append({**f, "value": v})
    return {"fields": fields}

def card(c):
    base = {"type": c.get("type") or "fields", "title": c.get("title"), "color": c.get("color"), "link": c.get("link")}
    try:
        if base["type"] == "nba-player": return {**base, **nba_player(str(c.get("player") or "Stephen Curry"))}
        if not (c.get("url") or c.get("command")): return {**base, "error": "noSource"}
        return {**base, **fields_card(c)}
    except Exception as e:
        return {**base, "error": "failed", "detail": str(e)[:120]}

def main():
    for name in ("config.json", "config.example.json"):
        path = os.path.join(HERE, name)
        if os.path.exists(path):
            try: cfg = json.load(open(path, encoding="utf-8"))
            except ValueError as e: return {"error": "config", "detail": f"{name}: {e}"}
            break
    else:
        return {"error": "config", "detail": "config.json not found"}
    cards = [c for c in cfg.get("cards") or [] if isinstance(c, dict)]
    try: old = json.load(open(RESULTS))
    except Exception: old = {}
    now = int(time.time())
    keys = [json.dumps(c, sort_keys=True) for c in cards]

    def one(i):
        hit = old.get(keys[i])
        try: every = float(cards[i].get("every") or 0)
        except (TypeError, ValueError): every = 0
        if hit and now - hit["at"] < every: return hit["card"], hit
        r = card(cards[i])
        if r.get("error") == "unreachable" and hit: return {**hit["card"], "stale": True}, hit
        r["updated"] = now
        return r, (None if r.get("error") else {"at": now, "card": r})

    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        done = list(ex.map(one, range(len(cards))))
    keep = {k: h for k, (_, h) in zip(keys, done) if h}  # only cards still in the config
    try:
        with open(RESULTS + ".tmp", "w") as f: json.dump(keep, f, ensure_ascii=False)
        os.replace(RESULTS + ".tmp", RESULTS)
    except OSError: pass
    return {"lang": cfg.get("lang", "en"), "cards": [r for r, _ in done], **{k: cfg[k] for k in ("top", "left", "width") if k in cfg}}

def paths(obj, prefix=""):
    """Every leaf path in a JSON value with its value; lists show their first 3 items."""
    if isinstance(obj, dict):
        for k, v in obj.items(): yield from paths(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:3]): yield from paths(v, f"{prefix}.{i}" if prefix else str(i))
    else:
        yield prefix, obj

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 2 and sys.argv[1] == "--paths":
        src = " ".join(sys.argv[2:])
        if src.startswith(("http://", "https://")): raw = get(src)
        else:
            out = subprocess.run(src, shell=True, capture_output=True, text=True, timeout=20).stdout.strip()
            try: raw = json.loads(out)
            except ValueError: raw = out
        if raw is None: sys.exit("Could not fetch that URL (or it is not JSON).")
        for k, v in paths(raw): print(f"{k or '(whole output)'}  =  {json.dumps(v, ensure_ascii=False)[:80]}")
    else:
        print(json.dumps(main(), ensure_ascii=False))

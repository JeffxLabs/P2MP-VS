#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build the per-week analytics bundle and the site manifest from the captured leaderboards.

Input : data/weeks/<id>/{mon,tue,wed,thu,fri,sat,week}.json   (rank, player, alliance_tag, ... points)
        data/weeks/<id>/capture.json, capture_qa.json            (optional, written by capture_all.py)
        data/weeks/<id>/duel_summary.json                        (optional legacy official totals)
        data/weeks/<id>/meta.json                                (optional overrides: opponent server, notes)
Output: data/weeks/<id>/week_summary.json   analytics for the week (the site reads the .js twin)
        data/weeks/<id>/week_data.js        window.VS_WEEKS["<id>"] = {...}
        data/manifest.json / manifest.js    window.VS_MANIFEST = [...] newest last, with data_version hashes

Usage:
  python3 pipeline/build_week.py 2026-10-03 [--profile p1mp] [--opp-server 119]
  python3 pipeline/build_week.py --all
"""
import argparse
from datetime import date, datetime, timedelta, timezone
import difflib
import hashlib
import json
import os
import re
import unicodedata
from collections import Counter

from aliases import apply as alias_name

SERVER_TZ = timezone(timedelta(hours=-2))

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(PIPELINE_DIR)
DATA_DIR = os.path.join(BASE_DIR, "data")
WEEKS_DIR = os.path.join(DATA_DIR, "weeks")

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat"]
WINS = {"mon": 1, "tue": 2, "wed": 2, "thu": 2, "fri": 2, "sat": 4}
TOTAL_WINS = 13
QUOTA = 11_400_000
TIERS = [  # (min weekly points, id) — ids are translated on the site
    (100_000_000, "titan"), (50_000_000, "high"), (20_000_000, "core"),
    (QUOTA, "quota_met"), (11_000_000, "near_quota"), (0, "passenger"),
]


def name_key(name):
    return "".join(ch for ch in unicodedata.normalize("NFKC", name or "") if ch.isalnum()).casefold()


def fold_key(k):
    return (k or "").replace("0", "o").replace("1", "l").replace("i", "l")


def load(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def tier_of(points):
    for floor, tid in TIERS:
        if points >= floor:
            return tid
    return "passenger"


def match_to_weekly(rows, weekly_by_key, weekly_rows, weekly_by_pid=None):
    """Map each daily row to a weekly-board player key: exact player_id first (when both have IDs),
    then exact letter/digit core, then the most similar name in the same alliance whose weekly total
    can contain the day's points."""
    out = {}
    for r in rows:
        pid = str(r.get("player_id") or "").strip()
        if pid and weekly_by_pid and pid in weekly_by_pid:
            wk_key = name_key(weekly_by_pid[pid]["player"])
            if wk_key:
                out[r["rank"]] = wk_key
                continue
        k = name_key(r["player"])
        if k and k in weekly_by_key:
            out[r["rank"]] = k
            continue
        best, best_ratio = None, 0.0
        for w in weekly_rows:
            if w["alliance_tag"] != r["alliance_tag"] or (w["points"] or 0) < (r["points"] or 0):
                continue
            ratio = difflib.SequenceMatcher(None, k, name_key(w["player"])).ratio()
            if ratio > best_ratio:
                best, best_ratio = name_key(w["player"]), ratio
        if best and best_ratio >= 0.8:
            out[r["rank"]] = best
        else:
            out[r["rank"]] = k or f"#{r['rank']}"
    return out


def set_quota(profile):
    """Weekly quota is an alliance rule: profile weekly_quota / near_quota (default 11.4M / 11.0M)."""
    global QUOTA, TIERS
    QUOTA = int(profile.get("weekly_quota", 11_400_000))
    near = int(profile.get("near_quota", QUOTA - 400_000))
    TIERS = [(100_000_000, "titan"), (50_000_000, "high"), (20_000_000, "core"),
             (QUOTA, "quota_met"), (near, "near_quota"), (0, "passenger")]


def build(week_id, profile, opp_server=None):
    set_quota(profile)
    wdir = os.path.join(WEEKS_DIR, week_id)
    meta_over = load(os.path.join(wdir, "meta.json"), {}) or {}
    home = profile["home_tag"]
    boards = {t: load(os.path.join(wdir, f"{t}.json"), []) for t in DAYS + ["week"]}
    # Opponent hint (meta.json opponent_tag/opponent_name): OCR can mangle the bracketed tag
    # (e.g. "[JKRS]JOKERS" read as "UKRSJJOKERS"), so untagged rows whose alliance text is close to the
    # hinted "[TAG]Name" are assigned to it.
    hint_tag, hint_name = meta_over.get("opponent_tag"), meta_over.get("opponent_name", "")
    hint_core = re.sub(r"[^A-Z0-9]", "", f"{hint_tag}{hint_name}".upper()) if hint_tag else ""
    for rows in boards.values():
        for r in rows:
            if hint_tag and r["alliance_tag"] != home:
                raw_core = re.sub(r"[^A-Z0-9]", "", (r.get("alliance") or "").upper())
                if r["alliance_tag"] == hint_tag or (raw_core and difflib.SequenceMatcher(
                        None, raw_core, hint_core).ratio() >= 0.75):
                    r["alliance_tag"], r["alliance_name"] = hint_tag, hint_name
                    r["alliance"] = f"[{hint_tag}] {hint_name}"
            r["player"] = alias_name(r["player"], r.get("alliance", ""))
    has_weekly_board = bool(boards["week"])
    if not has_weekly_board and any(boards[d] for d in DAYS):
        agg = {}
        for d in DAYS:
            for r in boards[d]:
                k = name_key(r["player"])
                if not k:
                    continue
                cur = agg.get(k)
                pts = r.get("points") or 0
                if cur is None:
                    item = {
                        "player": r["player"],
                        "points": pts,
                        "alliance": r.get("alliance", ""),
                        "alliance_tag": r.get("alliance_tag", ""),
                        "alliance_name": r.get("alliance_name", ""),
                        "raw": "synthesized_from_days",
                    }
                    if r.get("player_id"):
                        item["player_id"] = str(r["player_id"])
                    agg[k] = item
                else:
                    cur["points"] += pts
                    if len(r["player"]) >= len(cur["player"]):
                        cur["player"] = r["player"]
                    if r.get("player_id") and not cur.get("player_id"):
                        cur["player_id"] = str(r["player_id"])
                    for fld in ("alliance", "alliance_tag", "alliance_name"):
                        if r.get(fld):
                            cur[fld] = r[fld]
        synth = sorted(agg.values(), key=lambda x: (-x["points"], x["player"].casefold()))
        for idx, row in enumerate(synth, 1):
            row["rank"] = idx
        boards["week"] = synth
    capture = load(os.path.join(wdir, "capture.json"), {}) or {}
    qa = load(os.path.join(wdir, "capture_qa.json"), {}) or {}
    legacy = load(os.path.join(wdir, "duel_summary.json"), {}) or {}
    meta_over = load(os.path.join(wdir, "meta.json"), {}) or {}
    home = profile["home_tag"]

    # Opponent = the non-home alliance with the most weekly points
    tag_pts = Counter()
    tag_name = {}
    for r in boards["week"]:
        if r["alliance_tag"] and r["alliance_tag"] != home:
            tag_pts[r["alliance_tag"]] += r["points"] or 0
            tag_name.setdefault(r["alliance_tag"], r["alliance_name"])
    opp = tag_pts.most_common(1)[0][0] if tag_pts else ""
    opp_name = tag_name.get(opp, "")
    opp_server = opp_server or meta_over.get("opponent_server") or \
        (legacy.get("opponent_alliance", {}) or {}).get("server") or ""
    if opp_server and not str(opp_server).upper().startswith("S"):
        opp_server = f"S{opp_server}"

    # Tabs that were still changing while being read (rescanned and merged at capture time). This only
    # affects the checksum: a capture is always the week's final record, because boards are read shortly
    # before the midnight server reset (UTC-2), after which the in-game rankings disappear.
    live = set(capture.get("live_tabs", meta_over.get("live_tabs", [])))

    # ---- stages
    stages = []
    score = {"home": 0, "opp": 0}
    for d in DAYS:
        rows = boards[d]
        hp = sum(r["points"] or 0 for r in rows if r["alliance_tag"] == home)
        op = sum(r["points"] or 0 for r in rows if r["alliance_tag"] == opp)
        hn = sum(1 for r in rows if r["alliance_tag"] == home)
        on = sum(1 for r in rows if r["alliance_tag"] == opp)
        status = "pending" if not rows else "final"
        official = next((x for x in (legacy.get("daily_stages") or meta_over.get("daily_stages") or [])
                         if x.get("day") == d), None)
        if official:
            if official.get("home_points") is not None and official.get("opp_points") is not None:
                hp, op = official["home_points"], official["opp_points"]
            elif official.get("p1mp_points") is not None and official.get("obs_points") is not None:
                # Legacy weeks recorded the official alliance stage scores; prefer them to leaderboard sums
                hp, op = official["p1mp_points"], official["obs_points"]
        winner = None
        if official and official.get("winner") in ("home", "opp", home, opp):
            winner = "home" if official["winner"] in ("home", home) else "opp"
        elif rows:
            winner = "home" if hp > op else ("opp" if op > hp else "tie")
        if status == "final" and winner in ("home", "opp"):
            score[winner] += WINS[d]
        mvp_h = next((r for r in rows if r["alliance_tag"] == home), None)
        mvp_o = next((r for r in rows if r["alliance_tag"] == opp), None)
        hpts = sorted((r["points"] or 0 for r in rows if r["alliance_tag"] == home), reverse=True)
        stages.append({
            "day": d, "stage": DAYS.index(d) + 1, "wins": WINS[d], "status": status,
            "home_points": hp, "opp_points": op, "home_players": hn, "opp_players": on,
            "winner": winner, "margin": abs(hp - op),
            "home_share": round(hp / (hp + op) * 100, 2) if hp + op else None,
            "home_top10_share": round(sum(hpts[:10]) / hp * 100, 1) if hp else None,
            "home_median": hpts[len(hpts) // 2] if hpts else 0,
            "mvp_home": {"player": mvp_h["player"], "points": mvp_h["points"], "rank": mvp_h["rank"]} if mvp_h else None,
            "mvp_opp": {"player": mvp_o["player"], "points": mvp_o["points"], "rank": mvp_o["rank"]} if mvp_o else None,
        })
    remaining = sum(WINS[s["day"]] for s in stages if s["status"] != "final")
    to_clinch = TOTAL_WINS // 2 + 1
    decided = None
    if score["home"] >= to_clinch:
        decided = "home"
    elif score["opp"] >= to_clinch:
        decided = "opp"
    leading_live = {s["day"]: s["winner"] for s in stages if s["status"] == "live"}

    # ---- players (both alliances, keyed on the weekly board)
    weekly = boards["week"]
    weekly_by_key = {name_key(r["player"]): r for r in weekly if r["player"]}
    weekly_by_pid = {str(r["player_id"]).strip(): r for r in weekly if r.get("player_id")}
    day_maps = {d: match_to_weekly(boards[d], weekly_by_key, weekly, weekly_by_pid=weekly_by_pid) for d in DAYS}
    players = {}
    for r in weekly:
        k = name_key(r["player"]) or f"#{r['rank']}"
        p_entry = {"key": k, "player": r["player"], "tag": r["alliance_tag"], "alliance": r["alliance_name"],
                   "weekly_points": r["points"] or 0, "weekly_rank": r["rank"], "days": {}}
        if r.get("player_id"):
            p_entry["player_id"] = str(r["player_id"]).strip()
        players[k] = p_entry
    for d in DAYS:
        tag_rank = Counter()
        for r in boards[d]:
            tag_rank[r["alliance_tag"]] += 1
            k = day_maps[d][r["rank"]]
            p = players.get(k)
            if p is None:
                # On a day board but not on the weekly board (left / renamed before the weekly capture)
                p = players[k] = {"key": k, "player": r["player"], "tag": r["alliance_tag"],
                                  "alliance": r["alliance_name"], "weekly_points": 0, "weekly_rank": None,
                                  "days": {}, "not_on_weekly": True}
            if r.get("player_id") and not p.get("player_id"):
                p["player_id"] = str(r["player_id"]).strip()
            p["days"][d] = {"points": r["points"] or 0, "rank": r["rank"],
                            "alliance_rank": tag_rank[r["alliance_tag"]], "tag": r["alliance_tag"]}

    # ---- optional full alliance roster merge (includes 0-point members and mid-week join metadata)
    roster_doc = load(os.path.join(wdir, "roster.json"), None)
    roster_members = (roster_doc or {}).get("members") or []
    roster_snap_days = []
    manual_new = {name_key(x) for x in meta_over.get("new_members", [])}
    if roster_members:
        mon_date = date.fromisoformat(week_id) - timedelta(days=5)
        mon_start_ms = int(datetime(mon_date.year, mon_date.month, mon_date.day, tzinfo=SERVER_TZ).timestamp() * 1000)
        daily_snaps = (roster_doc or {}).get("daily_snapshots") or {}
        roster_snap_days = [d for d in DAYS if d in daily_snaps]

        home_by_pid = {p["player_id"]: k for k, p in players.items() if p["tag"] == home and p.get("player_id")}
        home_by_key = {k: k for k, p in players.items() if p["tag"] == home}
        matched_home_keys = set()

        for idx, rm in enumerate(roster_members):
            pid = str(rm.get("player_id") or "").strip()
            raw_name = str(rm.get("player") or "")
            canon_name = alias_name(raw_name, f"[{home}] {profile['home_name']}")
            canon_name = meta_over.get("reviewed_aliases", {}).get(home, {}).get(canon_name, canon_name)
            nk = name_key(canon_name)

            mk = None
            if pid and pid in home_by_pid:
                mk = home_by_pid[pid]
            elif nk and nk in home_by_key:
                mk = home_by_key[nk]
            elif nk:
                fk = fold_key(nk)
                fold_hits = [hk for hk in home_by_key if hk not in matched_home_keys and fold_key(hk) == fk]
                if len(fold_hits) == 1:
                    mk = fold_hits[0]

            if mk is not None:
                p = players[mk]
                matched_home_keys.add(mk)
                p["in_roster"] = True
                if pid and not p.get("player_id"):
                    p["player_id"] = pid
            else:
                base_k = nk or (f"pid{pid}" if pid else f"member{idx + 1}")
                new_k = base_k
                if new_k in players:
                    cand = f"{base_k}_{pid[-4:]}" if pid else f"{base_k}_{idx + 1}"
                    while cand in players:
                        idx += 1
                        cand = f"{base_k}_{idx}"
                    new_k = cand
                p = players[new_k] = {
                    "key": new_k,
                    "player": canon_name or raw_name or f"Member {pid or idx + 1}",
                    "tag": home,
                    "alliance": profile["home_name"],
                    "weekly_points": 0,
                    "weekly_rank": None,
                    "days": {},
                    "in_roster": True,
                    "no_vs_points": True,
                    **({"player_id": pid} if pid else {}),
                }
                matched_home_keys.add(new_k)
                home_by_key[new_k] = new_k
                if pid:
                    home_by_pid[pid] = new_k

            p["roster_rank"] = rm.get("rank")
            p["power"] = rm.get("power")
            p["castle_level"] = rm.get("castle_level")
            p["active_value"] = rm.get("active_value")
            p["first_seen_day"] = rm.get("first_seen_day")
            p["seen_days"] = rm.get("seen_days") or []
            if rm.get("join_at_server"):
                p["join_at_server"] = rm.get("join_at_server")
            if rm.get("logout_at_server"):
                p["logout_at_server"] = rm.get("logout_at_server")

            join_ms = rm.get("join_time_ms")
            if p["key"] in manual_new or (nk and nk in manual_new):
                p["new_member"] = True
                p["new_member_reason"] = "manual"
            elif isinstance(join_ms, (int, float)) and join_ms > 0:
                if join_ms >= mon_start_ms:
                    join_dt = datetime.fromtimestamp(join_ms / 1000.0, tz=SERVER_TZ).date()
                    p["new_member"] = True
                    p["joined_day"] = DAYS[min(5, max(0, (join_dt - mon_date).days))]
                    p["new_member_reason"] = "join_time"
                else:
                    p["new_member"] = False
            elif len(roster_snap_days) >= 2 and rm.get("first_seen_day") and rm.get("first_seen_day") != roster_snap_days[0]:
                p["new_member"] = True
                p["joined_day"] = rm["first_seen_day"]
                p["new_member_reason"] = "first_seen_snapshot"
            else:
                p["new_member"] = False

        if len(roster_members) >= 20:
            for k, p in players.items():
                if p["tag"] == home and k not in matched_home_keys:
                    p["not_on_weekly"] = True
                    p["left_roster"] = True

    def finish(tag):
        lst = [p for p in players.values() if p["tag"] == tag]
        lst.sort(key=lambda p: (bool(p.get("not_on_weekly")), -p["weekly_points"], -p.get("sum_days", 0), p["player"].casefold()))
        total = sum(p["weekly_points"] for p in lst) or 1
        rank = 0
        for p in lst:
            if p.get("not_on_weekly"):
                p["alliance_rank"] = None   # left before the weekly capture: no weekly rank
            else:
                rank += 1
                p["alliance_rank"] = rank
            p["share"] = round(p["weekly_points"] / total * 100, 2)
            pts = [p["days"].get(d, {}).get("points", 0) for d in DAYS]
            p["active_days"] = sum(1 for x in pts if x > 0)
            best = max(range(6), key=lambda i2: pts[i2])
            p["best_day"] = DAYS[best] if pts[best] > 0 else None
            p["sum_days"] = sum(pts)
            diff = p["weekly_points"] - p["sum_days"]
            # Days spent in another alliance count toward the weekly total but appear under that tag
            other = [d for d in DAYS if p["days"].get(d, {}).get("tag") not in (None, tag)]
            if p.get("not_on_weekly"):
                st = "left"         # on day boards only: no longer listed on the weekly board (left the alliance)
            elif diff == 0:
                st = "exact"
            elif diff > 0 and p["days"] and min(p["days"], key=DAYS.index) != "mon":
                st = "joined"       # first on a day board after Monday: points from before joining are in the weekly total only
            elif live and diff > 0:
                st = "live"         # today's points kept growing between the day and weekly scans
            elif other:
                st = "alliance_change"
            else:
                st = "mismatch"
            p["check"] = {"diff": diff, "status": st}
            p["tier"] = tier_of(p["weekly_points"])
            p["new_member"] = bool(p.get("new_member")) or (p["key"] in manual_new)
            p["quota_met"] = p["weekly_points"] >= QUOTA
            p["deficit"] = max(0, QUOTA - p["weekly_points"])
            # Day-to-day consistency: coefficient of variation of the six days (lower = steadier)
            mean = sum(pts) / 6
            p["consistency"] = round((sum((x - mean) ** 2 for x in pts) / 6) ** 0.5 / mean, 3) if mean else None
        return lst

    home_members = finish(home)
    opp_members = finish(opp)
    others = [p for p in players.values() if p["tag"] not in (home, opp)]

    checks = Counter(p["check"]["status"] for p in home_members + opp_members)
    integrity = {"tabs": {}, "checksum": dict(checks),
                 "checksum_issues": [{"player": p["player"], "tag": p["tag"], "weekly": p["weekly_points"],
                                      "sum_days": p["sum_days"], "diff": p["check"]["diff"],
                                      "status": p["check"]["status"]}
                                     for p in home_members + opp_members if p["check"]["status"] not in ("exact", "live", "left", "joined")]}
    for t in DAYS + ["week"]:
        rows = boards[t]
        ranks = [r["rank"] for r in rows]
        integrity["tabs"][t] = {
            "rows": len(rows),
            "contiguous": ranks == list(range(1, len(rows) + 1)),
            "points_descending": all((a["points"] or 0) >= (b["points"] or 0) for a, b in zip(rows, rows[1:])),
            "missing_points": sum(1 for r in rows if r["points"] is None),
            "missing_names": sum(1 for r in rows if not r["player"]),
            "unresolved": (qa.get("tabs", {}).get(t, {}) or {}).get("unresolved", {}),
            "live": t in live,
        }

    current = [p for p in home_members if not p.get("not_on_weekly")]
    # ---- snapshot time of each board: last archived frame of that tab, else the QA log, else meta.json
    shots_index = load(os.path.join(wdir, "screenshots", "index.json"), {}) or {}
    snapshots = {}
    for t in DAYS + ["week"]:
        if not boards[t]:
            continue
        frames = [e["taken_at_server"] for e in shots_index.get(t, []) if e.get("taken_at_server")]
        at = max(frames) if frames else (qa.get("tabs", {}).get(t, {}) or {}).get("captured_at")
        source = "screenshots" if frames else ("capture log" if at else None)
        if not at and meta_over.get("captured_at_server"):
            at, source = meta_over["captured_at_server"], "legacy file times"
        if at:
            snapshots[t] = {"at": at, "source": source,
                            "approximate": bool(meta_over.get("captured_at_approximate")) and source == "legacy file times"}
    times = sorted(v["at"] for v in snapshots.values())
    wk_home = sum(p["weekly_points"] for p in home_members)
    wk_opp = sum(p["weekly_points"] for p in opp_members)
    summary = {
        "id": week_id,
        "home": {"tag": home, "name": profile["home_name"], "server": profile["home_server"]},
        "opponent": {"tag": opp, "name": opp_name, "server": opp_server},
        "status": "final" if (has_weekly_board and remaining == 0) else "in_progress",
        "live_tabs": sorted(live),
        "captured_at_server": times[-1] if times else capture.get("last_capture_server"),
        "capture_window_server": [times[0], times[-1]] if times else None,
        "captured_at_approximate": any(v["approximate"] for v in snapshots.values()),
        "snapshots": snapshots,
        "score": score, "wins_remaining": remaining, "decided": decided, "leading_live": leading_live,
        "total_wins": TOTAL_WINS, "wins_to_clinch": to_clinch,
        "weekly_points": {"home": wk_home, "opp": wk_opp},
        "official_points": ({"home": legacy["weekly_result"].get("p1mp_official_points"),
                             "opp": legacy["weekly_result"].get("obs_official_points")}
                            if legacy.get("weekly_result", {}).get("p1mp_official_points") else None),
        "quota": QUOTA,
        "home_quota": {"met": sum(1 for p in current if p["quota_met"]),
                       "near": sum(1 for p in current if p["tier"] == "near_quota"),
                       "below": sum(1 for p in current if p["tier"] == "passenger"),
                       "members": len(current), "left": len(home_members) - len(current),
                       "zero_points": sum(1 for p in current if p["weekly_points"] == 0),
                       "new_members": sum(1 for p in current if p.get("new_member"))},
        **({"roster": {"members": len(roster_members),
                       "source": roster_doc.get("roster_source"),
                       "captured_at_server": roster_doc.get("updated_at_server"),
                       "snapshot_days": roster_snap_days}} if roster_members else {}),
        "stages": stages,
        "integrity": integrity,
        "notes": meta_over.get("notes", []),
    }
    bundle = {"summary": summary, "boards": boards, "members": home_members, "opponents": opp_members,
              "others": others}
    with open(os.path.join(wdir, "week_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
    with open(os.path.join(wdir, "week_data.js"), "w", encoding="utf-8") as f:
        f.write("window.VS_WEEKS = window.VS_WEEKS || {};\n")
        f.write(f"window.VS_WEEKS[{json.dumps(week_id)}] = {json.dumps(bundle, ensure_ascii=False)};\n")
    return summary


def write_site_config(profile):
    """data/site.js: which alliance and repo this site is for (brand, links)."""
    site = {"home_tag": profile["home_tag"], "home_name": profile["home_name"],
            "server": profile["home_server"], "repo": profile.get("repo", "")}
    with open(os.path.join(DATA_DIR, "site.js"), "w", encoding="utf-8") as f:
        f.write(f"window.VS_SITE = {json.dumps(site, ensure_ascii=False)};\n")


def write_manifest():
    entries = []
    for wid in sorted(os.listdir(WEEKS_DIR)):
        wdir = os.path.join(WEEKS_DIR, wid)
        s = load(os.path.join(wdir, "week_summary.json"))
        js = os.path.join(wdir, "week_data.js")
        if not s or not os.path.exists(js):
            continue
        with open(js, "rb") as f:
            ver = hashlib.sha1(f.read()).hexdigest()[:10]
        entries.append({"id": wid, "home": s["home"], "opponent": s["opponent"], "status": s["status"],
                        "score": s["score"], "decided": s["decided"], "weekly_points": s["weekly_points"],
                        "members": s["home_quota"]["members"], "captured_at_server": s["captured_at_server"],
                        "capture_window_server": s.get("capture_window_server"),
                        "captured_at_approximate": s.get("captured_at_approximate", False),
                        "data_version": ver})
    with open(os.path.join(DATA_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2, ensure_ascii=False)
    with open(os.path.join(DATA_DIR, "manifest.js"), "w", encoding="utf-8") as f:
        f.write(f"window.VS_MANIFEST = {json.dumps(entries, indent=2, ensure_ascii=False)};\n")
    stamp = os.path.join(PIPELINE_DIR, "stamp_assets.py")
    if os.path.exists(stamp):
        import subprocess, sys
        subprocess.run([sys.executable, stamp], check=False)
    return entries


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("week", nargs="?")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--profile", default="p1mp")
    ap.add_argument("--opp-server")
    args = ap.parse_args()
    profile = load(os.path.join(PIPELINE_DIR, "profiles", f"{args.profile}.json"))
    weeks = sorted(os.listdir(WEEKS_DIR)) if args.all else [args.week]
    for w in weeks:
        wdir = os.path.join(WEEKS_DIR, w)
        if not (
            os.path.exists(os.path.join(wdir, "week.json"))
            or any(os.path.exists(os.path.join(wdir, f"{d}.json")) for d in DAYS)
        ):
            continue
        s = build(w, profile, args.opp_server if not args.all else None)
        integ = s["integrity"]
        print(f"[{w}] {s['home']['tag']} vs {s['opponent']['tag']} {s['opponent']['name']} {s['opponent']['server']}: "
              f"score {s['score']['home']}:{s['score']['opp']} ({s['status']}), members {s['home_quota']['members']}, "
              f"checksum {integ['checksum']}")
        for t, v in integ["tabs"].items():
            flag = "" if v["contiguous"] and v["points_descending"] and not v["missing_points"] and not v["missing_names"] else "  <-- CHECK"
            print(f"   {t}: {v['rows']} rows, contiguous={v['contiguous']}, descending={v['points_descending']}, "
                  f"missing pts={v['missing_points']} names={v['missing_names']}{flag}")
        for issue in integ["checksum_issues"][:20]:
            print(f"   checksum: {issue}")
    write_site_config(profile)
    m = write_manifest()
    print(f"manifest: {len(m)} week(s)")


if __name__ == "__main__":
    main()

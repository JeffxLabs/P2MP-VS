#!/usr/bin/env python3
"""Unit tests for full-alliance roster integration in build_week.py."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

PIPELINE_DIR = Path(__file__).resolve().parents[1]
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

import build_week

SERVER_TZ = timezone(timedelta(hours=-2))


class RosterBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "data"
        self.weeks_dir = self.data_dir / "weeks"
        self.weeks_dir.mkdir(parents=True)
        self.profile = {
            "home_tag": "P2MP",
            "home_name": "NowaPolandia",
            "home_server": "S117",
            "weekly_quota": 11_400_000,
            "near_quota": 11_000_000,
        }

    def _write_week(self, week_id, mon_rows, week_rows=None, roster_doc=None, meta=None):
        wdir = self.weeks_dir / week_id
        wdir.mkdir(parents=True, exist_ok=True)
        (wdir / "mon.json").write_text(json.dumps(mon_rows), encoding="utf-8")
        if week_rows is not None:
            (wdir / "week.json").write_text(json.dumps(week_rows), encoding="utf-8")
        if roster_doc is not None:
            (wdir / "roster.json").write_text(json.dumps(roster_doc), encoding="utf-8")
        if meta is not None:
            (wdir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return wdir

    def test_zero_point_members_join_time_snapshots_left_and_pid_rename(self):
        week_id = "2026-12-05"  # Monday is 2026-11-30 00:00 UTC-2
        mon_start = datetime(2026, 11, 30, 0, 0, tzinfo=SERVER_TZ)
        vet_join_ms = int((mon_start - timedelta(days=10)).timestamp() * 1000)
        mid_join_ms = int((mon_start + timedelta(days=2, hours=5)).timestamp() * 1000)  # wed

        mon_rows = [
            {"rank": 1, "player_id": "101", "player": "OldVet", "alliance": "[P2MP] NowaPolandia", "alliance_tag": "P2MP", "alliance_name": "NowaPolandia", "points": 20_000_000},
            {"rank": 2, "player_id": "102", "player": "RenamedVet", "alliance": "[P2MP] NowaPolandia", "alliance_tag": "P2MP", "alliance_name": "NowaPolandia", "points": 15_000_000},
            {"rank": 3, "player_id": "103", "player": "Departed", "alliance": "[P2MP] NowaPolandia", "alliance_tag": "P2MP", "alliance_name": "NowaPolandia", "points": 5_000_000},
            {"rank": 4, "player": "OppOne", "alliance": "[FOE] Enemy", "alliance_tag": "FOE", "alliance_name": "Enemy", "points": 12_000_000},
        ]
        members = [
            {"player_id": "101", "player": "OldVet", "rank": 105, "join_time_ms": vet_join_ms, "join_at_server": "2026-11-20T00:00:00-02:00", "power": 150_000_000, "castle_level": 30, "seen_days": ["mon", "thu"], "first_seen_day": "mon"},
            {"player_id": "102", "player": "RenamedNewHandle", "rank": 104, "join_time_ms": vet_join_ms, "join_at_server": "2026-11-20T00:00:00-02:00", "power": 140_000_000, "castle_level": 30, "seen_days": ["mon", "thu"], "first_seen_day": "mon"},
            {"player_id": "104", "player": "ZeroVet", "rank": 102, "join_time_ms": vet_join_ms, "join_at_server": "2026-11-20T00:00:00-02:00", "power": 80_000_000, "castle_level": 27, "seen_days": ["mon", "thu"], "first_seen_day": "mon"},
            {"player_id": "105", "player": "MidJoinZero", "rank": 101, "join_time_ms": mid_join_ms, "join_at_server": "2026-12-02T05:00:00-02:00", "power": 40_000_000, "castle_level": 24, "seen_days": ["thu"], "first_seen_day": "thu"},
            {"player_id": "106", "player": "SnapJoiner", "rank": 101, "join_time_ms": None, "power": 35_000_000, "castle_level": 23, "seen_days": ["thu"], "first_seen_day": "thu"},
        ]
        for i in range(15):
            members.append({
                "player_id": f"20{i:02d}",
                "player": f"VetZero_{i:02d}",
                "rank": 101,
                "join_time_ms": vet_join_ms,
                "join_at_server": "2026-11-20T00:00:00-02:00",
                "power": 10_000_000,
                "castle_level": 20,
                "seen_days": ["mon", "thu"],
                "first_seen_day": "mon",
            })

        roster_doc = {
            "schema_version": 1,
            "week": week_id,
            "roster_source": "query_public_info+memberDic",
            "updated_at_server": "2026-12-03T18:00:00-02:00",
            "members": members,
            "daily_snapshots": {"mon": {"member_count": 18}, "thu": {"member_count": 20}},
        }
        wdir = self._write_week(week_id, mon_rows, roster_doc=roster_doc)

        with patch.object(build_week, "DATA_DIR", str(self.data_dir)), \
                patch.object(build_week, "WEEKS_DIR", str(self.weeks_dir)):
            summary = build_week.build(week_id, self.profile)

        bundle = json.loads((wdir / "week_data.js").read_text(encoding="utf-8").splitlines()[1].split(" = ", 1)[1].rstrip(";\n"))
        by_pid = {m.get("player_id"): m for m in bundle["members"]}

        self.assertEqual(summary["home_quota"]["members"], 20)
        self.assertEqual(summary["home_quota"]["left"], 1)
        self.assertEqual(summary["home_quota"]["zero_points"], 18)
        self.assertEqual(summary["home_quota"]["new_members"], 2)
        self.assertEqual(summary["integrity"]["checksum_issues"], [])

        self.assertEqual(by_pid["102"]["weekly_points"], 15_000_000)
        self.assertFalse(by_pid["102"]["new_member"])

        self.assertEqual(by_pid["104"]["weekly_points"], 0)
        self.assertEqual(by_pid["104"]["check"], {"diff": 0, "status": "exact"})
        self.assertFalse(by_pid["104"].get("not_on_weekly"))
        self.assertFalse(by_pid["104"]["new_member"])

        self.assertTrue(by_pid["105"]["new_member"])
        self.assertEqual(by_pid["105"]["joined_day"], "wed")

        self.assertTrue(by_pid["106"]["new_member"])
        self.assertEqual(by_pid["106"]["joined_day"], "thu")

        self.assertTrue(by_pid["103"]["not_on_weekly"])
        self.assertEqual(by_pid["103"]["check"]["status"], "left")


if __name__ == "__main__":
    unittest.main()

"""联动复盘核心算法单测：事件检测、概念打分、主线聚合、角色、助攻、大单。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import linkage as lk


def make_bars(prices, start_minute=9 * 60 + 31, volumes=None):
    """按给定收盘价序列生成分钟线。"""
    bars = []
    total = start_minute
    for i, price in enumerate(prices):
        hh, mm = divmod(total, 60)
        vol = volumes[i] if volumes else 1000
        bars.append({
            "t": f"2026-12-04 {hh:02d}:{mm:02d}",
            "o": price, "c": price, "h": price * 1.001, "l": price * 0.999,
            "v": vol, "amt": vol * 100 * price,
        })
        total += 1
    return bars


class TestLimitPrices(unittest.TestCase):
    def test_main_board_10pct(self):
        self.assertEqual(lk.limit_prices(10.0, "600000"), (11.0, 9.0))

    def test_chinext_20pct(self):
        self.assertEqual(lk.limit_prices(10.0, "300001"), (12.0, 8.0))

    def test_star_market_20pct(self):
        self.assertEqual(lk.limit_prices(10.0, "688001"), (12.0, 8.0))

    def test_beijing_30pct(self):
        self.assertEqual(lk.limit_prices(10.0, "830001"), (13.0, 7.0))

    def test_st_5pct(self):
        self.assertEqual(lk.limit_prices(10.0, "000001", "ST宝安"), (10.5, 9.5))

    def test_rounding_to_cent(self):
        up, _ = lk.limit_prices(23.47, "600000")
        self.assertAlmostEqual(up, 25.82, places=2)


class TestFeatures(unittest.TestCase):
    def test_vwap_is_amount_over_shares(self):
        bars = make_bars([10.0, 10.0], volumes=[1000, 1000])
        feats = lk.build_features(bars, 10.0)
        self.assertAlmostEqual(feats[-1]["vwap"], 10.0, places=6)

    def test_vol_ratio_uses_previous_five_bars(self):
        bars = make_bars([10.0] * 6, volumes=[1000] * 5 + [3000])
        feats = lk.build_features(bars, 10.0)
        self.assertAlmostEqual(feats[-1]["vol_ratio"], 3.0, places=6)

    def test_ret_3m(self):
        bars = make_bars([10.0, 10.0, 10.0, 11.0])
        feats = lk.build_features(bars, 10.0)
        self.assertAlmostEqual(feats[3]["ret_3m"], 0.1, places=6)

    def test_minute_index(self):
        self.assertEqual(lk.minute_index("2026-12-04 09:31"), 1)
        self.assertEqual(lk.minute_index("2026-12-04 11:30"), 120)


class TestEvents(unittest.TestCase):
    def test_surge_detected(self):
        bars = make_bars([10.0] * 5 + [11.0], volumes=[1000] * 5 + [5000])
        feats = lk.build_features(bars, 10.0)
        events = lk.detect_events(feats, 11.0, None)
        self.assertTrue(any(e["type"] == "急拉" for e in events))

    def test_seal_and_break(self):
        bars = make_bars([10.0] * 3 + [11.0] * 3 + [10.5] * 2)
        feats = lk.build_features(bars, 10.0)
        events = lk.detect_events(feats, 11.0, None)
        types = [e["type"] for e in events]
        self.assertIn("封板", types)
        self.assertIn("开板", types)

    def test_broken_board_when_never_sealed(self):
        # 只触及涨停价 1 根就回落 → 炸板
        bars = make_bars([10.0] * 3 + [11.0] + [10.5])
        feats = lk.build_features(bars, 10.0)
        events = lk.detect_events(feats, 11.0, None)
        self.assertIn("炸板", [e["type"] for e in events])
        self.assertNotIn("封板", [e["type"] for e in events])

    def test_first_event_clock(self):
        events = [{"type": "继续拉升", "clock": "10:05"}, {"type": "急拉", "clock": "09:52"}]
        self.assertEqual(lk.first_event_clock(events), "09:52")

    def test_no_events_on_flat_bars(self):
        bars = make_bars([10.0] * 10)
        feats = lk.build_features(bars, 10.0)
        events = lk.detect_events(feats, 11.0, 9.0)
        self.assertEqual(events, [])


class TestConceptScore(unittest.TestCase):
    def test_percentile_map_ranks(self):
        pct = lk.percentile_map({"a": 1.0, "b": 2.0, "c": 3.0})
        self.assertAlmostEqual(pct["a"], 0.0)
        self.assertAlmostEqual(pct["c"], 1.0)

    def test_score_prefers_limit_up_heavy_concept(self):
        stats = {
            "强": {"limit_up_cnt": 8, "limit_up_ratio": 0.2, "wtd_ret": 5.0,
                   "up_ratio": 0.8, "max_streak": 4, "seal_quality": 0.7, "vol_ratio": 2.0},
            "弱": {"limit_up_cnt": 0, "limit_up_ratio": 0.0, "wtd_ret": -1.0,
                   "up_ratio": 0.3, "max_streak": 1, "seal_quality": 0.0, "vol_ratio": 0.8},
        }
        scored = lk.score_concepts(stats)
        self.assertGreater(scored["强"]["score"], scored["弱"]["score"])

    def test_scores_bounded(self):
        stats = {"a": {k: 1.0 for k in ("limit_up_cnt", "limit_up_ratio", "wtd_ret",
                                        "up_ratio", "max_streak", "seal_quality", "vol_ratio")}}
        scored = lk.score_concepts(stats)
        self.assertGreaterEqual(scored["a"]["score"], 0.0)
        self.assertLessEqual(scored["a"]["score"], 1.0)


class TestMainlineMerge(unittest.TestCase):
    def test_overlapping_concepts_merge(self):
        sets = {
            "液冷": {"a", "b", "c"},
            "算力": {"a", "b", "d"},
            "白酒": {"x", "y", "z", "w", "v"},
        }
        groups = lk.merge_by_jaccard(sets, min_strong=2)
        merged = [g for g in groups if "液冷" in g["concepts"]]
        self.assertEqual(len(merged), 1)
        self.assertIn("算力", merged[0]["concepts"])
        self.assertNotIn("白酒", merged[0]["concepts"])

    def test_disjoint_concepts_stay_separate(self):
        sets = {"a": {"1", "2", "3"}, "b": {"4", "5", "6"}}
        groups = lk.merge_by_jaccard(sets, min_strong=3)
        self.assertEqual(len(groups), 2)

    def test_min_strong_filter(self):
        sets = {"a": {"1", "2"}}
        groups = lk.merge_by_jaccard(sets, min_strong=5)
        self.assertEqual(groups, [])


class TestTiers(unittest.TestCase):
    def test_tiers_sorted_by_start_time(self):
        mainline = {"concepts": ["B", "A"], "strong": ["1", "2"]}
        events = {"1": [{"type": "急拉", "clock": "10:30"}], "2": [{"type": "急拉", "clock": "09:35"}]}
        stats = {"A": {"limit_up_cnt": 1, "amount": 100.0}, "B": {"limit_up_cnt": 5, "amount": 500.0}}
        # A 梯队由 2 号股组成（09:35 启动），B 梯队由 1 号股组成（10:30 启动）
        members = {"A": ["2"], "B": ["1"]}
        tiers = lk.build_tiers(mainline, stats, events, members)
        self.assertEqual(tiers[0]["concept"], "A")
        self.assertIn("先导", tiers[0]["role_tag"])

    def test_tiers_use_per_concept_members(self):
        """梯队启动时间应取本梯队成员的最早异动，而不是主线全体。"""
        mainline = {"concepts": ["A", "B"], "strong": ["1", "2"]}
        events = {"1": [{"type": "急拉", "clock": "09:30"}], "2": [{"type": "急拉", "clock": "10:30"}]}
        stats = {"A": {"limit_up_cnt": 1, "amount": 100.0}, "B": {"limit_up_cnt": 5, "amount": 500.0}}
        tiers = lk.build_tiers(mainline, stats, events, {"A": ["2"], "B": ["1"]})
        by_concept = {t["concept"]: t["start_time"] for t in tiers}
        self.assertEqual(by_concept["A"], "10:30")
        self.assertEqual(by_concept["B"], "09:30")

    def test_main_attack_tag(self):
        mainline = {"concepts": ["A", "B"], "strong": ["1", "2"]}
        events = {"1": [{"type": "急拉", "clock": "09:35"}], "2": [{"type": "急拉", "clock": "10:30"}]}
        stats = {"A": {"limit_up_cnt": 5, "amount": 100.0}, "B": {"limit_up_cnt": 1, "amount": 500.0}}
        tiers = lk.build_tiers(mainline, stats, events, {"A": ["1"], "B": ["2"]})
        self.assertIn("主攻", tiers[1]["role_tag"])


class TestRoles(unittest.TestCase):
    def test_leader_and_helper(self):
        tier_stocks = [
            {"code": "L", "name": "龙头", "pct": 10.0, "amount": 1e9,
             "float_cap": 1e10, "limit_up": True, "streak": 4, "max_drawdown": 0.01},
            {"code": "H", "name": "助攻", "pct": 6.0, "amount": 3e8,
             "float_cap": 5e9, "limit_up": False, "streak": 0, "max_drawdown": 0.02},
        ]
        events = {
            "L": [{"type": "封板", "clock": "10:00"}],
            "H": [{"type": "急拉", "clock": "09:50"}],
        }
        roles = lk.assign_roles(tier_stocks, "L", events, {})
        self.assertEqual(roles["L"]["role"], "龙头")
        self.assertEqual(roles["H"]["role"], "助攻")

    def test_late_follower_is_chase(self):
        """龙头走完后午后异动、且未涨停 → 补涨。"""
        tier_stocks = [{"code": "L", "name": "龙头", "pct": 10.0, "amount": 1e9,
                        "float_cap": 1e10, "limit_up": True, "streak": 2, "max_drawdown": 0.01},
                       {"code": "C", "name": "补涨", "pct": 3.0, "amount": 1e7,
                        "float_cap": 1e8, "limit_up": False, "streak": 0, "max_drawdown": 0.05}]
        events = {"L": [{"type": "封板", "clock": "10:00"}],
                  "C": [{"type": "急拉", "clock": "14:30"}]}
        roles = lk.assign_roles(tier_stocks, "L", events, {})
        self.assertEqual(roles["C"]["role"], "补涨")


class TestAssist(unittest.TestCase):
    def _setup(self):
        """助手在 09:42 先动（放量急拉），龙头在 09:50 后动。"""
        helper = make_bars(
            [10.0] * 4 + [10.4] * 4 + [10.5] * 12,
            volumes=[1000] * 4 + [5000] * 4 + [1000] * 12,
        )
        leader = make_bars(
            [10.0] * 10 + [10.6] * 10,
            volumes=[1000] * 10 + [5000] * 10,
        )
        lf = lk.build_features(leader, 10.0)
        hf = lk.build_features(helper, 10.0)
        return lf, hf

    def test_helper_before_leader_in_window(self):
        lf, hf = self._setup()
        leader_events = lk.detect_events(lf, 11.0, None)
        helper_events = lk.detect_events(hf, 11.0, None)
        edges = lk.score_assists(
            "L", leader_events,
            [{"code": "H", "name": "助攻股", "concepts": ["液冷"]}],
            {"L": lf, "H": hf}, {"L": leader_events, "H": helper_events},
            shared_concepts=["液冷"],
        )
        self.assertTrue(edges)
        self.assertEqual(edges[0]["code"], "H")
        self.assertGreaterEqual(edges[0]["delta_minutes"], 1)
        self.assertLessEqual(edges[0]["delta_minutes"], 15)

    def test_helper_after_leader_excluded(self):
        lf, hf = self._setup()
        leader_events = lk.detect_events(lf, 11.0, None)
        helper_events = lk.detect_events(hf, 11.0, None)
        # 把目标股的异动时间提前到比助攻更晚，方向反转后应被排除
        edges = lk.score_assists(
            "L", [{"type": "急拉", "clock": "09:32"}],
            [{"code": "H", "name": "助攻股", "concepts": ["液冷"]}],
            {"L": lf, "H": hf}, {"L": leader_events, "H": helper_events},
            shared_concepts=["液冷"],
        )
        self.assertEqual(edges, [])

    def test_no_leader_event_returns_empty(self):
        self.assertEqual(lk.score_assists("L", [], [], {}, {}, ["x"]), [])

    def test_concept_score_reflects_shared_concepts(self):
        lf, hf = self._setup()
        leader_events = lk.detect_events(lf, 11.0, None)
        helper_events = lk.detect_events(hf, 11.0, None)
        edges = lk.score_assists(
            "L", leader_events,
            [{"code": "H", "name": "助攻股", "concepts": ["液冷"]}],
            {"L": lf, "H": hf}, {"L": leader_events, "H": helper_events},
            shared_concepts=["液冷", "算力"],
        )
        self.assertTrue(edges)
        self.assertGreater(edges[0]["detail"]["concept"], 0)


class TestBigOrders(unittest.TestCase):
    def test_merge_same_direction_within_window(self):
        ticks = [
            {"ts": "10:00:00", "price": 10.0, "vol": 100, "amount": 100000, "side": "B"},
            {"ts": "10:00:02", "price": 10.0, "vol": 100, "amount": 100000, "side": "B"},
            {"ts": "10:00:04", "price": 10.0, "vol": 100, "amount": 100000, "side": "S"},
        ]
        orders = lk.extract_big_orders(ticks, abs_floor=100000, super_floor=1000000)
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["amount"], 200000)

    def test_separate_beyond_merge_window(self):
        ticks = [
            {"ts": "10:00:00", "price": 10.0, "vol": 100, "amount": 100000, "side": "B"},
            {"ts": "10:00:30", "price": 10.0, "vol": 100, "amount": 100000, "side": "B"},
        ]
        orders = lk.extract_big_orders(ticks, abs_floor=100000, super_floor=1000000)
        self.assertEqual(len(orders), 2)

    def test_super_level(self):
        ticks = [{"ts": "10:00:00", "price": 10.0, "vol": 2000, "amount": 2000000, "side": "B"}]
        orders = lk.extract_big_orders(ticks, abs_floor=100000, super_floor=1000000)
        self.assertEqual(orders[0]["level"], "SUPER")

    def test_below_threshold_excluded(self):
        ticks = [{"ts": "10:00:00", "price": 10.0, "vol": 10, "amount": 1000, "side": "B"}]
        orders = lk.extract_big_orders(ticks, abs_floor=500000, super_floor=1000000)
        self.assertEqual(orders, [])

    def test_empty_input(self):
        self.assertEqual(lk.extract_big_orders([]), [])


if __name__ == "__main__":
    unittest.main()

"""每日联动复盘：抓取 → 概念强度 → 主线 → 梯队 → 角色 → 助攻 → 落库。

对应《主线梯队助攻联动复盘系统_设计方案.md》的批处理模式：
收盘后跑一次，把当天的原始数据归档到 Supabase config KV，前端据此做复盘与回放。

同时负责大单提取（逐笔数据量大，放服务端算），前端只渲染结果。
"""
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import linkage as lk
import linkage_fetch as lf

try:
    from zoneinfo import ZoneInfo
    CN_TZ = ZoneInfo("Asia/Shanghai")
except Exception:
    CN_TZ = timezone(timedelta(hours=8))

LATEST_KEY = "linkage:latest"
SCORES_PREFIX = "linkage:scores:"
RAW_PREFIX = "linkage:raw:"

# 归档给前端的原始数据键（分钟线、逐笔等大对象单独存，避免把 config 单行撑爆）
BARS_PREFIX = "linkage:bars:"
BIGORDERS_PREFIX = "linkage:bigorders:"

MAX_BOARDS = 40          # 参与打分的概念数量
MAX_MAINLINE_STOCKS = 60 # 主线内抓分钟线的股票上限
MAX_TICK_STOCKS = 12     # 抓逐笔算大单的股票上限


def now_cn():
    return datetime.now(CN_TZ)


def resolve_trade_date(explicit=None):
    """确定要复盘的交易日。

    东财涨停池接口对历史日期会返回最近交易日的池子，所以先取回池子自带的 qdate
    作为真实交易日，再据此取分钟线。
    """
    if explicit:
        return explicit.replace("-", ""), None
    now = now_cn()
    # 15:05 前当天的收盘数据还没出
    probe_day = now.date()
    if now.hour * 60 + now.minute < 15 * 60 + 5:
        probe_day -= timedelta(days=1)
    day = probe_day.strftime("%Y%m%d")
    return day, day


def is_blacklist(name):
    """标签类/宽泛概念不作为主线候选。"""
    if not name:
        return True
    for token in lk.PARAMS["concept_blacklist"]:
        if token in name:
            return True
    return False


# ============ 概念强度 ============

def build_concept_stats(boards, board_names, board_members, board_amounts, pool, broken):
    """按设计方案 6.1 计算每个概念当天的指标。"""
    limitup_codes = {s["code"] for s in pool["stocks"]}
    streak_by_code = {s["code"]: s["streak"] for s in pool["stocks"]}
    seal_by_code = {s["code"]: s["first_seal"] for s in pool["stocks"]}
    broken_codes = {b["code"] for b in broken}

    stats = {}
    for board_code, members in board_members.items():
        name = board_names.get(board_code)
        if not name or is_blacklist(name):
            continue
        if len(members) < lk.PARAMS["min_concept_size"]:
            continue

        limit_up_cnt = 0
        weighted_ret = 0.0
        weighted_amount = 0.0
        up_count = 0
        max_streak = 0
        early_seal = 0
        sealed = 0
        board_broken = 0

        for m in members:
            code = m["code"]
            pct = m.get("pct") or 0.0
            amount = m.get("amount") or 0.0
            if pct > 0:
                up_count += 1
            weighted_ret += pct * amount
            weighted_amount += amount
            if code in limitup_codes:
                limit_up_cnt += 1
                max_streak = max(max_streak, streak_by_code.get(code, 1))
                sealed += 1
                first = seal_by_code.get(code, "")
                if first and first <= lk.PARAMS["tier_leader_early_time"]:
                    early_seal += 1
            if code in broken_codes:
                board_broken += 1

        member_count = len(members)
        early_ratio = early_seal / sealed if sealed else 0.0
        break_ratio = board_broken / (sealed + board_broken) if (sealed + board_broken) else 0.0

        amounts = board_amounts.get(board_code) or []
        today_amount = amounts[0]["amount"] if amounts else 0.0
        hist = [a["amount"] for a in amounts[1:6] if a["amount"]]
        vol_ratio = today_amount / (sum(hist) / len(hist)) if hist and today_amount else 1.0

        stats[name] = {
            "board_code": board_code,
            "member_count": member_count,
            "limit_up_cnt": limit_up_cnt,
            "limit_up_ratio": limit_up_cnt / member_count if member_count else 0.0,
            "wtd_ret": weighted_ret / weighted_amount if weighted_amount else 0.0,
            "up_ratio": up_count / member_count if member_count else 0.0,
            "max_streak": max_streak,
            "seal_quality": early_ratio - break_ratio,
            "vol_ratio": round(vol_ratio, 3),
            "amount": today_amount,
        }
    return stats


def strong_sets_from(members_by_board, stats, strong_ret):
    """每个概念的强势股集合：涨幅≥strong_ret 或涨停。"""
    limitup_codes = set()
    sets = {}
    for name, stat in stats.items():
        members = members_by_board.get(stat["board_code"]) or []
        strong = set()
        for m in members:
            if m["code"] in limitup_codes:
                strong.add(m["code"])
            elif (m.get("pct") or 0) >= strong_ret * 100:
                strong.add(m["code"])
        sets[name] = strong
    return sets


# ============ 主力函数 ============

def run(supabase, trade_date=None, dry_run=False):
    print(f"[{now_cn():%Y-%m-%d %H:%M:%S}] 开始生成 {trade_date or '当日'} 联动复盘...")

    probe_date, _ = resolve_trade_date(trade_date)
    pool = lf.fetch_limitup_pool(probe_date)
    if not pool or not pool["stocks"]:
        raise RuntimeError("涨停池为空，无法生成主线")
    real_date = str(pool["trade_date"] or probe_date)
    print(f"  涨停池交易日 {real_date}，涨停 {len(pool['stocks'])} 只")

    broken = lf.fetch_broken_pool(real_date)
    print(f"  炸板 {len(broken)} 只")

    # 涨停股的个股概念 → 找出真正有涨停聚集度的概念
    limitup_codes = [s["code"] for s in pool["stocks"]]
    print("  拉取涨停股概念归属...")
    stock_concepts = lf.fetch_stock_concepts_batch(limitup_codes)
    concept_hits = Counter()
    for boards in stock_concepts.values():
        for b in {b[0] for b in boards}:
            concept_hits[b] += 1

    boards = lf.fetch_concept_boards()
    print(f"  概念板块 {len(boards)} 个")
    if not boards:
        # 板块列表接口被掐断时，用涨停股的个股概念反推板块代码与名称
        boards = lf.fetch_concept_names_by_codes(stock_concepts)
        print(f"  板块列表不可用，改用个股概念反推，拿到 {len(boards)} 个板块")

    # 候选概念：有涨停聚集 或 板块涨幅居前
    board_list = fetch_board_quotes()
    ranked = sorted(
        boards.items(),
        key=lambda kv: (concept_hits.get(kv[0], 0), board_list.get(kv[0], {}).get("pct") or 0),
        reverse=True,
    )
    candidates = []
    for code, name in ranked:
        if is_blacklist(name):
            continue
        if concept_hits.get(code, 0) >= 2 or len(candidates) < 20:
            candidates.append((code, name))
        if len(candidates) >= MAX_BOARDS:
            break
    print(f"  候选概念 {len(candidates)} 个")

    members_by_board = {}
    board_amounts = {}
    for code, name in candidates:
        members = lf.fetch_board_members(code, limit=200)
        if not members:
            continue
        members_by_board[code] = members
        board_amounts[code] = lf.fetch_board_daily(code, limit=8)
    print(f"  成分股抓取完成，{len(members_by_board)} 个概念")

    if not members_by_board:
        # 板块成分股接口被掐断时，用涨停股的个股概念反推每个概念的强势股集合
        members_by_board = derive_members_from_concepts(stock_concepts, pool, boards)
        print(f"  成分股接口不可用，改用个股概念反推，{len(members_by_board)} 个概念有涨停成员")

    stats = build_concept_stats(boards, boards, members_by_board, board_amounts, pool, broken)
    print(f"  有效概念 {len(stats)} 个")

    persist = load_persist_map(supabase, real_date)
    scored = lk.score_concepts(stats, persist_map=persist)
    top_concepts = sorted(scored, key=lambda c: -scored[c]["score"])[:lk.PARAMS["concept_top_n"]]
    print(f"  强度前 5: " + ", ".join(f"{c}({scored[c]['score']:.3f})" for c in top_concepts[:5]))

    strong_sets = {}
    for name in top_concepts:
        strong_sets[name] = set()
    for name in top_concepts:
        board_code = stats[name]["board_code"]
        limitup_set = {s["code"] for s in pool["stocks"]}
        members = members_by_board.get(board_code) or []
        strong_sets[name] = {
            m["code"] for m in members
            if m["code"] in limitup_set or (m.get("pct") or 0) >= lk.PARAMS["strong_ret"] * 100
        }

    groups = lk.merge_by_jaccard(strong_sets)
    mainlines = lk.rank_mainlines(groups, scored)
    print(f"  主线 {len(mainlines)} 条：" + ", ".join(f"{m['name']}({len(m['strong'])})" for m in mainlines))

    # 分钟线与事件
    focus_codes = set()
    for ml in mainlines:
        focus_codes.update(ml["strong"][:MAX_MAINLINE_STOCKS])
    print(f"  抓取分钟线 {len(focus_codes)} 只...")
    bars_by_code = lf.fetch_minute_bars_batch(sorted(focus_codes), period="1", limit=300)
    bars_by_code = {c: b for c, b in bars_by_code.items() if b}

    pre_close_by_code = fetch_pre_close(sorted(focus_codes))
    feats_by_code = {}
    events_by_code = {}
    for code, bars in bars_by_code.items():
        pre = pre_close_by_code.get(code)
        if not pre:
            continue
        lu, ld = lk.limit_prices(pre, code)
        feats = lk.build_features(bars, pre)
        feats_by_code[code] = feats
        events_by_code[code] = lk.detect_events(feats, lu, ld)

    # 梯队与角色
    payload_mainlines = []
    for ml in mainlines:
        # 每个梯队（概念）自己的成员，用于确定该梯队自己的启动时间
        members_by_concept = {}
        for concept in ml["concepts"]:
            board_code = stats.get(concept, {}).get("board_code")
            members = members_by_board.get(board_code) or []
            members_by_concept[concept] = [m["code"] for m in members
                                            if m["code"] in set(ml["strong"])]
        tiers = lk.build_tiers(ml, stats, events_by_code, members_by_concept)

        # 个股归属去重（设计方案 6.3）：一只票常属于多个概念，
        # 按 (涨停占比高, 成分股少) 的优先级，只归到最合适的那个梯队
        priority = sorted(
            ml["concepts"],
            key=lambda c: (-(stats.get(c, {}).get("limit_up_ratio") or 0.0),
                           stats.get(c, {}).get("member_count", 10 ** 9)),
        )
        tier_assign = {tier["concept"]: [] for tier in tiers}
        assigned = {}
        for concept in priority:
            board_code = stats.get(concept, {}).get("board_code")
            members = members_by_board.get(board_code) or []
            for m in members:
                if m["code"] not in set(ml["strong"]):
                    continue
                if m["code"] in assigned:
                    continue
                assigned[m["code"]] = concept
                tier_assign[concept].append({
                    "code": m["code"], "name": m["name"], "pct": m.get("pct"),
                    "amount": m.get("amount"), "float_cap": m.get("float_cap"),
                    "limit_up": False, "streak": 0, "max_drawdown": 0.0,
                })

        # 龙头：主线内连板最高、封板最早（用于主线总览）
        pool_by_code = {s["code"]: s for s in pool["stocks"]}
        leader_code = pick_leader(ml, pool_by_code, tier_assign, events_by_code)

        roles_out = []
        seen_roles = set()
        assist_edges = []
        for tier in tiers:
            tier_stocks = tier_assign[tier["concept"]]
            for s in tier_stocks:
                if s["code"] in pool_by_code:
                    s["limit_up"] = True
                    s["streak"] = pool_by_code[s["code"]]["streak"]
                s["max_drawdown"] = max_drawdown(feats_by_code.get(s["code"]) or [])
            concept = tier["concept"]
            # 设计方案 6.5：自动模式下以「各梯队龙头」为目标股，而不是主线龙头。
            # 主线龙头往往开盘即封板，任何同板块个股都不可能比它更早，
            # 用主线龙头算助攻会恒为空。
            tier_leader = pick_leader_in(tier_stocks, pool_by_code) or leader_code
            roles = lk.assign_roles(tier_stocks, tier_leader, events_by_code, feats_by_code)
            candidates_for_assist = [
                {"code": s["code"], "name": s["name"], "concepts": [concept]}
                for s in tier_stocks if s["code"] != tier_leader
            ]
            edges = lk.score_assists(
                tier_leader, events_by_code.get(tier_leader, []),
                candidates_for_assist, feats_by_code, events_by_code,
                shared_concepts=[concept],
            )
            for e in edges:
                e["leader_code"] = tier_leader
                e["leader_name"] = roles.get(tier_leader, {}).get("name", tier_leader)
                e["concept"] = concept
                e["tier_no"] = tier["tier_no"]
            assist_edges.extend(edges)
            for code, role in roles.items():
                role["concept"] = concept
                role["tier_no"] = tier["tier_no"]
                role["tier_role_tag"] = tier["role_tag"]
                role["leader_code"] = tier_leader
                # 同一只票可能出现在多个梯队，只保留第一次的角色记录
                if code in seen_roles:
                    continue
                seen_roles.add(code)
                roles_out.append(role)

        payload_mainlines.append({
            "mainline_id": ml["mainline_id"],
            "name": ml["name"],
            "score": ml["score"],
            "concepts": ml["concepts"],
            "strong_count": len(ml["strong"]),
            "tiers": [{
                "tier_no": t["tier_no"], "concept": t["concept"],
                "start_time": t["start_time"], "role_tag": t["role_tag"],
                "limit_up_cnt": t["limit_up_cnt"], "amount": t["amount"],
            } for t in tiers],
            "leader": leader_code,
            "roles": roles_out,
            "assists": assist_edges,
        })

    # 大单（逐笔量大，只对主线核心股抓）
    big_order_targets = []
    for ml in payload_mainlines:
        if ml["leader"]:
            big_order_targets.append(ml["leader"])
        for e in ml["assists"][:2]:
            big_order_targets.append(e["code"])
    big_order_targets = list(dict.fromkeys(big_order_targets))[:MAX_TICK_STOCKS]
    print(f"  抓取逐笔 {len(big_order_targets)} 只算大单...")
    ticks_by_code = lf.fetch_ticks_batch(big_order_targets)
    big_orders = {}
    for code, ticks in ticks_by_code.items():
        if not ticks:
            continue
        orders = lk.extract_big_orders(ticks)
        if orders:
            big_orders[code] = orders
    print(f"  大单命中 {len(big_orders)} 只")

    payload = {
        "schema_version": 1,
        "trade_date": f"{real_date[:4]}-{real_date[4:6]}-{real_date[6:]}",
        "updated_at": now_cn().strftime("%Y-%m-%d %H:%M:%S"),
        "limitup_count": len(pool["stocks"]),
        "broken_count": len(broken),
        "concept_count": len(stats),
        "mainlines": payload_mainlines,
        "concepts": {
            name: {
                "score": scored[name]["score"],
                "percentiles": scored[name]["percentiles"],
                **{k: stats[name][k] for k in ("limit_up_cnt", "limit_up_ratio", "wtd_ret",
                                               "up_ratio", "max_streak", "seal_quality", "vol_ratio")},
            } for name in scored
        },
        "score_note": (
            "综合分用于候选排序，不是收益概率或买入指令。助攻是时间先后与统计相关的事后归因，"
            "不代表因果关系。"
        ),
    }

    if dry_run:
        print(json.dumps(payload, ensure_ascii=False)[:2000])
        return payload

    save(supabase, real_date, payload, bars_by_code, big_orders)
    print(f"  已保存：{LATEST_KEY} / {RAW_PREFIX}{real_date}")
    return payload


def derive_members_from_concepts(stock_concepts, pool, boards):
    """成分股接口不可用时的兜底：用涨停股的个股概念归属反推每个概念的涨停成员。

    只覆盖涨停成员，因此强度分里的 limit_up_ratio 会偏高，
    但主线聚合依赖的"强势股集合"仍然可用。
    """
    limitup_by_code = {s["code"]: s for s in pool["stocks"]}
    members_by_board = {}
    for code, boards_of_stock in (stock_concepts or {}).items():
        info = limitup_by_code.get(code)
        if not info:
            continue
        for board_code, _name in boards_of_stock:
            entry = members_by_board.setdefault(board_code, [])
            entry.append({
                "code": info["code"], "name": info["name"], "pct": info["pct"],
                "amount": info["amount"], "float_cap": info["float_cap"],
                "turnover": info["turnover"],
            })
    return members_by_board


def pick_leader_in(tier_stocks, pool_by_code):
    """梯队龙头：本梯队内连板数最高，同高度取封板最早，再取成交额大。"""
    if not tier_stocks:
        return None

    def key(stock):
        info = pool_by_code.get(stock["code"])
        streak = info["streak"] if info else (stock.get("streak") or 0)
        seal = info["first_seal"] if info else "99:99"
        broken = info["broken_times"] if info else 0
        amount = stock.get("amount") or 0
        return (-streak, seal or "99:99", broken, -amount, stock["code"])

    return sorted(tier_stocks, key=key)[0]["code"]


def pick_leader(mainline, pool_by_code, tier_assign, events_by_code):
    """龙头：主线内连板数最高，同高度取封板最早，再取成交额大。"""
    candidates = []
    for tier_stocks in tier_assign.values():
        for s in tier_stocks:
            candidates.append(s["code"])
    if not candidates:
        return None

    def key(code):
        info = pool_by_code.get(code)
        streak = info["streak"] if info else 0
        seal = info["first_seal"] if info else "99:99"
        broken = info["broken_times"] if info else 0
        return (-streak, seal, broken, code)

    return sorted(candidates, key=key)[0]


def max_drawdown(feats):
    if not feats:
        return 0.0
    peak = feats[0]["c"]
    worst = 0.0
    for f in feats:
        peak = max(peak, f["c"])
        if peak > 0:
            worst = min(worst, f["c"] / peak - 1)
    return abs(worst)


def fetch_board_quotes():
    """板块当日行情：涨跌幅、上涨家数等，用于粗排候选概念。"""
    out = {}
    for page in range(1, 8):
        params = {
            "ut": lf.CLIST_UT, "pn": str(page), "pz": "100", "po": "1", "np": "1",
            "fltt": "2", "invt": "2", "fid": "f3",
            "fs": "m:90+t:3+f:!50",
            "fields": "f3,f6,f8,f12,f14,f104,f105,f136",
        }
        data = lf.clist_json(params)
        if not data or not isinstance(data.get("data"), dict):
            break
        diff = data["data"].get("diff") or []
        if not diff:
            break
        for item in diff:
            if item.get("f12"):
                out[item["f12"]] = item
        if len(diff) < 100:
            break
    return out


def fetch_pre_close(codes):
    """昨收价（f18）。用 ulist 接口，它比 clist 稳定，且能一次取 80 只。"""
    out = {}
    codes = list(codes)
    for i in range(0, len(codes), 80):
        chunk = codes[i:i + 80]
        secids = ",".join(lf.em_secid(c) for c in chunk)
        params = {
            "ut": lf.CLIST_UT, "fltt": "2", "invt": "2",
            "fields": "f12,f14,f18,f2",
            "secids": secids,
        }
        data = lf.http_json(lf.ULIST_URL, params, timeout=20)
        if not data or not isinstance(data.get("data"), dict):
            continue
        diff = data["data"].get("diff") or []
        if isinstance(diff, dict):
            diff = list(diff.values())
        for item in diff:
            if item.get("f12") and item.get("f18"):
                out[item["f12"]] = float(item["f18"])
    return out


def load_persist_map(supabase, trade_date):
    """近 3 日进入强度前 20 的次数（持续性指标）。"""
    persist = defaultdict(int)
    day = datetime.strptime(trade_date, "%Y%m%d")
    for offset in range(1, 4):
        prev = (day - timedelta(days=offset)).strftime("%Y%m%d")
        row = supabase.table("config").select("value").eq(
            "key", f"{SCORES_PREFIX}{prev}").limit(1).execute()
        if not row.data:
            continue
        try:
            value = row.data[0]["value"]
            if isinstance(value, str):
                value = json.loads(value)
            for name in (value or {}).get("top20", []):
                persist[name] += 1
        except Exception:
            continue
    return dict(persist)


def save(supabase, trade_date, payload, bars_by_code, big_orders):
    def put(key, value):
        supabase.table("config").upsert(
            {"key": key, "value": json.dumps(value, ensure_ascii=False)},
            on_conflict="key",
        ).execute()

    put(LATEST_KEY, payload)
    put(f"{RAW_PREFIX}{trade_date}", {
        "trade_date": payload["trade_date"],
        "concepts": payload["concepts"],
        "mainlines": payload["mainlines"],
        "updated_at": payload["updated_at"],
    })
    put(f"{SCORES_PREFIX}{trade_date}", {
        "top20": [n for n, _ in sorted(
            ((k, v["score"]) for k, v in payload["concepts"].items()),
            key=lambda kv: -kv[1])[:20]],
    })
    # 分钟线按股票分键存，避免单行过大
    for code, bars in bars_by_code.items():
        put(f"{BARS_PREFIX}{trade_date}:{code}", bars)
    for code, orders in big_orders.items():
        put(f"{BIGORDERS_PREFIX}{trade_date}:{code}", orders)


def main():
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = os.getenv("SUPABASE_SERVICE_KEY")
    if not supabase_url or not supabase_key:
        raise RuntimeError("缺少 SUPABASE_URL / SUPABASE_SERVICE_KEY")
    from supabase import create_client
    supabase = create_client(supabase_url, supabase_key)
    run(supabase, trade_date=os.getenv("LINKAGE_DATE"))


if __name__ == "__main__":
    main()

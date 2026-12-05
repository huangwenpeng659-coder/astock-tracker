"""主线·梯队·助攻联动复盘 —— 核心算法（纯逻辑，不含 I/O）。

对应《主线梯队助攻联动复盘系统_设计方案.md》第五、六章：
    ⑤ 分钟特征与事件检测 → ① 概念强度打分 → ② 主线聚合 → ③ 梯队划分
    → ④ 个股角色 → ⑤ 助攻关系打分

所有阈值集中在 PARAMS，便于回测调参；前端联动复盘页的实时计算使用同一套阈值。
"""

import math
from collections import defaultdict

# ===================== 阈值与权重 =====================

PARAMS = {
    # 板块过滤
    "min_concept_size": 10,
    "concept_blacklist": [
        "昨日涨停", "昨日连板", "昨日触板", "昨日跌停", "昨日高振幅", "昨日换手",
        "最近多板", "最近涨停", "近期新高", "近期新低", "历史新高", "历史新低",
        "百日新高", "昨日放量大涨", "昨日放量下跌", "昨日活跃股", "昨日连板_含一字",
        "融资融券", "转融券标的", "MSCI", "标准普尔", "富时罗素",
        "沪深300", "上证380", "中证500", "深证1000", "上证50", "创业板指", "科创50",
        "机构重仓", "基金重仓", "社保重仓", "QFII重仓", "券商重仓", "信托重仓",
        "预盈预增", "业绩预升", "高送转", "送转填权", "破净股", "低价股", "高价股",
        "次新股", "创业板综", "科创板", "北交所", "AH股", "B股",
        "沪股通", "深股通", "标普", "股权转让", "定增", "员工持股", "参股",
        "举牌", "摘帽", "st板块", "同花顺", "东方财富", "融资余额",
        "连续亏损", "连续盈利", "东方财富热股", "同花顺热股", "小盘股", "中盘股",
        "大盘股", "微盘股", "白马股", "绩优股", "亏损股", "ST股",
        "趋势股", "题材股", "昨日高换手", "高市盈率", "低市盈率", "中盘成长",
        "大盘成长", "小盘成长", "中盘价值", "大盘价值", "小盘价值", "高市净率",
        "低市净率", "高股息", "证金持股", "汇金持股", "地方国资",
    ],
    # 事件检测
    "surge_ret_3m": 0.02,
    "surge_vol_ratio": 3.0,
    "move_ret_3m": 0.008,        # 无量能确认时的上行标记阈值
    "continue_rise_vol_ratio": 1.5,
    "seal_min_minutes": 2,
    "second_board_max_minutes": 2,
    # 概念强度
    "concept_score_weights": {
        "limit_up_cnt": 0.25,
        "wtd_ret": 0.20,
        "limit_up_ratio": 0.15,
        "vol_ratio": 0.15,
        "max_streak": 0.10,
        "seal_quality": 0.10,
        "persist": 0.05,
    },
    "concept_top_n": 30,
    # 主线聚合
    "strong_ret": 0.05,
    "jaccard_thr": 0.30,
    "jaccard_thr_large": 0.40,
    "max_group_concepts": 8,
    "min_strong_stocks": 5,
    "mainline_top_k": 3,
    # 梯队
    "tier_leader_early_time": "10:00",
    "tier_chase_after": "13:00",
    # 助攻
    "assist_window_minutes": [1, 15],
    "assist_tau_minutes": 5,
    "assist_weights": {"lead": 0.30, "surge": 0.20, "volume": 0.15,
                       "concept": 0.15, "corr": 0.20},
    "assist_top_n": 3,
    # 大单
    "big_order_abs_floor": 500000,
    "big_order_super_floor": 1000000,
    "big_order_quantile": 0.97,
    "big_order_merge_seconds": 3,
}


# ===================== 涨跌停 =====================

def limit_pct(code, name=""):
    """按板块给出涨跌幅限制。ST 5%、创业板/科创板 20%、北交所 30%、其余 10%。"""
    c = str(code).zfill(6)
    upper = (name or "").upper().replace(" ", "")
    if "ST" in upper or "退" in (name or ""):
        return 0.05
    if c.startswith(("300", "301", "688", "689")):
        return 0.20
    if c.startswith(("4", "8", "92")):
        return 0.30
    return 0.10


def round_price(value):
    """A 股价格按 0.01 四舍五入。"""
    return math.floor(value * 100 + 0.5) / 100


def limit_prices(pre_close, code, name=""):
    """返回 (涨停价, 跌停价)。"""
    pct = limit_pct(code, name)
    return (round_price(pre_close * (1 + pct)), round_price(pre_close * (1 - pct)))


# ===================== 分钟特征与事件检测 =====================

def minute_index(ts):
    """'2026-12-04 09:31' → 相对 09:30 的分钟序号。"""
    return (int(ts[11:13]) * 60 + int(ts[14:16])) - (9 * 60 + 30)


def clock(ts):
    return ts[11:16]


def build_features(bars, pre_close):
    """逐分钟特征：均价线(VWAP)、3 分钟涨跌、量比、是否创新高。

    bars: [{"t": "2026-12-04 09:31", "o","c","h","l","v","amt"}, ...]
    v 为手，amt 为元；VWAP = 累计成交额 / 累计成交量(股)。
    """
    feats = []
    cum_amt = 0.0
    cum_vol = 0.0
    prev_high = None
    for i, bar in enumerate(bars):
        volume_shares = bar["v"] * 100
        cum_amt += bar["amt"]
        cum_vol += volume_shares
        vwap = cum_amt / cum_vol if cum_vol > 0 else bar["c"]
        ret_3m = (bar["c"] / bars[i - 3]["c"] - 1) if i >= 3 else 0.0
        window = bars[max(0, i - 5):i]
        avg_v = sum(b["v"] for b in window) / len(window) if window else 0.0
        vol_ratio = bar["v"] / avg_v if avg_v > 0 else 0.0
        new_high = prev_high is not None and bar["c"] >= prev_high
        feats.append({
            "t": bar["t"],
            "o": bar["o"], "c": bar["c"], "h": bar["h"], "l": bar["l"],
            "v": bar["v"], "amt": bar["amt"],
            "vwap": vwap,
            "ret_pct": (bar["c"] / pre_close - 1) if pre_close else 0.0,
            "ret_3m": ret_3m,
            "vol_ratio": vol_ratio,
            "new_high": new_high,
            "idx": minute_index(bar["t"]),
        })
        prev_high = bar["h"] if prev_high is None else max(prev_high, bar["h"])
    return feats


def _event(kind, feats, index, strength=0.0, price=None):
    bar = feats[index]
    return {
        "type": kind,
        "ts": bar["t"],
        "clock": clock(bar["t"]),
        "price": price if price is not None else bar["c"],
        "strength": round(float(strength), 4),
        "idx": bar["idx"],
    }


def detect_events(feats, limit_up, limit_down):
    """按设计方案 5.3 的规则检测事件。

    急拉 ret_3m≥2% 且量比≥3；秒板 急拉起点到触板≤2分钟；
    封板 价格≥涨停价持续≥2分钟；开板 封板后跌破；炸板 触板但收盘未封住；
    打开跌停 触及跌停后回升；继续拉升 创分时新高且量比≥1.5。
    """
    events = []
    if not feats:
        return events

    seal_run = 0
    seal_start = 0
    sealed = False
    touched_up = False
    touched_down = False

    for i, f in enumerate(feats):
        if f["ret_3m"] >= PARAMS["surge_ret_3m"] and f["vol_ratio"] >= PARAMS["surge_vol_ratio"]:
            events.append(_event("急拉", feats, i, f["ret_3m"]))
        elif f["ret_3m"] >= PARAMS["move_ret_3m"]:
            # 无量能确认的稳步上行也要留下时间标记，否则这类票永远进不了助攻候选
            events.append(_event("异动", feats, i, f["ret_3m"]))
        if f["new_high"] and f["vol_ratio"] >= PARAMS["continue_rise_vol_ratio"]:
            events.append(_event("继续拉升", feats, i, f["vol_ratio"]))

        if limit_up and f["h"] >= limit_up:
            touched_up = True
            # 急拉起点 2 分钟内触板 → 秒板
            for e in reversed(events):
                if e["type"] == "急拉" and e["idx"] >= f["idx"] - PARAMS["second_board_max_minutes"]:
                    events.append(_event("秒板", feats, i, f["ret_3m"], limit_up))
                    break

        at_limit = limit_up is not None and f["c"] >= limit_up
        if at_limit:
            seal_run += 1
            if seal_run == 1:
                seal_start = i
            if seal_run >= PARAMS["seal_min_minutes"] and not sealed:
                sealed = True
                events.append(_event("封板", feats, seal_start, 1.0, limit_up))
        else:
            if sealed:
                sealed = False
                events.append(_event("开板", feats, i, 0.0))
            seal_run = 0

        if limit_down and f["l"] <= limit_down:
            touched_down = True
        elif touched_down and limit_down and f["c"] > limit_down:
            touched_down = False
            events.append(_event("打开跌停", feats, i, 0.0))

    if touched_up and not sealed:
        events.append(_event("炸板", feats, len(feats) - 1, 0.0))
    return events


def first_event_clock(events, kinds=("急拉", "封板", "秒板", "继续拉升")):
    """一组事件中最早的时钟时间，用于梯队排序。

    "异动"只在前述强事件都没有时才用：它由很小的涨幅触发，
    开盘几分钟的噪音就会命中，若与强事件并列取最早，
    会把所有助攻候选挤出 1~15 分钟窗口。
    """
    times = [e["clock"] for e in events if e["type"] in kinds]
    if times:
        return min(times)
    fallback = [e["clock"] for e in events if e["type"] == "异动"]
    return min(fallback) if fallback else None


# ===================== ① 概念强度打分 =====================

def percentile_map(values):
    """把一组指标值转成 0~1 分位（并列取平均秩）。"""
    items = [(k, v) for k, v in values.items() if v is not None]
    if not items:
        return {}
    items.sort(key=lambda kv: kv[1])
    n = len(items)
    ranks = {}
    i = 0
    while i < n:
        j = i
        while j + 1 < n and items[j + 1][1] == items[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0
        for k in range(i, j + 1):
            ranks[items[k][0]] = avg_rank / (n - 1) if n > 1 else 1.0
        i = j + 1
    return ranks


def score_concepts(concept_stats, weights=None, persist_map=None):
    """按设计方案 6.1 对每个概念打分。

    concept_stats: {concept: {"limit_up_cnt","limit_up_ratio","wtd_ret",
                              "up_ratio","max_streak","seal_quality","vol_ratio"}}
    persist_map: {concept: 近 3 日进入前 20 的次数}
    """
    weights = weights or PARAMS["concept_score_weights"]
    persist_map = persist_map or {}
    metrics = ["limit_up_cnt", "wtd_ret", "limit_up_ratio", "vol_ratio",
               "max_streak", "seal_quality"]
    percentiles = {}
    for metric in metrics:
        percentiles[metric] = percentile_map(
            {c: s.get(metric) for c, s in concept_stats.items()})
    persist_pct = percentile_map(persist_map)

    scored = {}
    for concept, stats in concept_stats.items():
        score = 0.0
        detail = {}
        for metric, weight in weights.items():
            if metric == "persist":
                value = persist_pct.get(concept, 0.0)
            else:
                value = percentiles[metric].get(concept, 0.0)
            score += weight * value
            detail[metric] = round(value, 4)
        scored[concept] = {
            "score": round(score, 4),
            "percentiles": detail,
            "raw": {k: stats.get(k) for k in metrics},
        }
    return scored


# ===================== ② 主线聚合 =====================

def _jaccard(a, b):
    if not a and not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def merge_by_jaccard(strong_sets, threshold=None, max_size=None, min_strong=None):
    """把强势股集合高度重叠的概念合并成主线（连通分量）。

    strong_sets: {concept: set(code)}
    返回 [{concepts: [...], strong: set(code)}]
    """
    threshold = threshold if threshold is not None else PARAMS["jaccard_thr"]
    max_size = max_size or PARAMS["max_group_concepts"]
    min_strong = min_strong if min_strong is not None else PARAMS["min_strong_stocks"]

    concepts = list(strong_sets)
    if not concepts:
        return []
    parent = {c: c for c in concepts}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x, y):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    thr = threshold
    for _ in range(3):
        for i, a in enumerate(concepts):
            for b in concepts[i + 1:]:
                if _jaccard(strong_sets[a], strong_sets[b]) >= thr:
                    union(a, b)
        groups = defaultdict(list)
        for c in concepts:
            groups[find(c)].append(c)
        if groups and max(len(g) for g in groups.values()) <= max_size:
            break
        thr = PARAMS["jaccard_thr_large"]  # 过大则提高阈值重新切分

    result = []
    for members in groups.values():
        strong = set()
        for c in members:
            strong |= strong_sets[c]
        if len(strong) < min_strong:
            continue
        result.append({"concepts": sorted(members), "strong": strong})
    result.sort(key=lambda g: (-len(g["strong"]), g["concepts"][0]))
    return result


def rank_mainlines(groups, scored, top_k=None):
    """给主线打分并排序：组内概念分按强势股数加权求和。"""
    top_k = top_k or PARAMS["mainline_top_k"]
    ranked = []
    for idx, group in enumerate(groups):
        concepts = group["concepts"]
        total = sum(len(group["strong"]) for _ in [0]) or 1
        score = sum(
            scored.get(c, {}).get("score", 0.0) * len(group["strong"])
            for c in concepts
        ) / (total * max(1, len(concepts)))
        best = max(concepts, key=lambda c: scored.get(c, {}).get("score", 0.0))
        ranked.append({
            "mainline_id": f"ML{idx + 1}",
            "name": best,
            "score": round(score, 4),
            "concepts": concepts,
            "strong": sorted(group["strong"]),
        })
    ranked.sort(key=lambda m: -m["score"])
    return ranked[:top_k]


# ===================== ③ 梯队划分 =====================

def build_tiers(mainline, concept_stats, events_by_code, members_by_concept=None):
    """主线内每个概念即一个梯队，按该梯队首个异动时间升序。

    members_by_concept: {concept: [code, ...]}，用于确定该梯队自己的启动时间。
    labels: 先导（最早异动）/ 主攻（涨停数最多或成交额最大）/ 补涨（午后启动）
    """
    members_by_concept = members_by_concept or {}
    tiers = []
    for concept in mainline["concepts"]:
        stats = concept_stats.get(concept, {})
        codes = members_by_concept.get(concept) or mainline["strong"]
        first = None
        for code in codes:
            if code not in events_by_code:
                continue
            t = first_event_clock(events_by_code[code])
            if t is None:
                continue
            if first is None or t < first:
                first = t
        tiers.append({
            "concept": concept,
            "start_time": first,
            "limit_up_cnt": stats.get("limit_up_cnt", 0),
            "amount": stats.get("amount", 0.0),
        })

    tiers.sort(key=lambda t: (t["start_time"] or "99:99", -t["limit_up_cnt"]))
    max_lu = max((t["limit_up_cnt"] for t in tiers), default=0)
    max_amt = max((t["amount"] for t in tiers), default=0.0)
    for i, tier in enumerate(tiers):
        labels = []
        if i == 0:
            labels.append("先导")
        if max_lu and tier["limit_up_cnt"] == max_lu and max_lu > 0:
            labels.append("主攻")
        elif max_amt and tier["amount"] == max_amt and tier["amount"] > 0:
            labels.append("主攻")
        if tier["start_time"] and tier["start_time"] >= PARAMS["tier_chase_after"]:
            labels.append("补涨")
        tier["tier_no"] = i + 1
        tier["role_tag"] = "+".join(labels) if labels else "跟随"
    return tiers


def assign_stock_tier(code, mainline, tiers, concept_stats, limit_up_ratio_by_concept=None):
    """个股归属去重：归属到 (涨停占比最大, 成分股最少) 的概念。"""
    candidates = []
    for tier in tiers:
        stats = concept_stats.get(tier["concept"], {})
        ratio = (limit_up_ratio_by_concept or {}).get(tier["concept"])
        if ratio is None:
            ratio = stats.get("limit_up_ratio", 0.0)
        size = stats.get("member_count", 10 ** 9)
        candidates.append((-ratio, size, tier))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


# ===================== ④ 个股角色 =====================

def assign_roles(tier_stocks, leader_code, events_by_code, feats_by_code, assist_scores=None):
    """在梯队内划分 龙头/中军/助攻/补涨/跟风。

    tier_stocks: [{code,name,pct,amount,float_cap,limit_up,streak,max_drawdown}]
    """
    assist_scores = assist_scores or {}
    roles = {}
    for stock in tier_stocks:
        code = stock["code"]
        events = events_by_code.get(code, [])
        first = first_event_clock(events)
        roles[code] = {
            "code": code,
            "name": stock.get("name", code),
            "pct": stock.get("pct"),
            "amount": stock.get("amount"),
            "float_cap": stock.get("float_cap"),
            "limit_up": bool(stock.get("limit_up")),
            "streak": stock.get("streak", 0),
            "first_event": first,
            "role": "跟风",
            "why": [],
        }

    if leader_code in roles:
        roles[leader_code]["role"] = "龙头"
        roles[leader_code]["why"].append("主线内连板数最高/封板最早")

    # 中军：成交额或流通市值居前、涨幅≥5%、走势平稳
    ordered = sorted(tier_stocks, key=lambda s: -(s.get("amount") or 0))
    if ordered:
        top_amount = ordered[0].get("amount") or 0
        for stock in tier_stocks:
            code = stock["code"]
            if code == leader_code or roles[code]["role"] != "跟风":
                continue
            big = (stock.get("amount") or 0) >= top_amount * 0.5 if top_amount else False
            stable = (stock.get("max_drawdown") or 1) < 0.06
            if big and (stock.get("pct") or 0) >= 5 and stable:
                roles[code]["role"] = "中军"
                roles[code]["why"].append("成交额居前且走势平稳")

    # 助攻：异动早于龙头 1~15 分钟
    leader_events = events_by_code.get(leader_code, [])
    leader_clock = first_event_clock(leader_events)
    if leader_clock:
        lo, hi = PARAMS["assist_window_minutes"]
        for stock in tier_stocks:
            code = stock["code"]
            if code == leader_code or roles[code]["role"] != "跟风":
                continue
            first = roles[code]["first_event"]
            if not first:
                continue
            delta = _clock_delta(leader_clock, first)
            if delta is not None and lo <= delta <= hi:
                roles[code]["role"] = "助攻"
                score = assist_scores.get(code, {}).get("score", 0)
                roles[code]["why"].append(f"早于龙头 {delta} 分钟异动，助攻分 {score}")

    # 补涨：未涨停、异动在龙头之后且偏午后
    for stock in tier_stocks:
        code = stock["code"]
        if code == leader_code or roles[code]["role"] != "跟风":
            continue
        first = roles[code]["first_event"]
        if not stock.get("limit_up") and first and leader_clock:
            delta = _clock_delta(first, leader_clock)
            if delta is not None and delta > 0 and first >= PARAMS["tier_chase_after"]:
                roles[code]["role"] = "补涨"
                roles[code]["why"].append("龙头走完后午后跟随")

    return roles


def _clock_delta(later, earlier):
    """later 相对 earlier 晚多少分钟（later 格式 HH:MM）。"""
    if not later or not earlier:
        return None
    l = int(later[:2]) * 60 + int(later[3:5])
    e = int(earlier[:2]) * 60 + int(earlier[3:5])
    return l - e


# ===================== ⑤ 助攻关系打分 =====================

def _percentile_ranks(values):
    """返回 {key: 0~1 分位}，用于 surge/volume 分项。"""
    return percentile_map(values)


def score_assists(leader_code, leader_events, candidates, feats_by_code, events_by_code,
                  shared_concepts=None, weights=None):
    """对单个龙头计算助攻候选的得分。

    candidates: [{code, name, concepts:[...]}]，需与龙头同概念
    返回按分数降序的 assist_edge 列表。
    """
    weights = weights or PARAMS["assist_weights"]
    lo, hi = PARAMS["assist_window_minutes"]
    tau = PARAMS["assist_tau_minutes"]

    leader_clock = first_event_clock(leader_events)
    if not leader_clock:
        return []

    # 候选的异动时间必须早于龙头 1~15 分钟
    entries = []
    for cand in candidates:
        code = cand["code"]
        if code == leader_code:
            continue
        events = events_by_code.get(code, [])
        first = first_event_clock(events)
        if not first:
            continue
        delta = _clock_delta(leader_clock, first)
        if delta is None or not (lo <= delta <= hi):
            continue
        feats = feats_by_code.get(code) or []
        # 异动强度：急拉幅度（3 分钟涨幅）取最大值，秒板额外加分
        max_ret = max((f.get("ret_3m", 0.0) for f in feats), default=0.0)
        has_second_board = any(e["type"] == "秒板" for e in events)
        surge = max_ret + (0.01 if has_second_board else 0.0)
        vol_ratio = max((f.get("vol_ratio", 0.0) for f in feats), default=0.0)
        shared = len(set(cand.get("concepts") or []) & set(shared_concepts or []))
        entries.append({
            "code": code,
            "name": cand.get("name", code),
            "delta": delta,
            "surge": surge,
            "vol_ratio": vol_ratio,
            "shared": shared,
            "helper_ts": first,
            "leader_ts": leader_clock,
        })
    if not entries:
        return []

    surge_pct = _percentile_ranks({e["code"]: e["surge"] for e in entries})
    vol_pct = _percentile_ranks({e["code"]: e["vol_ratio"] for e in entries})
    max_shared = max(e["shared"] for e in entries) or 1
    corr_map = _lead_correlation(leader_code, entries, feats_by_code)

    out = []
    for e in entries:
        lead = math.exp(-e["delta"] / tau)
        concept = e["shared"] / max_shared if max_shared else 0.0
        corr = corr_map.get(e["code"], 0.0)
        parts = {
            "lead": lead,
            "surge": surge_pct.get(e["code"], 0.0),
            "volume": vol_pct.get(e["code"], 0.0),
            "concept": concept,
            "corr": corr,
        }
        score = sum(weights[k] * parts[k] for k in weights)
        out.append({
            "code": e["code"],
            "name": e["name"],
            "score": round(score, 4),
            "detail": {k: round(v, 4) for k, v in parts.items()},
            "helper_ts": e["helper_ts"],
            "leader_ts": e["leader_ts"],
            "delta_minutes": e["delta"],
            "surge": round(e["surge"], 4),
            "vol_ratio": round(e["vol_ratio"], 2),
        })
    out.sort(key=lambda item: -item["score"])
    return out[:PARAMS["assist_top_n"]]


def _returns(feats):
    out = []
    for i in range(1, len(feats)):
        prev = feats[i - 1]["c"]
        out.append(feats[i]["c"] / prev - 1 if prev else 0.0)
    return out


def _lead_correlation(leader_code, entries, feats_by_code, max_lag=3):
    """窗口内 1 分钟收益率 lag=1~3 的最大相关系数（仅作加分）。"""
    leader = _returns(feats_by_code.get(leader_code, []))
    if len(leader) < 10:
        return {}
    result = {}
    for e in entries:
        other = _returns(feats_by_code.get(e["code"], []))
        if len(other) < 10:
            result[e["code"]] = 0.0
            continue
        best = 0.0
        for lag in range(1, max_lag + 1):
            a = leader[lag:]
            b = other[:-lag] if lag else other
            n = min(len(a), len(b))
            if n < 10:
                continue
            a, b = a[:n], b[:n]
            ma, mb = sum(a) / n, sum(b) / n
            cov = sum((x - ma) * (y - mb) for x, y in zip(a, b))
            va = math.sqrt(sum((x - ma) ** 2 for x in a))
            vb = math.sqrt(sum((y - mb) ** 2 for y in b))
            if va > 0 and vb > 0:
                best = max(best, cov / (va * vb))
        result[e["code"]] = max(0.0, best)
    return result


# ===================== ⑥ 大单提取 =====================

def extract_big_orders(ticks, abs_floor=None, super_floor=None, quantile=None,
                       merge_seconds=None):
    """从逐笔成交中提取大单。

    ticks: [{"ts":"09:31:05","price":12.3,"vol":500,"amount":6150,"side":"B"}]
    同方向、相邻间隔 ≤ merge_seconds 的成交合并为一笔母单；
    阈值取绝对下限与当日母单成交额分位数的较大者。
    """
    abs_floor = abs_floor if abs_floor is not None else PARAMS["big_order_abs_floor"]
    super_floor = super_floor if super_floor is not None else PARAMS["big_order_super_floor"]
    quantile = quantile if quantile is not None else PARAMS["big_order_quantile"]
    merge_seconds = merge_seconds if merge_seconds is not None else PARAMS["big_order_merge_seconds"]

    if not ticks:
        return []
    ordered = sorted(ticks, key=lambda t: t["ts"])

    merged = []
    for tick in ordered:
        if merged:
            last = merged[-1]
            gap = _seconds_between(last["end_ts"], tick["ts"])
            if last["side"] == tick["side"] and gap is not None and gap <= merge_seconds:
                last["end_ts"] = tick["ts"]
                last["amount"] += tick["amount"]
                last["volume"] += tick["vol"]
                last["price"] = tick["price"]
                continue
        merged.append({
            "start_ts": tick["ts"], "end_ts": tick["ts"],
            "price": tick["price"], "volume": tick["vol"], "amount": tick["amount"],
            "side": tick["side"],
        })

    amounts = sorted(m["amount"] for m in merged)
    idx = min(len(amounts) - 1, int(len(amounts) * quantile))
    threshold = max(abs_floor, amounts[idx])

    out = []
    for m in merged:
        if m["amount"] < threshold:
            continue
        out.append({
            "ts": m["start_ts"],
            "end_ts": m["end_ts"],
            "price": m["price"],
            "volume": m["volume"],
            "amount": round(m["amount"], 2),
            "side": m["side"],
            "level": "SUPER" if m["amount"] >= super_floor else "BIG",
        })
    out.sort(key=lambda o: o["ts"])
    return out


def _seconds_between(a, b):
    try:
        ta = int(a[:2]) * 3600 + int(a[3:5]) * 60 + int(a[6:8])
        tb = int(b[:2]) * 3600 + int(b[3:5]) * 60 + int(b[6:8])
        return tb - ta
    except (ValueError, TypeError):
        return None

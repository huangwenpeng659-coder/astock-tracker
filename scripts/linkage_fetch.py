"""东财数据抓取层（供联动复盘使用）。

东财接口在 GitHub runner 上会间歇性 RemoteDisconnected，所有调用都带重试。
每个接口都允许跨域，因此前端联动复盘页可以直接复用同样的 URL。
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"}
# 腾讯接口带上东财的 Referer 会返回 501，必须用自己的来源页
TENCENT_HEADERS = {"User-Agent": UA, "Referer": "https://gu.qq.com/"}

EM_UT = "fa5fd1943c7b386f172d6893dbfba10b"
CLIST_UT = "bd1d9ddb04089700cf9c27f6f7426281"

CLIST_URL = "https://push2.eastmoney.com/api/qt/clist/get"
ULIST_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
SLIST_URL = "https://push2.eastmoney.com/api/qt/slist/get"
ZTPOOL_URL = "https://push2ex.eastmoney.com/getTopicZTPool"
ZBPOOL_URL = "https://push2ex.eastmoney.com/getTopicZBPool"
DETAILS_URL = "https://push2.eastmoney.com/api/qt/stock/details/get"
TENCENT_MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query"

# clist 接口在同一 IP 连续请求后会被临时掐断，换镜像域名重试
CLIST_MIRRORS = [
    "https://push2.eastmoney.com/api/qt/clist/get",
    "https://push2delay.eastmoney.com/api/qt/clist/get",
    "https://1.push2.eastmoney.com/api/qt/clist/get",
    "https://7.push2.eastmoney.com/api/qt/clist/get",
    "https://82.push2.eastmoney.com/api/qt/clist/get",
]


def http_json(url, params, tries=4, timeout=20, backoff=1.5, mirrors=None, headers=None):
    """带重试的 GET。失败返回 None 而不是抛异常，让上层决定是否致命。

    mirrors 里的域名依次尝试，用于绕开单域名被掐断的情况。
    """
    hosts = mirrors or [url]
    last = None
    for attempt in range(tries):
        target = hosts[attempt % len(hosts)]
        try:
            resp = requests.get(target, params=params, timeout=timeout,
                                headers=headers or HEADERS)
            resp.raise_for_status()
            resp.encoding = "utf-8"
            return resp.json()
        except Exception as exc:
            last = exc
            time.sleep(backoff * (attempt + 1))
    print(f"  请求失败 {url}: {last}")
    return None


def clist_json(params, tries=6, timeout=20):
    """clist 接口专用：多域名轮换重试。"""
    last = None
    for attempt in range(tries):
        target = CLIST_MIRRORS[attempt % len(CLIST_MIRRORS)]
        try:
            resp = requests.get(target, params=params, timeout=timeout, headers=HEADERS)
            resp.raise_for_status()
            resp.encoding = "utf-8"
            return resp.json()
        except Exception as exc:
            last = exc
            time.sleep(1.5 * (attempt + 1))
    print(f"  clist 请求失败: {last}")
    return None


def em_secid(code):
    """代码 → 东财 secid。6/9 开头是沪市，其余深市，北交所用 0。"""
    c = str(code).zfill(6)
    if c.startswith(("6", "9")):
        return f"1.{c}"
    return f"0.{c}"


def board_secid(board_code):
    """概念板块 → 东财 secid（板块统一是 90.BKxxxx）。"""
    return f"90.{board_code}"


# ============ 涨停池 / 炸板池 ============

def fetch_limitup_pool(trade_date):
    """涨停池。date 形如 '20261204'。

    注意：东财该接口对非当日日期会返回最近交易日的池子，因此调用方需要自己核对 qdate。
    """
    params = {
        "ut": "7eea3edcaed734bea9cbfc24409ed989",
        "dpt": "wz.ztzt",
        "Pageindex": "0",
        "pagesize": "400",
        "sort": "fbt:asc",
        "date": trade_date,
    }
    data = http_json(ZTPOOL_URL, params, timeout=20)
    if not data or not isinstance(data.get("data"), dict):
        return None
    payload = data["data"]
    pool = []
    for item in payload.get("pool") or []:
        code = str(item.get("c") or "").zfill(6)
        if not code:
            continue
        pool.append({
            "code": code,
            "name": item.get("n") or code,
            "price": _div100(item.get("p")),
            "pct": item.get("zdp"),
            "amount": item.get("amount") or 0,
            "float_cap": item.get("ltsz") or 0,
            "turnover": item.get("hs"),
            "streak": int(item.get("lbc") or 1),
            "first_seal": _fmt_time(item.get("fbt")),
            "seal_fund": item.get("fund") or 0,
            "broken_times": int(item.get("zbc") or 0),
            "industry": item.get("hybk") or "",
        })
    return {"trade_date": payload.get("qdate"), "stocks": pool}


def fetch_broken_pool(trade_date):
    """炸板池。"""
    params = {
        "ut": "7eea3edcaed734bea9cbfc24409ed989",
        "dpt": "wz.ztzt",
        "Pageindex": "0",
        "pagesize": "400",
        "sort": "fbt:asc",
        "date": trade_date,
    }
    data = http_json(ZBPOOL_URL, params, timeout=20)
    if not data or not isinstance(data.get("data"), dict):
        return []
    out = []
    for item in data["data"].get("pool") or []:
        code = str(item.get("c") or "").zfill(6)
        if not code:
            continue
        out.append({
            "code": code,
            "name": item.get("n") or code,
            "pct": item.get("zdp"),
            "first_seal": _fmt_time(item.get("fbt")),
            "broken_times": int(item.get("zbc") or 0),
        })
    return out


def _div100(value):
    try:
        return round(float(value) / 100, 2)
    except (TypeError, ValueError):
        return 0.0


def _fmt_time(value):
    """'92500' / 92500 → '09:25'。"""
    if value in (None, "", "-"):
        return ""
    digits = str(int(value)).zfill(6)
    return f"{digits[:2]}:{digits[2:4]}"


# ============ 概念板块 ============

def fetch_concept_boards():
    """全部概念板块列表（东财 m:90+t:3）。返回 {board_code: name}。"""
    boards = {}
    for page in range(1, 12):
        params = {
            "ut": CLIST_UT, "pn": str(page), "pz": "100", "po": "1", "np": "1",
            "fltt": "2", "invt": "2", "fid": "f3",
            "fs": "m:90+t:3+f:!50", "fields": "f12,f14",
        }
        data = clist_json(params)
        if not data or not isinstance(data.get("data"), dict):
            break
        diff = data["data"].get("diff") or []
        if not diff:
            break
        for item in diff:
            if item.get("f12") and item.get("f14"):
                boards[item["f12"]] = item["f14"]
        total = int(data["data"].get("total") or 0)
        if len(boards) >= total or len(diff) < 100:
            break
    return boards


def fetch_concept_names_by_codes(stock_concepts):
    """用个股概念接口反推板块代码→名称。

    概念板块列表接口（clist）被掐断时，个股概念接口仍然可用，
    从涨停股的板块归属里就能拿到参与打分的板块名称。
    """
    names = {}
    for boards in (stock_concepts or {}).values():
        for code, name in boards:
            if code and name and code not in names:
                names[code] = name
    return names


def fetch_board_members(board_code, limit=200):
    """概念板块成分股（按涨幅倒序），返回 [{code,name,pct,amount,float_cap,turnover}]。"""
    params = {
        "ut": CLIST_UT, "pn": "1", "pz": str(limit), "po": "1", "np": "1",
        "fltt": "2", "invt": "2", "fid": "f3",
        "fs": f"b:{board_code}",
        "fields": "f2,f3,f5,f6,f8,f12,f14,f20,f21",
    }
    data = clist_json(params)
    if not data or not isinstance(data.get("data"), dict):
        return []
    out = []
    for item in data["data"].get("diff") or []:
        code = str(item.get("f12") or "").zfill(6)
        if not code:
            continue
        out.append({
            "code": code,
            "name": item.get("f14") or code,
            "price": item.get("f2"),
            "pct": item.get("f3"),
            "volume": item.get("f5"),
            "amount": item.get("f6"),
            "turnover": item.get("f8"),
            "float_cap": item.get("f21"),
        })
    return out


def fetch_stock_concepts(code):
    """单只股票所属的概念板块，返回 [(board_code, board_name)]。"""
    params = {
        "ut": CLIST_UT, "fltt": "2", "invt": "2", "fields": "f12,f14",
        "secid": em_secid(code), "pn": "1", "pz": "100", "po": "1", "np": "1",
        "fid": "f62", "spt": "3",
    }
    data = http_json(SLIST_URL, params, timeout=15, tries=3)
    if not data or not isinstance(data.get("data"), dict):
        return []
    return [(item.get("f12"), item.get("f14"))
            for item in data["data"].get("diff") or [] if item.get("f12")]


def fetch_stock_concepts_batch(codes, max_workers=8):
    """批量取概念归属，返回 {code: [(board_code, board_name)]}。"""
    result = {}
    codes = list(codes)

    def one(code):
        return code, fetch_stock_concepts(code)

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        for code, boards in ex.map(one, codes):
            result[code] = boards
    return result


def fetch_board_daily(board_code, limit=10):
    """概念板块日K（用于算成交额放量倍数与持续性）。"""
    params = {
        "secid": board_secid(board_code), "klt": "101", "fqt": "0",
        "lmt": str(limit), "end": "20500101",
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57",
        "ut": EM_UT,
    }
    data = http_json(KLINE_URL, params, timeout=20)
    if not data or not isinstance(data.get("data"), dict):
        return []
    out = []
    for line in data["data"].get("klines") or []:
        parts = line.split(",")
        if len(parts) < 7:
            continue
        out.append({
            "date": parts[0], "open": _f(parts[1]), "close": _f(parts[2]),
            "high": _f(parts[3]), "low": _f(parts[4]),
            "volume": _f(parts[5]), "amount": _f(parts[6]),
        })
    return out


def _f(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


# ============ 分钟线 / 逐笔 ============

def fetch_minute_bars(code, period="1", limit=300, beg=None, end=None):
    """分钟K线。东财只提供最近一个交易日，beg/end 参数不生效，调用方需注意。

    返回 [{"t","o","c","h","l","v","amt"}]，v 为手，amt 为元。
    """
    params = {
        "secid": em_secid(code), "klt": period, "fqt": "0",
        "lmt": str(limit), "end": "20500101",
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
        "ut": EM_UT,
    }
    if beg:
        params["beg"] = beg
    if end:
        params["end"] = end
    data = http_json(KLINE_URL, params, timeout=20)
    if data and isinstance(data.get("data"), dict):
        out = []
        for line in data["data"].get("klines") or []:
            parts = line.split(",")
            if len(parts) < 7:
                continue
            out.append({
                "t": parts[0],
                "o": _f(parts[1]), "c": _f(parts[2]), "h": _f(parts[3]), "l": _f(parts[4]),
                "v": _f(parts[5]), "amt": _f(parts[6]),
            })
        if out:
            return out
    return fetch_minute_bars_tencent(code)


def fetch_minute_bars_tencent(code):
    """腾讯分钟线兜底：东财 push2his 被掐断时使用。

    腾讯给的是累计量，需要逐根做差；只有价格没有 OHLC，
    因此用相邻收盘价近似开高低。
    """
    symbol = ("sh" if str(code).startswith("6") else "sz") + str(code)
    data = http_json(TENCENT_MINUTE_URL, {"code": symbol}, tries=3, timeout=15,
                     headers=TENCENT_HEADERS)
    payload = ((data or {}).get("data") or {}).get(symbol) or {}
    rows = ((payload.get("data") or {}).get("data")) or []
    date = ((payload.get("data") or {}).get("date")) or ""
    if not rows or len(date) < 8:
        return []
    out = []
    prev_vol = 0.0
    prev_close = None
    for line in rows:
        parts = line.strip().split()
        if len(parts) < 3:
            continue
        hhmm = parts[0]
        price = _f(parts[1])
        cum_vol = _f(parts[2])
        if price <= 0:
            continue
        vol = max(0.0, cum_vol - prev_vol)
        prev_vol = cum_vol
        open_price = price if prev_close is None else prev_close
        out.append({
            "t": f"{date[:4]}-{date[4:6]}-{date[6:8]} {hhmm[:2]}:{hhmm[2:4]}",
            "o": open_price, "c": price,
            "h": max(open_price, price), "l": min(open_price, price),
            "v": vol, "amt": vol * price,
        })
        prev_close = price
    return out


def fetch_ticks(code, limit=6000):
    """逐笔成交。side: B=主动买, S=主动卖, N=中性/集合竞价。"""
    params = {
        "secid": em_secid(code), "pos": "0",
        "fields1": "f1,f2,f3,f4", "fields2": "f51,f52,f53,f54,f55",
        "ut": EM_UT,
    }
    data = http_json(DETAILS_URL, params, timeout=25)
    if not data or not isinstance(data.get("data"), dict):
        return []
    payload = data["data"]
    out = []
    for line in payload.get("details") or []:
        parts = line.split(",")
        if len(parts) < 5:
            continue
        price = _f(parts[1])
        vol = _f(parts[2])       # 手
        kind = int(parts[4])
        # 东财类型：1=主买、2=主卖、4=中性/集合竞价
        side = {1: "B", 2: "S"}.get(kind, "N")
        out.append({
            "ts": parts[0],
            "price": price,
            "vol": vol,
            "amount": round(price * vol * 100, 2),
            "side": side,
        })
    out.sort(key=lambda t: t["ts"])
    return out


def fetch_minute_bars_batch(codes, period="1", limit=300, max_workers=8):
    """批量分钟线。返回 {code: [bar,...]}。"""
    result = {}
    codes = list(codes)

    def one(code):
        return code, fetch_minute_bars(code, period=period, limit=limit)

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        for code, bars in ex.map(one, codes):
            result[code] = bars
    return result


def fetch_ticks_batch(codes, max_workers=6):
    """批量逐笔。返回 {code: [tick,...]}。"""
    result = {}
    codes = list(codes)

    def one(code):
        return code, fetch_ticks(code)

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        for code, ticks in ex.map(one, codes):
            result[code] = ticks
    return result

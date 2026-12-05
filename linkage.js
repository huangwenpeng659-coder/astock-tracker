/* 主线·梯队·助攻联动 —— 前端实时计算引擎。
 *
 * 与 scripts/linkage.py 使用同一套阈值与规则，保证页面与后端批处理结果一致。
 * 东财各接口都允许跨域，浏览器直接取数，不经过服务器。
 */

const LinkageParams = {
  min_concept_size: 10,
  strong_ret: 0.05,
  assist_window_minutes: [1, 15],
  assist_tau_minutes: 5,
  assist_top_n: 3,
  surge_ret_3m: 0.02,
  surge_vol_ratio: 3.0,
  move_ret_3m: 0.008,        // 无量能确认时的上行标记阈值
  continue_rise_vol_ratio: 1.5,
  seal_min_minutes: 2,
  second_board_max_minutes: 2,
  max_panels: 4,
  /* 标签类/宽泛概念几乎每只票都有，用它们判断"同板块"没有意义 */
  concept_blacklist: [
    '昨日涨停', '昨日连板', '昨日触板', '昨日跌停', '昨日高振幅', '昨日换手',
    '最近多板', '最近涨停', '近期新高', '近期新低', '历史新高', '历史新低',
    '百日新高', '昨日放量大涨', '昨日放量下跌', '昨日活跃股', '昨日连板_含一字',
    '融资融券', '转融券标的', 'MSCI', '标准普尔', '富时罗素',
    '沪深300', '上证380', '中证500', '深证1000', '上证50', '创业板指', '科创50',
    '机构重仓', '基金重仓', '社保重仓', 'QFII重仓', '券商重仓', '信托重仓',
    '预盈预增', '业绩预升', '高送转', '送转填权', '破净股', '低价股', '高价股',
    '次新股', '创业板综', '科创板', '北交所', 'AH股', 'B股',
    '沪股通', '深股通', '标普', '股权转让', '定增', '员工持股', '参股',
    '举牌', '摘帽', 'st板块', '同花顺', '东方财富', '融资余额',
    '连续亏损', '连续盈利', '东方财富热股', '同花顺热股', '小盘股', '中盘股',
    '大盘股', '微盘股', '白马股', '绩优股', '亏损股', 'ST股',
    '趋势股', '题材股', '昨日高换手', '高市盈率', '低市盈率', '中盘成长',
    '大盘成长', '小盘成长', '中盘价值', '大盘价值', '小盘价值', '高市净率',
    '低市净率', '高股息', '证金持股', '汇金持股', '地方国资', '央企改革',
  ],
};

function isBlacklistConcept(name) {
  if (!name) return true;
  return LinkageParams.concept_blacklist.some(t => name.includes(t));
}

const EM_UA_HINT = { 'User-Agent': 'Mozilla/5.0' };

// 东财 clist 接口在同一 IP 连续请求后会被掐断，换镜像域名重试
const CLIST_MIRRORS = [
  'https://push2.eastmoney.com/api/qt/clist/get',
  'https://push2delay.eastmoney.com/api/qt/clist/get',
  'https://1.push2.eastmoney.com/api/qt/clist/get',
  'https://7.push2.eastmoney.com/api/qt/clist/get',
  'https://82.push2.eastmoney.com/api/qt/clist/get',
];

function emSecid(code) {
  const c = String(code).padStart(6, '0');
  return (c[0] === '6' || c[0] === '9' ? '1.' : '0.') + c;
}

function linkageTodayStr() {
  return new Date().toLocaleDateString('sv-SE');
}

async function emJson(url, params, tries = 3) {
  const mirrors = url.includes('/clist/get') ? CLIST_MIRRORS : [url];
  let last = null;
  for (let i = 0; i < tries; i++) {
    try {
      const q = new URLSearchParams(params);
      q.set('_', String(Date.now()));
      const res = await fetch(`${mirrors[i % mirrors.length]}?${q}`, { cache: 'no-store' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return await res.json();
    } catch (e) {
      last = e;
      await new Promise(r => setTimeout(r, 600 * (i + 1)));
    }
  }
  console.error('东财接口失败', url, last);
  return null;
}

/* ============ 数据获取 ============ */

async function fetchLimitupPool(date) {
  const j = await emJson('https://push2ex.eastmoney.com/getTopicZTPool', {
    ut: '7eea3edcaed734bea9cbfc24409ed989', dpt: 'wz.ztzt',
    Pageindex: '0', pagesize: '400', sort: 'fbt:asc', date: date,
  });
  if (!j || !j.data) return null;
  return {
    qdate: String(j.data.qdate || ''),
    stocks: (j.data.pool || []).map(x => ({
      code: String(x.c || '').padStart(6, '0'),
      name: x.n || '',
      pct: x.zdp,
      streak: Number(x.lbc || 1),
      first_seal: fmtEmTime(x.fbt),
      amount: x.amount || 0,
      industry: x.hybk || '',
    })).filter(s => s.code),
  };
}

function fmtEmTime(v) {
  if (v === null || v === undefined || v === '') return '';
  const d = String(Math.trunc(Number(v))).padStart(6, '0');
  return `${d.slice(0, 2)}:${d.slice(2, 4)}`;
}

async function fetchStockConcepts(code) {
  const j = await emJson('https://push2.eastmoney.com/api/qt/slist/get', {
    ut: 'bd1d9ddb04089700cf9c27f6f7426281', fltt: '2', invt: '2',
    fields: 'f12,f14', secid: emSecid(code), pn: '1', pz: '100',
    po: '1', np: '1', fid: 'f62', spt: '3',
  });
  if (!j || !j.data || !Array.isArray(j.data.diff)) return [];
  return j.data.diff.map(x => ({ code: x.f12, name: x.f14 })).filter(x => x.code);
}

async function fetchBoardMembers(boardCode, limit = 100) {
  const j = await emJson('https://push2.eastmoney.com/api/qt/clist/get', {
    ut: 'bd1d9ddb04089700cf9c27f6f7426281', pn: '1', pz: String(limit),
    po: '1', np: '1', fltt: '2', invt: '2', fid: 'f3',
    fs: `b:${boardCode}`, fields: 'f2,f3,f5,f6,f8,f12,f14,f20,f21',
  });
  if (!j || !j.data || !Array.isArray(j.data.diff)) return [];
  return j.data.diff.map(x => ({
    code: String(x.f12 || '').padStart(6, '0'),
    name: x.f14 || '',
    price: x.f2, pct: x.f3, amount: x.f6 || 0,
    turnover: x.f8, float_cap: x.f21,
  })).filter(s => s.code);
}

/* 批量取板块行情：一次请求拿到多个板块的涨跌幅与涨跌家数，
 * 用来先筛出值得展开的板块，避免对几十个概念逐个请求成分股。 */
async function fetchBoardQuotes(boardCodes) {
  const out = {};
  for (let i = 0; i < boardCodes.length; i += 50) {
    const chunk = boardCodes.slice(i, i + 50);
    const j = await emJson('https://push2.eastmoney.com/api/qt/ulist.np/get', {
      ut: 'bd1d9ddb04089700cf9c27f6f7426281', fltt: '2', invt: '2',
      fields: 'f2,f3,f12,f14,f104,f105,f20,f62',
      secids: chunk.map(c => '90.' + c).join(','),    });
    if (!j || !j.data) continue;
    const diff = Array.isArray(j.data.diff) ? j.data.diff : Object.values(j.data.diff || {});
    diff.forEach(d => {
      if (d && d.f12) out[d.f12] = d;
    });
  }
  return out;
}

async function fetchQuoteBatch(codes) {
  const out = {};
  for (let i = 0; i < codes.length; i += 50) {
    const chunk = codes.slice(i, i + 50);
    const j = await emJson('https://push2.eastmoney.com/api/qt/ulist.np/get', {
      ut: 'bd1d9ddb04089700cf9c27f6f7426281', fltt: '2', invt: '2',
      fields: 'f2,f3,f4,f5,f6,f12,f14,f15,f16,f17,f18',
      secids: chunk.map(emSecid).join(','),
    });
    if (!j || !j.data) continue;
    const diff = Array.isArray(j.data.diff) ? j.data.diff : Object.values(j.data.diff || {});
    diff.forEach(d => {
      if (d && d.f12) out[d.f12] = d;
    });
  }
  return out;
}

async function fetchMinuteBars(code, period = '1', limit = 300) {
  const j = await emJson('https://push2his.eastmoney.com/api/qt/stock/kline/get', {
    secid: emSecid(code), klt: period, fqt: '0', lmt: String(limit),
    end: '20500101', fields1: 'f1,f2,f3,f4,f5,f6',
    fields2: 'f51,f52,f53,f54,f55,f56,f57,f58',
    ut: 'fa5fd1943c7b386f172d6893dbfba10b',
  });
  if (j && j.data && Array.isArray(j.data.klines)) {
    return j.data.klines.map(line => {
      const p = line.split(',');
      return {
        t: p[0], o: +p[1], c: +p[2], h: +p[3], l: +p[4],
        v: +p[5], amt: +p[6],
      };
    }).filter(b => Number.isFinite(b.c) && b.c > 0);
  }
  return fetchMinuteBarsTencent(code);
}

/* 腾讯分钟线兜底：东财 push2his 被掐断时使用，同样允许跨域。
 * 腾讯给的是累计量，需要逐根做差；只有价格没有 OHLC，
 * 因此用相邻收盘价近似开高低。 */
async function fetchMinuteBarsTencent(code) {
  const symbol = (String(code)[0] === '6' ? 'sh' : 'sz') + String(code);
  const j = await emJson('https://web.ifzq.gtimg.cn/appstock/app/minute/query', {
    code: symbol,
  }, 2);
  const payload = j && j.data && j.data[symbol];
  if (!payload || !payload.data || !Array.isArray(payload.data.data)) return [];
  const rows = payload.data.data;
  const date = payload.data.date || '';
  const out = [];
  let prevVol = 0;
  let prevClose = null;
  rows.forEach(line => {
    const p = line.trim().split(/\s+/);
    if (p.length < 3) return;
    const hhmm = p[0];
    const price = parseFloat(p[1]);
    const cumVol = parseFloat(p[2]);
    if (!Number.isFinite(price) || price <= 0) return;
    const vol = Math.max(0, cumVol - prevVol);
    prevVol = cumVol;
    const open = prevClose === null ? price : prevClose;
    const high = Math.max(open, price);
    const low = Math.min(open, price);
    prevClose = price;
    out.push({
      t: `${date.slice(0, 4)}-${date.slice(4, 6)}-${date.slice(6, 8)} ${hhmm.slice(0, 2)}:${hhmm.slice(2, 4)}`,
      o: open, c: price, h: high, l: low,
      v: vol, amt: vol * price,
    });
  });
  return out;
}

/* ============ 特征与事件（与 linkage.py 一致） ============ */

function limitPct(code, name) {
  const c = String(code).padStart(6, '0');
  const upper = (name || '').toUpperCase().replace(/ /g, '');
  if (upper.includes('ST') || (name || '').includes('退')) return 0.05;
  if (c.startsWith('300') || c.startsWith('301') || c.startsWith('688') || c.startsWith('689')) return 0.20;
  if (c.startsWith('4') || c.startsWith('8') || c.startsWith('92')) return 0.30;
  return 0.10;
}

function roundPrice(v) { return Math.floor(v * 100 + 0.5) / 100; }

function limitPrices(preClose, code, name) {
  const pct = limitPct(code, name);
  return [roundPrice(preClose * (1 + pct)), roundPrice(preClose * (1 - pct))];
}

function minuteIndex(ts) {
  return (parseInt(ts.slice(11, 13), 10) * 60 + parseInt(ts.slice(14, 16), 10)) - 570;
}

function buildFeatures(bars, preClose) {
  const feats = [];
  let cumAmt = 0, cumVol = 0, prevHigh = null;
  for (let i = 0; i < bars.length; i++) {
    const b = bars[i];
    cumAmt += b.amt;
    cumVol += b.v * 100;
    const vwap = cumVol > 0 ? cumAmt / cumVol : b.c;
    const ret3m = i >= 3 ? b.c / bars[i - 3].c - 1 : 0;
    const win = bars.slice(Math.max(0, i - 5), i);
    const avgV = win.length ? win.reduce((s, x) => s + x.v, 0) / win.length : 0;
    const volRatio = avgV > 0 ? b.v / avgV : 0;
    const newHigh = prevHigh !== null && b.c >= prevHigh;
    feats.push({
      t: b.t, o: b.o, c: b.c, h: b.h, l: b.l, v: b.v, amt: b.amt,
      vwap, ret_pct: preClose ? b.c / preClose - 1 : 0,
      ret_3m: ret3m, vol_ratio: volRatio, new_high: newHigh,
      idx: minuteIndex(b.t), clock: b.t.slice(11, 16),
    });
    prevHigh = prevHigh === null ? b.h : Math.max(prevHigh, b.h);
  }
  return feats;
}

function detectEvents(feats, limitUp, limitDown) {
  const P = LinkageParams;
  const events = [];
  if (!feats.length) return events;
  let sealRun = 0, sealStart = 0, sealed = false, touchedUp = false, touchedDown = false;
  const ev = (type, i, strength, price) => ({
    type, ts: feats[i].t, clock: feats[i].clock,
    price: price !== undefined ? price : feats[i].c,
    strength: strength || 0, idx: feats[i].idx,
  });

  for (let i = 0; i < feats.length; i++) {
    const f = feats[i];
    if (f.ret_3m >= P.surge_ret_3m && f.vol_ratio >= P.surge_vol_ratio) {
      events.push(ev('急拉', i, f.ret_3m));
    } else if (f.ret_3m >= P.move_ret_3m) {
      // 无量能确认的稳步上行也要留下时间标记，否则这类票永远进不了助攻候选
      events.push(ev('异动', i, f.ret_3m));
    }
    if (f.new_high && f.vol_ratio >= P.continue_rise_vol_ratio) {
      events.push(ev('继续拉升', i, f.vol_ratio));
    }
    if (limitUp && f.h >= limitUp) {
      touchedUp = true;
      for (let k = events.length - 1; k >= 0; k--) {
        const e = events[k];
        if (e.type === '急拉' && e.idx >= f.idx - P.second_board_max_minutes) {
          events.push(ev('秒板', i, f.ret_3m, limitUp));
          break;
        }
        if (e.type !== '急拉') continue;
      }
    }
    if (limitUp && f.c >= limitUp) {
      sealRun++;
      if (sealRun === 1) sealStart = i;
      if (sealRun >= P.seal_min_minutes && !sealed) {
        sealed = true;
        events.push(ev('封板', sealStart, 1, limitUp));
      }
    } else {
      if (sealed) {
        sealed = false;
        events.push(ev('开板', i));
      }
      sealRun = 0;
    }
    if (limitDown && f.l <= limitDown) {
      touchedDown = true;
    } else if (touchedDown && limitDown && f.c > limitDown) {
      touchedDown = false;
      events.push(ev('打开跌停', i));
    }
  }
  if (touchedUp && !sealed) events.push(ev('炸板', feats.length - 1));
  return events;
}

function firstEventClock(events) {
  // "异动"只在前述强事件都没有时才用：它由很小的涨幅触发，开盘几分钟的噪音
  // 就会命中，若与强事件并列取最早，会把所有助攻候选挤出 1~15 分钟窗口。
  const kinds = ['急拉', '封板', '秒板', '继续拉升'];
  const times = events.filter(e => kinds.includes(e.type)).map(e => e.clock);
  if (times.length) return times.sort()[0];
  const fallback = events.filter(e => e.type === '异动').map(e => e.clock);
  return fallback.length ? fallback.sort()[0] : null;
}

function clockDelta(later, earlier) {
  if (!later || !earlier) return null;
  const l = parseInt(later.slice(0, 2), 10) * 60 + parseInt(later.slice(3, 5), 10);
  const e = parseInt(earlier.slice(0, 2), 10) * 60 + parseInt(earlier.slice(3, 5), 10);
  return l - e;
}

/* ============ 助攻打分（与 linkage.py 一致） ============ */

function returns(feats) {
  const out = [];
  for (let i = 1; i < feats.length; i++) {
    const prev = feats[i - 1].c;
    out.push(prev ? feats[i].c / prev - 1 : 0);
  }
  return out;
}

function pearson(a, b) {
  const n = Math.min(a.length, b.length);
  if (n < 10) return 0;
  const x = a.slice(0, n), y = b.slice(0, n);
  const mx = x.reduce((s, v) => s + v, 0) / n;
  const my = y.reduce((s, v) => s + v, 0) / n;
  let cov = 0, vx = 0, vy = 0;
  for (let i = 0; i < n; i++) {
    cov += (x[i] - mx) * (y[i] - my);
    vx += (x[i] - mx) ** 2;
    vy += (y[i] - my) ** 2;
  }
  if (vx <= 0 || vy <= 0) return 0;
  return cov / Math.sqrt(vx * vy);
}

function leadCorrelation(leaderCode, entries, featsByCode) {
  const leader = returns(featsByCode[leaderCode] || []);
  const out = {};
  if (leader.length < 10) return out;
  entries.forEach(e => {
    const other = returns(featsByCode[e.code] || []);
    if (other.length < 10) { out[e.code] = 0; return; }
    let best = 0;
    for (let lag = 1; lag <= 3; lag++) {
      const a = leader.slice(lag);
      const b = other.slice(0, other.length - lag);
      const c = pearson(a, b);
      if (c > best) best = c;
    }
    out[e.code] = Math.max(0, best);
  });
  return out;
}

function percentileMap(values) {
  const keys = Object.keys(values).filter(k => values[k] !== null && values[k] !== undefined);
  if (!keys.length) return {};
  const sorted = keys.slice().sort((a, b) => values[a] - values[b]);
  const out = {};
  let i = 0;
  while (i < sorted.length) {
    let j = i;
    while (j + 1 < sorted.length && values[sorted[j + 1]] === values[sorted[i]]) j++;
    const avgRank = (i + j) / 2;
    for (let k = i; k <= j; k++) out[sorted[k]] = sorted.length > 1 ? avgRank / (sorted.length - 1) : 1;
    i = j + 1;
  }
  return out;
}

function scoreAssists(leaderCode, leaderEvents, candidates, featsByCode, eventsByCode, sharedConcepts) {
  const P = LinkageParams;
  const [lo, hi] = P.assist_window_minutes;
  const leaderClock = firstEventClock(leaderEvents);
  if (!leaderClock) return [];

  const entries = [];
  candidates.forEach(cand => {
    if (cand.code === leaderCode) return;
    const events = eventsByCode[cand.code] || [];
    const first = firstEventClock(events);
    if (!first) return;
    const delta = clockDelta(leaderClock, first);
    if (delta === null || delta < lo || delta > hi) return;
    // 异动强度：急拉幅度（3 分钟涨幅）取最大值，秒板额外加分
    const feats = featsByCode[cand.code] || [];
    const maxRet = feats.reduce((s, f) => Math.max(s, f.ret_3m || 0), 0);
    const hasSecondBoard = events.some(e => e.type === '秒板');
    const surge = maxRet + (hasSecondBoard ? 0.01 : 0);
    const volRatio = feats.reduce((s, f) => Math.max(s, f.vol_ratio), 0);
    const shared = (cand.concepts || []).filter(c => (sharedConcepts || []).includes(c)).length;
    entries.push({
      code: cand.code, name: cand.name, delta, surge, vol_ratio: volRatio,
      shared, helper_ts: first, leader_ts: leaderClock,
    });
  });
  if (!entries.length) return [];

  const surgePct = percentileMap(Object.fromEntries(entries.map(e => [e.code, e.surge])));
  const volPct = percentileMap(Object.fromEntries(entries.map(e => [e.code, e.vol_ratio])));
  const maxShared = Math.max(...entries.map(e => e.shared)) || 1;
  const corr = leadCorrelation(leaderCode, entries, featsByCode);

  const weights = { lead: 0.30, surge: 0.20, volume: 0.15, concept: 0.15, corr: 0.20 };
  const out = entries.map(e => {
    const detail = {
      lead: Math.exp(-e.delta / P.assist_tau_minutes),
      surge: surgePct[e.code] || 0,
      volume: volPct[e.code] || 0,
      concept: e.shared / maxShared,
      corr: corr[e.code] || 0,
    };
    let score = 0;
    Object.keys(weights).forEach(k => { score += weights[k] * detail[k]; });
    return {
      code: e.code, name: e.name, score, detail,
      helper_ts: e.helper_ts, leader_ts: e.leader_ts,
      delta_minutes: e.delta,
    };
  });
  out.sort((a, b) => b.score - a.score);
  return out.slice(0, P.assist_top_n);
}

function corrWith(leaderCode, peerCode, featsByCode) {
  const leader = returns(featsByCode[leaderCode] || []);
  const peer = returns(featsByCode[peerCode] || []);
  if (leader.length < 20 || peer.length < 20) return 0;
  let best = 0;
  for (let lag = 0; lag <= 3; lag++) {
    const a = leader.slice(lag);
    const b = lag ? peer.slice(0, peer.length - lag) : peer;
    const c = pearson(a, b);
    if (Math.abs(c) > Math.abs(best)) best = c;
  }
  return best;
}

/* ============ 主流程：给一只票找同板块后排 ============= */

/* 兜底方案：从涨停池反查同概念个股。
 * clist（板块成分股）在同一 IP 连续请求后会被掐断，
 * 而涨停池 + 个股概念（slist）稳定，因此用它来定位同板块的强势股。 */
async function peersFromLimitupPool(targetCode, targetConcepts) {
  const day = linkageTodayStr().replace(/-/g, '');
  const pool = await fetchLimitupPool(day);
  if (!pool || !pool.stocks.length) return [];

  const names = new Set(targetConcepts.map(c => c.name));
  const codes = new Set(targetConcepts.map(c => c.code));
  const others = pool.stocks.filter(s => s.code !== targetCode);

  const peers = [];
  const batch = 8;
  for (let i = 0; i < others.length; i += batch) {
    const chunk = others.slice(i, i + batch);
    const results = await Promise.all(chunk.map(async s => {
      const cs = await fetchStockConcepts(s.code);
      // 只认有题材含义的概念，"融资融券""深股通"这类每只票都有，排除掉
      const hit = cs.filter(c => (codes.has(c.code) || names.has(c.name))
        && !isBlacklistConcept(c.name));
      return { stock: s, hit };
    }));
    results.forEach(({ stock, hit }) => {
      if (!hit.length) return;
      peers.push({
        code: stock.code, name: stock.name, pct: stock.pct,
        amount: stock.amount, streak: stock.streak, firstEvent: stock.first_seal,
        concepts: hit.map(h => h.name),
      });
    });
  }
  peers.sort((a, b) => (b.pct || 0) - (a.pct || 0));
  return peers;
}

async function analyzeLinkage(code, name) {
  const concepts = await fetchStockConcepts(code);
  if (!concepts.length) throw new Error('未取到该股的概念归属');

  // 先用一次批量请求拿到所有概念的板块行情，按涨幅与涨跌家数排序，
  // 只对最有希望的少数几个板块再拉成分股，避免几十次 clist 请求被限流
  const quotes = await fetchBoardQuotes(concepts.map(c => c.code));
  const ranked = concepts.map(c => {
    const q = quotes[c.code] || {};
    return {
      code: c.code, name: c.name,
      boardPct: q.f3 || 0,
      upCount: q.f104 || 0,
      downCount: q.f105 || 0,
      memberCount: (q.f104 || 0) + (q.f105 || 0),
    };
  }).filter(b => b.memberCount >= LinkageParams.min_concept_size)
    .sort((a, b) => (b.boardPct || 0) - (a.boardPct || 0));

  const topBoards = ranked.slice(0, 4);

  // 候选股票：优先用板块成分股；clist 被限流时退回涨停池反查
  const boards = [];
  for (const b of topBoards) {
    const members = await fetchBoardMembers(b.code, 100);
    if (!members.length) continue;
    const strong = members.filter(m => (m.pct || 0) >= LinkageParams.strong_ret * 100);
    boards.push({
      code: b.code, name: b.name, members, strong,
      pct: b.boardPct,
      memberCount: members.length,
    });
  }

  // 候选池：同概念板块的成分股（含未涨停的后排），并记录每个候选与目标的
  // 概念重合数——这是"市场关联性强"的第一个维度。
  let candidateMap = new Map();
  boards.forEach(b => {
    b.members.slice(0, 120).forEach(m => {
      if (m.code === code) return;
      let entry = candidateMap.get(m.code);
      if (!entry) {
        entry = {
          code: m.code, name: m.name, pct: m.pct, amount: m.amount,
          float_cap: m.float_cap, concepts: [], shared: 0,
        };
        candidateMap.set(m.code, entry);
      }
      if (!entry.concepts.includes(b.name)) entry.concepts.push(b.name);
    });
  });
  // 概念重合越多，关联越强
  candidateMap.forEach(e => { e.shared = e.concepts.length; });

  let usedFallback = false;
  if (candidateMap.size < 3) {
    usedFallback = true;
    const peers = await peersFromLimitupPool(code, concepts);
    peers.forEach(p => {
      if (!candidateMap.has(p.code)) {
        candidateMap.set(p.code, {
          code: p.code, name: p.name, pct: p.pct, amount: p.amount,
          float_cap: 0, concepts: p.concepts, shared: p.concepts.length,
        });
      } else {
        p.concepts.forEach(c => {
          if (!candidateMap.get(p.code).concepts.includes(c)) candidateMap.get(p.code).concepts.push(c);
        });
        candidateMap.get(p.code).shared = candidateMap.get(p.code).concepts.length;
      }
    });
  }

  // 先按概念重合 + 涨幅取一批候选（涨幅太低的不值得拉分钟线）
  const candidates = Array.from(candidateMap.values())
    .filter(c => (c.pct || 0) >= -3)
    .sort((a, b) => (b.shared - a.shared) || ((b.pct || 0) - (a.pct || 0)))
    .slice(0, 30);

  // 取这些票的分钟线与事件
  const allCodes = [code, ...candidates.map(c => c.code)];
  const stockQuotes = await fetchQuoteBatch(allCodes);
  const barsMap = {};
  await Promise.all(allCodes.map(async c => {
    barsMap[c] = await fetchMinuteBars(c, '1', 300);
  }));

  const preClose = {};
  allCodes.forEach(c => {
    const q = stockQuotes[c];
    preClose[c] = q && q.f18 ? Number(q.f18) : 0;
  });

  const featsByCode = {}, eventsByCode = {};
  allCodes.forEach(c => {
    const bars = barsMap[c] || [];
    if (!bars.length || !preClose[c]) return;
    const info = stockQuotes[c] || {};
    const [lu, ld] = limitPrices(preClose[c], c, info.f14 || '');
    featsByCode[c] = buildFeatures(bars, preClose[c]);
    eventsByCode[c] = detectEvents(featsByCode[c], lu, ld);
  });

  const leaderEvents = eventsByCode[code] || [];
  // 同概念相关度以「目标股自身的题材概念」为基准，候选股与它的交集才算相关
  const sharedConcepts = concepts.filter(c => !isBlacklistConcept(c.name)).map(c => c.name);
  const assists = scoreAssists(code, leaderEvents, candidates, featsByCode, eventsByCode,
    sharedConcepts);

  // 关联后排：同概念 + 分时走势相关性强（不论是否涨停）
  const related = candidates.map(c => {
    const corr = corrWith(code, c.code, featsByCode);
    const q = stockQuotes[c.code] || {};
    const evs = eventsByCode[c.code] || [];
    return {
      code: c.code, name: c.name, pct: c.pct, price: q.f2,
      shared: c.shared, corr,
      concepts: c.concepts,
      firstEvent: firstEventClock(evs),
      limitUp: (q.f3 || 0) >= 9.8,
      events: evs.map(e => ({ type: e.type, clock: e.clock, strength: e.strength })),
      bars: barsMap[c.code] || [],
    };
  }).filter(c => c.corr > 0.25 || c.shared >= 2)
    .sort((a, b) => (b.corr - a.corr) || (b.shared - a.shared) || ((b.pct || 0) - (a.pct || 0)));

  const leaderFeats = featsByCode[code] || [];
  const lastBar = leaderFeats[leaderFeats.length - 1];
  const targetQuote = stockQuotes[code] || {};

  // 面板顺序：主线标的 → 助攻股 → 关联后排（保证没有助攻时也能看到同板块分时）
  const assistCodes = new Set(assists.map(a => a.code));
  const panels = [{
    code,
    name: name || targetQuote.f14 || code,
    role: 'leader',
    pct: targetQuote.f3,
    price: targetQuote.f2,
    preClose: preClose[code],
    events: leaderEvents.map(e => ({ type: e.type, clock: e.clock, strength: e.strength })),
    bars: barsMap[code] || [],
  }];
  assists.forEach((a, idx) => {
    const q = stockQuotes[a.code] || {};
    panels.push({
      code: a.code,
      name: a.name,
      role: 'assist',
      score: a.score,
      delta_minutes: a.delta_minutes,
      helper_ts: a.helper_ts,
      leader_ts: a.leader_ts,
      pct: q.f3,
      price: q.f2,
      preClose: preClose[a.code],
      events: (eventsByCode[a.code] || []).map(e => ({ type: e.type, clock: e.clock, strength: e.strength })),
      bars: barsMap[a.code] || [],
    });
  });
  const peerSlots = Math.max(0, 3 - assists.length);
  related.filter(c => !assistCodes.has(c.code)).slice(0, peerSlots).forEach(c => {
    panels.push({
      code: c.code,
      name: c.name,
      role: 'peer',
      corr: c.corr,
      shared: c.shared,
      pct: c.pct,
      price: c.price,
      preClose: preClose[c.code],
      events: c.events,
      bars: c.bars,
    });
  });

  return {
    code,
    name: name || targetQuote.f14 || code,
    usedFallback,
    boards: boards.map(b => ({
      name: b.name, memberCount: b.memberCount,
      strongCount: b.strong.length, pct: b.pct,
    })),
    related: related.slice(0, 12).map(c => ({
      code: c.code, name: c.name, pct: c.pct, price: c.price,
      shared: c.shared, corr: c.corr, concepts: c.concepts,
      firstEvent: c.firstEvent, limitUp: c.limitUp,
    })),
    candidates: candidates.slice(0, 12).map(c => {
      const q = stockQuotes[c.code] || {};
      const evs = eventsByCode[c.code] || [];
      return {
        code: c.code, name: c.name, pct: c.pct,
        price: q.f2, firstEvent: firstEventClock(evs),
        events: evs.map(e => ({ type: e.type, clock: e.clock, strength: e.strength })),
        concepts: c.concepts,
      };
    }),
    assists: assists.map(a => {
      const q = stockQuotes[a.code] || {};
      return {
        ...a,
        price: q.f2,
        pct: q.f3,
        firstEvent: firstEventClock(eventsByCode[a.code] || []),
        events: (eventsByCode[a.code] || []).map(e => ({ type: e.type, clock: e.clock, strength: e.strength })),
        bars: barsMap[a.code] || [],
      };
    }),
    panels,
    bars: barsMap[code] || [],
    feats: leaderFeats,
    events: leaderEvents.map(e => ({ type: e.type, clock: e.clock, strength: e.strength, price: e.price })),
    preClose: preClose[code],
    price: targetQuote.f2,
    pct: targetQuote.f3,
    lastClock: lastBar ? lastBar.clock : '',
  };
}

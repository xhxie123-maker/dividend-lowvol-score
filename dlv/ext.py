# -*- coding: utf-8 -*-
"""免费观测数据接入（ext = external observations）。

补三类此前拿不到的数据：
1. 中证指数官方 long history（close / PE(peg) / 成分数 / 成交额），按年分段抓，缓存到 data/cache/ext。
2. ETF 真实分红明细（天天基金基金档案分红页），除息日 + 每 10 份派现。
3. ETF 跟踪标的与折溢价（收盘价 vs 单位净值）。

所有取数都失败可降级：缓存存在则用缓存，返回 (data, note)，note 里写 live/proxy/missing 来源。
"""
import csv
import io
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
CS_PERF = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
TTJJ = "https://fundf10.eastmoney.com"


def _get(url, headers=None, timeout=60, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=headers or UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as exc:      # noqa: BLE001
            last = exc
            time.sleep(1.5 * (i + 1))
    raise last


def _cache_path(root, *parts):
    p = os.path.join(root, "data", "cache", "ext", *parts)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


# ---------------------------------------------------------------- 指数长历史
def index_history(root, index_code, start_year=2015, refresh_days=3):
    """按年增量抓中证指数行情，返回 [{date, close, peg, cons, turnover}]（升序）。

    增量策略：历史年度只要有 200 条以上就不再重抓，当年每次补抓（覆盖当日最新）。
    单次超时 25s、不重试；抓取失败保留已有缓存，返回 (rows, note)。
    """
    cache = _cache_path(root, "index_{}.json".format(index_code))
    old = {}
    if os.path.exists(cache):
        try:
            with open(cache, "r", encoding="utf-8") as fh:
                old = json.load(fh)
        except Exception:
            old = {}
    rows = {r["date"]: r for r in (old.get("rows") or [])}
    now = datetime.now(CST)
    have = {}
    for d in rows:
        have[d[:4]] = have.get(d[:4], 0) + 1
    fetch_years = [y for y in range(start_year, now.year + 1)
                   if y == now.year or have.get(str(y), 0) < 200]
    fetched_ok, failed = 0, 0
    for y in fetch_years:
        s8 = "%d0101" % y
        e8 = now.strftime("%Y%m%d") if y == now.year else "%d1231" % y
        try:
            txt = _get("{}?indexCode={}&startDate={}&endDate={}".format(CS_PERF, index_code, s8, e8),
                       timeout=25, tries=1)
            for r in (json.loads(txt).get("data") or []):
                d = (r.get("tradeDate") or "")[:8]
                if len(d) != 8:
                    continue
                key = "{}-{}-{}".format(d[:4], d[4:6], d[6:])
                rows[key] = {"date": key, "close": r.get("close"), "peg": r.get("peg"),
                             "cons": r.get("consNumber"), "turnover": r.get("tradingValue")}
            fetched_ok += 1
        except Exception:      # noqa: BLE001
            failed += 1
        time.sleep(0.6)
    if fetched_ok:
        with open(cache, "w", encoding="utf-8") as fh:
            json.dump({"_fetched": now.strftime("%Y-%m-%d"), "rows": list(rows.values())}, fh)
    out = [rows[k] for k in sorted(rows)]
    note = "live csindex +{}y".format(fetched_ok) if fetched_ok else "cache csindex"
    if failed:
        note += "（{} 个年度抓取失败）".format(failed)
    return out, note


# ------------------------------------------------------------------ ETF 分红
DIV_ROW = re.compile(r"每10份派现金([0-9.]+)元")


def etf_dividends(root, code, refresh_days=7):
    """抓天天基金分红页，返回 [{ex_date, per10, pay_date}]（升序）。"""
    cache = _cache_path(root, "div_{}.json".format(code))
    if os.path.exists(cache):
        try:
            with open(cache, "r", encoding="utf-8") as fh:
                blob = json.load(fh)
            if (datetime.now(CST).replace(tzinfo=None) - datetime.strptime(blob.get("_fetched", "1970-01-01"), "%Y-%m-%d")
                    ).days < refresh_days:
                return blob["rows"], "cache ttjj"
        except Exception:
            pass
    rows = []
    try:
        html = _get("{}/fhsp_{}.html".format(TTJJ, code), headers={**UA, "Referer": TTJJ + "/"})
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
            cells = [re.sub(r"<[^>]+>", "", c).strip()
                     for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
            if len(cells) < 4:
                continue
            m = DIV_ROW.search(cells[3])
            if not m:
                continue
            ex = cells[2] if re.match(r"\d{4}-\d{2}-\d{2}", cells[2] or "") else cells[0]
            rows.append({"ex_date": ex, "per10": float(m.group(1)),
                         "pay_date": cells[4] if len(cells) > 4 else ""})
    except Exception as exc:      # noqa: BLE001
        return [], "missing {}".format(type(exc).__name__)
    rows.sort(key=lambda r: r["ex_date"])
    with open(cache, "w", encoding="utf-8") as fh:
        json.dump({"_fetched": datetime.now(CST).strftime("%Y-%m-%d"), "rows": rows}, fh)
    return rows, "live ttjj"


def ttm_dividend(div_rows, as_of):
    """近 12 个月每 10 份派现合计（按除息日）。"""
    d0 = (datetime.strptime(as_of, "%Y-%m-%d") - timedelta(days=365)).strftime("%Y-%m-%d")
    return sum(r["per10"] for r in div_rows if d0 < r["ex_date"] <= as_of)


# ------------------------------------------------------------------ 跟踪标的
def tracking_index(root, code, refresh_days=30):
    cache = _cache_path(root, "track_{}.json".format(code))
    if os.path.exists(cache):
        try:
            with open(cache, "r", encoding="utf-8") as fh:
                blob = json.load(fh)
            if (datetime.now(CST).replace(tzinfo=None) - datetime.strptime(blob.get("_fetched", "1970-01-01"), "%Y-%m-%d")
                    ).days < refresh_days:
                return blob.get("name", ""), "cache ttjj"
        except Exception:
            pass
    try:
        html = _get("{}/jbgk_{}.html".format(TTJJ, code), headers={**UA, "Referer": TTJJ + "/"})
        txt = re.sub(r"<[^>]+>", " ", html)
        i = txt.find("跟踪标的")
        seg = re.sub(r"\s+", " ", txt[i + 4:i + 60]).strip() if i >= 0 else ""
        name = seg.split(" ")[0] if seg else ""
        with open(cache, "w", encoding="utf-8") as fh:
            json.dump({"_fetched": datetime.now(CST).strftime("%Y-%m-%d"), "name": name}, fh)
        return name, "live ttjj"
    except Exception:      # noqa: BLE001
        return "", "missing"


def premium_series(bars, nav_map):
    """收盘价 vs 单位净值 → 折溢价序列 [(date, premium)]。"""
    out = []
    for b in bars:
        nav = nav_map.get(b["date"])
        if nav and nav > 0 and b.get("close"):
            out.append((b["date"], b["close"] / nav - 1.0))
    return out


def write_div_csv(root, code, div_rows):
    p = os.path.join(root, "data", "ext", "div_{}.csv".format(code))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["ex_date", "per10", "pay_date"])
        for r in div_rows:
            w.writerow([r["ex_date"], r["per10"], r["pay_date"]])
    return p

# ------------------------------------------------------- 十年指数级检验报告
IDX_PAIRS = [("000922", "中证红利（000922）"),
             ("H30269", "中证红利低波动（H30269）")]
_H = 60


def _pct_rank(vals, x):
    if not vals:
        return None
    return 100.0 * sum(1 for v in vals if v <= x) / len(vals)


def _analyze(rows, code, name):
    dates = [r["date"] for r in rows]
    closes = [r["close"] for r in rows]
    pegs = [r["peg"] for r in rows]
    n = len(rows)
    years = max((n - 1) / 250.0, 0.1)
    cagr = (closes[-1] / closes[0]) ** (1.0 / years) - 1.0 if closes[0] and closes[-1] else None
    peak, mdd = -1e9, 0.0
    for c in closes:
        peak = max(peak, c)
        mdd = min(mdd, c / peak - 1.0)
    samples = []
    for i in range(0, n - _H, _H):
        hist = [v for v in pegs[:i] if v]
        if len(hist) < 500 or not pegs[i]:
            continue
        samples.append((_pct_rank(hist, pegs[i]), closes[i + _H] / closes[i] - 1.0))
    buckets = {"0-20": [], "20-40": [], "40-60": [], "60-80": [], "80-100": []}
    for pch, fwd in samples:
        k = ("0-20" if pch < 20 else "20-40" if pch < 40 else "40-60" if pch < 60
             else "60-80" if pch < 80 else "80-100")
        buckets[k].append(fwd)
    cur_pct = _pct_rank([v for v in pegs if v], pegs[-1]) if pegs[-1] else None
    return {"rows": n, "first": dates[0], "last": dates[-1], "cagr": cagr, "mdd": mdd,
            "cur_pe": pegs[-1], "cur_pct": cur_pct, "buckets": buckets,
            "lo": buckets["0-20"] + buckets["20-40"], "hi": buckets["60-80"] + buckets["80-100"],
            "samples": len(samples), "code": code, "name": name}


def write_index10y(root):
    """抓两个指数十几年序列，检验 PE 分位对未来的方向性，输出 backtest/index10y.md|csv。"""
    stats, notes = [], []
    for code, name in IDX_PAIRS:
        rows, note = index_history(root, code, 2015)
        if not rows:
            notes.append("{} 指数历史抓取失败".format(code))
            continue
        stats.append(_analyze(rows, code, name))
        notes.append("{} {} 条（{}→{}，{}）".format(code, len(rows), rows[0]["date"], rows[-1]["date"], note))
    if not stats:
        return None, notes

    lines = ["# 十年指数级检验（中证官方数据，2015 起）", "",
             "数据来源：中证指数官网 `index-perf` 免费接口（收盘、PE「peg」、成分数、成交额），按年分段抓取并缓存到 `data/cache/ext`。",
             "用途：补上「ETF 只有 2020 年以来」的短板，用指数层十几年序列检验「估值分位到底有没有方向性」。",
             "口径：非重叠 60 交易日样本（每 60 日取一次），PE 分位用**扩张窗口**（只用当日之前、至少 500 个观测），无未来函数。", ""]
    for s in stats:
        lines.append("## {}".format(s["name"]))
        lines.append("")
        lines.append("- 区间 {} → {}，{} 个交易日（{:.1f} 年），全区间年化 {:.2%}，最大回撤 {:.2%}".format(
            s["first"], s["last"], s["rows"], s["rows"] / 250.0, s["cagr"], s["mdd"]))
        lines.append("- 当前 PE {:.2f}，历史 {:.1f}% 分位；非重叠样本 {} 个（60 日/个，十几年也就这么多）".format(
            s["cur_pe"], s["cur_pct"], s["samples"]))
        lines.append("")
        lines.append("| PE 分位区间 | 样本数 | 未来 60 日平均收益 | 胜率 |")
        lines.append("| --- | --- | --- | --- |")
        for k in ("0-20", "20-40", "40-60", "60-80", "80-100"):
            v = s["buckets"][k]
            lines.append("| {} | {} | {} | {} |".format(
                k, len(v),
                "{:.2%}".format(sum(v) / len(v)) if v else "—",
                "{:.0%}".format(sum(1 for x in v if x > 0) / len(v)) if v else "—"))
        lines.append("")

    lo = [x for s in stats for x in s["lo"]]
    hi = [x for s in stats for x in s["hi"]]
    mean = lambda v: sum(v) / len(v) if v else None   # noqa: E731
    lo_m, hi_m = mean(lo), mean(hi)
    lines.append("## 结论")
    lines.append("")
    if lo_m is not None and hi_m is not None:
        lines.append("- 把两个指数合起来：低分位（PE 分位 <40）{} 个样本，未来 60 日平均 {:.2%}、胜率 {:.0%}；"
                     "高分位（>60）{} 个样本，平均 {:.2%}、胜率 {:.0%}。".format(
                         len(lo), lo_m, sum(1 for x in lo if x > 0) / len(lo),
                         len(hi), hi_m, sum(1 for x in hi if x > 0) / len(hi)))
        lines.append("- 差额 {:.2%}。这个量级**不足以支撑择时**：样本只有几十个，单个分桶常常只有 2–7 个样本，"
                     "任一笔牛市/熊市都能把某档均值拉翻。所以估值分位在本项目里只做仓位倾斜（A–D 档 ±20pp），不做买卖开关。".format(
                         lo_m - hi_m))
        lines.append("- 这也解释了升级检验里「分数有一定方向性但没过门槛」：方向来自估值/波动，不稳定来自样本短。")
    lines.append("")
    lines.append("## 仍然拿不到的数据（免费源）")
    lines.append("")
    lines.append("| 数据 | 现状 | 原因 |")
    lines.append("| --- | --- | --- |")
    lines.append("| 标普中国A股大盘红利低波50 指数历史 | 无 | 标普指数不在中证官网，免费源不提供；只能用 515450 的 ETF 净值代替 |")
    lines.append("| 指数 PB / 股息率 | 无官方序列 | csindex `index-perf` 只给 PE(peg)，PB 与股息率要付费终端 |")
    lines.append("| 全量成分权重 | 只有前十大 | csindex 权重接口 404、`cons.xls` 403，天天基金只公开前十大 |")
    lines.append("| ETF IOPV / 实时折溢价 | 无 | 东财 `f78` 对 ETF 返回 0；只能用「收盘价/单位净值−1」估算日频折溢价 |")
    lines.append("| ETF 每日申赎份额 | 无日频，仅季度期末份额 | 交易所不公开历史份额；上交所 `commonQuery` 只回传当日快照且日期参数被忽略。资金流向子项改用东财订单流主力净流入代理（约 120 日，订单大小划分不等于真实申赎） |")
    lines.append("| 北向资金 | 停止披露 | 2024-08 起交易所不再逐日披露个股/板块口径 |")
    lines.append("")
    lines.append("已经补上的：ETF **真实分红明细**（天天基金基金档案，除息日 + 每 10 份派现，落盘 `data/ext/div_<code>.csv`）"
                 "和 ETF **跟踪标的**（515450 → 标普中国A股大盘红利低波50；563020 → 中证红利低波动）。")
    lines.append("")

    p_md = os.path.join(root, "backtest", "index10y.md")
    os.makedirs(os.path.dirname(p_md), exist_ok=True)
    io.open(p_md, "w", encoding="utf-8", newline="\n").write("\n".join(lines))

    p_csv = os.path.join(root, "backtest", "index10y.csv")
    with io.open(p_csv, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["index", "first", "last", "rows", "cagr", "mdd", "cur_pe", "cur_pct",
                    "lo_ret", "hi_ret", "lo_n", "hi_n"])
        for s in stats:
            w.writerow([s["code"], s["first"], s["last"], s["rows"], s["cagr"], s["mdd"],
                        s["cur_pe"], s["cur_pct"], mean(s["lo"]), mean(s["hi"]),
                        len(s["lo"]), len(s["hi"])])
    return p_md, notes

# ------------------------------------------------- 市场级拥挤度（成交额占比）
def crowding_share(root, index_code="H30269", market_code="000985", start_year=2015):
    """红利低波指数成交额 / 中证全指成交额，返回 {date: share}。

    这是市场级真观测：分母用全 A 口径（中证全指 000985），不再用两只 ETF 自己的
    成交额比值（那个只反映 ETF 自身活跃度，不是风格拥挤）。
    """
    a, _ = index_history(root, index_code, start_year)
    b, _ = index_history(root, market_code, start_year)
    tv_a = {r["date"]: r["turnover"] for r in a if r.get("turnover")}
    tv_b = {r["date"]: r["turnover"] for r in b if r.get("turnover")}
    out = {}
    for d, v in tv_a.items():
        m = tv_b.get(d)
        if m and m > 0:
            out[d] = float(v) / float(m)
    return out


def share_pct(share, window=1250, min_obs=250):
    """滚动分位（只用当日及之前 window 个观测），返回 {date: 0–100 分位}。"""
    dates = sorted(share)
    out = {}
    for i, d in enumerate(dates):
        seg = [share[x] for x in dates[max(0, i - window + 1):i + 1]]
        if len(seg) < min_obs:
            continue
        cur = share[d]
        out[d] = 100.0 * sum(1 for v in seg if v <= cur) / len(seg)
    return out

"""状态化输出（口径 v3）：不再用绝对分给仓位建议，改成三件事。

1) 同口径历史分位：当前总分在过去 750 个交易日（约 3 年）同一次重算序列里的百分位。
   同一次重算 = 同一口径，所以这个分位不会被「今天改了权重」带偏。
2) 三档（前 20% / 中间 60% / 后 20%），阈值不写死整数。
3) 弹药池开关（二元）：拥挤度分位 ≥85，或 250 日回撤深于 15%，即暂停投放。

外部复核（2026-11-29）的核心意见：分数不再声称能预测 60 日收益，
只回答「现在是什么状态」「两只谁更值得配」「弹药池开不开」。
"""

import bisect

WINDOW = 750          # 约 3 年交易日
CROWD_CAP = 85        # 拥挤度分位上限
DD_LIMIT = -0.15      # 250 日回撤阈值
HI, LO = 80, 20       # 分位切线：≥80 前 20%，≤20 后 20%


def percentile(rows, idx, key="score", window=WINDOW):
    """同口径历史分位（0–100）：窗口内不高于当前值的占比。"""
    v = rows[idx].get(key)
    if v is None:
        return None
    lo = max(0, idx - window + 1)
    pool = [r.get(key) for r in rows[lo:idx + 1] if r.get(key) is not None]
    if len(pool) < 60:
        return None
    return 100.0 * bisect.bisect_right(sorted(pool), v) / len(pool)


def band3(p):
    if p is None:
        return {"key": "na", "label": "分位不足", "advice": "样本不足，不给结论"}
    if p >= HI:
        return {"key": "hi", "label": "高位（前 20%）",
                "advice": "同口径下处于最有利区间，可作为加仓候选"}
    if p <= LO:
        return {"key": "lo", "label": "低位（后 20%）",
                "advice": "同口径下处于最差区间，不新增"}
    return {"key": "mid", "label": "中位（中间 60%）",
            "advice": "无优势，只在两只之间做取舍"}


def ammo(r, alert_list=None):
    """弹药池：二元开关。返回 (是否开放, 原因列表)。"""
    why = []
    cp = r.get("crowd_pct")
    if cp is not None and cp >= CROWD_CAP:
        why.append("红利低波成交额占比 {} 分位（≥{} 触发拥挤闸）".format(round(cp, 1), CROWD_CAP))
    dd = r.get("dd250")
    if dd is not None and dd <= DD_LIMIT:
        why.append("距 250 日高点 {}（回撤超 {}%）".format(
            "{:.2f}%".format(dd * 100), int(-DD_LIMIT * 100)))
    for a in (alert_list or []):
        if a.get("level") == "高":
            why.append(a.get("title", "高风险预警"))
    return (len(why) == 0), why


def anchors(r):
    """可当天验证的状态锚点，替换掉「未来胜率」类暗示。"""
    out = []
    out.append(("股息率", "—" if r.get("ttm_yield") is None else "{:.2f}%".format(r["ttm_yield"] * 100)
                + ("（近 5 年 {} 分位）".format(round(r["yield_pct5"], 0)) if r.get("yield_pct5") is not None else "")))
    out.append(("PE 分位", "—" if r.get("pe_pct") is None else "{:.0f}".format(r["pe_pct"])))
    out.append(("成交额占比分位", "—" if r.get("crowd_pct") is None else "{:.0f}".format(r["crowd_pct"])))
    out.append(("距 250 日高点", "—" if r.get("dd250") is None else "{:.2f}%".format(r["dd250"] * 100)))
    return out


def build(all_series, alerts_map=None):
    """返回 {code: state}，并给出横向排序结论。alerts_map 可传 dict 或 list。"""
    if isinstance(alerts_map, list):
        tmp = {}
        for a in alerts_map:
            if isinstance(a, dict) and a.get("code"):
                tmp.setdefault(a["code"], []).append(a)
        alerts_map = tmp
    st = {}
    for etf, rows in all_series:
        r = rows[-1]
        p = percentile(rows, len(rows) - 1)
        b = band3(p)
        al = (alerts_map or {}).get(etf["code"], [])
        open_, why = ammo(r, al)
        st[etf["code"]] = {
            "code": etf["code"], "short": etf["short"], "score": r.get("score"),
            "pct": p, "band": b, "ammo": open_, "ammo_why": why,
            "anchors": anchors(r),
        }
    codes = [s for s in st if st[s]["score"] is not None]
    if len(codes) >= 2:
        a, b = codes[0], codes[1]
        hi = a if st[a]["score"] >= st[b]["score"] else b
        lo = b if hi == a else a
        st["_rank"] = {"winner": hi, "loser": lo,
                       "gap": abs(st[a]["score"] - st[b]["score"]),
                       "text": "{} 优于 {}（{:.1f} vs {:.1f}，差 {:.1f} 分）".format(
                           st[hi]["short"], st[lo]["short"],
                           st[hi]["score"], st[lo]["score"],
                           abs(st[a]["score"] - st[b]["score"]))}
    return st


def lines(st, code):
    """日志/看板通用的一行式状态描述。"""
    s = st.get(code)
    if not s:
        return []
    p = "—" if s["pct"] is None else "{:.0f}%".format(s["pct"])
    out = ["状态（口径 v3）：同口径 3 年分位 {}（{}）；横向排序 {}".format(
        p, s["band"]["label"], (st.get("_rank") or {}).get("text", "—")),
        "弹药池：{}".format("开放" if s["ammo"] else "暂停（" + "；".join(s["ammo_why"]) + "）")]
    return out


def fingerprint(all_series, gates=None, version="v3"):
    """数据指纹：口径版本、样本区间与交易日数、观察项。报告里留这一行，云端与本地数值不一致时可先对指纹。"""
    dates = sorted({r["date"] for _, rows in all_series for r in rows if r.get("score") is not None})
    return {"version": version, "gates": sorted(gates or []),
            "range": (dates[0], dates[-1]) if dates else (None, None), "n": len(dates)}


def fingerprint_line(fp, data_date):
    lo, hi = fp["range"]
    return ("数据指纹：口径 {} · 样本区间 {} ~ {}（{} 个交易日）· 观察项 {} · 数据日期 {}".format(
        fp["version"], lo or "—", hi or "—", fp["n"],
        "、".join(fp["gates"]) or "无", data_date))

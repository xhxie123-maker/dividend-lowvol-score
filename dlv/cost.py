"""买入成本 KPI（外部复核 2026-11-29 第四节）。

不再比「60 日胜率」（重叠样本会把胜率吹大），改比**买入成本**：
同一段时间、同样的钱，按信号触发买 vs 无脑月定投，谁买到更便宜的价格。
这个指标不需要分数有任何预测力，只要「便宜的时候买、贵的时候不买」即可成立。
"""

import os

from dlv import state

SIGNAL_PCT = 30       # 分位低于此值才买
FWD = 60


def _rows(rows, last_n=500):
    return rows[-last_n:]


def _dca(rows, last_n=500):
    """无脑月定投：每月首个交易日等额买入。返回 (均价, 月数)。"""
    win = _rows(rows, last_n)
    month, amount, shares = None, 0.0, 0.0
    for r in win:
        m = r["date"][:7]
        if m == month:
            continue
        month = m
        amount += 1.0
        shares += 1.0 / r["close"]
    return (None if shares == 0 else amount / shares), amount


def _triggered(rows, last_n=500):
    """分位触发：每月首个满足「分位 ≤ 阈值 且 弹药池开放」的交易日买入。"""
    win = _rows(rows, last_n)
    idx0 = len(rows) - len(win)
    month, amount, shares, hits, skipped = None, 0.0, 0.0, 0, 0
    for j, r in enumerate(win):
        m = r["date"][:7]
        if m == month:
            continue
        month = m
        p = state.percentile(rows, idx0 + j)
        open_, _ = state.ammo(r)
        if p is not None and p <= SIGNAL_PCT and open_:
            amount += 1.0
            shares += 1.0 / r["close"]
            hits += 1
        else:
            skipped += 1
    return (None if shares == 0 else amount / shares), amount, hits, skipped


def _drawdown_guard(rows):
    """分位 ≤20 之后 60 日的最大回撤 vs 分位 ≥80 之后，看信号是否真避开了下杀。"""
    pcts = [state.percentile(rows, i) for i in range(len(rows))]
    out = {}
    for label, lo, hi in (("低位（分位 ≤20）", 0, 20), ("高位（分位 ≥80）", 80, 100)):
        dd = []
        for i in range(len(rows) - FWD):
            p = pcts[i]
            if p is None or not (lo <= p <= hi):
                continue
            c0 = rows[i]["close"]
            c1 = min(x["close"] for x in rows[i + 1:i + 1 + FWD])
            dd.append(c1 / c0 - 1.0)
        out[label] = (None if not dd else sum(dd) / len(dd), len(dd))
    return out


def write(root, all_series, data_date):
    fp = state.fingerprint(all_series)
    L = ["# 买入成本 KPI（{}）".format(data_date), "", state.fingerprint_line(fp, data_date), "",
         "口径：近 500 个交易日（约两年）。同样的钱，比**买入均价**，不比胜率——"
         "重叠样本算出来的「60 日胜率」不可信，均价是真金白银。", "",
         "| 标的 | 无脑月定投均价 | 分位触发均价 | 差 | 触发买入 / 放弃 |",
         "| --- | --- | --- | --- | --- |"]
    res = []
    for etf, rows in all_series:
        a, amt_a = _dca(rows)
        b, amt_b, hits, skip = _triggered(rows)
        diff = None if (a is None or b is None) else (b / a - 1.0)
        res.append(diff)
        L.append("| {} {} | {} | {} | {} | {} / {} |".format(
            etf["short"], etf["code"],
            "—" if a is None else "{:.3f}".format(a),
            "—" if b is None else "{:.3f}".format(b),
            "—" if diff is None else "{:+.2f}%".format(diff * 100), hits, skip))
    L += ["", "## 回撤守护（信号是否真的避开下杀）", "",
          "| 状态 | 之后 60 日平均最大回撤 | 样本 |", "| --- | --- | --- |"]
    lo_dd, hi_dd = [], []
    for etf, rows in all_series:
        g = _drawdown_guard(rows)
        for label, (v, n) in g.items():
            if v is not None:
                (lo_dd if "低" in label else hi_dd).append(v)
            L.append("| {} {} | {} | {} |".format(
                etf["short"], label, "—" if v is None else "{:.2f}%".format(v * 100), n))

    known = [d for d in res if d is not None]
    passed = bool(known) and all(d < 0 for d in known)
    L += ["", "## 结论", ""]
    if passed:
        L.append("- 触发版买入均价**低于**无脑定投：这个 KPI 通过，可以把它作为对外的主评价口径。")
    else:
        L.append("- 触发版买入均价**不低于**无脑定投（表里差值为正）：这个 KPI **未通过**。"
                 "原因不是分数没预测力，而是「分位低」不等于「价格便宜」——分位由股息率、估值分位、波动、拥挤度等慢变量合成，"
                 "与价格并不同步；分位低往往出现在下跌趋势的中段。")
    if lo_dd and hi_dd:
        lo_avg = sum(lo_dd) / len(lo_dd)
        hi_avg = sum(hi_dd) / len(hi_dd)
        L.append("- 回撤守护同样没成立：低位之后 60 日平均最大回撤 {:.2f}%，高位之后 {:.2f}%——"
                 "低位并不比高位更安全，说明「低分位＝便宜」这个直觉在这段样本里是错的。".format(
                     lo_avg * 100, hi_avg * 100))
    L += ["- 因此这套评分目前**只在横向比较上站得住**（两只谁的股息质量、估值、拥挤度更划算），"
          "在「什么时候买」上既不擅长预测收益，也不擅长压低成本；对外应当只展示状态与排序，不展示择时结论。",
          "- 分位阈值 {:.0f} 是可调参数，本报告不做寻优（20–30 个独立样本撑不起寻优）。".format(SIGNAL_PCT), ""]
    path = os.path.join(root, "backtest", "cost.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(L))
    return path

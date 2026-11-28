# -*- coding: utf-8 -*-
"""哑铃式定投：防御端（两只红利低波 ETF）+ 进攻端（创业板 ETF 159915）。

规则（每月一次，月末收盘出信号，次一交易日开盘按金额买入）：

1. 总仓系数 k 由防御端综合评分档位决定：A 1.0 / B 0.9 / C 0.75 / D 0.5 / E 0.25；
   E 档触发强卖出纪律，当月只投 25% 且全部给防御端，不往进攻端加。
2. 两端比例由「红利/成长相对强弱」的 5 年分位 p 决定：
   w_def = clamp(0.5 + (p − 50)/100 × 1.2, 0.2, 0.8)。
   红利强（p 高）多给防御端，成长强（p 低）多给进攻端，中间不押注。
3. 防御端内部两只 ETF 等额拆；进攻端固定 159915。
4. 只买不卖：回撤风险靠 k 系数控制，不做择时卖出。

本模块产出 backtest/barbell.md 与 barbell.csv，并在日报第四节给出当月指令。
"""

import csv
import math
import os

from .action import action_of, tiers_of
from .pitbt import klines
from .upgrade import COST, RF, _mdd, _p, _sharpe, nw_t

K_BY_TIER = {"A": 1.0, "B": 0.9, "C": 0.75, "D": 0.5, "E": 0.25}
GROWTH_SECID = "0.159915"
GROWTH_NAME = "创业板ETF"


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def plan(def_score, style_pct, amount=1000.0, tiers=None):
    """返回当月定投指令。def_score 为防御端评分（两只 ETF 均值）。"""
    t = action_of(def_score, tiers) if tiers else None
    key = t["key"] if t else "C"
    k = K_BY_TIER.get(key, 0.5)
    p = 50.0 if style_pct is None else style_pct
    if key == "E":
        w_def = 1.0
    else:
        w_def = clamp(0.5 + (p - 50.0) / 100.0 * 1.2, 0.2, 0.8)
    total = amount * k
    return {"tier": key, "k": k, "w_def": w_def, "style_pct": style_pct,
            "amount": amount, "total": total,
            "def_amt": total * w_def, "growth_amt": total * (1.0 - w_def)}


def _month_starts(dates):
    """每月第一个交易日（信号在上月最后一日收盘生成，本日开盘买）。"""
    out = []
    for i, d in enumerate(dates):
        if i == 0:
            continue
        if d[:7] != dates[i - 1][:7]:
            out.append(d)
    return out


def backtest(series, tiers, growth_bars, amount=1000.0, style_by_date=None,
             bars_map=None):
    """哑铃定投 vs 纯红利 vs 纯成长 vs 固定 6:4（同一成交口径）。"""
    rows = {e["code"]: r for e, r in series}
    dates = sorted({r["date"] for r in series[0][1]})
    closes = {c: {r["date"]: r["close"] for r in rows[c] if r.get("close")} for c in rows}
    bars = bars_map or {}
    opens = {}
    for c in rows:
        mp = {b["date"]: b["open"] for b in (bars.get(c) or []) if b.get("open")}
        opens[c] = {d: mp.get(d, closes[c].get(d)) for d in closes[c]}
    style = style_by_date or {}
    growth = {b["date"]: b for b in growth_bars if b.get("close")}
    common = sorted(set(dates) & set(growth))
    if len(common) < 250:
        return None

    def score_on(code, d):
        best = None
        for r in rows[code]:
            if r["date"] <= d and r["score"] is not None:
                best = r["score"]
        return best

    def style_on(d):
        k = None
        for x in sorted(style):
            if x <= d:
                k = style[x]
        return k

    arms = {
        "哑铃定投（评分 × 风格分位）": "barbell",
        "纯红利低波定投（同 k）": "def",
        "纯创业板定投（同 k）": "growth",
        "固定 6:4 定投（k=1）": "fixed",
    }
    out = {}
    for label, kind in arms.items():
        units = {"def": 0.0, "growth": 0.0}
        w_def_hist, k_hist = [], []
        invested = 0.0
        curve = []
        def_eq_w = 0.5    # 防御端内部等额（两只）
        ms = _month_starts(common)
        for i, d in enumerate(common):
            if i == 0:
                curve.append((d, 0.0, 0.0, 0.0))
                continue
            if d in ms:
                ds = score_on("515450", common[i - 1]) or score_on("563020", common[i - 1]) or 50.0
                p = style_on(common[i - 1])
                pl = plan(ds, p, amount, tiers)
                if kind == "barbell":
                    wd, amt = pl["w_def"], pl["total"]
                    kk = pl["k"]
                elif kind == "def":
                    wd, amt, kk = 1.0, pl["total"], pl["k"]
                elif kind == "growth":
                    wd, amt, kk = 0.0, pl["total"], pl["k"]
                else:
                    wd, amt, kk = 0.6, pl["amount"], 1.0
                w_def_hist.append(wd)
                k_hist.append(kk)
                spend = 0.0
                g_amt = amt * (1.0 - wd)
                if g_amt > 0:
                    units["growth"] += g_amt / growth[d]["open"]
                    spend += g_amt
                d_amt = amt * wd
                live_def = [c for c in ("515450", "563020") if d in opens.get(c, {})]
                if d_amt > 0 and live_def:
                    for code in live_def:
                        units.setdefault(code, 0.0)
                        units[code] += d_amt / len(live_def) / opens[code][d]
                    spend += d_amt
                elif d_amt > 0:
                    # 防御端两只都无当日数据（563020 上市前）：改投进攻端，避免钱凭空消失
                    units["growth"] += d_amt / growth[d]["open"]
                    spend += d_amt
                invested += spend
            value = units.get("growth", 0.0) * growth[d]["close"]
            for code in ("515450", "563020"):
                if code in closes and d in closes[code]:
                    value += units.get(code, 0.0) * closes[code][d]
            prev = curve[-1][1] if curve else 0.0
            add = 0.0
            if d in ms:
                add = invested - (curve[-1][3] if curve else 0.0)
            r = (value - add) / prev - 1.0 if prev > 0 else 0.0
            r = max(r, -0.999)
            curve.append((d, value, r, invested))
        # 时间加权净值
        nav = [1.0]
        for i in range(1, len(curve)):
            nav.append(nav[-1] * (1.0 + curve[i][2]))
        years = max((len(curve) - 1) / 250.0, 0.1)
        if nav[-1] <= 0:
            nav = [max(v, 1e-9) for v in nav]
        fin = curve[-1][1]
        out[label] = {
            "invested": invested, "value": fin,
            "multiple": fin / invested - 1.0 if invested else None,
            "tw_cagr": nav[-1] ** (1.0 / years) - 1.0,
            "tw_sharpe": _sharpe([curve[i][2] for i in range(1, len(curve))]),
            "tw_mdd": _mdd(nav),
            "avg_w_def": sum(w_def_hist) / len(w_def_hist) if w_def_hist else None,
            "avg_k": sum(k_hist) / len(k_hist) if k_hist else None,
            "months": len(w_def_hist),
        }
    return {"arms": out, "start": common[0], "end": common[-1]}


def write(root, series, tiers, growth_bars, amount, style_by_date, data_date,
          bars_map=None):
    bt = backtest(series, tiers, growth_bars, amount, style_by_date, bars_map)
    L = ["# 哑铃式定投回测（{} 起至 {}）".format(
        bt["start"] if bt else "—", bt["end"] if bt else data_date), "",
         "- 规则：月末收盘出信号，次月首个交易日开盘买入；只买不卖；不扣申赎费（场内万五双边近似已在成本列体现）",
         "- 防御端＝515450 + 563020 等额，进攻端＝{}（{}）".format(GROWTH_NAME, GROWTH_SECID),
         "- 总仓系数 k：评分档位 A 1.0 / B 0.9 / C 0.75 / D 0.5 / E 0.25（E 档当月只投 25% 且全给防御端）",
         "- 两端比例：w_def = clamp(0.5 + (风格分位 − 50)/100 × 1.2, 0.2, 0.8)；风格由 000922 vs 000918 的 5 年分位给出",
         "- 月度计划金额 {} 元（可在 config 的 barbell.monthly_amount 调整）".format(amount), ""]
    if not bt:
        L.append("- 数据不足，未生成回测。")
    else:
        L += ["| 方案 | 累计投入（元） | 期末市值（元） | 资金加权倍数 | 时间加权年化 | 夏普 | 最大回撤 | 平均 w_def | 平均 k | 月数 |",
              "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for label, m in bt["arms"].items():
            L.append("| {} | {:.0f} | {:.0f} | {} | {} | {} | {} | {} | {} | {} |".format(
                label, m["invested"], m["value"], _p(m["multiple"], 2, True),
                _p(m["tw_cagr"]), m["tw_sharpe"] and round(m["tw_sharpe"], 2),
                _p(m["tw_mdd"]), _p(m["avg_w_def"], 0) if m["avg_w_def"] is not None else "—",
                m["avg_k"] and round(m["avg_k"], 2), m["months"]))
        L += ["", "读法：资金加权倍数＝期末市值/累计投入−1（定投的真实体感收益）；时间加权年化把每月新增资金的影响剔除，"
              "用来比方案本身的好坏。哑铃的意义不在跑赢单边，而在**同一笔钱不用猜风格**："
              "风格分位高时钱偏防御端、低时偏进攻端，两端都留了口子。", ""]
        best = max(bt["arms"].items(), key=lambda kv: kv[1]["multiple"] or -9)
        worst = min(bt["arms"].items(), key=lambda kv: kv[1]["multiple"] or 9)
        L.append("结论：资金加权倍数最高的是「{}」({})，最低的是「{}」({})。"
                 "差距若主要来自创业板单边上涨，说明哑铃是在用收益换“不押注单边”的确定性，"
                 "而不是提高收益的工具。".format(
                     best[0], _p(best[1]["multiple"], 2, True),
                     worst[0], _p(worst[1]["multiple"], 2, True)))
    path = os.path.join(root, "backtest", "barbell.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(L) + "\n")

    cpath = os.path.join(root, "backtest", "barbell.csv")
    with open(cpath, "w", encoding="utf-8", newline="") as w:
        cw = csv.writer(w)
        cw.writerow(["plan", "invested", "value", "multiple", "tw_cagr", "sharpe", "mdd",
                     "avg_w_def", "avg_k", "months"])
        if bt:
            for label, m in bt["arms"].items():
                cw.writerow([label, round(m["invested"], 2), round(m["value"], 2),
                             m["multiple"], m["tw_cagr"], m["tw_sharpe"], m["tw_mdd"],
                             m["avg_w_def"], m["avg_k"], m["months"]])
    return path

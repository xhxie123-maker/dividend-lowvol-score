# -*- coding: utf-8 -*-
"""产物层：历史表、当日快照、每日日志、在线看板。"""

import csv
import json
import os
from datetime import datetime

from .action import CLS as TIER_CLS, action_of, band_text, legend_rows, tiers_of
from . import state
from .model import DIMENSIONS, STATUS_LABEL, clamp, num_fmt

FIELDS = ["date", "code", "short", "close", "score", "rating", "action", "coverage",
          "div_attraction", "div_quality", "low_risk", "valuation", "financial", "market_env",
          "ttm_yield", "yield_avg3", "yield_pct5", "fwd_yield", "spread", "erp", "bond10y",
          "consec_years", "dps_growth", "div_cv", "payout", "fcf_cover", "roe", "roa",
          "ocf_np", "debt_ratio", "np_stab", "interest_cover", "pe", "pe_pct",
          "score_pct", "state", "schema",
          "vol20", "vol60", "vol120", "vol250", "mdd250", "dd250", "downside250",
          "premium", "amount20_yi", "flow20", "flow_net", "mkt_vol", "crowding",
          "crowd_share", "crowd_pct", "style_ratio", "style_slope", "bond_chg60",
          "amount_chg", "r20", "r60"]


def pct(x, nd=2):
    return "—" if x is None else "{:.{}f}%".format(x * 100, nd)


def pct_raw(x, nd=1):
    """已是百分数单位的数值（如资产负债率 49.6）直接加 %。"""
    return "—" if x is None else "{:.{}f}%".format(x, nd)


def row_to_dict(etf, r, bands, pct=None, band_label=None):
    d = r["dim"]
    sub = r["sub"]

    def g(x, nd=4):
        return None if x is None else round(x, nd)

    out = {
        "date": r["date"], "code": etf["code"], "short": etf["short"],
        "close": round(r["close"], 3),
        "score": None if r["score"] is None else round(r["score"], 2),
        "score_pct": None if pct is None else round(pct, 1),
        "state": band_label or "—",
        "rating": band_label or "—",
        "action": "状态档（口径 v3，不给仓位百分比）" if r["score"] is not None else "—",
        "schema": "v3",
        "coverage": round(r["coverage"], 3),
    }
    for k in ("div_attraction", "div_quality", "low_risk", "valuation", "financial", "market_env"):
        out[k] = None if d.get(k) is None else round(d[k], 2)
    out.update({
        "ttm_yield": g(r["ttm_yield"], 5), "yield_avg3": g(r["yield_avg3"], 5),
        "yield_pct5": g(r["yield_pct5"], 1), "fwd_yield": g(r["fwd_yield"], 5),
        "spread": g(r["spread"], 5), "erp": g(r["erp"], 5), "bond10y": g(r["bond10y"], 3),
        "consec_years": r["consec_years"], "dps_growth": g(r["dps_growth"], 5),
        "div_cv": g(r["div_cv"], 5), "payout": g(r.get("fin_payout"), 4),
        "fcf_cover": g(sub.get("fcf_cover"), 1), "roe": g(r.get("fin_roe"), 2),
        "roa": g(r.get("fin_roa"), 2), "ocf_np": g(r.get("fin_ocf_np"), 4),
        "debt_ratio": g(r.get("fin_debt"), 2), "np_stab": g(r.get("fin_np_stab"), 2),
        "interest_cover": g(r.get("fin_icr"), 2), "pe": g(r["pe"], 2), "pe_pct": g(sub.get("pe_pct"), 1),
        "vol20": g(r["vol20"], 5), "vol60": g(r["vol60"], 5), "vol120": g(r["vol120"], 5),
        "vol250": g(r["vol250"], 5), "mdd250": g(r["mdd250"], 5), "dd250": g(r["dd250"], 5),
        "downside250": g(r["downside250"], 5), "premium": g(r["premium"], 5),
        "amount20_yi": None if r["amount20"] is None else round(r["amount20"] / 1e8, 3),
        "flow20": g(r["flow20"], 5), "flow_net": g(r.get("flow_net"), 0),
        "mkt_vol": g(r["mkt_vol"], 5),
        "crowding": None if r.get("amount20") is None or not r.get("bench_amount20")
        else round(r["amount20"] / r["bench_amount20"], 4),
        "crowd_share": g(r.get("crowd_share"), 6), "crowd_pct": g(r.get("crowd_pct"), 1),
        "style_ratio": g(r.get("style_ratio"), 5), "style_slope": g(r.get("style_slope"), 5),
        "bond_chg60": g(r.get("bond_chg60"), 2), "amount_chg": g(r.get("amount_chg"), 5),
        "r20": g(r["r20"], 5), "r60": g(r["r60"], 5),
    })
    return out


def write_csv(root, all_series, bands, backfill):
    path = os.path.join(root, "data", "daily_scores.csv")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fresh = []
    for etf, rows in all_series:
        n = len(rows)
        for i in range(max(0, n - backfill), n):
            r = rows[i]
            if r["score"] is None:
                continue
            p = state.percentile(rows, i)
            b = state.band3(p)
            fresh.append((r["date"], etf["code"], row_to_dict(etf, r, bands, p, b["label"])))
    old = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8", newline="") as fh:
            old = list(csv.DictReader(fh))
    if fresh:
        cutoff = min(x[0] for x in fresh)
        old = [r for r in old if r["date"] < cutoff]
    for r in old:
        r.setdefault("schema", "v2")
    merged = list(old) + [{k: ("" if v is None else v) for k, v in row.items()} for _, _, row in fresh]
    merged.sort(key=lambda r: (r["date"], r["code"]))
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for r in merged:
            w.writerow({k: r.get(k, "") for k in FIELDS})
    return merged


def write_snapshot(root, payload, data_date, run_at):
    path = os.path.join(root, "data", "history", "{}.json".format(data_date))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"run_at": run_at, "data_date": data_date, "etfs": payload},
                  fh, ensure_ascii=False, indent=2, default=str)
    return path


def write_log(root, all_series, alerts, data_date, run_at, errors, coverage_stats,
              etf_states=None, div_info=None):
    states_map = {etf["code"]: st for etf, st in (etf_states or [])}
    path = os.path.join(root, "logs", "{}.md".format(data_date))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    L = []

    def add(s=""):
        L.append(s)

    add("# 红利低波 ETF 监测评分 · {}".format(data_date))
    add()
    add("- 生成时间：{}（北京时间）".format(run_at))
    add("- 数据日期：{}（最新交易日收盘）".format(data_date))
    add("- 监测标的：{}".format("、".join("{} {}".format(e["short"], e["code"]) for e, _ in all_series)))
    add("- 评分体系：六维 100 分（股息吸引力 20 / 分红质量 20 / 低波动 20 / 估值 14 / 财务质量 14 / 市场环境 12，其中含「红利/成长相对强弱」3 分）")
    add()
    add("## 一、当前状态（口径 v3）")
    add()
    add("| 标的 | 代码 | 收盘价 | 综合评分 | 同口径 3 年分位 | 三档 | 较前一日 | 数据覆盖率 |")
    add("| --- | --- | --- | --- | --- | --- | --- | --- |")
    stt = state.build(all_series, alerts)
    for etf, rows in all_series:
        r = rows[-1]
        prev = [x for x in rows if x["score"] is not None][-2:]
        delta = None if len(prev) < 2 else prev[-1]["score"] - prev[-2]["score"]
        s = stt.get(etf["code"], {})
        add("| {} | {} | {} | {} | {} | {} | {} | {:.0f}% |".format(
            etf["short"], etf["code"], num_fmt(r["close"], 3), num_fmt(r["score"], 1),
            "—" if s.get("pct") is None else "{:.0f}%".format(s["pct"]),
            s.get("band", {}).get("label", "—"),
            "—" if delta is None else "{:+.1f}".format(delta), r["coverage"] * 100))
    add()
    for code in [e["code"] for e, _ in all_series]:
        s = stt.get(code)
        if not s:
            continue
        add("- **{}**：同口径 3 年分位 {}，{}（{}）。弹药池：{}".format(
            s["short"],
            "—" if s["pct"] is None else "{:.0f}%".format(s["pct"]),
            s["band"]["label"], s["band"]["advice"],
            "开放" if s["ammo"] else "暂停 —— " + "；".join(s["ammo_why"])))
    rank = stt.get("_rank")
    if rank:
        add("- 横向排序：{}。".format(rank["text"]))
    add()
    add("口径说明：分数只描述**当期状态**（股息率、估值分位、分红连续性、波动与拥挤度），"
        "不声称预测未来 60 日收益；对外主展示的是「同口径 3 年分位」，而不是绝对分，"
        "所以改权重不会让分数虚涨（同一次重算覆盖全历史，分位天然可比）。三档按历史分位切："
        "前 20% / 中间 60% / 后 20%。档位与仓位百分比不再显示，仓位只由「弹药池」二元开关决定。")
    add()
    if div_info:
        add("### 分红实况（真实派息，非估算）")
        add()
        add("| 标的 | 近 12 个月派息（每 10 份） | 折算股息率 | 估算股息率 | 近 12 个月次数 | 跟踪标的 |")
        add("| --- | --- | --- | --- | --- | --- |")
        for d in div_info:
            rate = None if not d.get("per10") or not d.get("close") else d["per10"] / 10.0 / d["close"]
            add("| {} | {} 元 | {} | {} | {} 次 | {} |".format(
                d["short"], num_fmt(d.get("per10"), 3),
                "—" if rate is None else "{:.2f}%".format(rate * 100),
                "—" if d.get("ttm_yield") is None else "{:.2f}%".format(d["ttm_yield"] * 100),
                d.get("count", 0), d.get("track") or "—"))
        add()
        add("派息明细来自天天基金基金档案分红页（除息日 + 每 10 份派现），已落盘 `data/ext/div_<code>.csv`；"
            "折算股息率＝派息/10/收盘价，是**实际到手**口径；两列一致说明与模型估算口径互相印证，出现差异时以折算值为准。")
        add()

    add("## 二、六维拆解")
    add()
    for etf, rows in all_series:
        r = rows[-1]
        add("### {}（{}）".format(etf["short"], etf["code"]))
        add()
        st = states_map.get(etf["code"], {})
        add("| 维度 | 权重 | 得分 | 维度覆盖率 | 子项（状态·分值） |")
        add("| --- | --- | --- | --- | --- |")
        for key, name, dw, subs in DIMENSIONS:
            txt = "；".join("{} {} {}分".format(sn, STATUS_LABEL[st.get((key, sk), sstatus)], sw)
                           for sk, sn, sw, sstatus in subs)
            add("| {} | {} | {} | {:.0f}% | {} |".format(
                name, dw, num_fmt(r["dim"].get(key), 1), r["dim_cov"][key] * 100, txt))
        add()
        add("关键指标：")
        add()
        add("- 不复权收盘价 {}，单位净值 {}（{}），折溢价 {}".format(
            num_fmt(r["close_raw"], 3), num_fmt(r["nav"], 4), r["nav_date"] or "缺失", pct(r["premium"])))
        add("- TTM 现金分红率 {}（每份 {} 元），3 年平均 {}，5 年分位 {}".format(
            pct(r["ttm_yield"]), num_fmt(r["ttm_div"], 4), pct(r["yield_avg3"]), num_fmt(r["yield_pct5"], 0)))
        add("- 股债收益差 {}，股权风险溢价 {}，10Y 国债 {}".format(
            pct(r["spread"]), pct(r["erp"]), "—" if r["bond10y"] is None else "{:.3f}%".format(r["bond10y"])))
        add("- 连续分红 {} 年，每股股息年化 {}，分红 CV {}".format(
            r["consec_years"], pct(r["dps_growth"]), pct(r["div_cv"])))
        add("- 成分股财务（前十大加权）：ROE {} / ROA {} / 经营现金流÷净利润 {} / 资产负债率 {} / 利息保障 {} / 支付率 {} / 净利润增速标准差 {}".format(
            num_fmt(r.get("fin_roe"), 1), num_fmt(r.get("fin_roa"), 2), num_fmt(r.get("fin_ocf_np"), 2),
            pct_raw(r.get("fin_debt")), num_fmt(r.get("fin_icr"), 1), pct(r.get("fin_payout"), 1),
            num_fmt(r.get("fin_np_stab"), 1)))
        add("- 年化波动：20 日 {} / 60 日 {} / 120 日 {} / 250 日 {}；250 日最大回撤 {}，距高点 {}，下行波动 {}".format(
            pct(r["vol20"]), pct(r["vol60"]), pct(r["vol120"]), pct(r["vol250"]),
            pct(r["mdd250"]), pct(r["dd250"]), pct(r["downside250"])))
        add("- 20 日均成交 {} 亿元，20 日主力净流入/成交额 {}；拥挤度：红利低波/全指成交额占比 {}（{} 分位）".format(
            num_fmt(None if r["amount20"] is None else r["amount20"] / 1e8, 2),
            pct(r["flow20"]),
            pct(r.get("crowd_share")), num_fmt(r.get("crowd_pct"), 1)))
        add("- 风格轮动观察（暂不计分，依据 `backtest/style_rotation.md`）：红利/成长比值 {}，60 日斜率 {}；"
            "10Y 国债 60 日变化 {}bp；成交额 20/60 变化 {}".format(
                num_fmt(r.get("style_ratio"), 3), pct(r.get("style_slope")),
                num_fmt(r.get("bond_chg60"), 1), pct(r.get("amount_chg"))))
        add()
        add("子项标准化得分（窗口内百分位 0–100）：")
        add()
        add("| 维度 | 子项 | 分值 | 得分 | 计分状态 |")
        add("| --- | --- | --- | --- | --- |")
        for key, name, dw, subs in DIMENSIONS:
            for sk, sn, sw, st in subs:
                v = r["sub"].get(sk)
                add("| {} | {} | {} | {} | {} |".format(
                    name, sn, sw, "—" if v is None else num_fmt(v, 1),
                    "观察（不计分）" if sk in (r.get("gated") or ()) else "计分"))
        add()

    add("## 三、风险预警")
    add()
    add("| 级别 | 项目 | 说明 |")
    add("| --- | --- | --- |")
    for a in alerts:
        add("| {} | {} | {} |".format(a["level"], a["title"], a["detail"]))
    add()
    add("预警独立于综合分：综合分高不等于无风险，触发高等级预警时单独立项核查。")
    add()

    add("## 四、状态与仓位开关（三档 + 二元）")
    add()
    add("五档（A–E）与「参考仓位 30–50%」这类写法已撤下：档位与收益不单调，五个档就是五个假精度。"
        "现在只保留三档状态描述，仓位不进连续公式，只由「弹药池」一个二元开关决定。")
    add()
    add("| 三档 | 分位区间 | 含义 |")
    add("| --- | --- | --- |")
    add("| 高位 | 分位 ≥ 80（前 20%） | 同口径下处于最有利区间，可作为加仓候选 |")
    add("| 中位 | 20 < 分位 < 80（中间 60%） | 无优势，只在两只之间做取舍 |")
    add("| 低位 | 分位 ≤ 20（后 20%） | 同口径下处于最差区间，不新增 |")
    add()
    add("弹药池触发规则：成交额占比分位 ≥ 85 → 暂停；250 日回撤深于 15% → 暂停；出现高风险预警 → 暂停。"
        "三条都不触发才开放。")
    add()
    for etf, rows in all_series:
        r = rows[-1]
        s = stt.get(etf["code"], {})
        if not s or r["score"] is None:
            add("- {}（{}）：无评分".format(etf["short"], etf["code"]))
            continue
        add("- **{}（{}）**：分位 {}，{}（{}）。弹药池 {}。".format(
            etf["short"], etf["code"],
            "—" if s["pct"] is None else "{:.0f}%".format(s["pct"]),
            s["band"]["label"], s["band"]["advice"],
            "开放" if s["ammo"] else "暂停 —— " + "；".join(s["ammo_why"])))
        add("  当日可验证锚点：" + "｜".join("{} {}".format(k, v) for k, v in s["anchors"]))
    add()
    add("调仓节奏：月频 + 迟滞带（升档需连续 2 期高于阈值 +3，降档需连续 2 期低于阈值 −3），最小持有 20 个交易日；"
        "日频只用于看状态，不用于下单。口径冻结至 config.json 的 `freeze_until`，期间不调权重。")
    add()

    add("## 五、横向对比")
    add()
    ranked = sorted([(rows[-1]["score"], etf, rows) for etf, rows in all_series],
                    key=lambda t: t[0], reverse=True)
    add("- 评分排序：{}（{}） > {}（{}）".format(
        ranked[0][1]["short"], num_fmt(ranked[0][0], 1), ranked[1][1]["short"], num_fmt(ranked[1][0], 1)))
    diff = ranked[0][0] - ranked[1][0]
    add("- 分差 {} 分。{}".format(num_fmt(diff, 1),
                              "差距超过 5 分，同等条件下优先高评分标的。" if diff >= 5
                              else "差距在 5 分内，不构成明显优劣，费率（563020 综合 0.20% vs 515450 0.60%）与跟踪误差更关键。"))
    add()
    add("| 维度 | {} | {} | 差值 |".format(ranked[0][1]["short"], ranked[1][1]["short"]))
    add("| --- | --- | --- | --- |")
    for key, name, dw, subs in DIMENSIONS:
        a = ranked[0][2][-1]["dim"].get(key)
        b = ranked[1][2][-1]["dim"].get(key)
        add("| {} | {} | {} | {} |".format(name, num_fmt(a, 1), num_fmt(b, 1),
                                           "—" if (a is None or b is None) else "{:+.1f}".format(a - b)))
    add()

    add("## 六、指标覆盖与数据源")
    add()
    add("| 标的 | 已实现 | 代理 | 观察 | 待接入 | 待接入明细 |")
    add("| --- | --- | --- | --- | --- | --- |")
    for etf, st_map in (etf_states or []):
        cnt = {"live": 0, "proxy": 0, "missing": 0, "observe": 0}
        miss = []
        for key, name, dw, subs in DIMENSIONS:
            for sk, sn, sw, s2 in subs:
                s = st_map.get((key, sk), s2)
                cnt[s] += 1
                if s == "missing":
                    miss.append("{}·{}".format(name, sn))
        add("| {} | {} | {} | {} | {} | {} |".format(
            etf["short"], cnt["live"], cnt["proxy"], cnt["observe"], cnt["missing"],
            "、".join(miss) or "无"))
    add()
    for line in coverage_stats:
        add("- {}".format(line))
    add()
    add("## 七、数据异常")
    add()
    if errors:
        for e in errors:
            add("- {}".format(e))
    else:
        add("- 本次未发现异常（交易日一致、数据抓取与缓存均正常）。")
    add()
    add("## 八、口径与免责")
    add()
    add("- 评分衡量配置吸引力，是相对排序工具，不是买卖信号。")
    add("- 五档操作建议只换算仓位区间，不预测涨跌；E 档是纪律性减仓提示，不是收益预测；实际仓位还受个人风险预算、持仓成本与账户约束。")
    add("- 子项统一用窗口内百分位排名（默认 1250 交易日，当前股息率 250 日），不使用固定绝对阈值。")
    add("- 折溢价与股息率以不复权收盘价为分母；分红只计已实施（除息）部分。")
    add("- 成分股财务为前十大持仓加权代理（季度持仓快照，按公告日 point-in-time），非全成分股口径。")
    add("- ROIC 以总资产净利率（ROA）代理；PB 分位因无免费日频序列未接入。")
    add("- TTM 分红为滚动 12 个月合计，分红到账日会阶跃，维度当日跳变属口径特性。")
    add("- ETF 当日净值披露滞后，折溢价多用前一交易日净值。")
    add()
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(L))
    return path


BANDS = []
ACTIONS = []
DIM_NAME = {}


def set_globals(bands, actions=None):
    global BANDS, ACTIONS, DIM_NAME
    BANDS = bands
    ACTIONS = tiers_of(actions)
    DIM_NAME = {k: n for k, n, w, subs in DIMENSIONS}


def sparkline(values, width=250, height=58, color="#0f766e"):
    if len(values) < 2:
        return ""
    n = len(values)
    lo, hi = min(values), max(values)
    pad = max(2.0, (hi - lo) * 0.15)
    d0, d1 = lo - pad, hi + pad
    span = (d1 - d0) or 1.0

    def y(v):
        return height - 6 - ((clamp(v, d0, d1) - d0) / span) * (height - 12)

    step = width / float(n - 1)
    pts = [(i * step, y(v)) for i, v in enumerate(values)]
    poly = " ".join("{:.1f},{:.1f}".format(a, b) for a, b in pts)
    area = "{:.1f},{:.1f} ".format(pts[0][0], height) + poly + " {:.1f},{:.1f}".format(pts[-1][0], height)
    mid = y(sum(values) / float(n))
    last = pts[-1]
    return ('<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" preserveAspectRatio="none" class="spark">'
            '<line x1="0" y1="{mid:.1f}" x2="{w}" y2="{mid:.1f}" stroke="#94a3b8" stroke-width="1" stroke-dasharray="4 4" opacity="0.55"/>'
            '<polygon points="{area}" fill="{color}" opacity="0.10"/>'
            '<polyline points="{poly}" fill="none" stroke="{color}" stroke-width="2.4" stroke-linejoin="round"/>'
            '<circle cx="{cx:.1f}" cy="{cy:.1f}" r="3.2" fill="{color}"/></svg>').format(
        w=width, h=height, mid=mid, area=area, poly=poly, color=color, cx=last[0], cy=last[1])


def write_dashboard(root, all_series, alerts_map, data_date, run_at, repo, scores, coverage_stats):
    path = os.path.join(root, "docs", "index.html")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    stt = state.build(all_series, alerts_map)
    cards = []
    for etf, rows in all_series:
        r = rows[-1]
        s = stt.get(etf["code"], {})
        vals = [x["score"] for x in rows if x["score"] is not None][-30:]
        prev = [x for x in rows if x["score"] is not None][-2:]
        delta = None if len(prev) < 2 else prev[-1]["score"] - prev[-2]["score"]
        dims = []
        for key, name, dw, subs in DIMENSIONS:
            v = r["dim"].get(key)
            dims.append('<div class="dim"><div class="dim-h"><span>{n}<i>{w}分 · 覆盖 {c:.0f}%</i></span>'
                        '<span class="dim-v">{v}</span></div><div class="dim-bar"><i style="width:{p:.1f}%"></i></div></div>'.format(
                            n=name, w=dw, c=r["dim_cov"][key] * 100,
                            v="—" if v is None else num_fmt(v, 1), p=0 if v is None else v))
        al = alerts_map.get(etf["code"], [])
        al_html = "".join('<li class="al {cls}">{lv} · {t}</li>'.format(
            cls="hi" if a["level"] == "高" else ("mid" if a["level"] == "中" else "lo"),
            lv=a["level"], t=a["title"]) for a in al)
        lab = s.get("band", {}).get("label", "—")
        cls = {"hi": "s1", "mid": "s2", "lo": "s4"}.get(s.get("band", {}).get("key"), "s3")
        pctxt = "—" if s.get("pct") is None else "{:.0f}%".format(s["pct"])
        act = "同口径 3 年分位 {} · {}。弹药池 {}".format(
            pctxt, s.get("band", {}).get("advice", "—"),
            "开放" if s.get("ammo") else "暂停（" + "；".join(s.get("ammo_why") or []) + "）")
        anch = "｜".join("{} {}".format(k, v) for k, v in (s.get("anchors") or []))
        cards.append(
            '<section class="card"><header><div><h2>{short}</h2><p class="sub">{code} · {index}</p></div>'
            '<span class="badge {bc}">{lab}</span></header>'
            '<div class="score-row"><div class="score">{sc}<i class="pct">{pc}</i></div><div class="score-meta">'
            '<span class="delta">较前一日 {d1}</span><span>收盘价 {close}</span>'
            '<span>覆盖率 {cov:.0f}% · 股息率 {dy}</span></div></div>'
            '<div class="spark-wrap">{spark}</div>'
            '<p class="spark-cap">近 {nd} 日评分区间 {lo} – {hi}（虚线为均值 {avg}）</p>'
            '<p class="action">状态：{act}<br><span class="anch">当日锚点：{anch}</span></p>'
            '<div class="dims">{bars}</div>'
            '<ul class="alerts">{al}</ul></section>'.format(
                short=etf["short"], code=etf["code"], index=etf["index"],
                bc=cls, lab=lab, sc=num_fmt(r["score"], 1), pc=pctxt,
                d1="—" if delta is None else "{:+.1f}".format(delta),
                close=num_fmt(r["close"], 3), cov=r["coverage"] * 100, dy=pct(r["ttm_yield"], 1),
                spark=sparkline(vals), nd=len(vals), lo=num_fmt(min(vals), 1), hi=num_fmt(max(vals), 1),
                avg=num_fmt(sum(vals) / len(vals), 1), act=act, anch=anch,
                bars="".join(dims), al=al_html))
    names = [e["short"] for e, _ in all_series]
    comp = ['<table class="tbl"><thead><tr><th>维度</th><th>权重</th>' +
            "".join("<th>{}</th>".format(n) for n in names) + "</tr></thead><tbody>"]
    for key, name, dw, subs in DIMENSIONS:
        vals = [rows[-1]["dim"].get(key) for _, rows in all_series]
        mx = max([v for v in vals if v is not None] or [0])
        cells = ['<td class="{}">{}</td>'.format("best" if (v is not None and v == mx) else "",
                                               "—" if v is None else num_fmt(v, 1)) for v in vals]
        comp.append('<tr><td>{}</td><td>{}分</td>{}</tr>'.format(name, dw, "".join(cells)))
    comp.append('<tr class="total"><td>综合评分</td><td>100分</td>' +
                "".join('<td>{}</td>'.format(num_fmt(rows[-1]["score"], 1)) for _, rows in all_series) +
                "</tr></tbody></table>")

    legend = ['<table class="tbl small"><thead><tr><th>三档</th><th>分位区间</th><th>含义</th></tr></thead><tbody>'
              '<tr><td>高位</td><td>≥ 80（前 20%）</td><td class="txt">同口径最有利区间，可作加仓候选</td></tr>'
              '<tr><td>中位</td><td>20–80（中间 60%）</td><td class="txt">无优势，只在两只之间取舍</td></tr>'
              '<tr><td>低位</td><td>≤ 20（后 20%）</td><td class="txt">同口径最差区间，不新增</td></tr>'
              '</tbody></table>'
              '<p class="cap">弹药池（二元）：成交额占比分位 ≥ 85、或 250 日回撤深于 15%、或出现高风险预警 → 暂停；'
              '三条均不触发才开放。仓位百分比不再展示。</p>']

    dates = sorted({r["date"] for r in scores})[-30:]
    hist = ['<table class="tbl small"><thead><tr><th>交易日</th>' +
            "".join("<th>{}</th>".format(n) for n in names) + "</tr></thead><tbody>"]
    for d in reversed(dates):
        cells = []
        for etf, _ in all_series:
            v = next((x for x in scores if x["date"] == d and x["code"] == etf["code"]), None)
            spct = v.get("score_pct") if v else None
            cells.append("<td>{}</td>".format("—" if not v else (
                "{} ({:.0f}%)".format(v["score"], float(spct)) if spct not in (None, "") else v["score"])))
        hist.append("<tr><td>{}</td>{}</tr>".format(d, "".join(cells)))
    hist.append("</tbody></table>")

    logs = sorted(f[:-3] for f in os.listdir(os.path.join(root, "logs"))
                  if f.endswith(".md") and f[:4].isdigit())[-12:][::-1]
    log_items = "".join('<li><a href="https://github.com/{}/blob/main/logs/{}.md">{} 日志</a></li>'.format(
        repo, l, l) for l in logs)
    src_items = "".join("<li>{}</li>".format(s) for s in coverage_stats)

    html = TEMPLATE.replace("{{DATA_DATE}}", data_date).replace("{{RUN_AT}}", run_at) \
        .replace("{{CARDS}}", "".join(cards)).replace("{{COMP}}", "".join(comp)) \
        .replace("{{LEGEND}}", "".join(legend)) \
        .replace("{{HIST}}", "".join(hist)).replace("{{LOGS}}", log_items) \
        .replace("{{SRC}}", src_items).replace("{{REPO}}", repo)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(html)
    return path


TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>红利低波 ETF 当前状态 · {{DATA_DATE}}</title>
<style>
:root{--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--bg:#f7f6f2;--teal:#0f766e}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;line-height:1.6}
.wrap{max-width:1080px;margin:0 auto;padding:28px 20px 48px}
h1{font-size:24px;margin:0 0 6px}
.meta{color:var(--muted);font-size:13px;margin:0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:16px;margin:22px 0}
.card{background:#fff;border:1px solid var(--line);border-radius:14px;padding:18px}
.card header{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}
.card h2{font-size:17px;margin:0}
.card .sub{color:var(--muted);font-size:12px;margin:2px 0 0}
.badge{font-size:12px;padding:3px 10px;border-radius:999px;white-space:nowrap}
.s5{background:#dcfce7;color:#166534}.s4{background:#e0f2f1;color:#115e59}
.s3{background:#f1f5f9;color:#475569}.s2{background:#fef3c7;color:#92400e}
.s1{background:#fee2e2;color:#991b1b}
.score-row{display:flex;align-items:flex-end;gap:14px;margin:12px 0 2px}
.score{font-size:44px;font-weight:700;color:var(--teal);line-height:1}
.score .pct{font-style:normal;font-size:13px;font-weight:600;color:var(--muted);margin-left:8px}
.anch{color:#475569;font-size:12px}
.cap{color:var(--muted);font-size:12px;margin:6px 0 0}
.score-meta{display:flex;flex-direction:column;font-size:12px;color:var(--muted)}
.delta{color:var(--ink);font-weight:600}
.spark-wrap{margin:6px 0 0}
.spark-cap{font-size:11px;color:var(--muted);margin:2px 0 8px}
.action{font-size:13px;color:#334155;background:#f8fafc;border-left:3px solid var(--teal);padding:8px 10px;border-radius:6px;margin:6px 0 12px}
.dims{display:grid;grid-template-columns:1fr;gap:8px}
.dim-h{display:flex;justify-content:space-between;font-size:12px;color:var(--muted)}
.dim-h i{font-style:normal;font-size:11px;margin-left:6px;opacity:.75}
.dim-v{color:var(--ink);font-weight:600}
.dim-bar{height:6px;background:#eef2f6;border-radius:4px;overflow:hidden}
.dim-bar i{display:block;height:100%;background:linear-gradient(90deg,#0f766e,#34a89b)}
.alerts{list-style:none;margin:12px 0 0;padding:0;font-size:12px}
.al{color:#475569;padding:2px 0}
.al.mid{color:#92400e}.al.hi{color:#991b1b;font-weight:600}
h3{font-size:15px;margin:26px 0 10px}
.tbl{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);border-radius:12px;overflow:hidden;font-size:13px}
.tbl th,.tbl td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:center}
.tbl th{background:#f8fafc;font-weight:600;color:#334155}
.tbl td:first-child,.tbl th:first-child{text-align:left}
.tbl td.txt{text-align:left}
.tbl .best{color:var(--teal);font-weight:700}
.tbl .total td{font-weight:700;background:#f8fafc}
.tbl.small td,.tbl.small th{padding:6px 10px}
.box{background:#fff;border:1px solid var(--line);border-radius:12px;padding:12px 18px}
.box ul{margin:6px 0;padding-left:18px;font-size:13px}
.box a{color:var(--teal);text-decoration:none}
.note{color:var(--muted);font-size:12px;margin-top:26px;border-top:1px solid var(--line);padding-top:14px}
</style>
</head>
<body>
<div class="wrap">
<h1>红利低波 ETF 当前状态 · 同口径分位 · 横向排序</h1>
<p class="meta">数据日期 {{DATA_DATE}} · 生成时间 {{RUN_AT}}（北京时间） · 每交易日收盘后（北京 16:20）自动更新 · 口径 v3（冻结期内不调权重）</p>
<div class="cards">{{CARDS}}</div>
<h3>六维横向对比（谁更值得配）</h3>
{{COMP}}
<h3>三档与弹药池开关</h3>
{{LEGEND}}
<h3>近 30 个交易日评分</h3>
{{HIST}}
<h3>数据源与覆盖</h3>
<div class="box"><ul>{{SRC}}</ul></div>
<h3>日志存档</h3>
<div class="box"><ul>{{LOGS}}</ul></div>
<p class="note">评分为**状态描述**，不预测未来收益。体系：股息吸引力 20 / 分红质量 20 / 低波动 20 / 估值 14（仅作横向比较，PB 分位已撤）/ 盈利与财务质量 14 / 市场环境 12；子项统一用窗口内百分位标准化。对外主展示「同口径 3 年历史分位」（同一次重算覆盖全历史，改权重不会让分数虚涨），三档按分位切前 20% / 中间 60% / 后 20%。**仓位不预测涨跌**：满 beta 起步，按 15% 目标波动缩放（20 日已实现波动，月度调仓，上限 100%）；评分分位与拥挤度 ≥85 预警只作提示、不决定买卖（回测显示「分位 ≥70 才在场」的门槛换标的不成立，拥挤降档会降低夏普）。数据全部来自公开免费接口；成分股财务为前十大持仓加权代理。风险预警独立于评分。不构成投资建议。源码、回测与逐日日志：<a href="https://github.com/{{REPO}}">github.com/{{REPO}}</a></p>
</div>
</body>
</html>
"""


RISK_A = "<!--RISK:START-->"
RISK_B = "<!--RISK:END-->"
RISK_RULES = ["买入持有", "波动目标 15%", "评分高分位持有（趋势版）", "趋势确认 + 波动目标 15%", "MA200 趋势"]


def write_risk_dashboard(root, res, data_date):
    """看板插入「跟随市场」执行口径块。幂等：先删旧块再插，位置固定在日志存档之前。"""
    import re

    path = os.path.join(root, "docs", "index.html")
    if not os.path.exists(path) or not res:
        return None
    with open(path, "r", encoding="utf-8") as fh:
        html = fh.read()
    html = re.sub(re.escape(RISK_A) + r".*?" + re.escape(RISK_B), "", html, flags=re.S)

    codes = sorted(res)
    muted = '<span style="color:#64748b;font-size:12px">'

    rows = []
    for c in codes:
        d = res[c]
        nw = d["now"]
        v = "—" if nw["vol20"] is None else "{:.1f}%".format(nw["vol20"] * 100)
        base = "—" if nw["base"] is None else "{:.0%}".format(nw["base"])
        trend = "—" if nw.get("trend") is None else ("在场" if nw["trend"] else "不在场")
        pct = "—" if nw.get("pct") is None else "{:.0f}%".format(nw["pct"])
        gate = "开放" if nw["ammo"] else "拥挤"
        rows.append("<tr><td>{} {}</td><td>{}</td><td><b>{}</b></td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            d["short"], muted + c + "</span>", v, base, gate, pct, trend))

    head = "".join("<th>{}</th>".format(res[c]["short"]) for c in codes)
    body = []
    for nm in RISK_RULES:
        tds = []
        for c in codes:
            k = res[c]["rules"].get(nm, (None,))[0]
            if not k or k.get("sharpe") is None:
                tds.append("<td>—</td>")
            else:
                tds.append("<td>{:.2f}<br>回撤 {:.1f}%</td>".format(k["sharpe"], k["mdd"] * 100))
        body.append("<tr><td>{}</td>{}</tr>".format(nm, "".join(tds)))

    block = [
        RISK_A,
        "<h3>跟随市场：目标仓位与基准对照（不做方向预测）</h3>",
        '<p class="cap">评分不判断涨跌、也不决定买卖。执行口径 = 满 beta 起步，按 20 日已实现波动把仓位缩放到 15% 目标波动，'
        '月度调仓、上限 100%、不加杠杆；拥挤度与评分分位只作提示（拥挤降档实测降低夏普，已否决；'
        '「分位 ≥70 才在场」在两只标的上最优门槛不一致，只列为参考）。下方对照含 5bp 单边成本，单元格为 夏普 / 最大回撤。</p>',
        '<table class="tbl small"><thead><tr><th>标的</th><th>20 日已实现波动</th><th>目标仓位（主推）</th>'
        '<th>拥挤度提示</th><th>评分分位</th><th>趋势确认（参考）</th></tr></thead><tbody>',
        "".join(rows),
        "</tbody></table>",
        '<table class="tbl small"><thead><tr><th>规则</th>' + head + "</tr></thead><tbody>",
        "".join(body),
        "</tbody></table>",
        RISK_B,
        "",
    ]
    if "<h3>日志存档</h3>" in html:
        html = html.replace("<h3>日志存档</h3>", "\n".join(block) + "<h3>日志存档</h3>", 1)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(html)
    return path


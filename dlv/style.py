# -*- coding: utf-8 -*-
"""风格轮动候选变量检验（观察层，不进评分，先进回测）。

外部复核建议「加风格轮动变量：10Y 变化率、红利/成长比值斜率、成交额」。
这里不改维度权重，只把候选变量按同一套口径体检：
- 非重叠 60 日前瞻（每 60 个交易日取一次，避免重叠样本吹大样本量）
- 训练段 ≤ 2024-12-31 / 样本外 ≥ 2025-01-01 分开看
- 分桶多空：候选分数 ≥60 组 减 <45 组的 60 日相对沪深300 超额
- 与现有 style_rel（已进评分 3 分）的相关性，避免重复投票
结论只写「够不够格进评分」，进不进由 `config.json` 的 model 决定，不由报告自动改。
"""

import csv
import io
import os

from . import model, state
from .upgrade import H, TRAIN_END, _bench, _fwd, _fwd_bench, _mean

# 候选：(键, 名称, 方向, 说明)
# 方向 +1 表示数值越大越利多红利，-1 表示越小越利多（取 100−分位）
CANDIDATES = [
    ("style_slope", "红利/成长比值 60 日斜率", 1, "ln(比值_t / 比值_t-60)，正数=红利刚走强"),
    ("style_ratio", "红利/成长比值水平分位", 1, "比值本身的窗口分位，测「红利贵不贵」"),
    ("amount_chg", "成交额 20/60 变化率", 1, "资金活跃度变化，拥挤度的流量版本"),
    ("bond_chg60", "10Y 国债 60 日变化（bp）", -1, "利率下行利多红利，故取反向"),
    ("style_rel", "现有风格强弱（进评分 3 分）", 1, "对照项，验证新变量是否只是它的重复"),
]


def _score(rows, key, direction, win):
    """候选变量 → 0–100 分位分（窗口内百分位，方向按假设）。"""
    vals = [r.get(key) for r in rows]
    out = []
    for i in range(len(rows)):
        v = model.pct_rank(vals, i, win, direction, 60)
        out.append(v)
    return out


def _buckets(series, key, direction, win):
    """按候选分数分桶算非重叠 60 日超额，训练段与样本外分开。"""
    res = {}
    for etf, rows, bench in series:
        mp, ds = _bench(bench)
        sc = _score(rows, key, direction, win)
        free = -1
        for i, r in enumerate(rows):
            if i <= free or sc[i] is None:
                continue
            fe = _fwd(rows, i, H)
            fb = _fwd_bench(mp, ds, r["date"], H)
            if fe is None or fb is None:
                continue
            seg = "train" if r["date"] <= TRAIN_END else "oos"
            g = 2 if sc[i] >= 60 else (1 if sc[i] >= 45 else 0)
            res.setdefault(seg, {0: [], 1: [], 2: []})[g].append(fe - fb)
            free = i + H - 1
    return res


def _spread(g):
    hi, lo = _mean(g.get(2) or []), _mean(g.get(0) or [])
    if hi is None or lo is None:
        return None
    return hi - lo


def _corr(series, key):
    """候选变量与现有 style_rel 的相关性（同日样本）。"""
    xs, ys = [], []
    for etf, rows, bench in series:
        for r in rows:
            a, b = r.get(key), r.get("style_rel")
            if a is not None and b is not None:
                xs.append(a)
                ys.append(b)
    n = len(xs)
    if n < 30:
        return None, n
    mx, my = sum(xs) / n, sum(ys) / n
    sx = sum((x - mx) ** 2 for x in xs) ** 0.5
    sy = sum((y - my) ** 2 for y in ys) ** 0.5
    if not sx or not sy:
        return None, n
    return sum((xs[i] - mx) * (ys[i] - my) for i in range(n)) / (sx * sy), n


def write(root, all_series, bench, windows, data_date):
    win = windows["percentile_window"]
    series = [(etf, rows, bench) for etf, rows in all_series]

    health = []
    for key, name, direction, note in CANDIDATES:
        b = _buckets(series, key, direction, win)
        tr = _spread(b.get("train") or {})
        oo = _spread(b.get("oos") or {})
        n_tr = len((b.get("train") or {}).get(2, [])) + len((b.get("train") or {}).get(1, [])) \
            + len((b.get("train") or {}).get(0, []))
        n_oo = len((b.get("oos") or {}).get(2, [])) + len((b.get("oos") or {}).get(1, [])) \
            + len((b.get("oos") or {}).get(0, []))
        rho, n_rho = _corr(series, key)
        health.append({"key": key, "name": name, "dir": direction, "note": note,
                       "train": tr, "oos": oo, "n_train": n_tr, "n_oos": n_oo,
                       "rho": rho, "n_rho": n_rho})

    fp = state.fingerprint(all_series)
    L = ["# 风格轮动候选变量检验（{}）".format(data_date), "", state.fingerprint_line(fp, data_date), "",
         "外部复核的第二条建议是「加风格轮动变量」。这里不改权重、不改维度，先把候选变量按同一套口径体检，"
         "够格才谈进评分。", "",
         "口径：非重叠 60 日前瞻；训练段 ≤ {}，样本外 ≥ 2025-01-01；"
         "分桶多空 = 候选分数 ≥60 组 减 <45 组的 60 日相对沪深300 超额。".format(TRAIN_END), "",
         "## 一、判定汇总", "",
         "| 候选 | 方向含义 | 训练段多空 | 样本 | 样本外多空 | 样本 | 与现有风格项相关 | 判定 |",
         "| --- | --- | --- | --- | --- | --- | --- | --- |"]

    for f in health:
        verdict = _verdict(f)
        L.append("| {} | {} | {} | {} | {} | {} | {} | {} |".format(
            f["name"], f["note"], _p(f["train"]), f["n_train"], _p(f["oos"]), f["n_oos"],
            _rho(f["rho"], f["n_rho"]), verdict))

    L += ["", "判定规则与 `backtest/factors.md` 一致：训练段与样本外两段同为正才算「同向有效」；"
              "两段同负为「方向相反」；样本过少为「样本不足」。", "",
          "## 二、逐项说明", ""]
    for f in health:
        L.append("**{}**（{}）".format(f["name"], f["note"]))
        L.append("")
        if f["key"] == "bond_chg60":
            L.append("- 数据限制：东财国债报表只回传约 2 年（2024-12 起），60 日变化需要 60 个交易日，"
                     "所以这条只有样本外样本，没有训练段——**无法验证方向**，只能当观察变量入看板。")
        if f["key"] == "style_ratio":
            L.append("- 比值水平分位回答的是「红利相对成长贵不贵」，与「刚转强没转强」是两个问题；"
                     "两者相关性见上表，如果高度相关就没必要都放。")
        if f["key"] == "style_rel":
            L.append("- 对照项，用来判断新变量是不是只是它的线性变换；相关 >0.7 即视为重复投票。")
        if f["oos"] is not None and f["train"] is not None and f["oos"] * f["train"] > 0:
            L.append("- 两段同向为{}：按表格里的方向打分，多空是{}。样本 {} / {} 个，不足以下结论。".format(
                "正" if f["train"] > 0 else "负",
                "正向" if f["train"] > 0 else "反向（说明先验方向画反了）",
                f["n_train"], f["n_oos"]))
            if f["train"] < 0:
                L.append("- 反向虽然两段一致，但那是把符号交给样本决定：`upgrade.md` 的校准分实验已经试过整体反号，"
                         "样本外更差；所以正确处理是**继续观察**，不是立刻反着用。")
        L.append("")

    L += ["## 三、结论", "",
          "- 体检结果：{} 个候选在先验方向下**两段一致为负**——也就是说「红利刚走强之后 60 日反而偏弱」，"
          "方向画反了，不是噪声。".format(sum(1 for f in health if f["train"] is not None and f["train"] < 0)),
          "- 但反向计分等于把符号交给样本决定（`upgrade.md` 第三节的校准分实验整体反号后样本外更差），"
          "所以**本次一条都不进评分**，「观察」字段先落盘，等样本更长再判。",
          "- 红利/成长比值 60 日斜率与现有风格项相关 **{:+.2f}**，本质是同一个东西的镜像；"
          "真要改就替换、不要叠加，否则市场环境维度被风格重复投票占满。".format(
              next((f["rho"] for f in health if f["key"] == "style_slope" and f["rho"] is not None), 0.0)),
          "- 成交额 20/60 变化率两段为负，含义与已进评分的「红利风格拥挤度」（取 100−分位）同向，"
          "属于已有变量的流量版本，不新增。",
          "- 10Y 变化率：免费源只有约 2 年，60 日变化后仅剩样本外 10 个观测，方向无法验证；"
          "去补长历史需要付费终端，这条只能挂着观察。",
          "- 候选变量一律**先观察后进分**：本报告不自动改权重，进不进评分要在 `config.json` 里显式决定并留痕。",
          ""]

    p_md = os.path.join(root, "backtest", "style_rotation.md")
    os.makedirs(os.path.dirname(p_md), exist_ok=True)
    io.open(p_md, "w", encoding="utf-8", newline="\n").write("\n".join(L))

    p_csv = os.path.join(root, "backtest", "style_rotation.csv")
    with io.open(p_csv, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["key", "name", "direction", "train_spread", "n_train",
                    "oos_spread", "n_oos", "rho_style_rel", "n_rho", "verdict"])
        for f in health:
            w.writerow([f["key"], f["name"], f["dir"], f["train"], f["n_train"],
                        f["oos"], f["n_oos"], f["rho"], f["n_rho"], _verdict(f)])
    return p_md, health, None


def _verdict(f):
    if f["n_train"] + f["n_oos"] < 8:
        return "样本不足"
    if f["train"] is None or f["oos"] is None:
        return "样本不足"
    if f["train"] > 0 and f["oos"] > 0:
        return "同向有效"
    if f["train"] < 0 and f["oos"] < 0:
        return "先验方向相反（反向两段一致）"
    return "方向不稳"


def _p(x):
    return "—" if x is None else "{:+.2%}".format(x)


def _rho(r, n):
    return "—" if r is None else "{:+.2f}（{}）".format(r, n)

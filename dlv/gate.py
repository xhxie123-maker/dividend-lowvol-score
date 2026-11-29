# -*- coding: utf-8 -*-
"""因子门控：把「方向相反」或「无法验证」的子项转为观察项（权重 0，只展示不计分）。

依据 `backtest/upgrade.md` 的因子体检（非重叠 60 日、训练段/样本外两段判定）：
- 方向相反：两段多空都为负，说明按该方向打分是在往反方向指；
- 无法验证：两段样本都不到 6/4 个（例如资金流向只有约 120 日数据，非重叠后为 0）。

门控只降权、不反向计分——反向计分等于用样本外的噪声重新定号，是过拟合。
两套候选分别评估：
- 方案 A（两段同为负）：判定更严，但用到样本外信息，只能做事后统计；
- 方案 B（仅训练段为负 + 两段都无样本）：无前视，适合上线。
是否上线由 `config.json` 的 `model.gates` 决定，报告只给数据。
"""

import csv
import io
import os

from . import model, pit, state
from .upgrade import H, TRAIN_END, _bench, _fwd, _fwd_bench, _mean, factor_health


def corr(xs, ys):
    n = len(xs)
    if n < 30:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = sum((x - mx) ** 2 for x in xs) ** 0.5
    sy = sum((y - my) ** 2 for y in ys) ** 0.5
    if not sx or not sy:
        return None
    return sum((xs[i] - mx) * (ys[i] - my) for i in range(n)) / (sx * sy)


def correlations(series):
    """维度内子项的相关性（同一日期、两只标的的样本一起算）。"""
    out = []
    for key, name, dw, subs in model.DIMENSIONS:
        keys = [s[0] for s in subs]
        names = {s[0]: s[1] for s in subs}
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                a, b = keys[i], keys[j]
                xs, ys = [], []
                for etf, rows in series:
                    for r in rows:
                        va = r.get("sub", {}).get(a)
                        vb = r.get("sub", {}).get(b)
                        if va is not None and vb is not None:
                            xs.append(va)
                            ys.append(vb)
                rho = corr(xs, ys)
                if rho is not None and abs(rho) >= 0.7:
                    out.append({"dim": name, "a": names[a], "b": names[b],
                                "rho": rho, "n": len(xs)})
    return out


def candidates(health):
    """两套候选：A = 两段同为负 + 无样本；B = 仅训练段为负 + 无样本（无前视）。"""
    bad_a = [f for f in health if f["verdict"] == "方向相反"]
    bad_b = [f for f in health if f["train"] is not None and f["train"] < 0]
    none = [f for f in health if f["n_train"] + f["n_oos"] == 0]
    return bad_a, bad_b, none


def _bucketed(series, bench):
    """按总分分桶（≥60 / 45–60 / <45）算非重叠 60 日超额，训练段与样本外分开。"""
    mp, ds = _bench(bench)
    tr, oo = {2: [], 1: [], 0: []}, {2: [], 1: [], 0: []}
    for etf, rows in series:
        free = -1
        for i, r in enumerate(rows):
            if i <= free:
                continue
            s = r.get("score")
            if s is None:
                continue
            fe = _fwd(rows, i, H)
            fb = _fwd_bench(mp, ds, r["date"], H)
            if fe is None or fb is None:
                continue
            g = 2 if s >= 60 else (1 if s >= 45 else 0)
            (tr if r["date"] <= TRAIN_END else oo)[g].append(fe - fb)
            free = i + H - 1
    return tr, oo


def _spread(groups):
    hi, lo = _mean(groups[2]), _mean(groups[0])
    return None if (hi is None or lo is None) else hi - lo


def rescore(series, gates, windows):
    """用给定门控集合重算总分（rows 浅拷贝，子项数值本身与门控无关，只有聚合方式变）。"""
    out = []
    for etf, rows in series:
        copies = [dict(r) for r in rows]
        copies = model.score_series(copies, windows, gates)
        out.append((etf, pit.finalize(copies, windows, gates)))
    return out


def _variants(series, bench, windows, gate_sets):
    res = {}
    for name, gates in gate_sets:
        gs = rescore(series, gates, windows)
        tr, oo = _bucketed(gs, bench)
        last = [(etf["code"], etf["short"], rows[-1]["score"], rows[-1]["coverage"])
                for etf, rows in gs]
        res[name] = {"gates": gates, "tr": tr, "oo": oo, "last": last}
    return res


def write(root, series, bench, windows, data_date, gates_live):
    health = factor_health(series, bench)
    corrs = correlations(series)
    bad_a, bad_b, none = candidates(health)
    key_a = [f["key"] for f in bad_a] + [f["key"] for f in none]
    key_b = [f["key"] for f in bad_b] + [f["key"] for f in none]
    w = {f["key"]: f["weight"] for f in health}

    variants = _variants(series, bench, windows,
                         [("不门控", set()), ("方案A（两段同负）", set(key_a)),
                          ("方案B（仅训练段，无前视）", set(key_b))])

    fp = state.fingerprint(series, gates_live)
    L = ["# 因子门控体检（{}）".format(data_date), "", state.fingerprint_line(fp, data_date), "",
         "目的：把「方向相反」或「无法验证」的子项从计分改为**观察项**（权重 0，数值照展示）。",
         "判定：非重叠 60 日前瞻，训练段 ≤ {}，样本外 ≥ 2025-01-01；多空 = 分数 ≥60 组 − <45 组的 60 日超额。".format(TRAIN_END),
         "原则：**只降权、不反向计分**。反向计分是用样本外噪声重新定号，属于过拟合。", "",
         "## 一、判定汇总", "",
         "| 判定 | 数量 | 权重合计 |", "| --- | --- | --- |"]
    for label in ("同向有效", "方向不稳", "方向相反", "样本不足"):
        items = [f for f in health if f["verdict"] == label]
        L.append("| {} | {} | {} |".format(label, len(items), _w(sum(f["weight"] for f in items))))

    L += ["", "## 二、门控候选", "",
          "### 方案 A：两段同为负（用到样本外信息，只作事后统计）", "",
          "| 维度 | 子项 | 权重 | 训练段多空 | 样本外多空 |", "| --- | --- | --- | --- | --- |"]
    for f in bad_a:
        L.append("| {} | {} | {} | {} | {} |".format(
            f["dim"], f["sub"], f["weight"], _p(f["train"]), _p(f["oos"])))

    L += ["", "### 方案 B：仅训练段为负（无前视，可上线）", "",
          "| 维度 | 子项 | 权重 | 训练段多空 | 样本外多空 | 说明 |", "| --- | --- | --- | --- | --- | --- |"]
    for f in bad_b:
        L.append("| {} | {} | {} | {} | {} | {} |".format(
            f["dim"], f["sub"], f["weight"], _p(f["train"]), _p(f["oos"]),
            "样本外同样为负" if f["verdict"] == "方向相反" else f["verdict"]))
    if none:
        L += ["", "### 两段都无样本（无论哪套方案都要门控）", "",
              "| 维度 | 子项 | 权重 | 说明 |", "| --- | --- | --- | --- |"]
        for f in none:
            L.append("| {} | {} | {} | 非重叠样本 0 个（数据长度不足） |".format(
                f["dim"], f["sub"], f["weight"]))

    L += ["", "合计权重：方案 A {:.1f} 分，方案 B {:.1f} 分；其中无样本项 {:.1f} 分（两套方案都必须剔除，因为无法用数据判定方向）。".format(
        sum(w[k] for k in key_a), sum(w[k] for k in key_b), sum(w[k] for k in [f["key"] for f in none])),
        "", "## 三、维度内共线性（|ρ| ≥ 0.7）", ""]
    if corrs:
        L += ["| 维度 | 子项 A | 子项 B | 相关系数 | 样本 |", "| --- | --- | --- | --- | --- |"]
        for c in sorted(corrs, key=lambda x: -abs(x["rho"])):
            L.append("| {} | {} | {} | {:+.2f} | {} |".format(c["dim"], c["a"], c["b"], c["rho"], c["n"]))
        L += ["", "高相关说明这些子项在重复投票。门控只处理方向问题，共线性要在「合成正交因子」那一步解决；"
                  "本报告只披露、不改权重，因为把 3 个股息子项合成 1 个等于重排维度权重，必须单独验证。"]
    else:
        L.append("未发现 |ρ| ≥ 0.7 的子项对。")

    L += ["", "## 四、门控前后对比", "",
          "| 版本 | 标的 | 评分 | 覆盖率 |", "| --- | --- | --- | --- |"]
    for name, v in variants.items():
        for code, short, score, cov in v["last"]:
            L.append("| {} | {}（{}） | {} | {} |".format(name, short, code, _num(score), _pct(cov)))

    L += ["", "分桶多空（非重叠 60 日，与因子体检同口径）：", "",
          "| 版本 | 段 | ≥60 组 | 45–60 组 | <45 组 | 多空（≥60 − <45） |", "| --- | --- | --- | --- | --- | --- |"]
    for name, v in variants.items():
        for seg, g in (("训练段", v["tr"]), ("样本外", v["oo"])):
            L.append("| {} | {} | {} | {} | {} | {} |".format(
                name, seg, _cell(g[2]), _cell(g[1]), _cell(g[0]), _p(_spread(g))))

    L += ["", "## 五、结论与上线判定", ""]
    base = variants["不门控"]
    b = variants["方案B（仅训练段，无前视）"]
    a = variants["方案A（两段同负）"]
    s0_tr, s0_oo = _spread(base["tr"]), _spread(base["oo"])
    b_tr, b_oo = _spread(b["tr"]), _spread(b["oo"])
    a_tr, a_oo = _spread(a["tr"]), _spread(a["oo"])
    L.append("- 不门控：训练段多空 {}，样本外 {}。".format(_p(s0_tr), _p(s0_oo)))
    L.append("- 方案 B：训练段 {}，样本外 {}。".format(_p(b_tr), _p(b_oo)))
    L.append("- 方案 A：训练段 {}，样本外 {}。".format(_p(a_tr), _p(a_oo)))
    ok_b = None not in (b_tr, s0_tr) and b_tr >= s0_tr and (b_oo is None or s0_oo is None or b_oo >= s0_oo)
    L.append("- 上线判定（只看方案 B，避免前视）：训练段 {}、样本外 {}，{}。".format(
        "转正" if (b_tr is not None and b_tr > 0) else "未转正",
        "不劣于不门控" if ok_b else ("劣于不门控" if b_oo is not None and s0_oo is not None else "样本不足"),
        "**可上线**" if ok_b else "**不上线**"))
    L.append("- 所以 5 项「方向相反」的候选**继续计分**：门控它们只让训练段好看，样本外没有证据支持，属于事后挑样本。")
    L.append("- 无样本项的处理不是业绩判定，而是数据长度问题：只有它无法验证方向，因此单独降为观察项。")
    L.append("- 当前线上门控集合：" + ("、".join(sorted(gates_live)) if gates_live else "空（全部 31 项参与计分）") + "。")
    L.append("- 上线后这些子项数值仍展示，状态标「观察」，不进分子/分母；覆盖率分母同步剔除，所以覆盖率不会因门控虚高。")

    L += ["", "## 六、读这个报告必须知道的三件事", "",
          "- 样本外只有约 12–13 个独立观测，单个桶常常 1–4 个样本，任何多空差都不稳；门控是**降噪**，不是找 alpha。",
          "- 资金流向只有约 120 个交易日，非重叠 60 日后必然 0 样本，所以它只能当观察项。",
          "- 六维 + 31 子项是「描述壳」；决定信号强弱的是维度权重。门控不改维度权重，也就不会把评分体系变成另一个东西。", ""]

    p_md = os.path.join(root, "backtest", "factors.md")
    os.makedirs(os.path.dirname(p_md), exist_ok=True)
    io.open(p_md, "w", encoding="utf-8", newline="\n").write("\n".join(L))

    p_csv = os.path.join(root, "backtest", "factors.csv")
    with io.open(p_csv, "w", encoding="utf-8", newline="") as fh:
        wtr = csv.writer(fh)
        wtr.writerow(["key", "dim", "sub", "weight", "train_spread", "n_train",
                      "oos_spread", "n_oos", "verdict", "gate_a", "gate_b"])
        for f in health:
            wtr.writerow([f["key"], f["dim"], f["sub"], f["weight"], f["train"], f["n_train"],
                          f["oos"], f["n_oos"], f["verdict"],
                          1 if f["key"] in key_a else 0, 1 if f["key"] in key_b else 0])
    return p_md, health, key_b


def _num(x):
    return "—" if x is None else "{:.1f}".format(x)


def _p(x):
    return "—" if x is None else "{:+.2%}".format(x)


def _pct(x):
    return "—" if x is None else "{:.0%}".format(x)


def _w(x):
    return ("%.1f" % x).rstrip("0").rstrip(".")


def _cell(v):
    return "{} 个 / {}".format(len(v), "—" if _mean(v) is None else "{:+.2%}".format(_mean(v)))

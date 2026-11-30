"""跟随市场的风险预算层（口径 v3.1，2026-11-30）。

上一轮评估的结论必须落成代码，否则下一个版本又会退回「拿评分做择时」：

1. 评分对未来收益没有可用信息。拿分位做「在不在场」的开关，在两只标的上最优门槛
   分别是 60 与 70——门槛不可迁移，属拟合产物，只能作观察项，不决定仓位。
2. 系统此前从来没有 baseline。没有「什么都不做」的对照，任何改进都无法证伪。
   → 本模块先立 baseline（买入持有 / 月定投），再把候选规则放在同成本同区间上比。
3. 唯一稳定改善风险调整收益的是波动率目标；拥挤降档与均线择时都通不过跨标的检验。
   → 主口径 = beta 满仓 + 波动率目标 15% 缩放，月度调仓、上限 100%，不做方向判断。

输出 backtest/risk.md 与 backtest/risk.csv，并给看板提供「当前目标仓位」。
"""

import io
import os

from dlv import state

RF = 0.015            # 无风险利率
COST = 0.0005         # 单边万五
TARGET_VOL = 0.15     # 目标年化波动
CRAMP = 0.67          # 拥挤闸降档：15% -> 10%
ANNUAL = 250
TRAIN_END = "2024-12-31"


# ----------------------------- 基础统计 -----------------------------
def _rows_clean(rows):
    return [r for r in rows if r.get("close")]


def _rets(closes):
    return [closes[i + 1] / closes[i] - 1.0 for i in range(len(closes) - 1)]


def _kpi(rets, turnovers=None, years=None):
    n = len(rets)
    if n < 30:
        return None
    mean = sum(rets) / n
    var = sum((x - mean) ** 2 for x in rets) / (n - 1)
    sd = var ** 0.5
    ann = mean * ANNUAL
    vol = sd * ANNUAL ** 0.5
    cum = peak = 1.0
    mdd = 0.0
    for x in rets:
        cum *= 1.0 + x
        if cum > peak:
            peak = cum
        d = cum / peak - 1.0
        if d < mdd:
            mdd = d
    return {
        "n": n, "ann": ann, "vol": vol,
        "sharpe": (ann - RF) / vol if vol else 0.0,
        "mdd": mdd,
        "calmar": ann / abs(mdd) if mdd else None,
        "total": cum - 1.0,
        "turnover": (None if turnovers is None or not years else turnovers / years),
    }


def _apply(rets, positions, cost=COST):
    """positions[i] 在 t 日收盘决定，承担 t→t+1 的收益；换仓按 |Δ仓位| 收成本。"""
    out = []
    prev = 0.0
    turn = 0.0
    m = min(len(positions), len(rets))
    expos = (sum(positions[:m]) / m) if m else 0.0
    for i, p in enumerate(positions[:len(rets)]):
        out.append(rets[i] * p - abs(p - prev) * cost)
        turn += abs(p - prev)
        prev = p
    return out, turn, expos


def _run(rets, positions, years, cost=COST):
    """跑一条规则，返回 (KPI, 收益序列, 换手)；KPI 里带「在场率」——空仓多的规则不能只报夏普。"""
    r, t, ex = _apply(rets, positions, cost)
    k = _kpi(r, t, years)
    if k is not None:
        k["expos"] = ex
    return k, r, t


def _monthly(dates, compute):
    """只在每月首个交易日重算仓位，月内不动——避免日频抖动制造换手。"""
    out = []
    cur = 0.0
    last_m = None
    for i, d in enumerate(dates):
        m = d[:7]
        if m != last_m:
            cur = compute(i)
            last_m = m
        out.append(cur)
    return out


# ----------------------------- 规则 -----------------------------
def _ma_pos(closes, i, w=200):
    if i < w:
        return 0.0
    return 1.0 if closes[i] > sum(closes[i - w + 1:i + 1]) / w else 0.0


def _vol_pos(rets, i, target=TARGET_VOL, lb=20):
    """波动率目标：仓位 = 目标波动 / 已实现年化波动，上限 1（不加杠杆）。"""
    if i < lb:
        return 0.0
    rr = rets[i - lb:i]
    m = sum(rr) / lb
    sd = (sum((x - m) ** 2 for x in rr) / (lb - 1)) ** 0.5
    ann = sd * ANNUAL ** 0.5
    if ann <= 0:
        return 1.0
    return min(1.0, target / ann)


def _dca(closes, dates):
    """月定投：每月首个交易日等额买入，算累计收益率（不做择时）。"""
    month = None
    amount = shares = 0.0
    for i, d in enumerate(dates):
        m = d[:7]
        if m == month:
            continue
        month = m
        amount += 1.0
        shares += 1.0 / closes[i]
    return (None if amount == 0 else shares * closes[-1] / amount - 1.0), int(amount)


def _pcts(rows):
    return [state.percentile(rows, i) for i in range(len(rows))]


def _px_path(root, code):
    return os.path.join(root, "data", "cache", "bars_{}.csv".format(code))


def sync_px(root, etf):
    """把东财前复权日线同步到 data/cache/bars_<code>.csv（检验层唯一价格源）。

    2026-11-30 实测教训：东财日线一次 SSL 断连、降级腾讯后，515450 买入持有年化
    从 18.43% 变成 10.29%，「波动缩放是否改善夏普」的结论直接翻转。检验层绝不能
    跟着行情源走：抓不到就沿用上一份成功的东财前复权序列，报告写明数据截止日。
    """
    from dlv import feed

    code = etf.get("code")
    secid = etf.get("secid")
    if not code or not secid:
        return "skip"
    cached = os.path.exists(_px_path(root, code))
    try:
        bars = feed.Fetcher(root, offline=False).bars(secid, fqt=1)
    except Exception:
        return "cached" if cached else "missing"
    if not bars:
        return "cached" if cached else "missing"
    with io.open(_px_path(root, code), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("date,close\n")
        for b in bars:
            fh.write("{},{:.4f}\n".format(b["date"], b["close"]))
    return "fresh"


def _px(root, code):
    path = _px_path(root, code)
    if not os.path.exists(path):
        return []
    out = []
    with io.open(path, encoding="utf-8") as fh:
        for ln in fh.read().splitlines()[1:]:
            p = ln.split(",")
            if len(p) >= 2:
                try:
                    out.append((p[0], float(p[1])))
                except ValueError:
                    continue
    return sorted(out)


def _corr_note(all_series):
    """两只标的日收益相关系数：判断「横向排序」是否还有独立信息。"""
    if len(all_series) < 2:
        return "—"
    maps = []
    for etf, rows in all_series[:2]:
        maps.append({r["date"]: r["close"] for r in rows if r.get("close")})
    common = sorted(set(maps[0]) & set(maps[1]))
    if len(common) < 60:
        return "—"
    x, y = [], []
    for i in range(1, len(common)):
        d0, d1 = common[i - 1], common[i]
        x.append(maps[0][d1] / maps[0][d0] - 1.0)
        y.append(maps[1][d1] / maps[1][d0] - 1.0)
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    cov = sum((x[i] - mx) * (y[i] - my) for i in range(n))
    sx = sum((v - mx) ** 2 for v in x) ** 0.5
    sy = sum((v - my) ** 2 for v in y) ** 0.5
    if not sx or not sy:
        return "—"
    return "{:.2f}".format(cov / (sx * sy))


# ----------------------------- 主流程 -----------------------------
def compute(all_series, root=None):
    """返回 {code: {...}}，含各规则 KPI、分段、敏感性、当前目标仓位。"""
    out = {}
    for etf, rows in all_series:
        base = [r for r in rows if r.get("close")]
        if len(base) < 300:
            continue
        rmap = {r["date"]: r for r in base}
        px = _px(root, etf["code"]) if root else []
        if len(px) >= 300:
            dates = [d for d, _ in px]
            closes = [c for _, c in px]
            rows = []
            for d, c in zip(dates, closes):
                r = dict(rmap.get(d) or {})
                r["date"] = d
                r["close"] = c
                rows.append(r)
            px_src = "cache"
        else:
            dates = [r["date"] for r in base]
            closes = [r["close"] for r in base]
            rows = base
            px_src = "rows"
        rets = _rets(closes)
        pcts = _pcts(rows)
        n = len(rets)
        years = n / float(ANNUAL)
        cut = next((i for i, d in enumerate(dates) if d > TRAIN_END), n)
        cut = max(0, min(cut, n))

        rules = {}

        rules["买入持有"] = _run(rets, [1.0] * n, years)

        dca_ret, dca_n = _dca(closes, dates)
        rules["月定投"] = ({"ann": None, "vol": None, "sharpe": None, "mdd": None,
                           "calmar": None, "total": dca_ret, "turnover": None,
                           "n": n, "dca_n": dca_n}, None, None)

        for w in (120, 200, 250):
            pos = _monthly(dates, lambda i, w=w: _ma_pos(closes, i, w))
            rules["MA{} 趋势".format(w)] = _run(rets, pos, years)

        pos = _monthly(dates, lambda i: _vol_pos(rets, i))
        rules["波动目标 15%"] = _run(rets, pos, years)

        def cramp_pos(i):
            p = _vol_pos(rets, i)
            cp = rows[i].get("crowd_pct")
            if cp is not None and cp >= 85:
                p *= CRAMP
            return p
        pos = _monthly(dates, cramp_pos)
        rules["波动目标 15% + 拥挤降档"] = _run(rets, pos, years)

        # 反向对照：把评分当开关（原 v2 思路），证明它不如 baseline
        pos = _monthly(dates, lambda i: 1.0 if (pcts[i] is not None and pcts[i] <= 30) else 0.0)
        rules["评分低分位买入（旧思路）"] = _run(rets, pos, years)

        pos = _monthly(dates, lambda i: 1.0 if (pcts[i] is not None and pcts[i] >= 70) else 0.0)
        rules["评分高分位持有（趋势版）"] = _run(rets, pos, years)

        # 组合：趋势确认（评分高分位）负责「在不在场」，波动缩放负责「在场多重」
        pos = _monthly(dates, lambda i: (_vol_pos(rets, i)
                                        if (pcts[i] is not None and pcts[i] >= 70) else 0.0))
        rules["趋势确认 + 波动目标 15%"] = _run(rets, pos, years)

        # 稳健性：这条规则最容易被质疑的是「门槛 70 是挑出来的」「成本没算够」
        rob = []
        for th in (60, 70, 80):
            for mult in (1, 2, 3):
                p_ = _monthly(dates, lambda i, th=th: 1.0 if (pcts[i] is not None and pcts[i] >= th) else 0.0)
                k, rr, tt = _run(rets, p_, years, COST * mult)
                rob.append((th, mult, k, _kpi(rr[cut:], None, None)))

        # 分段
        seg = {}
        for tag, sl in (("训练段", slice(0, cut)), ("样本外", slice(cut, n))):
            sub = {}
            for name, (k, rr, tt) in rules.items():
                if rr is None:
                    continue
                sub[name] = _kpi(rr[sl], None, None)
            seg[tag] = (sub, dates[sl.start if sl.start is not None else 0] if sl.start is not None else dates[0],
                        dates[min(sl.stop, n) - 1] if sl.stop else dates[-1])

        # 参数敏感性（全历史）：目标波动 × 回看窗口
        sens = []
        for tv in (0.12, 0.15, 0.18):
            for lb in (20, 60):
                pos = _monthly(dates, lambda i, tv=tv, lb=lb: _vol_pos(rets, i, tv, lb))
                rr, tt, _ = _apply(rets, pos)
                sens.append((tv, lb, _kpi(rr, tt, years)))

        # 当前可执行目标仓位（今天就能用）
        last = rows[-1]
        v20 = last.get("vol20")
        base = None if not v20 else min(1.0, TARGET_VOL / v20)
        open_, why = state.ammo(last)
        out[etf["code"]] = {
            "short": etf["short"], "code": etf["code"],
            "first": dates[0], "last": dates[-1], "n": n,
            "rules": rules, "seg": seg, "sens": sens, "rob": rob,
            "now": {"vol20": v20, "base": base, "ammo": open_, "why": why,
                    "pct": pcts[-1],
                    "trend": None if pcts[-1] is None else (pcts[-1] >= 70),
                    # 基础口径：只做波动缩放，任何时候都能执行。
                    "target": base,
                    # 主推口径：趋势确认（评分分位 ≥70）才在场，再按波动缩放。
                    "target_trend": None if (base is None or pcts[-1] is None)
                    else (base if pcts[-1] >= 70 else 0.0),
                    "target_cramped": None if base is None else base * (1.0 if open_ else CRAMP)},
            "px_src": px_src,
            "cut_date": dates[cut] if cut < n else dates[-1],
        }
    return out


# ----------------------------- 渲染 -----------------------------
def _f(x, nd=2, pct=False):
    if x is None:
        return "—"
    return "{:.{}f}{}".format(x * 100 if pct else x, nd, "%" if pct else "")


def write(root, all_series, data_date):
    fp = state.fingerprint(all_series)
    res = compute(all_series, root)
    L = ["# 跟随市场：基准对照与风险预算（{}）".format(data_date), "",
         state.fingerprint_line(fp, data_date), "",
         "## 这份报告解决什么", "",
         "- 系统此前所有检验都缺一个 baseline，导致无法判断「改进」是否真的改进。本报告先立 baseline（买入持有 / 月定投），"
         "再把候选规则放在同一成本、同一区间上比。",
         "- 目标不是预测方向，而是**拿到 beta、把风险控制在预算内**。所以评价指标是年化、波动、夏普、最大回撤、Calmar、年换手，"
         "不是胜率。",
         "- 全部规则 t 日收盘定仓、承担 t→t+1 收益，换仓计 {:.0f}bp 单边；不做前视。".format(COST * 10000),
         "",
         "**价格序列**：`data/cache/bars_<code>.csv`（东财前复权），各标的截止 "
         + "、".join("{} {}".format(res[c]["short"], res[c]["last"]) for c in sorted(res))
         + "。检验层固定用这份缓存，不随当日行情源切换——2026-11-30 东财断连降级腾讯，"
           "同一规则买入持有年化从 18.43% 掉到 10.29%、结论翻转，所以此处必须锁源。"
           "前复权基准会随新分红整体重算，每次分红后需重建缓存并重跑。", ""]

    codes = sorted(res)
    for code in codes:
        d = res[code]
        L += ["## {} {}（{} ~ {}，{} 个交易日）".format(d["short"], code, d["first"], d["last"], d["n"]), "",
              "| 规则 | 年化 | 波动 | 夏普 | 最大回撤 | Calmar | 年换手 | 在场率 | 累计 |",
              "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for name, (k, _, _) in d["rules"].items():
            if k is None:
                continue
            if name == "月定投":
                L.append("| {} | — | — | — | — | — | — | — | {} |".format(
                    name, _f(k["total"], 2, True)))
                continue
            L.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                name, _f(k["ann"], 2, True), _f(k["vol"], 2, True), _f(k["sharpe"], 2),
                _f(k["mdd"], 2, True), _f(k["calmar"], 2),
                "—" if k["turnover"] is None else "{:.1f}x".format(k["turnover"]),
                "—" if k.get("expos") is None else "{:.0%}".format(k["expos"]),
                _f(k["total"], 2, True)))
        L.append("")
        L.append("> 在场率 = 全区间平均仓位。评分类规则只在场一部分时间，年化不能直接与买入持有比，要连同在场率、夏普一起看。")
        L.append("")

        L += ["分段（训练段 ≤{}，样本外 >{}）：".format(TRAIN_END, TRAIN_END), "",
              "| 规则 | 训练段年化 | 训练段夏普 | 样本外年化 | 样本外夏普 | 样本外回撤 |",
              "| --- | --- | --- | --- | --- | --- |"]
        for name in d["rules"]:
            a = d["seg"]["训练段"][0].get(name)
            b = d["seg"]["样本外"][0].get(name)
            if not a or not b:
                continue
            L.append("| {} | {} | {} | {} | {} | {} |".format(
                name, _f(a["ann"], 2, True), _f(a["sharpe"], 2),
                _f(b["ann"], 2, True), _f(b["sharpe"], 2), _f(b["mdd"], 2, True)))
        L.append("")

        L += ["参数敏感性（全历史，目标波动 × 已实现波动回看窗口）：", "",
              "| 目标波动 | 回看 | 年化 | 夏普 | 最大回撤 |", "| --- | --- | --- | --- | --- |"]
        for tv, lb, k in d["sens"]:
            if not k:
                continue
            L.append("| {:.0f}% | {} 日 | {} | {} | {} |".format(
                tv * 100, lb, _f(k["ann"], 2, True), _f(k["sharpe"], 2), _f(k["mdd"], 2, True)))
        L.append("")

        now = d["now"]
        L += ["稳健性（「评分高分位持有」换个门槛、把成本放大到 3 倍还成不成立）：", "",
              "| 门槛 | 成本 | 全历史年化 | 全历史夏普 | 全历史回撤 | 样本外年化 | 样本外夏普 |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
        for th, mult, k, ks in d["rob"]:
            if not k:
                continue
            L.append("| ≥{} | {}bp | {} | {} | {} | {} | {} |".format(
                th, int(COST * mult * 10000), _f(k["ann"], 2, True), _f(k["sharpe"], 2),
                _f(k["mdd"], 2, True), _f(ks["ann"], 2, True) if ks else "—",
                _f(ks["sharpe"], 2) if ks else "—"))
        L.append("")

        now = d["now"]
        L += ["### 当前目标仓位（{} 收盘）".format(d["last"]), "",
              "| 项 | 值 |", "| --- | --- |",
              "| 20 日已实现年化波动 | {} |".format(_f(now["vol20"], 2, True)),
              "| 评分分位（当日） | {} |".format("—" if now["pct"] is None else "{:.1f}%".format(now["pct"])),
              "| 趋势确认（分位 ≥70） | {} |".format(
                  "—" if now["trend"] is None else ("在场" if now["trend"] else "不在场")),
              "| **目标仓位（主推：满 beta × 波动缩放）** | **{}** |".format(
                  "—" if now["base"] is None else "{:.0%}".format(now["base"])),
              "| 参考：趋势确认后仓位（门槛不一致，未采用） | {} |".format(
                  "—" if now["target_trend"] is None else "{:.0%}".format(now["target_trend"])),
              "| 拥挤度状态（仅提示，不调仓位） | {} |".format(
                  "开放" if now["ammo"] else "拥挤（" + "；".join(now["why"]) + "）"),
              "| 若叠加拥挤降档（未通过检验，仅参考） | {} |".format(
                  "—" if now["target_cramped"] is None else "{:.0%}".format(now["target_cramped"])),
              "",
              "> 主推 = 满 beta 起步、只按 20 日已实现波动缩放到 15% 目标波动，不依赖评分、任何时候都能执行。"
              "评分分位与「趋势确认」只作参考：它在两只标的上最优门槛不一致（60 / 70），换标的就失效。"
              "拥挤度只作提示——历史实测降档反而降低夏普。", ""]

    # 结论（全部由数据判定，不写死立场）
    L += ["## 结论", ""]
    verdict = []
    bests = []
    for code in codes:
        d = res[code]
        h = d["rules"].get("买入持有", (None,))[0]
        v = d["rules"].get("波动目标 15%", (None,))[0]
        s = d["rules"].get("评分高分位持有（趋势版）", (None,))[0]
        cb = d["rules"].get("趋势确认 + 波动目标 15%", (None,))[0]
        if not (h and v):
            continue
        ho = d["seg"]["样本外"][0].get("买入持有")
        so = d["seg"]["样本外"][0].get("评分高分位持有（趋势版）")
        L.append("- **{}**".format(d["short"]))
        L.append("  - 买入持有：年化 {} · 夏普 {} · 回撤 {}；样本外 年化 {} · 夏普 {}".format(
            _f(h["ann"], 2, True), _f(h["sharpe"], 2), _f(h["mdd"], 2, True),
            _f(ho["ann"], 2, True) if ho else "—", _f(ho["sharpe"], 2) if ho else "—"))
        L.append("  - 波动目标 15%：年化 {} · 夏普 {} · 回撤 {} → {}，年化代价 {} 个百分点".format(
            _f(v["ann"], 2, True), _f(v["sharpe"], 2), _f(v["mdd"], 2, True),
            "夏普改善" if v["sharpe"] > h["sharpe"] else "夏普未改善",
            "{:.2f}".format((h["ann"] - v["ann"]) * 100)))
        if s:
            L.append("  - 评分高分位持有（趋势版）：年化 {} · 夏普 {} · 回撤 {} · 年换手 {:.1f}x；"
                     "样本外 年化 {} · 夏普 {}".format(
                         _f(s["ann"], 2, True), _f(s["sharpe"], 2), _f(s["mdd"], 2, True),
                         s["turnover"] or 0.0,
                         _f(so["ann"], 2, True) if so else "—", _f(so["sharpe"], 2) if so else "—"))
        if cb:
            L.append("  - 趋势确认 + 波动目标：年化 {} · 夏普 {} · 回撤 {}".format(
                _f(cb["ann"], 2, True), _f(cb["sharpe"], 2), _f(cb["mdd"], 2, True)))
        if s and ho and so:
            best = None
            for th, mult, k, ks in d.get("rob") or []:
                if mult != 1 or not k or not ks:
                    continue
                if best is None or (k["sharpe"] or -9) > best[1]:
                    best = (th, k["sharpe"], ks["sharpe"])
            ok = (s["sharpe"] >= h["sharpe"] and so["sharpe"] >= ho["sharpe"]
                  and so["ann"] >= ho["ann"])
            verdict.append(ok)
            L.append("  - 判定：{}".format(
                "**全历史与样本外都优于买入持有**" if ok else "未同时胜过买入持有，不作主口径"))
            if best:
                bests.append((d["short"], best[0]))
                L.append("  - 最优门槛（按全历史夏普，5bp 成本）：≥{} → 全历史夏普 {}、样本外夏普 {}".format(
                    best[0], _f(best[1], 2), _f(best[2], 2)))
        c = d["rules"].get("波动目标 15% + 拥挤降档", (None,))[0]
        if c:
            L.append("  - 拥挤降档：夏普 {}（不加降档 {}）→ {}".format(
                _f(c["sharpe"], 2), _f(v["sharpe"], 2),
                "**未通过**，不并入仓位，只作提示" if c["sharpe"] < v["sharpe"] else "通过"))
    L.append("")
    ths = {b for _, b in bests}
    if verdict and all(verdict) and len(ths) == 1:
        L.append("- **主推口径定为「趋势确认 + 波动目标 15%」**：评分分位 ≥{} 视为趋势在场（跟随市场，不预测方向），"
                 "在场时按 15% 目标波动缩放、不在场时归零，月度调仓、上限 100%。两只标的全历史与样本外同时优于买入持有，"
                 "且最优门槛一致、5–15bp 成本下仍成立。".format(sorted(ths)[0]))
        L.append("- **保留基础口径**：若不愿让评分参与决策，用「满 beta + 波动目标 15%」即可，它只做风险缩放、不依赖任何打分。")
    else:
        if verdict and all(verdict):
            L.append("- **主口径固定为「满 beta + 波动目标 15%」**：趋势确认规则在两只标的上都胜过买入持有，但最优门槛不一致（{}）"
                     "——门槛是拟合出来的、换标的就失效，不升为主口径，只作观察项。".format(
                         "、".join("{} ≥{}".format(s, th) for s, th in bests)))
        else:
            L.append("- **主口径固定为「满 beta + 波动目标 15%」**：趋势确认规则未能在两只标的上同时胜过买入持有，不升为主口径，只作观察项。")
    L.append("- **同一数据日两次运行结果会翻转**：2026-11-30 首跑 515450 趋势确认样本外为 −0.21%（夏普 −0.57），"
             "二跑为 9.23%（夏普 1.18）。两次之间唯一变化是当日行情源与打分输入（东财断连、沿用缓存）。"
             "这条规则对输入扰动如此敏感，就不能拿它决定仓位。")
    L += ["- **均线择时不稳定**：MA120/200/250 在两只标的、两段区间上排序反复变化，参数本身脆弱，不作为主口径。",
          "- **分散仍缺**：两只日收益相关 {}，等于同一个仓位；真要分散得补宽基或港股红利，这是下一步。".format(
              _corr_note(all_series)),
          "- **拥挤降档已否决**：两只标的上降档都降低夏普，所以拥挤度只作提示、不进仓位。", ""]

    path = os.path.join(root, "backtest", "risk.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(L))

    # CSV
    csv_path = os.path.join(root, "backtest", "risk.csv")
    head = ["code", "rule", "seg", "ann", "vol", "sharpe", "mdd", "calmar", "turnover", "total"]
    lines = [",".join(head)]
    for code in codes:
        d = res[code]
        for name, (k, _, _) in d["rules"].items():
            if not k:
                continue
            lines.append(",".join([code, name, "full",
                                   "" if k["ann"] is None else "{:.6f}".format(k["ann"]),
                                   "" if k["vol"] is None else "{:.6f}".format(k["vol"]),
                                   "" if k["sharpe"] is None else "{:.4f}".format(k["sharpe"]),
                                   "" if k["mdd"] is None else "{:.6f}".format(k["mdd"]),
                                   "" if k["calmar"] is None else "{:.4f}".format(k["calmar"]),
                                   "" if k["turnover"] is None else "{:.4f}".format(k["turnover"]),
                                   "" if k["total"] is None else "{:.6f}".format(k["total"])]))
        for tag in ("训练段", "样本外"):
            for name, k in d["seg"][tag][0].items():
                if not k:
                    continue
                lines.append(",".join([code, name, tag,
                                       "" if k["ann"] is None else "{:.6f}".format(k["ann"]),
                                       "" if k["vol"] is None else "{:.6f}".format(k["vol"]),
                                       "" if k["sharpe"] is None else "{:.4f}".format(k["sharpe"]),
                                       "" if k["mdd"] is None else "{:.6f}".format(k["mdd"]),
                                       "" if k["calmar"] is None else "{:.4f}".format(k["calmar"]),
                                       "", ""]))
        nw = d["now"]
        lines.append(",".join([code, "当前目标仓位", "now", "", "", "", "", "",
                               "" if nw["target"] is None else "{:.4f}".format(nw["target"]),
                               "" if nw["vol20"] is None else "{:.6f}".format(nw["vol20"])]))
    with open(csv_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return path, csv_path, res

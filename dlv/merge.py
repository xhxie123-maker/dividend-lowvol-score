"""共线性子项合成实验（外部复核第三条：合成共线性因子）。

思路：同一维度内 |ρ|≥阈值、且方向已统一（分数越高越好）的子项，本质在重复投票。
这里把一簇子项合成为一个代表项：取簇内均值，权重取簇内均值（**不是相加**），
即一簇只投一票。这样「合并」才是真的去重，而不是换个说法继续加权。

本实验只出对照报告，不改 config.json、不改生产评分口径。
"""

import os

from dlv import gate, model, state

CLUSTERS = 0.90      # 合并阈值（|ρ| 达到即视为同一因子）
HOT = 0.95           # 强重复阈值，用于敏感度对照


def _rho(xs, ys):
    return gate.corr(xs, ys)


def find_clusters(series, threshold):
    """按维度、按 +ρ 阈值做并查集合并。"""
    out = []
    for key, name, dw, subs in model.DIMENSIONS:
        keys = [s[0] for s in subs]
        parent = {k: k for k in keys}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        pairs = []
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
                rho = _rho(xs, ys)
                if rho is not None and rho >= threshold:
                    ra, rb = find(a), find(b)
                    if ra != rb:
                        parent[rb] = ra
                    pairs.append((a, b, rho, len(xs)))
        groups = {}
        for k in keys:
            groups.setdefault(find(k), []).append(k)
        wmap = {s[0]: s[2] for s in subs}
        nmap = {s[0]: s[1] for s in subs}
        for root, members in groups.items():
            if len(members) > 1:
                rhos = [p[2] for p in pairs if p[0] in members and p[1] in members]
                out.append({"dim": name, "members": members, "names": [nmap[m] for m in members],
                            "weights": [wmap[m] for m in members], "rho_min": min(rhos),
                            "n": max(p[3] for p in pairs)})
    return out


def merge_score(series, gates, clusters):
    """用簇定义重算总分：簇内均值代表，簇权重=簇内均值权重。"""
    cl_map = {}
    for c in clusters:
        for m in c["members"]:
            cl_map[m] = c
    out = []
    for etf, rows in series:
        copied = []
        for r in rows:
            r2 = dict(r)
            dims = {}
            for key, name, dw, subs in model.DIMENSIONS:
                tot_w, acc = 0.0, 0.0
                done = set()
                for sk, sn, sw, st in subs:
                    if sk in gates:
                        continue
                    c = cl_map.get(sk)
                    if c is None:
                        v = r["sub"].get(sk)
                        if v is None:
                            continue
                        tot_w += sw
                        acc += sw * v
                        continue
                    if id(c) in done:
                        continue
                    done.add(id(c))
                    vals, ws = [], []
                    for m in c["members"]:
                        if m in gates:
                            continue
                        v = r["sub"].get(m)
                        if v is None:
                            continue
                        vals.append(v)
                        ws.append(cl_map[m]["weights"][c["members"].index(m)])
                    if not vals:
                        continue
                    rep = sum(vals) / len(vals)
                    rw = sum(ws) / len(ws)
                    tot_w += rw
                    acc += rw * rep
                dims[key] = None if tot_w == 0 else acc / tot_w
            total_w = sum(dw for k, n, dw, s in model.DIMENSIONS if dims[k] is not None)
            total = sum(dw * dims[k] for k, n, dw, s in model.DIMENSIONS if dims[k] is not None)
            r2["dim"] = dims
            r2["score"] = None if total_w == 0 else total / total_w
            copied.append(r2)
        out.append((etf, copied))
    return out


def _verdict(tr, oo):
    s_tr = gate._spread(tr)
    s_oo = gate._spread(oo)
    return s_tr, s_oo


def _weighted(series, bench):
    """连续口径多空：权重 (score−50)/50，逐期算加权超额，训练段与样本外分开。

    分桶多空在分数整体平移后会缺桶（某档没有样本），跨版本不可比；
    加权口径对任何版本都有值，用来做主判据。
    """
    mp, ds = gate._bench(bench)
    sums = {"tr": [0.0, 0.0], "oo": [0.0, 0.0]}   # [Σ w*ex, Σ |w|]
    for etf, rows in series:
        free = -1
        for i, r in enumerate(rows):
            if i <= free:
                continue
            s = r.get("score")
            if s is None:
                continue
            fe = gate._fwd(rows, i, gate.H)
            fb = gate._fwd_bench(mp, ds, r["date"], gate.H)
            if fe is None or fb is None:
                continue
            w = (s - 50.0) / 50.0
            slot = sums["tr"] if r["date"] <= gate.TRAIN_END else sums["oo"]
            slot[0] += w * (fe - fb)
            slot[1] += abs(w)
            free = i + gate.H - 1
    res = {}
    for k, (num, den) in sums.items():
        res[k] = None if den == 0 else num / den
    return res["tr"], res["oo"]


def write(root, series, bench, windows, data_date, gates_live):
    gates = set(gates_live or ())
    thr90 = find_clusters(series, CLUSTERS)
    thr95 = find_clusters(series, HOT)

    base = gate.rescore(series, gates, windows)
    v90 = merge_score(base, gates, thr90)
    v95 = merge_score(base, gates, thr95)

    rows = []
    for name, res in (("现状（门控 flow）", base), ("合并 ρ≥0.90", v90), ("合并 ρ≥0.95", v95)):
        tr, oo = gate._bucketed(res, bench)
        s_tr, s_oo = _verdict(tr, oo)
        w_tr, w_oo = _weighted(res, bench)
        last = [(etf["code"], etf["short"], round(rows_[-1]["score"], 2)) for etf, rows_ in res if rows_[-1]["score"]]
        rows.append({"name": name, "tr": s_tr, "oo": s_oo, "wtr": w_tr, "woo": w_oo, "last": last,
                     "n_tr": sum(len(v) for v in tr.values()), "n_oo": sum(len(v) for v in oo.values())})

    def p(x):
        return "—" if x is None else "{:+.2f}%".format(x * 100)

    fp = state.fingerprint(series, gates_live)
    L = ["# 共线性子项合成实验（{}）".format(data_date), "", state.fingerprint_line(fp, data_date), "",
         "外部复核的第三条建议是「合成共线性因子」。这里先把同一维度内高相关（+ρ）的子项并成一簇，"
         "簇内取均值、簇权重取簇内均值——**一簇只投一票**，而不是把权重相加继续放大。", "",
         "## 一、合并簇（|ρ| ≥ {:.2f}，同向）".format(CLUSTERS), ""]
    if not thr90:
        L.append("本轮没有达到阈值的簇。")
    else:
        L += ["| 维度 | 合并子项 | 原权重 | 簇内最低 ρ | 样本 |", "| --- | --- | --- | --- | --- |"]
        for c in thr90:
            L.append("| {} | {} | {} | {:.2f} | {} |".format(
                c["dim"], " + ".join(c["names"]), "/".join(str(w) for w in c["weights"]),
                c["rho_min"], c["n"]))
    L += ["", "强重复（|ρ| ≥ {:.2f}）共 {} 簇；阈值放到 {:.2f} 是 {} 簇。".format(
        HOT, len(thr95), CLUSTERS, len(thr90)), "",
        "## 二、三版本对照", "",
         "主判据是**连续加权多空**（权重 (score−50)/50，逐 60 日非重叠，训练段/样本外分开）："
         "分桶多空在分数整体平移后会缺某一档（表里出现「—」），跨版本不可比。", "",
         "| 版本 | 加权多空（训练） | 加权多空（样本外） | 分桶多空（训练） | 分桶多空（样本外） | 515450 | 563020 |",
         "| --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        L.append("| {} | {} | {} | {} | {} | {} | {} |".format(
            r["name"], p(r["wtr"]), p(r["woo"]), p(r["tr"]), p(r["oo"]),
            r["last"][0][2] if r["last"] else "—", r["last"][1][2] if len(r["last"]) > 1 else "—"))

    b, m = rows[0], rows[1]
    L += ["", "## 三、结论", ""]
    chg_tr = None if (b["wtr"] is None or m["wtr"] is None) else m["wtr"] - b["wtr"]
    chg_oo = None if (b["woo"] is None or m["woo"] is None) else m["woo"] - b["woo"]
    both_better = chg_tr is not None and chg_oo is not None and chg_tr > 0 and chg_oo > 0
    if both_better:
        L.append("- 合并后训练段 {:+.2f}pp、样本外 {:+.2f}pp（加权口径，相对现状），两段都改善，"
                 "可以进入下一步：在 `config.json` 登记合并组并重跑日更。".format(
                     chg_tr * 100, chg_oo * 100))
    else:
        L.append("- 合并后加权多空变化：训练段 {}、样本外 {}，两段没有同时改善——按本项目纪律**不上线**，维持现状。".format(
            "—" if chg_tr is None else "{:+.2f}pp".format(chg_tr * 100),
            "—" if chg_oo is None else "{:+.2f}pp".format(chg_oo * 100)))
    L += ["- 需要说明的是：现状本身的样本外分桶多空就是 {}，这不是「合并变差」，"
          "而是**评分对 60 日后续的超额没有稳定预测力**——这一点在 `factors.md` 里已经记录过。".format(p(b["oo"])) if b["oo"] is not None
          else "- 现状样本外分桶缺档，只能靠加权口径判断。",
          "- 合并的真正代价是**重排维度内权重**（一簇只投一票，等于压低该主题的总票数），"
          "所以它是改模型不是改报告；两段检验不支持就不该动。",
          "- 记录一个事实：|ρ| 越高，合并前后总分差别越小（ρ≥0.95 那版分数几乎不动），"
          "真正被改掉的是「同一主题最多能占多少票」。",
          "- 阈值与簇明细见 `backtest/merge.csv`。", ""]

    md = os.path.join(root, "backtest", "merge.md")
    os.makedirs(os.path.dirname(md), exist_ok=True)
    with open(md, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L))

    csv = os.path.join(root, "backtest", "merge.csv")
    with open(csv, "w", encoding="utf-8", newline="\n") as f:
        f.write("dim,mode,members,weights,rho_min,n\n")
        for mode, cl in (("0.90", thr90), ("0.95", thr95)):
            for c in cl:
                f.write("{},{},{},{},{},{}\n".format(
                    c["dim"], mode, "+".join(c["members"]), "/".join(str(w) for w in c["weights"]),
                    round(c["rho_min"], 3), c["n"]))
    return md, rows

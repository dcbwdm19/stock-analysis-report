#!/usr/bin/env python3
"""基金“4433”筛选（AkShare 开放基金排行）。输出 fund_screen.json。
口径：近1年、近2年、近3年业绩排名在同类前1/4；近6个月、近3个月在同类前1/3。
数据源没有“近5年”，所以本脚本是缺近5年的版本。排名是在同一“基金类型”内、同一产品的A/C份额只算一次后计算。
仅是历史业绩筛选，不构成投资建议。"""
import json, time, datetime
import pandas as pd
import akshare as ak

PERIODS = [("近3月", 1/3), ("近6月", 1/3), ("近1年", 0.25), ("近2年", 0.25), ("近3年", 0.25)]
MIN_N = 30          # 同类基金少于这个数量就不评估
TOP = 30            # 页面展示通过筛选的前多少只

def retry(label, fn, tries=3):
    err = None
    for _ in range(tries):
        try:
            return fn()
        except Exception as e:
            err = e
            time.sleep(3)
    raise RuntimeError(f"{label} 失败: {str(err)[:120]}")

def my_codes():
    try:
        lines = open("funds.txt", encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        return []
    return [l.split("#")[0].strip() for l in lines if l.split("#")[0].strip()]

rank = retry("开放基金排行", lambda: ak.fund_open_fund_rank_em(symbol="全部"))
names = retry("基金类型表", lambda: ak.fund_name_em())
print("排行表基金数:", len(rank))

for p, _ in PERIODS:
    rank[p] = pd.to_numeric(rank[p], errors="coerce")
tmap = dict(zip(names["基金代码"], names["基金类型"]))
rank["类型"] = rank["基金代码"].map(tmap).fillna("未知")
rank = rank[~rank["类型"].str.contains("货币|理财", na=False)]
rank["_base"] = rank["基金简称"].str.replace(r"[A-Z]$", "", regex=True)

# 同一产品的多个份额只保留一个（简称排序靠前的，通常是A份额）
pop = rank.sort_values("基金简称").drop_duplicates(subset=["类型", "_base"]).copy()
cnt = {}
for p, _ in PERIODS:
    g = pop.groupby("类型")[p]
    cnt[p] = g.transform("count")
    pop[p + "_pct"] = g.rank(ascending=False, method="min") / cnt[p]
    pop.loc[cnt[p] < MIN_N, p + "_pct"] = float("nan")

okcols = [p + "_pct" for p, _ in PERIODS]
pop["_eval"] = pop[okcols].notna().all(axis=1)
pop["_pass"] = pop["_eval"]
for p, th in PERIODS:
    pop["_pass"] &= pop[p + "_pct"] <= th + 1e-9
pop["_score"] = pop[okcols].mean(axis=1)

def num(x, nd=2):
    return None if x is None or x != x else round(float(x), nd)

def row_info(r):
    return {"code": r["基金代码"], "name": r["基金简称"], "type": r["类型"],
            "ret": {p: num(r[p]) for p, _ in PERIODS},
            "pct": {p: num(r[p + "_pct"] * 100, 1) for p, _ in PERIODS}}

passed = pop[pop["_pass"]].sort_values("_score").head(TOP)
out = {"date": str(rank["日期"].max()), "rule": "近1/2/3年前1/4，近3/6月前1/3（数据源无近5年）",
       "evaluated": int(pop["_eval"].sum()), "passed_total": int(pop["_pass"].sum()),
       "passed": [row_info(r) for _, r in passed.iterrows()], "mine": []}

# 我的基金：不做份额去重，用同类（去重后）人群计算名次
for c in my_codes():
    m = rank[rank["基金代码"] == c]
    if m.empty:
        out["mine"].append({"code": c, "name": c, "note": "排行表里没有这只基金（可能是新基金或不在开放式排行范围）"})
        continue
    r = m.iloc[0]
    cat = pop[pop["类型"] == r["类型"]]
    info = {"code": c, "name": r["基金简称"], "type": r["类型"], "ret": {}, "pct": {}, "ok": {}}
    allok = True
    for p, th in PERIODS:
        v = r[p]
        info["ret"][p] = num(v)
        n = int(cat[p].notna().sum())
        if v != v or n < MIN_N:
            info["pct"][p] = None; info["ok"][p] = None; allok = False
        else:
            pc = ((cat[p] > v).sum() + 1) / n
            info["pct"][p] = round(float(pc) * 100, 1)
            info["ok"][p] = bool(pc <= th + 1e-9)
    if not allok:
        info["note"] = "成立时间不足或同类样本太少，无法完整评估"
        info["pass"] = None
    else:
        info["pass"] = all(info["ok"].values())
    out["mine"].append(info)

with open("fund_screen.json", "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=2)
print(f"已生成 fund_screen.json：评估 {out['evaluated']} 只，通过 {out['passed_total']} 只，我的基金 {len(out['mine'])} 只")

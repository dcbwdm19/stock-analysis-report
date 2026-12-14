#!/usr/bin/env python3
"""“4433”基金筛选的历史回测（AkShare 累计收益率数据）。
每个季度末，用当时已知的业绩给同类基金排名、按4433规则选基，再看之后3/6/12个月的实际表现，
和同类全部基金的平均表现比较。输出 backtest_4433.md / backtest_4433.json。
重要局限：基金列表只含现在还存在的基金（幸存者偏差）；季度调仓+6/12个月窗口互相重叠，独立样本很少；
结果强烈依赖所选年份的市场环境。仅供研究，不构成投资建议。"""
import os, re, sys, json, time, random, datetime
import numpy as np
import pandas as pd
import akshare as ak
from concurrent.futures import ThreadPoolExecutor, as_completed

TYPES = [t.strip() for t in (os.environ.get("FUND_TYPES") or "混合型-偏股,股票型").split(",") if t.strip()]
MAX_FUNDS = int(os.environ.get("MAX_FUNDS") or 600)
WORKERS = int(os.environ.get("WORKERS") or 4)
START = os.environ.get("START") or "2019-12-31"
CACHE = os.environ.get("CACHE_DIR") or "nav_cache"
REQ_SLEEP = float(os.environ.get("REQ_SLEEP") or 0.2)
MIN_N = 30      # 排名人群至少多少只
MIN_SEL = 3     # 当期选出的基金少于这个数就跳过该期
os.makedirs(CACHE, exist_ok=True)
DIAG = {"done": False}

def fetch(code):
    path = os.path.join(CACHE, f"{code}.csv")
    if os.path.exists(path):
        return pd.read_csv(path, index_col=0, parse_dates=True)["v"]
    err = None
    for i in range(3):
        try:
            # 单位净值走势来自 pingzhongdata，是完整的日度历史；用日增长率连乘得到含分红的收益指数
            df = ak.fund_open_fund_info_em(symbol=code, indicator="单位净值走势", period="成立来")
            g = pd.to_numeric(df["日增长率"], errors="coerce")
            if g.isna().mean() > 0.2:
                v = pd.to_numeric(df["单位净值"], errors="coerce")
            else:
                v = (1 + g.fillna(0) / 100).cumprod()
            s = pd.Series(v.values, index=pd.to_datetime(df["净值日期"]))
            s = s[~s.index.duplicated()].sort_index().dropna()
            s = s[s > 0]
            time.sleep(REQ_SLEEP)
            if not DIAG["done"]:
                DIAG["done"] = True
                gaps = s.index.to_series().diff().dt.days.dropna()
                print(f"  [诊断] {code}: {len(s)} 个点，{s.index[0].date()} 至 {s.index[-1].date()}，中位间隔 {gaps.median()} 天")
            if len(s) > 250:
                s.to_csv(path, header=["v"])
                return s
            return None
        except Exception as e:
            err = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(str(err)[:100])

def load_type(names, ftype):
    sub = names[names["基金类型"] == ftype].copy()
    sub["_b"] = sub["基金简称"].str.replace(r"[A-Z]$", "", regex=True)
    sub = sub.sort_values("基金简称").drop_duplicates("_b")
    codes = sorted(sub["基金代码"])
    if len(codes) > MAX_FUNDS:
        codes = sorted(random.Random(42).sample(codes, MAX_FUNDS))
    print(f"[{ftype}] 去重后 {len(sub)} 只，本次抽样 {len(codes)} 只")
    series, tried, fails = {}, 0, 0
    with ThreadPoolExecutor(WORKERS) as ex:
        futs = {ex.submit(fetch, c): c for c in codes}
        for fu in as_completed(futs):
            tried += 1
            try:
                s = fu.result()
            except Exception:
                fails += 1; s = None
            if s is not None:
                series[futs[fu]] = s
            if tried >= 60 and fails / tried > 0.5:
                ex.shutdown(wait=False, cancel_futures=True)
                sys.exit(f"[错误] {ftype}：前 {tried} 只里失败了 {fails} 只，数据接口可能被限流，已中止。")
            if tried % 100 == 0:
                print(f"  进度 {tried}/{len(codes)}，失败 {fails}")
    print(f"[{ftype}] 取到有效净值 {len(series)} 只（失败 {fails}，历史不足 {len(codes)-len(series)-fails}）")
    if not series:
        print(f"[{ftype}] 没有取到任何有效数据，跳过。")
        return None
    V = pd.DataFrame(series).sort_index()
    cal = pd.date_range(V.index.min(), V.index.max(), freq="D")
    return V.reindex(cal).ffill(limit=10)

def month_ends(start, end):
    t, out = pd.Timestamp(start), []
    while t <= end:
        out.append(t)
        t = t + pd.offsets.MonthEnd(3)
    return out

HORIZONS = [3, 6, 12]
TRAIL = {"3m": 3, "6m": 6, "1y": 12, "2y": 24, "3y": 36, "5y": 60}

def backtest_type(V):
    rows, lo, hi = [], V.index[0], V.index[-1]
    dates = month_ends(START, hi - pd.DateOffset(months=3))
    at = lambda d: V.loc[d] if lo <= d <= hi else None
    for t in dates:
        now = at(t)
        if now is None:
            continue
        r, pct = {}, {}
        ok = True
        for k, m in TRAIL.items():
            p0 = at(t - pd.DateOffset(months=m))
            if p0 is None:
                if k == "5y":
                    r[k] = pd.Series(np.nan, index=V.columns)
                    pct[k] = r[k]; continue
                ok = False; break
            r[k] = now / p0 - 1
            n = r[k].notna().sum()
            pct[k] = r[k].rank(ascending=False, method="min") / n if n >= MIN_N else r[k] * np.nan
        if not ok:
            continue
        passes = {
            "A_5周期": (pct["3m"] <= 1/3) & (pct["6m"] <= 1/3) & (pct["1y"] <= .25) & (pct["2y"] <= .25) & (pct["3y"] <= .25),
            "C_仅近1年前1/4": pct["1y"] <= .25,
        }
        passes["B_完整含5年"] = passes["A_5周期"] & (pct["5y"] <= .25)
        universe = r["1y"].notna()
        for h in HORIZONS:
            t1 = t + pd.DateOffset(months=h)
            if t1 > hi:
                continue
            fwd = (at(t1) / now - 1)[universe].dropna()
            if len(fwd) < MIN_N:
                continue
            for name, flag in passes.items():
                sel = fwd[flag.reindex(fwd.index).fillna(False).values]
                if len(sel) < MIN_SEL:
                    continue
                rows.append({"date": t.date().isoformat(), "year": t.year, "strat": name, "h": h, "n_sel": len(sel),
                             "n_univ": len(fwd), "sel_mean": sel.mean() * 100, "peer_mean": fwd.mean() * 100,
                             "peer_median": fwd.median() * 100, "hit": float((sel > fwd.median()).mean())})
    return pd.DataFrame(rows)

def summarize(df):
    out = []
    for (strat, h), g in df.groupby(["strat", "h"]):
        ex = g["sel_mean"] - g["peer_mean"]
        out.append({"strat": strat, "h": h, "dates": len(g), "avg_selected": round(g["n_sel"].mean(), 1),
                    "sel_mean": round(g["sel_mean"].mean(), 2), "peer_mean": round(g["peer_mean"].mean(), 2),
                    "excess": round(ex.mean(), 2), "pos_dates": round(float((ex > 0).mean()) * 100, 0),
                    "hit": round(g["hit"].mean() * 100, 0)})
    return pd.DataFrame(out)

if __name__ == "__main__":
    names = ak.fund_name_em()
    print("AkShare 版本:", ak.__version__, "｜类型:", TYPES, "｜每类上限:", MAX_FUNDS)
    results, md = {}, []
    for ftype in TYPES:
        V = load_type(names, ftype)
        if V is None:
            continue
        df = backtest_type(V)
        if df.empty:
            print(f"[{ftype}] 没有足够的数据做回测"); continue
        sm = summarize(df)
        by_year = (df[(df.strat == "A_5周期") & (df.h == 6)].assign(ex=lambda d: d.sel_mean - d.peer_mean)
                   .groupby("year")["ex"].agg(["mean", "count"]).round(2))
        results[ftype] = {"summary": sm.to_dict("records"),
                          "A_6m_excess_by_year": {str(y): {"excess": float(r["mean"]), "dates": int(r["count"])} for y, r in by_year.iterrows()},
                          "range": [V.index[0].date().isoformat(), V.index[-1].date().isoformat()], "funds": int(V.shape[1])}
        md.append(f"## {ftype}（{V.shape[1]} 只基金，数据 {results[ftype]['range'][0]} 至 {results[ftype]['range'][1]}）\n")
        md.append("收益单位：%。“超额”= 选中基金的平均后续收益 − 同类全部基金的平均后续收益，按各调仓日再取平均。\n")
        md.append("| 策略 | 持有 | 期数 | 平均选出 | 选中均值 | 同类均值 | 超额 | 超额为正的期数占比 | 跑赢同类中位数的占比 |")
        md.append("|---|---|---|---|---|---|---|---|---|")
        for _, r in sm.iterrows():
            md.append(f"| {r.strat} | {r.h}个月 | {r.dates} | {r.avg_selected} | {r.sel_mean} | {r.peer_mean} | {r.excess:+} | {int(r.pos_dates)}% | {int(r.hit)}% |")
        md.append("\nA策略持有6个月的超额，按调仓年份：" + "；".join(f"{y}年 {v['excess']:+}（{v['dates']}期）" for y, v in results[ftype]["A_6m_excess_by_year"].items()) + "\n")
    if not results:
        open("backtest_4433.md", "w", encoding="utf-8").write("# 4433 规则历史回测\n\n本次没有产出结果：数据不足或取数失败，详见运行日志。\n")
        sys.exit("[错误] 没有任何基金类型产出回测结果，请看上面的日志。")
    caveat = """## 怎么读这份结果（必读）
- **幸存者偏差**：基金列表只包含现在还存在的基金，已清盘、合并的差基金不在里面，所有基金的收益都会被高估；选中基金和同类都受影响，但程度不一定相同。
- **样本很少**：季度调仓，6个月、12个月的持有窗口互相重叠，真正独立的观察只有几个，不能当作统计上显著的证据。3个月持有是不重叠的，但期数也只有二十来期。
- **和市场环境强相关**：这几年A股经历了大涨和长期下跌，结论可能只适用于这个阶段。看“按年份”那一行，如果某些年份为正、某些年份为负，说明规则的效果不稳定。
- **简化处理**：同类用“基金类型”划分，A/C份额只保留一个；没有计入申赎费用、没有考虑选中基金的规模和限购；排名用的是同样的抽样人群，不是全市场。
- 超额接近0，或者各年份正负不一，都应该理解为“这个规则没有表现出稳定的预测能力”，而不是“出错了”。
- 以上只是历史统计，不构成投资建议。
"""
    md.append(caveat)
    text = "# 4433 规则历史回测\n\n" + "\n".join(md)
    open("backtest_4433.md", "w", encoding="utf-8").write(text)
    json.dump(results, open("backtest_4433.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(text)

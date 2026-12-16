#!/usr/bin/env python3
"""A股收盘数据抓取（AkShare，带备用数据源）。收盘后（15:30 以后）运行，生成 close_data.json，
再到「A股收盘复盘」页面点“导入今日数据”。
用法: pip install -U akshare && python fetch_close.py"""
import json, time, datetime, os, sys, urllib.request, urllib.parse
from zoneinfo import ZoneInfo
import akshare as ak

print("AkShare 版本:", ak.__version__)
def expected_cn_date(now=None):
    """北京时间 15:30 以后算当天收盘，之前算上一个工作日；用它代替运行机器（UTC）的日期。"""
    bj = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(ZoneInfo("Asia/Shanghai"))
    d = bj.date()
    if bj.time() < datetime.time(15, 30):
        d -= datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d

def quiet_delay(now=None):
    """安静时段（多伦多 22:00-07:00）：让 ntfy 在早上 07:00 再送达，返回 Unix 时间戳；非安静时段返回 None。"""
    tz = ZoneInfo(os.environ.get("QUIET_TZ") or "America/Toronto")
    n = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(tz)
    if 7 <= n.hour < 22:
        return None
    target = n.replace(hour=7, minute=0, second=0, microsecond=0)
    if n.hour >= 22:
        target += datetime.timedelta(days=1)
    return int(target.timestamp())

today = expected_cn_date()   # 最近一个已收盘的A股工作日（北京时间）
_n = datetime.datetime.now(datetime.timezone.utc)
print(f"运行时间 UTC {_n:%Y-%m-%d %H:%M}｜多伦多 {_n.astimezone(ZoneInfo('America/Toronto')):%Y-%m-%d %H:%M}｜应取的最近已收盘交易日 {today}")
ymd = today.strftime("%Y%m%d")
out = {"date": today.isoformat(), "source": "AkShare"}
miss = []

def col(df, *names):
    for n in names:
        if n in df.columns:
            return n
    raise KeyError(f"缺少列 {names}，实际列: {list(df.columns)}")

blocked = {"em": False}   # 东财行情被限流后，本次运行不再请求，避免延长限流

def attempt(label, fn, tries=3, em=False):
    if em and blocked["em"]:
        return None
    err = None
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            err = e
            if em and any(k in str(e) for k in ("限流", "push2", "Connection", "断开")):
                blocked["em"] = True
                print(f"[提示] 东财行情被限流，本次跳过其余东财行情接口，改用备用源（约5~40分钟后恢复）")
                return None
            time.sleep(2)
    print(f"[警告] {label} 失败: {str(err)[:100]}")
    return None

def pick(*names):
    for n in names:
        f = getattr(ak, n, None)
        if f:
            return f
    raise AttributeError(f"当前 AkShare 没有这些函数: {names}")

def read_codes():
    try:
        lines = open("funds.txt", encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        return []
    return [l.split("#")[0].strip() for l in lines if l.split("#")[0].strip()]

def fetch_funds():
    """场外基金：取最新一个已公布的单位净值和日增长率。[代码, 名称, 净值, 日涨幅%, 净值日期]"""
    codes = read_codes()
    print("基金代码（来自 funds.txt）:", codes or "无，请确认 funds.txt 在仓库根目录且里面有代码")
    if not codes:
        return []
    names = {}
    df = attempt("基金名称表", lambda: pick("fund_name_em")(), tries=2)
    if df is not None:
        try:
            names = dict(zip(df[col(df, "基金代码")], df[col(df, "基金简称")]))
        except Exception as e:
            print("[警告] 基金名称解析失败:", e)
    rows = []
    for c in codes:
        def one(c=c):
            df = pick("fund_open_fund_info_em")(symbol=c, indicator="单位净值走势", period="1月").tail(1)
            g = df[col(df, "日增长率")].iloc[-1]
            g = None if g is None or g != g else round(float(g), 2)
            return [c, names.get(c, c), round(float(df[col(df, "单位净值")].iloc[-1]), 4), g,
                    str(df[col(df, "净值日期")].iloc[-1])[:10]]
        r = attempt(f"基金{c}", one, tries=2)
        if r:
            rows.append(r)
        else:
            print(f"[警告] 基金 {c} 没取到数据")
    print(f"基金取数结果：{len(rows)}/{len(codes)} 只成功")
    return rows

def fund_line(o, limit=None):
    """推送和小结里的基金行：最多显示 limit 只（默认8，按涨跌幅绝对值从大到小）；页面和 JSON 里保留全部。"""
    limit = limit or int(os.environ.get("PUSH_MAX_FUNDS") or 8)
    funds = sorted(o["funds"], key=lambda f: -abs(f[3]) if f[3] is not None else 1)
    shown, parts = funds[:limit], []
    for code, name, nav, pct, d in shown:
        p = f"{name}{pct:+.2f}%" if pct is not None else f"{name}（涨幅暂无）"
        if d and o.get("date") and d < o["date"]:
            p += f"（净值日期{d[5:]}，当天净值未公布）"
        parts.append(p)
    more = f"；另有{len(funds) - limit}只见页面" if len(funds) > limit else ""
    return "【基金】" + "；".join(parts) + more + "。"

def build_summary(o):
    L = []
    if o.get("idx"):
        best = max(o["idx"], key=lambda r: r[2]); worst = min(o["idx"], key=lambda r: r[2])
        main = "、".join(f"{n}{c:+.2f}%" for n, _, c in o["idx"][:3])
        L.append(f"【指数】{main}。{best[0]}最强（{best[2]:+.2f}%），{worst[0]}最弱（{worst[2]:+.2f}%）。")
    if o.get("turn"):
        L.append(f"【量能】两市成交额{o['turn']}" + (f"，{o['turnChg']}" if o.get("turnChg") else "") + "。")
    if o.get("up") is not None:
        up, dn = o["up"], o.get("down", 0)
        tone = "涨多跌少" if up > dn else "跌多涨少" if dn > up else "涨跌均衡"
        t = f"【情绪】上涨{up}家、下跌{dn}家，{tone}"
        if "limitUp" in o:
            t += f"；涨停{o['limitUp']}家、跌停{o.get('limitDown', '暂无')}家"
        if o.get("north"):
            t += f"；北向资金净买额{o['north']}"
        L.append(t + "。")
    if o.get("sec"):
        f = lambda rows: "、".join(f"{n}{c:+.2f}%" for n, c in rows)
        L.append(f"【板块】领涨：{f(o['sec'][:3])}；领跌：{f(o['sec'][3:])}。")
    if o.get("funds"):
        L.append(fund_line(o))
    return "\n".join(L)

def notify_wechat(o, title=None, text=None):
    key = os.environ.get("SERVERCHAN_KEY")
    if not key:
        return
    url = os.environ.get("PAGES_URL", "")
    body = (text or o["summary"]) + (f"\n\n[查看完整复盘]({url})" if url else "")
    data = urllib.parse.urlencode({"title": title or f"A股收盘复盘 {o['date']}", "desp": body}).encode()
    try:
        urllib.request.urlopen(f"https://sctapi.ftqq.com/{key}.send", data, timeout=20)
        print("已推送到微信（Server酱）")
    except Exception as e:
        print("[警告] 推送失败:", e)

def notify_ntfy(o, title=None, text=None):
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        print("[提示] 没有读到 NTFY_TOPIC，跳过 ntfy 推送（请检查 GitHub 的 Repository secret 名称和位置）")
        return
    msg = {"topic": topic, "title": title or f"A股收盘复盘 {o['date']}", "message": text or o["summary"],
           "tags": ["chart_with_upwards_trend"]}
    if os.environ.get("PAGES_URL"):
        msg["click"] = os.environ["PAGES_URL"]
    dl = quiet_delay()
    for attempt in ([dict(msg, delay=str(dl))] if dl else []) + [msg]:
        try:
            urllib.request.urlopen(urllib.request.Request("https://ntfy.sh", json.dumps(attempt).encode("utf-8"),
                                   {"Content-Type": "application/json"}), timeout=20)
            print("已推送到 ntfy" + ("（安静时段，已设为多伦多早上 7:00 送达）" if "delay" in attempt else ""))
            return
        except Exception as e:
            print("[警告] ntfy 推送失败:", e)

# 晚间模式（MODE=funds）：只更新基金净值，合并进已有数据，只推送基金这一行
if os.environ.get("MODE") == "funds":
    try:
        base = json.load(open("close_data.json", encoding="utf-8"))
    except Exception:
        base = {"date": today.isoformat(), "source": "AkShare"}
    if os.environ.get("EVENT") == "schedule" and base.get("funds"):
        have = {f[0]: f[4] for f in base["funds"]}
        if set(have) == set(read_codes()) and all(d == today.isoformat() for d in have.values()):
            print("今天的基金净值已经更新过，本次跳过。")
            sys.exit(0)
    funds = fetch_funds()
    if not funds or (not any(f[4] == today.isoformat() for f in funds) and not os.environ.get("FORCE")):
        print("基金当天净值还没公布或没取到，本次不更新。")
        sys.exit(0)
    base["funds"] = funds
    base["summary"] = build_summary(base)
    with open("close_data.json", "w", encoding="utf-8") as f:
        json.dump(base, f, ensure_ascii=False, indent=2)
    print("已更新基金净值:", funds)
    ttl, txt = f"基金净值 {today.isoformat()}", fund_line(base)
    notify_wechat(base, ttl, txt)
    notify_ntfy(base, ttl, txt)
    sys.exit(0)

# 定时任务有多个补跑时间点：今天的收盘数据如果已经生成过，就直接跳过，避免重复推送和重复调用 AI
if os.environ.get("GITHUB_ACTIONS") and os.environ.get("EVENT") == "schedule":
    try:
        prev = json.load(open("close_data.json", encoding="utf-8"))
        if prev.get("date") == today.isoformat() and prev.get("idx"):
            print("今天的收盘数据已经生成过，本次跳过。")
            sys.exit(0)
    except (FileNotFoundError, ValueError):
        pass

# 1) 指数
INDEXES = [("上证指数","000001","sh"),("深证成指","399001","sz"),("创业板指","399006","sz"),
           ("沪深300","000300","sh"),("科创50","000688","sh"),("中证1000","000852","sh")]
turn = {"t": 0.0, "p": 0.0}

def idx_em(name, sym, mk):
    f = pick("index_zh_hist_em", "index_zh_a_hist")
    df = f(symbol=sym, period="daily",
           start_date=(today - datetime.timedelta(days=15)).strftime("%Y%m%d"), end_date=ymd).tail(2)
    c, p = col(df, "收盘"), col(df, "涨跌幅")
    if sym in ("000001", "399001"):
        a = col(df, "成交额")
        turn["t"] += float(df[a].iloc[-1])
        if len(df) > 1:
            turn["p"] += float(df[a].iloc[-2])
    return [name, round(float(df[c].iloc[-1]), 2), round(float(df[p].iloc[-1]), 2)]

def idx_sina(name, sym, mk):
    f = pick("index_zh_daily_sina", "stock_zh_index_daily")
    df = f(symbol=mk + sym).tail(2)
    c = col(df, "close")
    last, prev = float(df[c].iloc[-1]), float(df[c].iloc[-2])
    out["date"] = str(df["date"].iloc[-1])
    return [name, round(last, 2), round((last / prev - 1) * 100, 2)]

rows = []
for name, sym, mk in INDEXES:
    r = attempt(f"指数{name}(东财)", lambda: idx_em(name, sym, mk), tries=1, em=True) \
        or attempt(f"指数{name}(新浪备用)", lambda: idx_sina(name, sym, mk), tries=2)
    if r:
        rows.append(r)
out["idx"] = rows
FORCE = bool(os.environ.get("FORCE"))   # 测试用：非交易日也生成数据（使用最近一个交易日）
if FORCE and out.get("date"):
    ymd = out["date"].replace("-", "")
if turn["t"]:
    out["turn"] = f"{turn['t']/1e12:.2f}万亿"
    if turn["p"]:
        out["turnChg"] = f"较前一日 {(turn['t']/turn['p']-1)*100:+.1f}%"

# 1b) 成交额备用：腾讯证券日线（上证+深证，单位元）
if not turn["t"]:
    def tx_turn():
        t = p = 0.0
        for sym in ("sh000001", "sz399001"):
            df = pick("index_zh_daily_tx")(symbol=sym).tail(2)
            a = col(df, "amount")
            t += float(df[a].iloc[-1]); p += float(df[a].iloc[-2])
        return t, p
    r = attempt("成交额(腾讯备用)", tx_turn, tries=2)
    if r and r[0]:
        out["turn"] = f"{r[0]/1e12:.2f}万亿"
        if r[1]:
            out["turnChg"] = f"较前一日 {(r[0]/r[1]-1)*100:+.1f}%"

# 2) 涨跌家数、涨停跌停：优先东财全市场行情，失败则用乐咕乐股市场活跃度（单次请求）
spot = attempt("个股行情(东财)", lambda: pick("stock_zh_a_spot_em")(), tries=1, em=True)
if spot is not None:
    pc, nm = col(spot, "涨跌幅"), col(spot, "名称")
    s = spot.dropna(subset=[pc])
    out["up"], out["down"], out["flat"] = int((s[pc] > 0).sum()), int((s[pc] < 0).sum()), int((s[pc] == 0).sum())
    top = s.sort_values(pc, ascending=False)
    out["mov"] = [[r[nm], round(float(r[pc]), 2)] for _, r in top.head(2).iterrows()] + \
                 [[r[nm], round(float(r[pc]), 2)] for _, r in top.tail(2).iloc[::-1].iterrows()]
else:
    def legu():
        df = pick("stock_market_activity_legu")()
        m = dict(zip(df[col(df, "item")], df[col(df, "value")]))
        return {k: int(float(m[k])) for k in ("上涨", "下跌", "平盘")}
    m = attempt("涨跌家数(乐咕备用)", legu, tries=2)
    if m:
        out["up"], out["down"], out["flat"] = m["上涨"], m["下跌"], m["平盘"]
        print("[提示] 涨跌家数来自乐咕乐股；个股涨跌榜本次缺失")

lu = attempt("涨停", lambda: len(pick("stock_zt_pool_em")(date=ymd)))
ld = attempt("跌停", lambda: len(pick("stock_zt_pool_dtgc_em")(date=ymd)))
if lu is not None: out["limitUp"] = lu
if ld is not None: out["limitDown"] = ld

# 3) 北向资金
def north():
    df = pick("stock_hsgt_fund_flow_summary_em")()
    d = df[df[col(df, "资金方向")] == "北向"]
    v = float(d[col(d, '成交净买额')].sum())
    if v != v or abs(v) < 1e-9:   # 2024年8月起交易所不再披露北向每日净买额，接口常返回0
        print("[提示] 北向资金净买额为0或无数据（该数据已停止披露），本次不显示")
        return None
    return f"{v:+.1f}亿"
n = attempt("北向资金", north, tries=2)
if n: out["north"] = n

# 4) 行业板块：优先东财，失败用同花顺行业一览
def sectors(df, name_col):
    n_, p_ = col(df, name_col), col(df, "涨跌幅")
    df = df.copy(); df[p_] = df[p_].astype(float)
    df = df.sort_values(p_, ascending=False)
    return [[r[n_], round(float(r[p_]), 2)] for _, r in df.head(3).iterrows()] + \
           [[r[n_], round(float(r[p_]), 2)] for _, r in df.tail(2).iloc[::-1].iterrows()]
sec = attempt("行业板块(东财)", lambda: sectors(pick("stock_board_industry_name_em")(), "板块名称"), tries=1, em=True) \
   or attempt("行业板块(同花顺备用)", lambda: sectors(pick("stock_board_industry_summary_ths")(), "板块"), tries=2)
if sec: out["sec"] = sec

# 云端运行时：非交易日（指数最后日期不是今天）直接退出，不更新数据、不推送
if os.environ.get("GITHUB_ACTIONS") and not FORCE and out["date"] != today.isoformat():
    print(f"今天不是交易日或数据未更新（最新数据日期 {out['date']}），本次不更新。")
    sys.exit(0)

out["funds"] = fetch_funds()
out["summary"] = build_summary(out)
try:
    import ai_review
    keys = ("date", "idx", "up", "down", "flat", "limitUp", "limitDown", "turn", "turnChg", "north", "sec", "mov")
    out["ai"] = ai_review.review("A股", {k: out[k] for k in keys if k in out})
except Exception as e:
    print("[警告] AI 复盘模块出错:", e)
    out["ai"] = None
with open("close_data.json", "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=2)
need = {"idx": "指数", "up": "涨跌家数", "turn": "成交额", "north": "北向资金", "sec": "行业板块", "mov": "个股榜"}
print("已生成 close_data.json；缺失项:", [v for k, v in need.items() if not out.get(k)] or "无")
notify_wechat(out, text=out.get("ai"))
notify_ntfy(out, text=out.get("ai"))

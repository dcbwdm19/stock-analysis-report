#!/usr/bin/env python3
"""美股收盘数据（yfinance 为主，指数用 AkShare 新浪数据做备用）。生成 us_data.json。
建议美股收盘后（北京时间早上 6:30 以后）运行。仅作信息参考，不构成投资建议。"""
import json, os, sys, time, datetime, urllib.request, urllib.parse, urllib.error
from zoneinfo import ZoneInfo

CORE = [("标普500", "^GSPC"), ("纳斯达克", "^IXIC"), ("道琼斯", "^DJI")]
SINA = {"^GSPC": ".INX", "^IXIC": ".IXIC", "^DJI": ".DJI"}
SECTORS = [("科技", "XLK"), ("金融", "XLF"), ("能源", "XLE"), ("医疗", "XLV"), ("可选消费", "XLY"),
           ("必需消费", "XLP"), ("工业", "XLI"), ("材料", "XLB"), ("公用事业", "XLU"),
           ("房地产", "XLRE"), ("通信服务", "XLC")]

def utcnow():
    ov = os.environ.get("NOW_OVERRIDE")   # 仅测试用
    if ov:
        return datetime.datetime.fromisoformat(ov).replace(tzinfo=datetime.timezone.utc)
    return datetime.datetime.now(datetime.timezone.utc)

def expected_us_date(now=None):
    """应该取到的“最近一个已收盘的美股交易日”（工作日，美东 16:30 以后算当天收盘）。休市日会比它更早，视为没有新数据。"""
    ny = (now or utcnow()).astimezone(ZoneInfo("America/New_York"))
    d = ny.date()
    if ny.time() < datetime.time(16, 30):
        d -= datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d

def quiet_delay(now=None):
    """安静时段（多伦多 22:00-07:00）：让 ntfy 在早上 07:00 再送达，返回 Unix 时间戳；非安静时段返回 None。"""
    tz = ZoneInfo(os.environ.get("QUIET_TZ") or "America/Toronto")
    n = (now or utcnow()).astimezone(tz)
    if 7 <= n.hour < 22:
        return None
    target = n.replace(hour=7, minute=0, second=0, microsecond=0)
    if n.hour >= 22:
        target += datetime.timedelta(days=1)
    return int(target.timestamp())

_n = utcnow()
print(f"运行时间 UTC {_n:%Y-%m-%d %H:%M}｜多伦多 {_n.astimezone(ZoneInfo('America/Toronto')):%Y-%m-%d %H:%M}｜应取的最近已收盘交易日 {expected_us_date()}")

def read_extra_indexes():
    try:
        lines = open("us_indexes.txt", encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        return []
    core = {c for _, c in CORE} | {"^VIX"}
    rows, seen = [], set()
    for l in lines:
        code, _, label = l.partition("#")
        code = code.strip().upper()
        if code and code not in core and code not in seen:
            seen.add(code)
            rows.append((label.strip() or code, code))
    return rows

INDEXES = CORE + read_extra_indexes() + [("VIX", "^VIX")]   # VIX 放在最后

def read_watch():
    try:
        lines = open("us_watch.txt", encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        return []
    rows = []
    for l in lines:
        code, _, label = l.partition("#")
        code = code.strip().upper()
        if code:
            rows.append((code, label.strip() or code))
    return rows

def download(tickers):
    import yfinance as yf
    err = None
    for i in range(3):
        try:
            df = yf.download(tickers, period="10d", interval="1d", auto_adjust=False,
                             progress=False, group_by="ticker", threads=False)
            if df is not None and not df.empty:
                return df
            err = "返回空数据"
        except Exception as e:
            err = e
        time.sleep(5 * (i + 1))
    print("[警告] yfinance 下载失败:", str(err)[:120])
    return None

def completed(s, now=None):
    """去掉美东“今天”还没收盘时的那根日线（盘中数据会被雅虎当成当天的日线返回）。"""
    ny = (now or utcnow()).astimezone(ZoneInfo("America/New_York"))
    if ny.time() < datetime.time(16, 30):
        s = s[[d != ny.date() for d in s.index.date]]
    return s

def last2(df, t, exp):
    """只接受日期正好等于 exp（应取的最近已收盘交易日）的数据，返回 (日期, 收盘, 前一日收盘)；
    数据源里还没有这一天，就当作没有，绝不拿更早的日子顶替。"""
    try:
        s = completed(df[t]["Close"].dropna())
    except Exception:
        return None
    s = s[[d <= exp for d in s.index.date]]
    if len(s) < 2 or s.index[-1].date() != exp:
        return None
    return exp, float(s.iloc[-1]), float(s.iloc[-2])

def sina_last2(t, exp):
    try:
        import akshare as ak
        d = ak.index_us_daily_sina(symbol=SINA[t]).tail(2)
        day = datetime.date.fromisoformat(str(d["date"].iloc[-1])[:10])
        if day != exp:
            return None
        return day, float(d["close"].iloc[-1]), float(d["close"].iloc[-2])
    except Exception as e:
        print(f"[警告] {t} 新浪备用也失败: {str(e)[:100]}")
        return None

watch = read_watch()
tickers = [t for _, t in INDEXES] + [t for _, t in SECTORS] + [c for c, _ in watch]
df = download(tickers)
out = {"source": "yfinance"}
pc = lambda r: round((r[1] / r[2] - 1) * 100, 2)

exp = expected_us_date()
if os.environ.get("FORCE") and df is not None:   # 手动强制运行：用标普500里最新的已收盘日期
    try:
        exp = completed(df["^GSPC"]["Close"].dropna()).index[-1].date()
    except Exception:
        pass
print(f"本次要取的收盘日期：{exp}")

idx = []
for name, t in INDEXES:
    r = last2(df, t, exp) if df is not None else None
    if r is None and t in SINA:
        r = sina_last2(t, exp)
        if r:
            out["source"] = "yfinance + 新浪(部分)"
    if r:
        idx.append([name, round(r[1], 2), pc(r)])
    else:
        print(f"[提示] {name}（{t}）还没有 {exp} 的收盘数据")
if not any(r[0] == "标普500" for r in idx):
    if df is None:
        print("[错误] 雅虎和新浪都没取到数据，本次失败。")
        sys.exit(1)
    print(f"[提示] 标普500 {exp} 的收盘数据还没出现在数据源里（休市日，或数据源还没更新），本次不更新。")
    sys.exit(0)
out["date"] = exp.isoformat()
out["idx"] = idx

sec = []
for name, t in SECTORS:
    r = last2(df, t, exp) if df is not None else None
    if r:
        sec.append([name, pc(r)])
out["sec"] = sorted(sec, key=lambda x: -x[1])
out["watch"] = []
for code, label in watch:
    r = last2(df, code, exp) if df is not None else None
    if r:
        out["watch"].append([code, label, round(r[1], 2), pc(r)])
    else:
        print(f"[警告] {code} 没取到数据")

def build_summary(o):
    L = []
    plain = [r for r in o["idx"] if r[0] != "VIX"]
    vix = next((r for r in o["idx"] if r[0] == "VIX"), None)
    core, rest = plain[:3], plain[3:]
    main = "、".join(f"{n}{c:+.2f}%" for n, _, c in core)
    if main:
        t = f"【指数】{main}"
        if len(rest) >= 2:
            best, worst = max(rest, key=lambda r: r[2]), min(rest, key=lambda r: r[2])
            t += f"；其他指数中{best[0]}最强（{best[2]:+.2f}%），{worst[0]}最弱（{worst[2]:+.2f}%）"
        elif rest:
            t += "；" + "、".join(f"{n}{c:+.2f}%" for n, _, c in rest)
        L.append(t + (f"；VIX {vix[1]}（{vix[2]:+.2f}%）" if vix else "") + "。")
    if len(o["sec"]) >= 5:
        f = lambda rows: "、".join(f"{n}{c:+.2f}%" for n, c in rows)
        L.append(f"【板块】领涨：{f(o['sec'][:3])}；领跌：{f(o['sec'][-2:][::-1])}。")
    if o["watch"]:
        limit = int(os.environ.get("PUSH_MAX_US") or 8)
        w = sorted(o["watch"], key=lambda x: -abs(x[3]))
        t = "；".join(f"{lab}{c:+.2f}%" for _, lab, _, c in w[:limit])
        more = f"；另有{len(w) - limit}只见页面" if len(w) > limit else ""
        L.append(f"【自选】{t}{more}。")
    return "\n".join(L)

out["summary"] = build_summary(out)

if os.environ.get("EVENT") == "schedule":
    try:
        prev = json.load(open("us_data.json", encoding="utf-8"))
        if prev.get("date") == out["date"] and prev.get("idx"):
            print("这个交易日的美股数据已经生成过，本次跳过。")
            sys.exit(0)
    except (FileNotFoundError, ValueError):
        pass

try:
    import ai_review
    out["ai"] = ai_review.review("美股", {k: out[k] for k in ("date", "idx", "sec", "watch") if k in out})
except Exception as e:
    print("[警告] AI 复盘模块出错:", e)
    out["ai"] = None

with open("us_data.json", "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=2)
print(f"已生成 us_data.json：指数 {len(idx)}，板块 {len(sec)}，自选 {len(out['watch'])}/{len(watch)}")

title = f"美股收盘复盘 {out['date']}"
url = os.environ.get("PAGES_URL", "")
key = os.environ.get("SERVERCHAN_KEY")
if key:
    body = (out.get("ai") or out["summary"]) + (f"\n\n[查看完整复盘]({url})" if url else "")
    try:
        urllib.request.urlopen(f"https://sctapi.ftqq.com/{key}.send",
                               urllib.parse.urlencode({"title": title, "desp": body}).encode(), timeout=20)
        print("已推送到微信（Server酱）")
    except Exception as e:
        print("[警告] 推送失败:", e)
topic = os.environ.get("NTFY_TOPIC", "").strip()
if not topic:
    print("[提示] 没有读到 NTFY_TOPIC，跳过 ntfy 推送")
else:
    msg = {"topic": topic, "title": title, "message": out.get("ai") or out["summary"], "tags": ["flag-us"]}
    if url:
        msg["click"] = url
    dl = quiet_delay()
    for attempt in ([dict(msg, delay=str(dl))] if dl else []) + [msg]:
        try:
            urllib.request.urlopen(urllib.request.Request("https://ntfy.sh", json.dumps(attempt).encode("utf-8"),
                                   {"Content-Type": "application/json"}), timeout=20)
            print("已推送到 ntfy" + ("（安静时段，已设为多伦多早上 7:00 送达）" if "delay" in attempt else ""))
            break
        except Exception as e:
            print("[警告] ntfy 推送失败:", e)

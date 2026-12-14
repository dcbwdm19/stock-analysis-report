"""用 Claude API 根据当天数据写一段收盘复盘。没有 ANTHROPIC_API_KEY 或调用失败时返回 None，
调用方会退回到规则生成的小结，不影响数据更新。"""
import json, os, time, urllib.request, urllib.error

BASE = (os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").rstrip("/")
MODEL = os.environ.get("AI_MODEL") or "claude-sonnet-5-5"
VERSION = "2026-10-21"

SYSTEM = """你是一名严谨、克制的市场复盘助手，为个人投资者写每日收盘复盘。
硬性要求：
1. 只能使用用户提供的数据。不要编造任何数字、新闻、政策、财报或事件，也不要断言某个涨跌的外部原因；你没有新闻信息，只描述数据体现出的结构。
2. 不预测明天涨跌，不给买入、卖出、加仓、减仓的建议。
3. 输出中文纯文本，不用 Markdown 符号（不要 #、*、- 列表），不超过 350 字，分三段：
   第一段：一句话概括当天整体表现。
   第二段：结构观察，比如指数之间的强弱分化、领涨领跌板块的特点、量能和市场情绪（涨跌家数、涨停跌停）。数据里没有的项目就不提。
   第三段：明天可以观察的几个点，用“看……是否……”这样的条件式写法，不做预测。
4. 语气平实，不夸张，不用感叹号。"""

HINTS = {
    "A股": "这是A股收盘数据。红涨绿跌。指数包含大盘（上证、沪深300）、成长（创业板、科创50）和小盘（中证1000），可比较风格。",
    "美股": "这是美股收盘数据（美东时间收盘）。板块用SPDR行业ETF代表，自选是个股。VIX是恐慌指数，上升表示避险情绪升温。",
}

def review(market, data):
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        print("[提示] 没有读到 ANTHROPIC_API_KEY，跳过 AI 复盘（使用规则小结）")
        return None
    user = (f"{HINTS.get(market, '')}\n数据日期：{data.get('date')}\n数据（JSON）：\n"
            + json.dumps(data, ensure_ascii=False) + "\n\n请按要求写今天的复盘。")
    body = json.dumps({"model": MODEL, "max_tokens": 8000, "system": SYSTEM,
                       "messages": [{"role": "user", "content": user}]}).encode("utf-8")
    headers = {"x-api-key": key, "anthropic-version": VERSION, "content-type": "application/json"}
    for attempt in range(3):
        try:
            req = urllib.request.Request(BASE + "/v1/messages", body, headers)
            resp = json.load(urllib.request.urlopen(req, timeout=120))
            text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text").strip()
            if not text:
                print("[警告] AI 返回了空内容，stop_reason =", resp.get("stop_reason"))
                return None
            u = resp.get("usage", {})
            print(f"AI 复盘已生成（模型 {MODEL}，输入 {u.get('input_tokens')} / 输出 {u.get('output_tokens')} tokens）")
            return text
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "ignore")[:200]
            print(f"[警告] AI 调用失败 HTTP {e.code}: {detail}")
            if e.code in (429, 500, 502, 503, 529) and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            return None
        except Exception as e:
            print("[警告] AI 调用失败:", str(e)[:150])
            if attempt < 2:
                time.sleep(5)
                continue
            return None

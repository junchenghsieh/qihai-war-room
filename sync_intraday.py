import json
import os
import re
from datetime import datetime, timezone, timedelta
import requests

TZ_TW = timezone(timedelta(hours=8))
OUTPUT_FILE = "qihai_intraday.json"
TAIFEX_URL = "https://mis.taifex.com.tw/futures/api/getQuoteList"
YAHOO_TW_URL = "https://tw.quote.finance.yahoo.net/quote/q"
TV_SCAN_URL = "https://scanner.tradingview.com/global/scan"

COMMON_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
}


def to_float(val):
    try:
        if val is None or str(val).strip() in ("", "-", "--", "null", "None"):
            return None
        return float(str(val).replace(",", ""))
    except (ValueError, TypeError):
        return None


def get_market_type(now_tw: datetime) -> str:
    """0 = 日盤 (08:40~14:00), 1 = 夜盤 (15:00~05:15)"""
    hm = now_tw.hour * 100 + now_tw.minute
    if 840 <= hm <= 1400:
        return "0"
    return "1"


def get_trading_date_key(now_tw: datetime) -> str:
    """全盤歸屬交易日（週五夜盤與週六凌晨歸屬下週一交易周期）"""
    wd = now_tw.weekday()  # 0=Mon ... 4=Fri, 5=Sat
    if now_tw.hour >= 15:
        delta = 3 if wd == 4 else 1
        return (now_tw + timedelta(days=delta)).strftime("%Y-%m-%d")
    if wd == 5:  # 週六凌晨夜盤
        return (now_tw + timedelta(days=2)).strftime("%Y-%m-%d")
    return now_tw.strftime("%Y-%m-%d")


def fetch_from_taifex(market_type: str):
    """第 1 順位：期交所官方即時行情"""
    headers = {
        **COMMON_HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": "https://mis.taifex.com.tw",
        "Referer": "https://mis.taifex.com.tw/futures/RegularSession/EquityIndices/FuturesDomestic/",
    }
    payload = {
        "MarketType": market_type,
        "SymbolType": "F",
        "KindID": "1",
        "CID": "TXF",
        "ExpireMonth": "",
        "RowSize": "全部",
        "PageNo": "",
        "SortColumn": "",
        "AscDesc": "A",
    }
    resp = requests.post(TAIFEX_URL, json=payload, headers=headers, timeout=(5, 8))
    resp.raise_for_status()
    quotes = resp.json().get("RtData", {}).get("QuoteList", [])

    pattern = re.compile(r"^TXF[A-L]\d-[FM]$")
    for q in quotes:
        sym = q.get("SymbolID", "")
        if pattern.match(sym):
            last_p = to_float(q.get("CLastPrice"))
            high_p = to_float(q.get("CHighPrice"))
            low_p = to_float(q.get("CLowPrice"))
            open_p = to_float(q.get("COpenPrice"))
            ref_p = to_float(q.get("CReferPrice"))
            vol = int(to_float(q.get("CTotalVolume")) or 0)
            if last_p and high_p and low_p:
                return {
                    "source": "taifex",
                    "symbol": sym,
                    "name": q.get("DispCName", "台指近"),
                    "marketType": "day" if market_type == "0" else "night",
                    "open": open_p or ref_p or last_p,
                    "high": high_p,
                    "low": low_p,
                    "close": last_p,
                    "ref": ref_p or open_p or last_p,
                    "volume": vol,
                }
    return None


def fetch_from_yahoo_tw(market_type: str):
    """第 2 順位：Yahoo 奇摩股市即時行情（WTX& 日盤 / WTXP& 夜盤）"""
    sym = "WTX&" if market_type == "0" else "WTXP&"
    params = {"type": "tick", "perd": "1m", "mkt": "10", "sym": sym}
    headers = {
        **COMMON_HEADERS,
        "Referer": f"https://tw.stock.yahoo.com/future/{sym}",
    }
    resp = requests.get(YAHOO_TW_URL, params=params, headers=headers, timeout=(5, 10))
    resp.raise_for_status()

    text = resp.text.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        return None

    data = json.loads(text[start : end + 1])
    mem = data.get("mem", {})
    ticks = data.get("tick", [])

    last_p = to_float(mem.get("125"))
    open_p = to_float(mem.get("126"))
    ref_p = to_float(mem.get("129"))
    high_p = to_float(mem.get("130"))
    low_p = to_float(mem.get("131"))
    vol = int(to_float(mem.get("404")) or 0)

    # 若 mem 缺極值則以當盤 tick 序列補算
    if ticks:
        prices = [to_float(t.get("p")) for t in ticks if to_float(t.get("p"))]
        if prices:
            last_p = last_p or prices[-1]
            open_p = open_p or prices[0]
            high_p = high_p or max(prices)
            low_p = low_p or min(prices)

    if last_p and high_p and low_p and low_p <= high_p:
        return {
            "source": "yahoo_tw",
            "symbol": sym,
            "name": mem.get("name", "台指近(日)" if market_type == "0" else "台指近(夜)"),
            "marketType": "day" if market_type == "0" else "night",
            "open": open_p or ref_p or last_p,
            "high": high_p,
            "low": low_p,
            "close": last_p,
            "ref": ref_p or open_p or last_p,
            "volume": vol,
        }
    return None


def fetch_from_tradingview(market_type: str):
    """第 3 順位：TradingView Scanner（TAIFEX:TXF1!）"""
    payload = {
        "symbols": {"tickers": ["TAIFEX:TXF1!"]},
        "columns": ["open", "high", "low", "close", "volume", "change_abs"],
    }
    headers = {**COMMON_HEADERS, "Content-Type": "application/json"}
    resp = requests.post(TV_SCAN_URL, json=payload, headers=headers, timeout=(5, 10))
    resp.raise_for_status()

    rows = resp.json().get("data", [])
    if not rows:
        return None

    d = rows[0].get("d", [])
    if len(d) < 6:
        return None

    open_p, high_p, low_p, close_p, vol, chg = (
        to_float(d[0]),
        to_float(d[1]),
        to_float(d[2]),
        to_float(d[3]),
        int(to_float(d[4]) or 0),
        to_float(d[5]),
    )
    if close_p and high_p and low_p:
        ref_p = round(close_p - chg, 2) if chg is not None else (open_p or close_p)
        return {
            "source": "tradingview",
            "symbol": "TXF1!",
            "name": "台指期近一 (TV)",
            "marketType": "day" if market_type == "0" else "night",
            "open": open_p or ref_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "ref": ref_p,
            "volume": vol,
        }
    return None


def fetch_txf_quote(market_type: str):
    fetchers = [
        ("TAIFEX", fetch_from_taifex),
        ("YahooTW", fetch_from_yahoo_tw),
        ("TradingView", fetch_from_tradingview),
    ]
    for label, fn in fetchers:
        try:
            quote = fn(market_type)
            if quote:
                print(f"[{label}] 抓價成功：{quote['symbol']} C={quote['close']} H={quote['high']} L={quote['low']}")
                return quote
            print(f"[{label}] 回傳空白報價，嘗試下一個資料源...")
        except Exception as e:
            print(f"[{label}] 連線失敗（{type(e).__name__}: {e}），自動切換備援...")
    return None


def load_existing():
    if os.path.exists(OUTPUT_FILE):
        try:
            with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def main():
    now_tw = datetime.now(TZ_TW)
    m_type = get_market_type(now_tw)
    quote = fetch_txf_quote(m_type)

    if not quote:
        print(f"[{now_tw.strftime('%H:%M:%S')}] 所有資料源暫無有效報價（可能休市或維護中），略過更新。")
        return

    prev = load_existing()
    trade_key = get_trading_date_key(now_tw)
    is_new_cycle = prev.get("tradingCycle") != trade_key

    day_data = {} if is_new_cycle else prev.get("day", {})
    night_data = {} if is_new_cycle else prev.get("night", {})

    session_obj = {
        "open": quote["open"],
        "high": quote["high"],
        "low": quote["low"],
        "close": quote["close"],
        "ref": quote["ref"],
        "volume": quote["volume"],
    }

    if quote["marketType"] == "day":
        day_data = session_obj
    else:
        night_data = session_obj

    highs = [d["high"] for d in (night_data, day_data) if d.get("high")]
    lows = [d["low"] for d in (night_data, day_data) if d.get("low")]
    full_open = night_data.get("open") or day_data.get("open") or quote["open"]
    full_ref = night_data.get("ref") or day_data.get("ref") or quote["ref"]

    full_data = {
        "open": full_open,
        "high": max(highs) if highs else quote["high"],
        "low": min(lows) if lows else quote["low"],
        "close": quote["close"],
        "ref": full_ref,
        "volume": (night_data.get("volume", 0) or 0) + (day_data.get("volume", 0) or 0),
    }

    history = [] if is_new_cycle else prev.get("history", [])
    snapshot = {
        "time": now_tw.strftime("%H:%M"),
        "session": quote["marketType"],
        "close": quote["close"],
        "high": quote["high"],
        "low": quote["low"],
        "range": round(quote["high"] - quote["low"], 1),
    }
    if not history or history[0]["time"] != snapshot["time"] or history[0]["close"] != snapshot["close"]:
        history.insert(0, snapshot)
        history = history[:12]

    output = {
        "updatedAt": now_tw.strftime("%Y-%m-%d %H:%M:%S"),
        "tradingCycle": trade_key,
        "activeSession": quote["marketType"],
        "source": quote["source"],
        "symbol": quote["symbol"],
        "name": quote["name"],
        "day": day_data or full_data,
        "night": night_data,
        "full": full_data,
        "history": history,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"[{output['updatedAt']}] 已寫入 {OUTPUT_FILE}（來源：{quote['source']}）")


if __name__ == "__main__":
    main()

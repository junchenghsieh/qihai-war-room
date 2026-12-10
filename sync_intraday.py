import json
import os
import re
from datetime import datetime, timezone, timedelta
import requests

TZ_TW = timezone(timedelta(hours=8))
OUTPUT_FILE = "qihai_intraday.json"
TAIFEX_URL = "https://mis.taifex.com.tw/futures/api/getQuoteList"


def to_float(val):
    try:
        if val is None or str(val).strip() in ("", "-", "--"):
            return None
        return float(str(val).replace(",", ""))
    except ValueError:
        return None


def get_market_type(now_tw: datetime) -> str:
    """0 = 日盤 (08:45~13:55), 1 = 夜盤 (15:00~05:10)"""
    hm = now_tw.hour * 100 + now_tw.minute
    if 840 <= hm <= 1400:
        return "0"
    return "1"


def get_trading_date_key(now_tw: datetime) -> str:
    """全盤歸屬交易日：15:00 後視為下一個日盤歸屬的交易周期"""
    if now_tw.hour >= 15:
        return (now_tw + timedelta(days=1)).strftime("%Y-%m-%d")
    return now_tw.strftime("%Y-%m-%d")


def fetch_txf_quote(market_type: str):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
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
    resp = requests.post(TAIFEX_URL, json=payload, headers=headers, timeout=15)
    resp.raise_for_status()
    quotes = resp.json().get("RtData", {}).get("QuoteList", [])

    # 精準匹配台指近月標準期貨契約（如 TXFL6-F 日盤 / TXFL6-M 夜盤），排除價差單與現貨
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
                    "symbol": sym,
                    "name": q.get("DispCName", "台指近"),
                    "marketType": "day" if market_type == "0" else "night",
                    "open": open_p or ref_p or last_p,
                    "high": high_p,
                    "low": low_p,
                    "close": last_p,
                    "ref": ref_p or open_p or last_p,
                    "volume": vol,
                    "quoteTime": q.get("CTime", ""),
                }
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
        print(f"[{now_tw.strftime('%H:%M:%S')}] 查無有效報價（可能尚未開盤或休市），略過更新。")
        return

    prev = load_existing()
    trade_key = get_trading_date_key(now_tw)
    is_new_cycle = prev.get("tradingCycle") != trade_key

    # 1. 更新日盤 / 夜盤獨立紀錄
    day_data = {} if is_new_cycle else prev.get("day", {})
    night_data = {} if is_new_cycle else prev.get("night", {})

    if quote["marketType"] == "day":
        day_data = {
            "open": quote["open"],
            "high": quote["high"],
            "low": quote["low"],
            "close": quote["close"],
            "ref": quote["ref"],
            "volume": quote["volume"],
        }
    else:
        night_data = {
            "open": quote["open"],
            "high": quote["high"],
            "low": quote["low"],
            "close": quote["close"],
            "ref": quote["ref"],
            "volume": quote["volume"],
        }

    # 2. 合併「全盤（含夜盤＋日盤）」極值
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

    # 3. 保留最近 12 筆 5 分鐘刷新紀錄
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
        "symbol": quote["symbol"],
        "name": quote["name"],
        "day": day_data or full_data,
        "night": night_data,
        "full": full_data,
        "history": history,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"[{output['updatedAt']}] 更新成功：{quote['symbol']} C={quote['close']} H={quote['high']} L={quote['low']}")


if __name__ == "__main__":
    main()

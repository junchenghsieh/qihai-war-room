import json
import os
import re
from datetime import datetime, timezone, timedelta
import requests

try:
    from zoneinfo import ZoneInfo
    TZ_NY = ZoneInfo("America/New_York")
except Exception:
    TZ_NY = timezone(timedelta(hours=-5))

TZ_TW = timezone(timedelta(hours=8))
OUTPUT_FILE = "qihai_intraday.json"

TAIFEX_URL = "https://mis.taifex.com.tw/futures/api/getQuoteList"
YAHOO_TW_URL = "https://tw.quote.finance.yahoo.net/quote/q"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
TV_GLOBAL_SCAN_URL = "https://scanner.tradingview.com/global/scan"
TV_US_SCAN_URL = "https://scanner.tradingview.com/america/scan"

US_LEADER_TICKERS = [
    "NASDAQ:NVDA", "NYSE:TSM", "NASDAQ:AAPL", "NASDAQ:MSFT",
    "NASDAQ:AVGO", "NASDAQ:META", "NASDAQ:GOOGL", "NASDAQ:AMZN",
    "NASDAQ:TSLA", "NASDAQ:AMD", "NASDAQ:SOXX", "NASDAQ:QQQ", "AMEX:SPY",
]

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


def get_tw_market_type(now_tw: datetime):
    """0 = 日盤 (08:40~14:00), 1 = 夜盤 (15:00~05:15), None = 台灣休市空檔"""
    hm = now_tw.hour * 100 + now_tw.minute
    wd = now_tw.weekday()
    if wd == 6:  # 週日全日休市
        return None
    if wd == 5 and hm > 515:  # 週六 05:15 後休市
        return None
    if 840 <= hm <= 1400 and wd <= 4:
        return "0"
    if hm >= 1455 or hm <= 515:
        return "1"
    return None


def get_trading_date_key(now_tw: datetime) -> str:
    wd = now_tw.weekday()
    if now_tw.hour >= 15:
        delta = 3 if wd == 4 else 1
        return (now_tw + timedelta(days=delta)).strftime("%Y-%m-%d")
    if wd == 5:
        return (now_tw + timedelta(days=2)).strftime("%Y-%m-%d")
    return now_tw.strftime("%Y-%m-%d")


# ==================== 台指期抓價（三層備援） ====================

def fetch_txf_taifex(market_type: str):
    headers = {
        **COMMON_HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": "https://mis.taifex.com.tw",
        "Referer": "https://mis.taifex.com.tw/futures/RegularSession/EquityIndices/FuturesDomestic/",
    }
    payload = {
        "MarketType": market_type, "SymbolType": "F", "KindID": "1",
        "CID": "TXF", "ExpireMonth": "", "RowSize": "全部",
        "PageNo": "", "SortColumn": "", "AscDesc": "A",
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
                    "source": "taifex", "symbol": sym,
                    "name": q.get("DispCName", "台指近"),
                    "marketType": "day" if market_type == "0" else "night",
                    "open": open_p or ref_p or last_p, "high": high_p,
                    "low": low_p, "close": last_p,
                    "ref": ref_p or open_p or last_p, "volume": vol,
                }
    return None


def fetch_txf_yahoo_tw(market_type: str):
    sym = "WTX&" if market_type == "0" else "WTXP&"
    params = {"type": "tick", "perd": "1m", "mkt": "10", "sym": sym}
    headers = {**COMMON_HEADERS, "Referer": f"https://tw.stock.yahoo.com/future/{sym}"}
    resp = requests.get(YAHOO_TW_URL, params=params, headers=headers, timeout=(5, 10))
    resp.raise_for_status()

    text = resp.text.strip()
    start, end = text.find("{"), text.rfind("}")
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

    if ticks:
        prices = [to_float(t.get("p")) for t in ticks if to_float(t.get("p"))]
        if prices:
            last_p = last_p or prices[-1]
            open_p = open_p or prices[0]
            high_p = high_p or max(prices)
            low_p = low_p or min(prices)

    if last_p and high_p and low_p and low_p <= high_p:
        return {
            "source": "yahoo_tw", "symbol": sym,
            "name": mem.get("name", "台指近(日)" if market_type == "0" else "台指近(夜)"),
            "marketType": "day" if market_type == "0" else "night",
            "open": open_p or ref_p or last_p, "high": high_p,
            "low": low_p, "close": last_p,
            "ref": ref_p or open_p or last_p, "volume": vol,
        }
    return None


def fetch_txf_tv(market_type: str):
    payload = {
        "symbols": {"tickers": ["TAIFEX:TXF1!"]},
        "columns": ["open", "high", "low", "close", "volume", "change_abs"],
    }
    resp = requests.post(TV_GLOBAL_SCAN_URL, json=payload, headers={**COMMON_HEADERS, "Content-Type": "application/json"}, timeout=(5, 10))
    resp.raise_for_status()
    rows = resp.json().get("data", [])
    if not rows:
        return None
    d = rows[0].get("d", [])
    if len(d) < 6:
        return None
    open_p, high_p, low_p, close_p, vol, chg = (
        to_float(d[0]), to_float(d[1]), to_float(d[2]),
        to_float(d[3]), int(to_float(d[4]) or 0), to_float(d[5]),
    )
    if close_p and high_p and low_p:
        ref_p = round(close_p - chg, 2) if chg is not None else (open_p or close_p)
        return {
            "source": "tradingview", "symbol": "TXF1!", "name": "台指期近一 (TV)",
            "marketType": "day" if market_type == "0" else "night",
            "open": open_p or ref_p, "high": high_p, "low": low_p,
            "close": close_p, "ref": ref_p, "volume": vol,
        }
    return None


def fetch_txf_quote(market_type: str):
    for label, fn in [("TAIFEX", fetch_txf_taifex), ("YahooTW", fetch_txf_yahoo_tw), ("TV-TXF", fetch_txf_tv)]:
        try:
            q = fn(market_type)
            if q:
                print(f"[{label}] 台指抓價成功：{q['symbol']} C={q['close']} H={q['high']} L={q['low']}")
                return q
        except Exception as e:
            print(f"[{label}] 台指抓取失敗（{type(e).__name__}），切換備援...")
    return None


# ==================== 美股小那 NQ 5 分鐘精準組裝 ====================

def get_us_session_phase(now_ny: datetime) -> str:
    wd = now_ny.weekday()
    hm = now_ny.hour * 100 + now_ny.minute
    if wd == 5 or (wd == 6 and hm < 1800) or (wd == 4 and hm >= 1700):
        return "closed"
    if 1700 <= hm < 1800:
        return "break"
    if 930 <= hm <= 1600:
        return "regular"
    return "electronic"


def fetch_us_nq_yahoo():
    """以 Yahoo 5m K 線依 CME 美東 18:00~17:00 交易日精準重建，徹底避免日線截斷"""
    url = YAHOO_CHART_URL.format(symbol="NQ=F")
    params = {"interval": "5m", "range": "5d", "includePrePost": "true"}
    resp = requests.get(url, params=params, headers=COMMON_HEADERS, timeout=(5, 12))
    resp.raise_for_status()
    res = (resp.json().get("chart", {}).get("result") or [None])[0]
    if not res:
        return None

    timestamps = res.get("timestamp") or []
    quote = (res.get("indicators", {}).get("quote") or [{}])[0]
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    vols = quote.get("volume") or []

    sessions = {}
    for i, ts in enumerate(timestamps):
        o = to_float(opens[i]) if i < len(opens) else None
        h = to_float(highs[i]) if i < len(highs) else None
        l = to_float(lows[i]) if i < len(lows) else None
        c = to_float(closes[i]) if i < len(closes) else None
        v = int(to_float(vols[i]) or 0) if i < len(vols) else 0
        if not (o and h and l and c) or h < l:
            continue

        dt_ny = datetime.fromtimestamp(ts, tz=TZ_NY)
        # CME 交易日定義：美東 18:00 開盤起歸屬次一日（週日 18:00 -> 週一）
        if dt_ny.hour >= 18:
            cme_date = (dt_ny + timedelta(days=1)).strftime("%Y-%m-%d")
        else:
            cme_date = dt_ny.strftime("%Y-%m-%d")

        if cme_date not in sessions:
            sessions[cme_date] = {
                "date": cme_date, "open": round(o, 2), "high": round(h, 2),
                "low": round(l, 2), "close": round(c, 2), "volume": v,
                "bars": 1, "lastTs": ts,
            }
        else:
            s = sessions[cme_date]
            s["high"] = round(max(s["high"], h), 2)
            s["low"] = round(min(s["low"], l), 2)
            s["close"] = round(c, 2)
            s["volume"] += v
            s["bars"] += 1
            s["lastTs"] = ts

    if not sessions:
        return None

    sorted_days = [sessions[k] for k in sorted(sessions.keys())]
    for idx, d in enumerate(sorted_days):
        d["range"] = round(d["high"] - d["low"], 2)
        d["ref"] = sorted_days[idx - 1]["close"] if idx > 0 else d["open"]
        d["change"] = round(d["close"] - d["ref"], 2)
        d["changePct"] = round((d["change"] / d["ref"]) * 100, 2) if d["ref"] else 0.0

    current = sorted_days[-1]
    prev_complete = sorted_days[-2] if len(sorted_days) >= 2 else None
    now_ny = datetime.now(TZ_NY)
    last_bar_ny = datetime.fromtimestamp(current["lastTs"], tz=TZ_NY)

    return {
        "source": "yahoo_5m_cme",
        "symbol": "NQ=F",
        "name": "小那斯達克近月 (NQ)",
        "sessionPhase": get_us_session_phase(now_ny),
        "cmeDate": current["date"],
        "lastBarNY": last_bar_ny.strftime("%Y-%m-%d %H:%M ET"),
        "open": current["open"],
        "high": current["high"],
        "low": current["low"],
        "close": current["close"],
        "ref": current["ref"],
        "range": current["range"],
        "change": current["change"],
        "changePct": current["changePct"],
        "volume": current["volume"],
        "bars": current["bars"],
        "prevComplete": prev_complete,
        "recentDays": sorted_days[-5:],
    }


def fetch_us_nq_tv():
    """備援：TradingView Scanner CME_MINI:NQ1!"""
    payload = {
        "symbols": {"tickers": ["CME_MINI:NQ1!"]},
        "columns": ["open", "high", "low", "close", "volume", "change_abs", "change"],
    }
    resp = requests.post(TV_GLOBAL_SCAN_URL, json=payload, headers={**COMMON_HEADERS, "Content-Type": "application/json"}, timeout=(5, 10))
    resp.raise_for_status()
    rows = resp.json().get("data", [])
    if not rows:
        return None
    d = rows[0].get("d", [])
    if len(d) < 7:
        return None
    o, h, l, c, v, chg, chg_pct = (
        to_float(d[0]), to_float(d[1]), to_float(d[2]), to_float(d[3]),
        int(to_float(d[4]) or 0), to_float(d[5]), to_float(d[6]),
    )
    if not (c and h and l):
        return None
    ref = round(c - chg, 2) if chg is not None else (o or c)
    now_ny = datetime.now(TZ_NY)
    cme_date = (now_ny + timedelta(days=1)).strftime("%Y-%m-%d") if now_ny.hour >= 18 else now_ny.strftime("%Y-%m-%d")
    return {
        "source": "tradingview", "symbol": "NQ1!", "name": "小那斯達克近一 (TV)",
        "sessionPhase": get_us_session_phase(now_ny), "cmeDate": cme_date,
        "lastBarNY": now_ny.strftime("%Y-%m-%d %H:%M ET"),
        "open": round(o or ref, 2), "high": round(h, 2), "low": round(l, 2),
        "close": round(c, 2), "ref": ref, "range": round(h - l, 2),
        "change": round(chg or 0, 2), "changePct": round(chg_pct or 0, 2),
        "volume": v, "bars": 0, "prevComplete": None, "recentDays": [],
    }


def fetch_us_nq():
    for label, fn in [("Yahoo-NQ-5m", fetch_us_nq_yahoo), ("TV-NQ", fetch_us_nq_tv)]:
        try:
            q = fn()
            if q:
                print(f"[{label}] 小那抓價成功：{q['cmeDate']} C={q['close']} H={q['high']} L={q['low']} R={q['range']} ({q['sessionPhase']})")
                return q
        except Exception as e:
            print(f"[{label}] 小那抓取失敗（{type(e).__name__}: {e}），切換備援...")
    return None


# ==================== 美股科技權值股（單次批次 5 分鐘刷新） ====================

def fetch_us_leaders():
    try:
        payload = {
            "symbols": {"tickers": US_LEADER_TICKERS},
            "columns": [
                "name", "close", "change", "change_abs", "high", "low", "open",
                "volume", "premarket_close", "premarket_change",
                "postmarket_close", "postmarket_change",
            ],
        }
        resp = requests.post(TV_US_SCAN_URL, json=payload, headers={**COMMON_HEADERS, "Content-Type": "application/json"}, timeout=(5, 10))
        resp.raise_for_status()
        rows = resp.json().get("data", [])
        leaders = []
        for row in rows:
            d = row.get("d", [])
            if len(d) < 12 or not to_float(d[1]):
                continue
            close_p = round(to_float(d[1]), 2)
            pre_p = to_float(d[8])
            post_p = to_float(d[10])
            leaders.append({
                "symbol": d[0],
                "close": close_p,
                "changePct": round(to_float(d[2]) or 0, 2),
                "change": round(to_float(d[3]) or 0, 2),
                "high": round(to_float(d[4]) or close_p, 2),
                "low": round(to_float(d[5]) or close_p, 2),
                "open": round(to_float(d[6]) or close_p, 2),
                "volume": int(to_float(d[7]) or 0),
                "preClose": round(pre_p, 2) if pre_p else None,
                "preChangePct": round(to_float(d[9]), 2) if to_float(d[9]) is not None else None,
                "postClose": round(post_p, 2) if post_p else None,
                "postChangePct": round(to_float(d[11]), 2) if to_float(d[11]) is not None else None,
            })
        print(f"[TV-US-Leaders] 成功抓取 {len(leaders)} 檔美股權值股")
        return leaders
    except Exception as e:
        print(f"[TV-US-Leaders] 權值股抓取失敗（{type(e).__name__}: {e}）")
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
    prev = load_existing()

    # 1. 台指期（台灣休市空檔則保留前次有效台指資料）
    m_type = get_tw_market_type(now_tw)
    txf_quote = fetch_txf_quote(m_type) if m_type is not None else None

    # 2. 美股小那 & 權值股
    us_nq = fetch_us_nq()
    us_leaders = fetch_us_leaders()

    if not txf_quote and not us_nq and not us_leaders:
        print(f"[{now_tw.strftime('%H:%M:%S')}] 台美股皆無有效報價，略過更新。")
        return

    # 整理台指區塊
    trade_key = get_trading_date_key(now_tw)
    if txf_quote:
        is_new_cycle = prev.get("tradingCycle") != trade_key
        day_data = {} if is_new_cycle else prev.get("day", {})
        night_data = {} if is_new_cycle else prev.get("night", {})
        session_obj = {
            "open": txf_quote["open"], "high": txf_quote["high"],
            "low": txf_quote["low"], "close": txf_quote["close"],
            "ref": txf_quote["ref"], "volume": txf_quote["volume"],
        }
        if txf_quote["marketType"] == "day":
            day_data = session_obj
        else:
            night_data = session_obj

        highs = [d["high"] for d in (night_data, day_data) if d.get("high")]
        lows = [d["low"] for d in (night_data, day_data) if d.get("low")]
        full_data = {
            "open": night_data.get("open") or day_data.get("open") or txf_quote["open"],
            "high": max(highs) if highs else txf_quote["high"],
            "low": min(lows) if lows else txf_quote["low"],
            "close": txf_quote["close"],
            "ref": night_data.get("ref") or day_data.get("ref") or txf_quote["ref"],
            "volume": (night_data.get("volume", 0) or 0) + (day_data.get("volume", 0) or 0),
        }
        history = [] if is_new_cycle else prev.get("history", [])
        snap = {
            "time": now_tw.strftime("%H:%M"), "session": txf_quote["marketType"],
            "close": txf_quote["close"], "high": txf_quote["high"],
            "low": txf_quote["low"], "range": round(txf_quote["high"] - txf_quote["low"], 1),
        }
        if not history or history[0]["time"] != snap["time"] or history[0]["close"] != snap["close"]:
            history.insert(0, snap)
            history = history[:12]

        txf_block = {
            "tradingCycle": trade_key,
            "activeSession": txf_quote["marketType"],
            "source": txf_quote["source"],
            "symbol": txf_quote["symbol"],
            "name": txf_quote["name"],
            "day": day_data or full_data,
            "night": night_data,
            "full": full_data,
            "history": history,
        }
    else:
        txf_block = {
            "tradingCycle": prev.get("tradingCycle", trade_key),
            "activeSession": prev.get("activeSession", "closed"),
            "source": prev.get("source", "cached"),
            "symbol": prev.get("symbol", "TXF"),
            "name": prev.get("name", "台指近"),
            "day": prev.get("day", {}),
            "night": prev.get("night", {}),
            "full": prev.get("full", {}),
            "history": prev.get("history", []),
        }

    # 整理美股區塊
    prev_us = prev.get("us", {})
    if us_nq:
        prev_cme_date = prev_us.get("nq", {}).get("cmeDate")
        nq_history = [] if prev_cme_date != us_nq["cmeDate"] else prev_us.get("nqHistory", [])
        nq_snap = {
            "time": now_tw.strftime("%H:%M"),
            "phase": us_nq["sessionPhase"],
            "close": us_nq["close"],
            "high": us_nq["high"],
            "low": us_nq["low"],
            "range": us_nq["range"],
        }
        if not nq_history or nq_history[0]["time"] != nq_snap["time"] or nq_history[0]["close"] != nq_snap["close"]:
            nq_history.insert(0, nq_snap)
            nq_history = nq_history[:12]
    else:
        us_nq = prev_us.get("nq", {})
        nq_history = prev_us.get("nqHistory", [])

    output = {
        "updatedAt": now_tw.strftime("%Y-%m-%d %H:%M:%S"),
        **txf_block,
        "us": {
            "updatedAt": now_tw.strftime("%Y-%m-%d %H:%M:%S"),
            "nq": us_nq,
            "nqHistory": nq_history,
            "leaders": us_leaders if us_leaders is not None else prev_us.get("leaders", []),
        },
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"[{output['updatedAt']}] 已寫入 {OUTPUT_FILE}")


if __name__ == "__main__":
    main()

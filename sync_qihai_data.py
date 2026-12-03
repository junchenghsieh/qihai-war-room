#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
期海戰情室 v3.0｜當下即時快照 ＋ 週選未平倉大量區同步引擎 (sync_qihai_data.py)
--------------------------------------------------------------------
核心升級：
1. 隨時執行皆抓取「當下最新報價」：
   - 盤前（05:00～08:45）：自動抓期交所剛收盤之台指夜盤 OHLC，即時更新全盤最新價、日/週/月振幅與明日壘包基準
   - 盤中（08:45～13:45）：自動抓期交所台指即時快照 (mis.taifex.com.tw) ＋ 證交所加權指數即時報價 (mis.twse.com.tw)，
     動態重算今日已實現振幅、剩餘空間、即時正逆價差 (Basis / ΔBasis) 與本週/合約月位階
   - 美股與小那 (NQ=F)：即時合併 Yahoo Finance 最新電子盤/盤中報價 (regularMarketPrice)
2. 新增「週選未平倉大量區 (Weekly Option OI Wall)」：
   - 透過 FinMind TaiwanOptionDaily (TXO) 抓取近週/近月選擇權各履約價 Call/Put 未平倉量與「單日增減 (ΔOI)」
   - 內建期交所 OpenAPI (DailyMarketReportOpt) 自動備援，免 Token 亦可取得官方最新大量區
3. 零第三方套件依賴（純 Python 內建標準庫，免 pip install）
4. 自動輸出 qihai_latest.json，並直接寫入同資料夾的 index.html

使用方式：
   python sync_qihai_data.py
選用環境變數：
   FINMIND_TOKEN=你的免費Token（若遇到 FinMind 每小時次數限制可填入）
"""

import os
import re
import ssl
import json
import math
import time
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, date, timezone

FINMIND_TOKEN = os.environ.get("FINMIND_TOKEN", "").strip()
TZ_TW = timezone(timedelta(hours=8))

US_LEADERS = [
    {"symbol": "NVDA",  "name": "輝達",     "sector": "AI晶片"},
    {"symbol": "TSM",   "name": "台積電ADR", "sector": "晶圓代工"},
    {"symbol": "AVGO",  "name": "博通",     "sector": "AI網通"},
    {"symbol": "AAPL",  "name": "蘋果",     "sector": "消費科技"},
    {"symbol": "MSFT",  "name": "微軟",     "sector": "雲端軟體"},
    {"symbol": "META",  "name": "Meta",     "sector": "社群AI"},
    {"symbol": "AMZN",  "name": "亞馬遜",   "sector": "雲端電商"},
    {"symbol": "GOOGL", "name": "Alphabet", "sector": "搜尋AI"},
    {"symbol": "AMD",   "name": "超微",     "sector": "半導體"},
    {"symbol": "TSLA",  "name": "特斯拉",   "sector": "電動車"},
]

BASE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}

SSL_CTX = ssl.create_default_context()


def now_tw():
    return datetime.now(TZ_TW)


def safe_float(val, default=None):
    if val is None:
        return default
    s = str(val).strip().replace(",", "").replace("%", "")
    if not s or s in ("-", "--", "N/A", "null", "None"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


def safe_int(val, default=0):
    f = safe_float(val, None)
    return int(round(f)) if f is not None else default


def http_get_json(url, params=None, headers=None, timeout=20):
    if params:
        qs = urllib.parse.urlencode(params)
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{qs}"
    hdrs = dict(BASE_HEADERS)
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def http_post_json(url, payload_dict, headers=None, timeout=18):
    hdrs = dict(BASE_HEADERS)
    hdrs["Content-Type"] = "application/json;charset=UTF-8"
    if headers:
        hdrs.update(headers)
    body = json.dumps(payload_dict).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def third_weekday_of_month(year, month, weekday):
    """weekday: Monday=0 ... Wednesday=2 ... Friday=4"""
    d = date(year, month, 1)
    offset = (weekday - d.weekday()) % 7
    return d + timedelta(days=offset + 14)


def get_tx_settlement_cycle(ref_date_str):
    """計算指定日期所屬的台指期結算合約月（每月第三個星期三）"""
    d = datetime.strptime(ref_date_str, "%Y-%m-%d").date()
    settle_this = third_weekday_of_month(d.year, d.month, 2)
    if d <= settle_this:
        prev_y, prev_m = (d.year - 1, 12) if d.month == 1 else (d.year, d.month - 1)
        prev_settle = third_weekday_of_month(prev_y, prev_m, 2)
        return {
            "contract": f"TX {d.year}{d.month:02d}",
            "start": (prev_settle + timedelta(days=1)).isoformat(),
            "end": settle_this.isoformat(),
            "daysLeft": max(0, (settle_this - d).days),
        }
    else:
        next_y, next_m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
        next_settle = third_weekday_of_month(next_y, next_m, 2)
        return {
            "contract": f"TX {next_y}{next_m:02d}",
            "start": (settle_this + timedelta(days=1)).isoformat(),
            "end": next_settle.isoformat(),
            "daysLeft": max(0, (next_settle - d).days),
        }


def get_nq_contract_cycle(ref_date_str):
    """計算小那斯達克季合約週期（3/6/9/12 月第三個星期五）"""
    d = datetime.strptime(ref_date_str, "%Y-%m-%d").date()
    quarters = [3, 6, 9, 12]
    candidates = []
    for y in (d.year - 1, d.year, d.year + 1):
        for m in quarters:
            candidates.append((y, m, third_weekday_of_month(y, m, 4)))
    for i, (y, m, s_date) in enumerate(candidates):
        if d <= s_date:
            prev_s = candidates[i - 1][2] if i > 0 else s_date - timedelta(days=90)
            return {
                "contract": f"NQ {y}{m:02d}",
                "start": (prev_s + timedelta(days=1)).isoformat(),
                "end": s_date.isoformat(),
                "daysLeft": max(0, (s_date - d).days),
            }
    return {"contract": f"NQ {d.year}12", "start": ref_date_str, "end": ref_date_str, "daysLeft": 0}


def get_natural_week_cycle(ref_date_str):
    """自然交易週：週一至週五"""
    d = datetime.strptime(ref_date_str, "%Y-%m-%d").date()
    iso_y, iso_w, _ = d.isocalendar()
    monday = d - timedelta(days=d.weekday())
    friday = monday + timedelta(days=4)
    return {
        "week": f"{iso_y}-W{iso_w:02d}",
        "label": monday.strftime("%m/%d"),
        "start": monday.isoformat(),
        "end": friday.isoformat(),
        "daysLeft": max(0, (friday - d).days),
    }


def get_wed_settle_week_cycle(ref_date_str):
    """台指週選結算週：上週四至本週三（每週三結算）"""
    d = datetime.strptime(ref_date_str, "%Y-%m-%d").date()
    days_to_wed = (2 - d.weekday()) % 7
    settle_wed = d + timedelta(days=days_to_wed)
    start_thu = settle_wed - timedelta(days=6)
    return {
        "week": f"W結{settle_wed.strftime('%m/%d')}",
        "label": settle_wed.strftime("%m/%d"),
        "start": start_thu.isoformat(),
        "end": settle_wed.isoformat(),
        "daysLeft": max(0, (settle_wed - d).days),
    }


def build_weekly_candles(daily_rows, mode="natural", limit=20):
    cyc_fn = get_wed_settle_week_cycle if mode == "settle" else get_natural_week_cycle
    buckets = {}
    order = []
    for r in daily_rows:
        cyc = cyc_fn(r["date"])
        key = cyc["week"]
        v = max(r.get("volume", 1), 1)
        tp = (r["high"] + r["low"] + r["close"]) / 3.0
        if key not in buckets:
            buckets[key] = {
                "week": key, "label": cyc["label"],
                "start": cyc["start"], "end": cyc["end"],
                "lastDate": r["date"], "days": 1, "daysLeft": cyc["daysLeft"],
                "open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"],
                "volSum": v, "pvSum": tp * v,
            }
            order.append(key)
        else:
            b = buckets[key]
            b["high"] = max(b["high"], r["high"])
            b["low"] = min(b["low"], r["low"])
            b["close"] = r["close"]
            b["lastDate"] = r["date"]
            b["daysLeft"] = cyc["daysLeft"]
            b["days"] += 1
            b["volSum"] += v
            b["pvSum"] += tp * v

    res = []
    for key in order[-limit:]:
        b = buckets[key]
        rng = round(b["high"] - b["low"], 2)
        vwap = round(b["pvSum"] / b["volSum"], 2) if b["volSum"] > 0 else b["close"]
        pos = round(((b["close"] - b["low"]) / rng * 100), 1) if rng > 0 else 50.0
        res.append({
            "week": b["week"], "label": b["label"],
            "start": b["start"], "end": b["end"], "lastDate": b["lastDate"],
            "days": b["days"], "daysLeft": b["daysLeft"],
            "open": round(b["open"], 2), "high": round(b["high"], 2),
            "low": round(b["low"], 2), "close": round(b["close"], 2),
            "range": rng, "vwap": vwap, "posPct": pos,
        })
    return res


def build_monthly_candles(daily_rows, cycle_fn):
    buckets = {}
    order = []
    for r in daily_rows:
        cyc = cycle_fn(r["date"])
        key = cyc["contract"]
        v = max(r.get("volume", 1), 1)
        tp = (r["high"] + r["low"] + r["close"]) / 3.0
        if key not in buckets:
            buckets[key] = {
                "contract": key, "start": cyc["start"], "end": cyc["end"],
                "daysLeft": cyc["daysLeft"], "open": r["open"], "high": r["high"],
                "low": r["low"], "close": r["close"], "volSum": v, "pvSum": tp * v, "days": 1,
            }
            order.append(key)
        else:
            b = buckets[key]
            b["high"] = max(b["high"], r["high"])
            b["low"] = min(b["low"], r["low"])
            b["close"] = r["close"]
            b["daysLeft"] = cyc["daysLeft"]
            b["volSum"] += v
            b["pvSum"] += tp * v
            b["days"] += 1

    res = []
    for key in order[-4:]:
        b = buckets[key]
        rng = round(b["high"] - b["low"], 2)
        vwap = round(b["pvSum"] / b["volSum"], 2) if b["volSum"] > 0 else b["close"]
        pos = round(((b["close"] - b["low"]) / rng * 100), 1) if rng > 0 else 50.0
        res.append({
            "contract": b["contract"], "start": b["start"], "end": b["end"],
            "days": b["days"], "daysLeft": b["daysLeft"],
            "open": round(b["open"], 2), "high": round(b["high"], 2),
            "low": round(b["low"], 2), "close": round(b["close"], 2),
            "range": rng, "vwap": vwap, "posPct": pos,
        })
    return res


def synthesize_intraday_from_ohlc(bar, labels):
    o, h, l, c = bar["open"], bar["high"], bar["low"], bar["close"]
    v = max(bar.get("volume", 60000), 1000)
    rng = max(h - l, 1.0)
    clv = ((c - l) - (h - c)) / rng
    n = len(labels)
    bullish = c >= o

    prices = []
    for i in range(n):
        t = i / max(n - 1, 1)
        if bullish:
            if t < 0.25:
                p = o - (o - l) * (t / 0.25)
            elif t < 0.78:
                p = l + (h - l) * ((t - 0.25) / 0.53)
            else:
                p = h - (h - c) * ((t - 0.78) / 0.22)
        else:
            if t < 0.25:
                p = o + (h - o) * (t / 0.25)
            elif t < 0.78:
                p = h - (h - l) * ((t - 0.25) / 0.53)
            else:
                p = l + (c - l) * ((t - 0.78) / 0.22)
        wave = math.sin(i * 1.35) * rng * 0.025 * (1 - abs(2 * t - 1))
        p = max(l, min(h, p + wave))
        prices.append(round(p, 2))
    prices[0] = round(o, 2)
    prices[-1] = round(c, 2)

    pts = []
    cum_pv = 0.0
    cum_v = 0.0
    cum_delta = 0.0
    base_vol = v / n
    for i, lbl in enumerate(labels):
        u_weight = 1.45 if (i < 2 or i >= n - 2) else 0.85
        seg_v = base_vol * u_weight
        p = prices[i]
        prev_p = prices[i - 1] if i > 0 else o
        cum_pv += p * seg_v
        cum_v += seg_v
        vwap = cum_pv / cum_v
        step_dir = (p - prev_p) / rng
        seg_delta = seg_v * (step_dir * 0.65 + clv * 0.12)
        cum_delta += seg_delta
        pts.append({
            "t": lbl, "price": round(p, 2),
            "vwap": round(vwap, 2), "netDelta": int(round(cum_delta)),
        })
    return pts


def fetch_finmind(dataset, data_id, start_date):
    params = {"dataset": dataset, "data_id": data_id, "start_date": start_date}
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    res = http_get_json("https://api.finmindtrade.com/api/v4/data", params=params)
    if res.get("status") != 200 or not res.get("data"):
        raise RuntimeError(f"FinMind {dataset} 回傳異常: {res.get('msg', '無資料')}")
    return res["data"]


# ==============================================================================
# 即時快照引擎：期交所 MIS 台指即時/夜盤 + 證交所 MIS 加權指數 + 期交所 OpenAPI
# ==============================================================================
def normalize_taifex_date(d_str):
    if not d_str:
        return None
    s = re.sub(r"[^0-9]", "", str(d_str))
    if len(s) == 8:
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return None


def normalize_taifex_time(t_str):
    if not t_str:
        return ""
    s = re.sub(r"[^0-9]", "", str(t_str))
    if len(s) >= 6:
        return f"{s[:2]}:{s[2:4]}:{s[4:6]}"
    if len(s) == 4:
        return f"{s[:2]}:{s[2:4]}:00"
    return str(t_str)


def infer_trading_date_for_night(cdate_str, ctime_str):
    """
    判斷夜盤歸屬的「台指交易日」：
    - 若時間在 15:00～23:59：歸屬下一個平日（週五夜盤歸屬下週一）
    - 若時間在 00:00～05:30：歸屬當日（若為週六凌晨 00:00~05:00，歸屬下週一）
    """
    now = now_tw()
    if cdate_str:
        try:
            d = datetime.strptime(cdate_str, "%Y-%m-%d").date()
        except ValueError:
            d = now.date()
    else:
        d = now.date()

    hh = int(ctime_str[:2]) if (ctime_str and len(ctime_str) >= 2 and ctime_str[:2].isdigit()) else now.hour
    if hh >= 14:
        d = d + timedelta(days=1)
    # 週六、週日順延至週一
    while d.weekday() >= 5:
        d = d + timedelta(days=1)
    return d.isoformat()


def fetch_taifex_mis_quote(market_type="0"):
    """
    從期交所即時行情網 (mis.taifex.com.tw) 抓取台指期近月報價
    market_type: "0" = 日盤一般交易時段, "1" = 盤後(夜盤)交易時段
    """
    url = "https://mis.taifex.com.tw/futures/api/getQuoteList"
    payload = {
        "MarketType": str(market_type),
        "SymbolType": "F",
        "KindID": "1",
        "CID": "TXF",
        "ExpireMonth": "",
        "RowSize": "全部",
        "PageNo": "",
        "SortColumn": "",
        "AscDesc": "A",
    }
    headers = {
        "Origin": "https://mis.taifex.com.tw",
        "Referer": "https://mis.taifex.com.tw/futures/RegularSession/EquityIndices/FuturesDomestic/",
    }
    try:
        res = http_post_json(url, payload, headers=headers, timeout=14)
        qlist = (res.get("RtData") or {}).get("QuoteList") or []
        candidates = []
        for q in qlist:
            sid = str(q.get("SymbolID", "")).strip()
            cname = str(q.get("DispCName", "")).strip()
            # 排除現貨指數 (TXF-S) 與跨月價差單 (含 "/" 或長度異常)
            if not sid.startswith("TXF") or "-S" in sid or "/" in sid or "/" in cname:
                continue
            last_p = safe_float(q.get("CLastPrice"))
            open_p = safe_float(q.get("COpenPrice"))
            high_p = safe_float(q.get("CHighPrice"))
            low_p = safe_float(q.get("CLowPrice"))
            vol = safe_int(q.get("CTotalVolume"), 0)
            if last_p is None or last_p <= 0:
                continue
            if open_p is None or open_p <= 0:
                open_p = last_p
            if high_p is None or high_p <= 0:
                high_p = max(open_p, last_p)
            if low_p is None or low_p <= 0:
                low_p = min(open_p, last_p)
            cdate = normalize_taifex_date(q.get("CDate") or q.get("TradeDate"))
            ctime = normalize_taifex_time(q.get("CTime"))
            candidates.append({
                "symbolId": sid,
                "name": cname or sid,
                "open": round(open_p, 2),
                "high": round(max(high_p, open_p, last_p), 2),
                "low": round(min(low_p, open_p, last_p), 2),
                "close": round(last_p, 2),
                "volume": vol,
                "cdate": cdate,
                "ctime": ctime,
                "marketType": str(market_type),
            })
        if not candidates:
            return None
        # 選成交量最大的近月主力合約
        candidates.sort(key=lambda x: x["volume"], reverse=True)
        return candidates[0]
    except Exception as e:
        print(f"  [提示] 期交所 MIS (MarketType={market_type}) 即時查詢未取得: {e}")
        return None


def fetch_twse_mis_taiex():
    """從證交所即時系統 (mis.twse.com.tw) 抓取加權指數 (TAIEX) 即時報價"""
    ts_ms = int(time.time() * 1000)
    url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=tse_t00.tw&json=1&delay=0&_={ts_ms}"
    headers = {"Referer": "https://mis.twse.com.tw/stock/index.jsp"}
    try:
        res = http_get_json(url, headers=headers, timeout=12)
        arr = res.get("msgArray") or []
        if not arr:
            return None
        m = arr[0]
        last_p = safe_float(m.get("z"))
        if last_p is None or last_p <= 0:
            last_p = safe_float(m.get("y"))
        if last_p is None or last_p <= 0:
            return None
        open_p = safe_float(m.get("o")) or last_p
        high_p = safe_float(m.get("h")) or max(open_p, last_p)
        low_p = safe_float(m.get("l")) or min(open_p, last_p)
        dt = normalize_taifex_date(m.get("d"))
        tm = str(m.get("t", "")).strip()
        return {
            "date": dt,
            "time": tm,
            "open": round(open_p, 2),
            "high": round(high_p, 2),
            "low": round(low_p, 2),
            "close": round(last_p, 2),
        }
    except Exception as e:
        print(f"  [提示] 證交所 MIS 加權指數查詢未取得: {e}")
        return None


def fetch_taifex_openapi_latest_fut():
    """備援：期交所 OpenAPI 最新交易日期貨行情 (DailyMarketReportFut)"""
    try:
        rows = http_get_json("https://openapi.taifex.com.tw/v1/DailyMarketReportFut", timeout=22)
        if not isinstance(rows, list):
            return None, None
        best_day = None
        best_night = None
        for r in rows:
            if str(r.get("Contract", "")).strip() != "TX":
                continue
            cm = str(r.get("ContractMonth(Week)", "")).strip()
            if "/" in cm or len(cm) != 6 or not cm.isdigit():
                continue
            vol = safe_int(r.get("Volume"), 0)
            if vol <= 0:
                continue
            dt = normalize_taifex_date(r.get("Date"))
            o = safe_float(r.get("Open"))
            h = safe_float(r.get("High"))
            l = safe_float(r.get("Low"))
            c = safe_float(r.get("Last")) or safe_float(r.get("SettlementPrice"))
            if None in (dt, o, h, l, c):
                continue
            sess = str(r.get("TradingSession", "")).strip()
            item = {
                "date": dt, "contract": cm,
                "open": round(o, 2), "high": round(h, 2),
                "low": round(l, 2), "close": round(c, 2), "volume": vol,
            }
            if "盤後" in sess or "After" in sess:
                if not best_night or vol > best_night["volume"]:
                    best_night = item
            else:
                if not best_day or vol > best_day["volume"]:
                    best_day = item
        return best_day, best_night
    except Exception as e:
        print(f"  [提示] 期交所 OpenAPI 期貨備援未取得: {e}")
        return None, None


def fetch_taifex_pc_ratio():
    try:
        rows = http_get_json("https://openapi.taifex.com.tw/v1/PutCallRatio", timeout=15)
        if isinstance(rows, list) and rows:
            latest = rows[-1]
            for k in ("PutCallRatio", "買賣權未平倉量比率%", "PutCallOIRatio"):
                val = safe_float(latest.get(k))
                if val is not None:
                    return round(val, 2)
    except Exception as e:
        print(f"  [警告] 期交所 Put/Call Ratio 抓取失敗: {e}")
    return None


# ==============================================================================
# 週選未平倉大量區引擎 (Weekly Option OI Wall)
# ==============================================================================
def select_front_option_contract(contract_totals):
    """
    優先鎖定「最近到期」的週選/月選合約（例如 202612W1 或 202612）。
    排序規則：依 YYYYMM 與週次 (W1 < W2 < 月選(W3) < W4 < W5) 排最前且 OI > 10000。
    """
    def sort_key(code):
        c = str(code).strip().upper()
        m = re.match(r"^(\d{6})(?:W(\d))?$", c)
        if not m:
            return (999999, 9, c)
        ym = int(m.group(1))
        w = int(m.group(2)) if m.group(2) else 3  # 月選落在第 3 週
        return (ym, w, c)

    valid = [k for k, tot in contract_totals.items() if tot >= 5000 and re.match(r"^\d{6}(W\d)?$", str(k).strip().upper())]
    if not valid:
        valid = list(contract_totals.keys())
    if not valid:
        return None
    valid.sort(key=sort_key)
    return valid[0]


def format_option_wall(contract_code, data_date, cur_map, prev_map, ref_price, source_label):
    """整理 Call/Put 前三大未平倉、單日最大增減、與近價位分布圖資料"""
    calls = []
    puts = []
    tot_c = 0
    tot_p = 0

    for (strike, cp), oi in cur_map.items():
        prev_oi = prev_map.get((strike, cp), None)
        chg = (oi - prev_oi) if prev_oi is not None else 0
        item = {
            "strike": int(round(strike)),
            "oi": int(oi),
            "chg": int(chg),
            "dist": int(round(strike - ref_price)),
        }
        if cp == "call":
            calls.append(item)
            tot_c += oi
        else:
            puts.append(item)
            tot_p += oi

    # 近價外核心過濾（距離現價 ±1200 點內優先，避免 2000 點外深價外樂透單干擾）
    near_calls = [x for x in calls if -300 <= x["dist"] <= 1200] or calls
    near_puts = [x for x in puts if -1200 <= x["dist"] <= 300] or puts

    top_calls = sorted(near_calls, key=lambda x: x["oi"], reverse=True)[:3]
    top_puts = sorted(near_puts, key=lambda x: x["oi"], reverse=True)[:3]

    max_call_add = max(near_calls, key=lambda x: x["chg"]) if near_calls else None
    max_put_add = max(near_puts, key=lambda x: x["chg"]) if near_puts else None

    # 建構近價位履約價雙向分布（涵蓋上下各約 700 點，最多 13 個關鍵履約價）
    all_strikes = sorted({k[0] for k in cur_map.keys()})
    near_strikes = [s for s in all_strikes if abs(s - ref_price) <= 800]
    if len(near_strikes) > 13:
        # 挑出最靠近現價的 13 個履約價
        near_strikes = sorted(sorted(near_strikes, key=lambda s: abs(s - ref_price))[:13])

    profile = []
    for s in near_strikes:
        c_oi = cur_map.get((s, "call"), 0)
        p_oi = cur_map.get((s, "put"), 0)
        c_prev = prev_map.get((s, "call"), None)
        p_prev = prev_map.get((s, "put"), None)
        profile.append({
            "strike": int(round(s)),
            "callOI": int(c_oi),
            "putOI": int(p_oi),
            "callChg": int(c_oi - c_prev) if c_prev is not None else 0,
            "putChg": int(p_oi - p_prev) if p_prev is not None else 0,
        })

    return {
        "contract": f"TXO {contract_code}",
        "asOf": data_date,
        "source": source_label,
        "hasDelta": bool(prev_map),
        "totalCallOI": int(tot_c),
        "totalPutOI": int(tot_p),
        "pcRatioContract": round((tot_p / tot_c * 100), 1) if tot_c > 0 else None,
        "topCalls": top_calls,
        "topPuts": top_puts,
        "maxCallAdd": max_call_add,
        "maxPutAdd": max_put_add,
        "profile": profile,
    }


def fetch_weekly_option_oi(ref_price):
    """抓取台指週選/近月選擇權未平倉大量區（優先 FinMind 算單日 ΔOI，備援期交所 OpenAPI）"""
    print("[2/4] 抓取週選未平倉大量區（TXO Call/Put OI ＆ 單日增減 ΔOI）...")

    # 來源 1：FinMind TaiwanOptionDaily（含前一日可精算 ΔOI）
    try:
        start_dt = (now_tw() - timedelta(days=12)).strftime("%Y-%m-%d")
        opt_raw = fetch_finmind("TaiwanOptionDaily", "TXO", start_dt)
        by_date = {}
        for r in opt_raw:
            sess = str(r.get("trading_session", "position")).strip()
            if sess == "after_market":
                continue
            dt = r.get("date")
            cd = str(r.get("contract_date", "")).strip().upper()
            strike = safe_float(r.get("strike_price"))
            oi = safe_int(r.get("open_interest"), 0)
            cp_raw = str(r.get("call_put", "")).strip().lower()
            cp = "call" if cp_raw in ("call", "c", "買權") else ("put" if cp_raw in ("put", "p", "賣權") else None)
            if not dt or not cd or strike is None or cp is None:
                continue
            by_date.setdefault(dt, {}).setdefault(cd, {})[(strike, cp)] = oi

        dates = sorted(by_date.keys())
        if dates:
            latest_dt = dates[-1]
            prev_dt = dates[-2] if len(dates) >= 2 else None
            contract_totals = {cd: sum(m.values()) for cd, m in by_date[latest_dt].items()}
            front_cd = select_front_option_contract(contract_totals)
            if front_cd:
                cur_map = by_date[latest_dt][front_cd]
                prev_map = (by_date.get(prev_dt, {}) or {}).get(front_cd, {}) if prev_dt else {}
                wall = format_option_wall(front_cd, latest_dt, cur_map, prev_map, ref_price, "FinMind TXO (含 ΔOI)")
                c1 = wall["topCalls"][0] if wall["topCalls"] else {}
                p1 = wall["topPuts"][0] if wall["topPuts"] else {}
                print(f"  -> 週選大量區完成 ({wall['contract']}｜{latest_dt})："
                      f"最大壓 Call {c1.get('strike')} ({c1.get('oi',0):,}口, {c1.get('chg',0):+,}) / "
                      f"最大撐 Put {p1.get('strike')} ({p1.get('oi',0):,}口, {p1.get('chg',0):+,})")
                return wall
    except Exception as e:
        print(f"  [提示] FinMind TXO 未平倉未取得 ({e})，改用期交所 OpenAPI 備援...")

    # 來源 2：期交所官方 OpenAPI DailyMarketReportOpt（單日快照，免 Token）
    try:
        rows = http_get_json("https://openapi.taifex.com.tw/v1/DailyMarketReportOpt", timeout=28)
        if isinstance(rows, list) and rows:
            by_cd = {}
            latest_dt = None
            for r in rows:
                if str(r.get("Contract", "")).strip() != "TXO":
                    continue
                sess = str(r.get("TradingSession", "")).strip()
                if "盤後" in sess or "After" in sess:
                    continue
                cd = str(r.get("ContractMonth(Week)", "")).strip().upper()
                strike = safe_float(r.get("StrikePrice"))
                oi = safe_int(r.get("OpenInterest"), 0)
                cp_raw = str(r.get("CallPut", "")).strip().lower()
                cp = "call" if cp_raw in ("call", "c", "買權") else ("put" if cp_raw in ("put", "p", "賣權") else None)
                dt = normalize_taifex_date(r.get("Date"))
                if dt:
                    latest_dt = dt
                if not cd or strike is None or cp is None:
                    continue
                by_cd.setdefault(cd, {})[(strike, cp)] = oi

            contract_totals = {cd: sum(m.values()) for cd, m in by_cd.items()}
            front_cd = select_front_option_contract(contract_totals)
            if front_cd:
                wall = format_option_wall(
                    front_cd, latest_dt or now_tw().strftime("%Y-%m-%d"),
                    by_cd[front_cd], {}, ref_price, "TAIFEX OpenAPI (官方最新盤後)"
                )
                print(f"  -> 期交所 OpenAPI 週選大量區完成 ({wall['contract']}｜{wall['asOf']})")
                return wall
    except Exception as e:
        print(f"  [警告] 期交所 OpenAPI 週選備援亦失敗: {e}")

    return None


def upsert_daily_row(rows, new_row):
    """依日期更新或附加最新交易日 K 棒，確保按日期排序"""
    out = [dict(r) for r in rows]
    for i, r in enumerate(out):
        if r["date"] == new_row["date"]:
            out[i] = new_row
            return out
    out.append(new_row)
    out.sort(key=lambda x: x["date"])
    return out


def fetch_taiwan_data():
    print("[1/4] 抓取台指期 (TX) 歷史基準（近 200 天）＋ 當下最新即時/夜盤快照...")
    start_date = (now_tw() - timedelta(days=200)).strftime("%Y-%m-%d")

    tx_raw = fetch_finmind("TaiwanFuturesDaily", "TX", start_date)
    taiex_raw = fetch_finmind("TaiwanStockPrice", "TAIEX", start_date)

    taiex_map = {}
    for r in taiex_raw:
        taiex_map[r["date"]] = {
            "open": float(r["open"]), "high": float(r["max"]),
            "low": float(r["min"]), "close": float(r["close"]),
        }

    by_date_day = {}
    by_date_night = {}
    for r in tx_raw:
        cd = str(r.get("contract_date", "")).strip()
        if "/" in cd or len(cd) != 6 or not cd.isdigit():
            continue
        vol = safe_int(r.get("volume"), 0)
        if vol <= 0:
            continue
        dt = r["date"]
        sess = r.get("trading_session", "position")
        target = by_date_night if sess == "after_market" else by_date_day
        if dt not in target or vol > target[dt]["volume"]:
            target[dt] = {
                "date": dt, "contract": cd,
                "open": float(r["open"]), "high": float(r["max"]),
                "low": float(r["min"]), "close": float(r["close"]),
                "volume": vol, "oi": safe_int(r.get("open_interest"), 0),
            }

    sorted_dates = sorted(by_date_day.keys())
    if len(sorted_dates) < 20:
        raise RuntimeError(f"台指期有效交易日不足 ({len(sorted_dates)} 日)")

    day_rows = []
    full_rows = []
    for idx, dt in enumerate(sorted_dates):
        dbar = by_date_day[dt]
        spot = taiex_map.get(dt)
        b_close = round(dbar["close"] - spot["close"], 2) if spot else 0.0
        b_open = round(dbar["open"] - spot["open"], 2) if spot else 0.0

        day_rows.append({
            "date": dt, "open": dbar["open"], "high": dbar["high"],
            "low": dbar["low"], "close": dbar["close"],
            "range": round(dbar["high"] - dbar["low"], 2), "volume": dbar["volume"],
            "spotClose": spot["close"] if spot else dbar["close"],
            "basisOpen": b_open, "basisClose": b_close, "basisDelta": round(b_close - b_open, 2),
        })

        nbar = by_date_night.get(dt)
        if not nbar and idx > 0:
            nbar = by_date_night.get(sorted_dates[idx - 1])
        if nbar:
            f_open = nbar["open"]
            f_high = max(nbar["high"], dbar["high"])
            f_low = min(nbar["low"], dbar["low"])
            f_vol = nbar["volume"] + dbar["volume"]
        else:
            f_open, f_high, f_low, f_vol = dbar["open"], dbar["high"], dbar["low"], dbar["volume"]

        full_rows.append({
            "date": dt, "open": f_open, "high": f_high, "low": f_low, "close": dbar["close"],
            "range": round(f_high - f_low, 2), "volume": f_vol,
            "spotClose": spot["close"] if spot else dbar["close"],
            "basisOpen": b_open, "basisClose": b_close, "basisDelta": round(b_close - b_open, 2),
        })

    # ---- 疊加「當下最新快照」（期交所 MIS 日盤 / 夜盤 ＋ 證交所即時加權）----
    now = now_tw()
    today_str = now.strftime("%Y-%m-%d")
    last_hist_date = day_rows[-1]["date"]

    mis_day = fetch_taifex_mis_quote("0")
    mis_night = fetch_taifex_mis_quote("1")
    mis_spot = fetch_twse_mis_taiex()

    # 若 MIS 沒拿到，嘗試期交所 OpenAPI 補齊最新一個盤後日
    if not mis_day and not mis_night:
        oa_day, oa_night = fetch_taifex_openapi_latest_fut()
        if oa_day and oa_day["date"] > last_hist_date:
            mis_day = {**oa_day, "cdate": oa_day["date"], "ctime": "13:45:00", "marketType": "0"}
        if oa_night:
            mis_night = {**oa_night, "cdate": oa_night["date"], "ctime": "05:00:00", "marketType": "1"}

    day_snapshot_mode = "EOD"
    day_snapshot_label = f"盤後定盤 ({last_hist_date})"
    full_snapshot_mode = "EOD"
    full_snapshot_label = f"盤後定盤 ({last_hist_date})"

    # 1) 檢查日盤即時快照（日期 >= FinMind 最後一日）
    latest_spot_close = day_rows[-1]["spotClose"]
    latest_spot_open = day_rows[-1]["spotClose"]
    if mis_spot and mis_spot["close"] > 0:
        latest_spot_close = mis_spot["close"]
        latest_spot_open = mis_spot["open"]

    day_mis_date = (mis_day.get("cdate") or today_str) if mis_day else None
    if mis_day and day_mis_date >= last_hist_date:
        # 只有在台灣時間 08:45 以後，或 MIS 日期確實比 FinMind 新，才覆寫/新增日盤
        if day_mis_date > last_hist_date or (now.hour > 8 or (now.hour == 8 and now.minute >= 45)):
            use_spot_c = mis_spot["close"] if (mis_spot and (mis_spot.get("date") == day_mis_date or day_mis_date == today_str)) else latest_spot_close
            use_spot_o = mis_spot["open"] if (mis_spot and (mis_spot.get("date") == day_mis_date or day_mis_date == today_str)) else latest_spot_open
            b_close = round(mis_day["close"] - use_spot_c, 2)
            b_open = round(mis_day["open"] - use_spot_o, 2)
            new_day = {
                "date": day_mis_date,
                "open": mis_day["open"], "high": mis_day["high"],
                "low": mis_day["low"], "close": mis_day["close"],
                "range": round(mis_day["high"] - mis_day["low"], 2),
                "volume": mis_day["volume"],
                "spotClose": use_spot_c,
                "basisOpen": b_open, "basisClose": b_close, "basisDelta": round(b_close - b_open, 2),
            }
            day_rows = upsert_daily_row(day_rows, new_day)
            in_session = (day_mis_date == today_str) and ((8, 45) <= (now.hour, now.minute) < (13, 46))
            day_snapshot_mode = "REALTIME" if in_session else "EOD_LATEST"
            tm_short = (mis_day.get("ctime") or now.strftime("%H:%M"))[:5]
            day_snapshot_label = f"即時盤中 ({day_mis_date} {tm_short})" if in_session else f"最新定盤 ({day_mis_date} {tm_short})"
            print(f"  -> [即時快照] 台指日盤更新：{day_mis_date} {tm_short}｜收/現 {new_day['close']:.0f}｜振幅 {new_day['range']:.0f}｜價差 {b_close:+.1f}")

    # 2) 檢查夜盤快照（盤前 05:00~08:45 剛收盤，或夜間 15:00~05:00 交易中，或與今日日盤合併為即時全盤）
    if mis_night:
        night_trade_date = infer_trading_date_for_night(mis_night.get("cdate"), mis_night.get("ctime"))
        tm_n = (mis_night.get("ctime") or now.strftime("%H:%M"))[:5]
        # 情境 A：當日日盤已有（例如盤中 10:30），將對應夜盤與今日即時日盤合併成今日完整全盤
        if day_rows[-1]["date"] == night_trade_date:
            dbar = day_rows[-1]
            f_h = max(mis_night["high"], dbar["high"])
            f_l = min(mis_night["low"], dbar["low"])
            new_full = {
                "date": night_trade_date,
                "open": mis_night["open"], "high": f_h, "low": f_l, "close": dbar["close"],
                "range": round(f_h - f_l, 2), "volume": mis_night["volume"] + dbar["volume"],
                "spotClose": dbar["spotClose"], "basisOpen": dbar["basisOpen"],
                "basisClose": dbar["basisClose"], "basisDelta": dbar["basisDelta"],
            }
            full_rows = upsert_daily_row(full_rows, new_full)
            full_snapshot_mode = day_snapshot_mode
            full_snapshot_label = f"全盤即時 ({night_trade_date} {now.strftime('%H:%M')})" if day_snapshot_mode == "REALTIME" else f"全盤最新 ({night_trade_date})"
            print(f"  -> [即時快照] 台指全盤合併：{night_trade_date}｜現價 {new_full['close']:.0f}｜全盤振幅 {new_full['range']:.0f}")
        # 情境 B：日盤尚未開盤（例如 12/3 08:28 盤前，剛收完夜盤），將夜盤作為新交易日 (12/3) 全盤最新快照！
        elif night_trade_date > full_rows[-1]["date"]:
            prev_spot = day_rows[-1]["spotClose"]
            b_close = round(mis_night["close"] - prev_spot, 2)
            b_open = round(mis_night["open"] - prev_spot, 2)
            new_full = {
                "date": night_trade_date,
                "open": mis_night["open"], "high": mis_night["high"],
                "low": mis_night["low"], "close": mis_night["close"],
                "range": round(mis_night["high"] - mis_night["low"], 2),
                "volume": mis_night["volume"],
                "spotClose": prev_spot,
                "basisOpen": b_open, "basisClose": b_close, "basisDelta": round(b_close - b_open, 2),
            }
            full_rows = upsert_daily_row(full_rows, new_full)
            full_snapshot_mode = "NIGHT_SNAPSHOT"
            full_snapshot_label = f"夜盤快照 ({night_trade_date} 截 {tm_n})"
            print(f"  -> [夜盤快照] 納入最新夜盤為 {night_trade_date} 全盤：收 {new_full['close']:.0f}｜夜盤振幅 {new_full['range']:.0f} 點")

    # 3) 三大法人未平倉 & Put/Call Ratio（固定為最新盤後結算日）
    inst_info = {
        "date": last_hist_date,
        "foreignOI": 0, "foreignChg": 0,
        "trustOI": 0,   "trustChg": 0,
        "dealerOI": 0,  "dealerChg": 0,
        "pcRatio": fetch_taifex_pc_ratio(),
    }
    try:
        inst_start = (now_tw() - timedelta(days=25)).strftime("%Y-%m-%d")
        inst_raw = fetch_finmind("TaiwanFuturesInstitutionalInvestors", "TX", inst_start)
        by_dt_inst = {}
        for r in inst_raw:
            dt = r["date"]
            name = r.get("institutional_investors", "")
            net_oi = safe_int(
                r.get("open_interest_balance_net_volume")
                if r.get("open_interest_balance_net_volume") is not None
                else (safe_float(r.get("long_open_interest_balance_volume"), 0) -
                      safe_float(r.get("short_open_interest_balance_volume"), 0)),
                0,
            )
            by_dt_inst.setdefault(dt, {})[name] = net_oi

        inst_dates = sorted(by_dt_inst.keys())
        if inst_dates:
            cur = by_dt_inst[inst_dates[-1]]
            prev = by_dt_inst[inst_dates[-2]] if len(inst_dates) >= 2 else {}

            def pick(d_map, keywords):
                for k, v in d_map.items():
                    if any(w in k for w in keywords):
                        return v
                return 0

            f_now, f_prv = pick(cur, ["外資", "Foreign"]), pick(prev, ["外資", "Foreign"])
            t_now, t_prv = pick(cur, ["投信", "Investment_Trust"]), pick(prev, ["投信", "Investment_Trust"])
            d_now, d_prv = pick(cur, ["自營商", "Dealer"]), pick(prev, ["自營商", "Dealer"])

            inst_info.update({
                "date": inst_dates[-1],
                "foreignOI": f_now, "foreignChg": f_now - f_prv,
                "trustOI": t_now,   "trustChg": t_now - t_prv,
                "dealerOI": d_now,  "dealerChg": d_now - d_prv,
            })
    except Exception as e:
        print(f"  [警告] 三大法人未平倉抓取失敗: {e}")

    # 4) 週選未平倉大量區（使用最新台指價格作為參考軸心）
    ref_price_for_opt = full_rows[-1]["close"] if full_rows else day_rows[-1]["close"]
    option_wall = fetch_weekly_option_oi(ref_price_for_opt)

    day_labels = ["08:45", "09:15", "09:45", "10:15", "10:45", "11:15", "11:45", "12:15", "12:45", "13:15", "13:45"]
    full_labels = ["15:00", "18:00", "21:30", "00:00", "03:00", "05:00", "08:45", "10:00", "11:30", "12:45", "13:45"]

    return {
        "asOf": full_rows[-1]["date"],
        "dayAsOf": day_rows[-1]["date"],
        "status": "LIVE",
        "priceMode": full_snapshot_mode if full_rows[-1]["date"] > day_rows[-1]["date"] else day_snapshot_mode,
        "daySnapshotLabel": day_snapshot_label,
        "fullSnapshotLabel": full_snapshot_label,
        "source": "FinMind v4 + TAIFEX/TWSE MIS 即時快照",
        "day": {
            "history": day_rows[-25:],
            "weekly": build_weekly_candles(day_rows, mode="natural", limit=20),
            "weeklySettle": build_weekly_candles(day_rows, mode="settle", limit=20),
            "monthly": build_monthly_candles(day_rows, get_tx_settlement_cycle),
            "intraday": synthesize_intraday_from_ohlc(day_rows[-1], day_labels),
        },
        "full": {
            "history": full_rows[-25:],
            "weekly": build_weekly_candles(full_rows, mode="natural", limit=20),
            "weeklySettle": build_weekly_candles(full_rows, mode="settle", limit=20),
            "monthly": build_monthly_candles(full_rows, get_tx_settlement_cycle),
            "intraday": synthesize_intraday_from_ohlc(full_rows[-1], full_labels),
        },
        "institutional": inst_info,
        "optionWall": option_wall,
    }


def fetch_yahoo_chart(symbol, range_str="9mo", interval="1d"):
    enc = urllib.parse.quote(symbol, safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{enc}?range={range_str}&interval={interval}"
    data = http_get_json(url, timeout=18)
    result = data.get("chart", {}).get("result")
    if not result:
        raise RuntimeError(f"Yahoo Finance 無資料: {symbol}")
    r0 = result[0]
    meta = r0.get("meta", {})
    ts = r0.get("timestamp", [])
    quote = r0.get("indicators", {}).get("quote", [{}])[0]
    opens = quote.get("open", [])
    highs = quote.get("high", [])
    lows = quote.get("low", [])
    closes = quote.get("close", [])
    vols = quote.get("volume", [])

    rows = []
    for i, t in enumerate(ts):
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        v = vols[i] if i < len(vols) and vols[i] is not None else 0
        if None in (o, h, l, c):
            continue
        dt_str = datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d")
        rows.append({
            "ts": t, "date": dt_str,
            "open": round(float(o), 2), "high": round(float(h), 2),
            "low": round(float(l), 2), "close": round(float(c), 2),
            "range": round(float(h) - float(l), 2), "volume": int(v),
        })

    # 若為日線，利用 meta.regularMarketPrice 補齊最新電子盤/盤中即時價
    if interval == "1d" and rows and meta.get("regularMarketPrice") is not None:
        rmp = round(float(meta["regularMarketPrice"]), 2)
        rmh = safe_float(meta.get("regularMarketDayHigh"))
        rml = safe_float(meta.get("regularMarketDayLow"))
        rmt = meta.get("regularMarketTime")
        rm_date = datetime.fromtimestamp(rmt, tz=timezone.utc).strftime("%Y-%m-%d") if rmt else rows[-1]["date"]
        if rm_date == rows[-1]["date"]:
            rows[-1]["close"] = rmp
            if rmh is not None:
                rows[-1]["high"] = round(max(rows[-1]["high"], rmh, rmp), 2)
            if rml is not None and rml > 0:
                rows[-1]["low"] = round(min(rows[-1]["low"], rml, rmp), 2)
            rows[-1]["range"] = round(rows[-1]["high"] - rows[-1]["low"], 2)
        elif rm_date > rows[-1]["date"]:
            o_est = rows[-1]["close"]
            h_est = round(max(rmh or rmp, o_est, rmp), 2)
            l_est = round(min(rml or rmp, o_est, rmp), 2)
            rows.append({
                "ts": int(rmt or time.time()), "date": rm_date,
                "open": o_est, "high": h_est, "low": l_est, "close": rmp,
                "range": round(h_est - l_est, 2),
                "volume": safe_int(meta.get("regularMarketVolume"), 0),
            })

    return rows, meta


def fetch_us_data():
    print("[3/4] 抓取小那斯達克 (NQ=F 即時電子盤) 與那斯達克100 (^NDX)...")
    nq_rows, nq_meta = fetch_yahoo_chart("NQ=F", range_str="9mo", interval="1d")
    ndx_rows, _ = fetch_yahoo_chart("^NDX", range_str="9mo", interval="1d")
    ndx_map = {r["date"]: r for r in ndx_rows}
    last_ndx = ndx_rows[-1] if ndx_rows else None

    if len(nq_rows) < 20:
        raise RuntimeError("NQ=F 歷史日線不足 20 日")

    enriched_nq = []
    for r in nq_rows:
        sp = ndx_map.get(r["date"]) or last_ndx
        b_close = round(r["close"] - sp["close"], 2) if sp else 0.0
        b_open = round(r["open"] - sp["open"], 2) if sp else 0.0
        enriched_nq.append({
            **r,
            "spotClose": sp["close"] if sp else r["close"],
            "basisOpen": b_open, "basisClose": b_close, "basisDelta": round(b_close - b_open, 2),
        })

    nq_intraday = []
    try:
        intra_raw, _ = fetch_yahoo_chart("NQ=F", range_str="2d", interval="15m")
        if intra_raw:
            last_bars = intra_raw[-16:]
            cum_pv = 0.0
            cum_v = 0.0
            cum_delta = 0.0
            for b in last_bars:
                tp = (b["high"] + b["low"] + b["close"]) / 3.0
                v = max(b["volume"], 100)
                cum_pv += tp * v
                cum_v += v
                rng = max(b["high"] - b["low"], 0.25)
                clv = ((b["close"] - b["low"]) - (b["high"] - b["close"])) / rng
                cum_delta += clv * v
                lbl = datetime.fromtimestamp(b["ts"], tz=TZ_TW).strftime("%H:%M")
                nq_intraday.append({
                    "t": lbl, "price": b["close"],
                    "vwap": round(cum_pv / cum_v, 2), "netDelta": int(round(cum_delta)),
                })
    except Exception:
        pass

    if not nq_intraday:
        nq_labels = ["21:30", "22:30", "23:30", "00:30", "01:30", "02:30", "03:30", "04:00", "05:00"]
        nq_intraday = synthesize_intraday_from_ohlc(enriched_nq[-1], nq_labels)

    print("[4/4] 抓取美股 10 大權值股多週期表現...")
    leaders = []
    nq_1d = ((enriched_nq[-1]["close"] / enriched_nq[-2]["close"]) - 1) * 100 if len(enriched_nq) >= 2 else 0.0
    nq_5d = ((enriched_nq[-1]["close"] / enriched_nq[-6]["close"]) - 1) * 100 if len(enriched_nq) >= 6 else 0.0
    nq_20d = ((enriched_nq[-1]["close"] / enriched_nq[-21]["close"]) - 1) * 100 if len(enriched_nq) >= 21 else 0.0

    for item in US_LEADERS:
        sym = item["symbol"]
        try:
            rows, _ = fetch_yahoo_chart(sym, range_str="3mo", interval="1d")
            if len(rows) < 21:
                continue
            c0, c1, c5, c20 = rows[-1]["close"], rows[-2]["close"], rows[-6]["close"], rows[-21]["close"]
            chg1 = round(((c0 / c1) - 1) * 100, 2)
            chg5 = round(((c0 / c5) - 1) * 100, 2)
            chg20 = round(((c0 / c20) - 1) * 100, 2)
            rs = round((chg1 - nq_1d) * 0.4 + (chg5 - nq_5d) * 0.35 + (chg20 - nq_20d) * 0.25, 2)
            leaders.append({
                "symbol": sym, "name": item["name"], "sector": item["sector"],
                "price": round(c0, 2), "chg1d": chg1, "chg5d": chg5, "chg20d": chg20,
                "rs": rs, "asOf": rows[-1]["date"],
            })
            time.sleep(0.12)
        except Exception as e:
            print(f"  [警告] {sym} 抓取失敗: {e}")

    nq_weekly = build_weekly_candles(enriched_nq, mode="natural", limit=20)
    rmt = nq_meta.get("regularMarketTime")
    snap_tw = datetime.fromtimestamp(rmt, tz=TZ_TW).strftime("%m/%d %H:%M") if rmt else now_tw().strftime("%m/%d %H:%M")
    latest_us = enriched_nq[-1]["date"]
    print(f"  -> 美股完成！NQ 最新：{enriched_nq[-1]['close']:.2f} (台灣時間 {snap_tw})｜權值股：{len(leaders)}/10")

    return {
        "asOf": latest_us,
        "snapshotLabel": f"即時/最新 ({snap_tw})",
        "status": "LIVE",
        "source": "Yahoo Finance Chart API v8 (含即時報價)",
        "nq": {
            "history": enriched_nq[-25:],
            "weekly": nq_weekly,
            "monthly": build_monthly_candles(enriched_nq, get_nq_contract_cycle),
            "intraday": nq_intraday,
        },
        "leaders": leaders,
    }


def inject_into_html(html_path, payload):
    if not os.path.exists(html_path):
        return False
    with open(html_path, "r", encoding="utf-8") as f:
        content = f.read()

    # 以字串拼接產生標記，避免被自身內嵌於 HTML 字串時誤匹配
    start_marker = "/*" + "__QIHAI_EMBEDDED_DATA_START__" + "*/"
    end_marker = "/*" + "__QIHAI_EMBEDDED_DATA_END__" + "*/"
    pattern = re.compile(
        r"(?m)^[ \t]*" + re.escape(start_marker) + r"[ \t]*\r?\n.*?^[ \t]*" + re.escape(end_marker) + r"[ \t]*$",
        re.DOTALL,
    )
    if not pattern.search(content):
        return False

    json_str = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    replacement = f"{start_marker}\nconst EMBEDDED_DATA = {json_str};\n{end_marker}"
    updated = pattern.sub(lambda _: replacement, content, count=1)

    with open(html_path, "w", encoding="utf-8") as f:
        f.write(updated)
    return True


def main():
    print("=" * 68)
    print(f"  期海戰情室 v3.0｜當下即時快照 ＋ 週選大量區同步 ({now_tw().strftime('%Y-%m-%d %H:%M:%S')})")
    print("=" * 68)

    payload = {
        "version": "3.0",
        "generatedAt": now_tw().strftime("%Y-%m-%d %H:%M:%S"),
        "tw": None,
        "us": None,
    }

    try:
        payload["tw"] = fetch_taiwan_data()
    except Exception as e:
        print(f"  [錯誤] 台股資料抓取失敗：{e}")

    try:
        payload["us"] = fetch_us_data()
    except Exception as e:
        print(f"  [錯誤] 美股資料抓取失敗：{e}")

    if not payload["tw"] and not payload["us"]:
        print("\n[失敗] 台美股皆未成功抓取，請確認網路連線後再試。")
        return

    base_dir = os.path.dirname(os.path.abspath(__file__))
    json_path = os.path.join(base_dir, "qihai_latest.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n[完成] 已產出資料檔：{json_path}")

    injected_any = False
    for fname in ("index.html", "qihai_war_room-v3.html", "qihai_war_room-v2.html", "qihai_war_room.html"):
        html_path = os.path.join(base_dir, fname)
        if inject_into_html(html_path, payload):
            print(f"[完成] 已直接將最新數據寫入：{html_path}")
            injected_any = True

    if injected_any:
        print("       現在重新整理（或雙擊打開）index.html 即可檢視當下最新戰情！")
    else:
        print("[提示] 同資料夾未偵測到 index.html，請打開網頁並匯入 qihai_latest.json。")


if __name__ == "__main__":
    main()

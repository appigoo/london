"""
TSLA Daily Report Scheduler v3 - No X API Required
"""

import streamlit as st
import yfinance as yf
import requests
import feedparser
import pytz
from datetime import datetime
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

LONDON_TZ = pytz.timezone("Europe/London")


def get_secret(key: str, default: str = "") -> str:
    try:
        return st.secrets[key]
    except Exception:
        return default


def get_tsla_data() -> dict:
    ticker = yf.Ticker("TSLA")
    hist   = ticker.history(period="60d", interval="1d")
    if hist.empty:
        return {}

    close = hist["Close"]
    high  = hist["High"]
    low   = hist["Low"]
    vol   = hist["Volume"]

    sma20  = float(close.rolling(20).mean().iloc[-1])
    sma50  = float(close.rolling(50).mean().iloc[-1])
    sma200 = float(close.rolling(min(200, len(close))).mean().iloc[-1])

    delta = close.diff()
    gain  = delta.clip(lower=0).rolling(14).mean()
    loss  = (-delta.clip(upper=0)).rolling(14).mean()
    rs    = gain.iloc[-1] / loss.iloc[-1] if loss.iloc[-1] != 0 else 100
    rsi   = float(100 - 100 / (1 + rs))

    ema12    = close.ewm(span=12, adjust=False).mean()
    ema26    = close.ewm(span=26, adjust=False).mean()
    macd_val = float((ema12 - ema26).iloc[-1])
    macd_sig = float((ema12 - ema26).ewm(span=9, adjust=False).mean().iloc[-1])

    tr  = (high - low).combine(abs(high - close.shift()), max).combine(
              abs(low - close.shift()), max)
    atr = float(tr.rolling(14).mean().iloc[-1])

    hist_1y = ticker.history(period="1y", interval="1d")
    w52h = float(hist_1y["High"].max())
    w52l = float(hist_1y["Low"].min())

    avg_vol   = float(vol.rolling(20).mean().iloc[-1])
    last_vol  = float(vol.iloc[-1])
    vol_ratio = last_vol / avg_vol if avg_vol else 1.0

    price = float(close.iloc[-1])
    prev  = float(close.iloc[-2])
    pct   = (price - prev) / prev * 100

    def _date_str(idx_val) -> str:
        try:
            return idx_val.strftime("%m/%d")
        except Exception:
            return str(idx_val)[:5]

    price_date = _date_str(close.index[-1])
    prev_date  = _date_str(close.index[-2])

    bb_std = float(close.rolling(20).std().iloc[-1])
    bb_up  = sma20 + 2 * bb_std
    bb_dn  = sma20 - 2 * bb_std
    bb_pos = max(0.0, min(1.0, (price - bb_dn) / (bb_up - bb_dn))) if (bb_up - bb_dn) > 0 else 0.5

    return {
        "price": price, "prev_price": prev, "pct_change": pct,
        "price_date": price_date, "prev_date": prev_date,
        "sma20": sma20, "sma50": sma50, "sma200": sma200,
        "rsi": rsi, "macd": macd_val, "macd_signal": macd_sig,
        "atr": atr, "week52h": w52h, "week52l": w52l,
        "vol_ratio": vol_ratio, "bb_pos": bb_pos,
        "bb_up": bb_up, "bb_dn": bb_dn,
    }


def get_vix() -> float:
    try:
        h = yf.Ticker("^VIX").history(period="2d")
        return float(h["Close"].iloc[-1]) if not h.empty else 20.0
    except Exception:
        return 20.0


def get_spy_trend() -> float:
    try:
        h = yf.Ticker("SPY").history(period="10d")
        return float((h["Close"].iloc[-1] - h["Close"].iloc[-5]) / h["Close"].iloc[-5] * 100) if len(h) >= 5 else 0.0
    except Exception:
        return 0.0


BEARISH_KW = [
    "recall","investigation","nhtsa","lawsuit","fine","penalty","crash",
    "accident","death","miss","cut","downgrade","layoff","decline","fall",
    "drop","loss","delay","cancel","protest","boycott","sells","fraud",
    "violation","ban","block","tariff","probe","subpoena","sec",
]
BULLISH_KW = [
    "record","beat","upgrade","buy","outperform","delivery","launch","fsd",
    "autonomy","robotaxi","terafab","ai chip","contract","deal","approval",
    "surge","rally","breakthrough","milestone","partnership","expansion",
    "optimus","humanoid","gigafactory","new model","refresh",
]
FOMC_KW  = ["fed","fomc","federal reserve","powell","rate decision","rate cut","rate hike","inflation"]
NHTSA_KW = ["nhtsa","recall","investigation","safety","probe","crash","accident"]

MUSK_RSS_FEEDS = [
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=TSLA&region=US&lang=en-US",
    "https://electrek.co/feed/",
    "https://www.teslarati.com/feed/",
    "https://cleantechnica.com/feed/",
]
TSLA_RSS_FEEDS = [
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=TSLA&region=US&lang=en-US",
    "https://electrek.co/feed/",
    "https://www.teslarati.com/feed/",
]
TSLA_CORE_KW = ["tesla","tsla","elon musk","musk"]


def analyse_news() -> dict:
    headlines = []
    sentiment = 0
    fomc_hit  = False
    nhtsa_hit = False
    catalysts = []
    risks     = []
    seen      = set()

    for url in TSLA_RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:25]:
                title = entry.get("title", "").strip()
                if title in seen:
                    continue
                tl = title.lower()
                if not any(k in tl for k in TSLA_CORE_KW):
                    continue
                seen.add(title)
                headlines.append(title[:110])
                bear = sum(1 for k in BEARISH_KW if k in tl)
                bull = sum(1 for k in BULLISH_KW if k in tl)
                sentiment += bull - bear
                if any(k in tl for k in FOMC_KW):  fomc_hit  = True
                if any(k in tl for k in NHTSA_KW): nhtsa_hit = True
                if bull > bear:   catalysts.append(title[:85])
                elif bear > bull: risks.append(title[:85])
        except Exception:
            continue

    return {
        "headlines"      : headlines[:6],
        "sentiment_score": max(-10, min(10, sentiment)),
        "fomc_detected"  : fomc_hit,
        "nhtsa_detected" : nhtsa_hit,
        "catalysts"      : catalysts[:3],
        "risks"          : risks[:3],
    }


MUSK_BULLISH_SIGNALS = [
    ("fsd v", 3), ("full self-driving", 2), ("robotaxi", 3),
    ("terafab", 3), ("ai6", 2), ("optimus", 2), ("gigafactory", 1),
    ("record", 2), ("ahead of schedule", 3), ("milestone", 2),
    ("new model", 2), ("refresh", 1), ("breakthrough", 2), ("autonomy", 2),
]
MUSK_BEARISH_SIGNALS = [
    ("sells tesla", -4), ("sold tesla", -4), ("stepping down", -5),
    ("doge", -2), ("distracted", -2), ("protest", -3), ("boycott", -3),
    ("investigation", -3), ("recall", -3), ("lawsuit", -2),
    ("delays", -2), ("pushes back", -2),
]


def get_musk_sentiment_rss() -> dict:
    score     = 0
    summaries = []
    seen      = set()

    MUSK_DIRECT_KW  = ["musk","elon musk","elon says","elon confirms","elon tweets"]
    COMPETITOR_KW   = ["rivian","waymo","uber","cruise","zoox","baidu","xpeng","nio","byd",
                       "lucid","fisker","polestar","ford ev","gm ev","volkswagen ev"]
    HARD_BEARISH_KW = ["nhtsa","recall","investigation","probe","one step away","crash","death"]

    COMPETITOR_THREAT_KW = [
        ("invest", -2), ("billion", -2), ("million", -1), ("deploy", -2),
        ("launch", -1), ("expand", -1), ("partner", -1), ("deal", -1),
        ("fund", -2), ("raise", -1), ("contract", -1), ("approval", -2),
    ]
    COMPETITOR_PROBLEM_KW = [
        ("recall", +1), ("crash", +1), ("accident", +1), ("delay", +1),
        ("cancel", +1), ("bankrupt", +2), ("shutdown", +2),
        ("investigation", +1), ("fine", +1), ("layoff", +1),
    ]

    for url in MUSK_RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:30]:
                title = entry.get("title", "").strip()
                if title in seen:
                    continue
                tl = title.lower()

                is_direct_musk = any(k in tl for k in MUSK_DIRECT_KW)
                is_tesla_news  = any(k in tl for k in ["tesla","tsla"])
                has_competitor = any(k in tl for k in COMPETITOR_KW)

                if not (is_direct_musk or is_tesla_news or has_competitor):
                    continue

                seen.add(title)

                if has_competitor and not is_tesla_news and not is_direct_musk:
                    s = 0
                    for kw, weight in COMPETITOR_THREAT_KW:
                        if kw in tl:
                            s += weight
                    for kw, weight in COMPETITOR_PROBLEM_KW:
                        if kw in tl:
                            s += weight
                    if s != 0:
                        score += s
                        tag = "竞争威胁" if s < 0 else "竞品利空"
                        summaries.append(f"[{tag}] {title[:90]}")
                    continue

                if any(k in tl for k in HARD_BEARISH_KW):
                    score += -3
                    summaries.append(f"[WARNING] {title[:90]}")
                    continue

                s = 0
                for kw, weight in MUSK_BULLISH_SIGNALS:
                    if kw in tl:
                        if kw == "robotaxi" and has_competitor and not is_tesla_news:
                            continue
                        s += weight
                for kw, weight in MUSK_BEARISH_SIGNALS:
                    if kw in tl:
                        s += weight
                if s != 0:
                    score += s
                    tag = "UP" if s > 0 else "DN"
                    summaries.append(f"[{tag}] {title[:90]}")
        except Exception:
            continue

    return {
        "score"   : max(-10, min(10, score)),
        "snippets": summaries[:5],
        "source"  : "RSS keyword scoring (no X API needed)",
    }


def score_macro(vix, spy_5d, fomc):
    s = 12
    if vix < 16:      s += 8
    elif vix < 20:    s += 4
    elif vix < 25:    s += 0
    elif vix < 32:    s -= 5
    else:             s -= 9
    if spy_5d > 2:    s += 5
    elif spy_5d > 0:  s += 2
    elif spy_5d > -2: s -= 2
    else:             s -= 5
    if fomc:          s -= 4
    note = f"VIX {vix:.1f} | SPY 5d {spy_5d:+.1f}%{'  FOMC shock' if fomc else ''}"
    return max(0, min(25, s)), note


def score_systemic(vix, nhtsa, news_sent):
    s = 13
    if vix > 30:   s -= 7
    elif vix > 25: s -= 4
    elif vix < 18: s += 4
    if nhtsa:      s -= 6
    s += max(-5, min(5, news_sent))
    note = f"{'NHTSA WARNING  ' if nhtsa else ''}news sentiment {news_sent:+d}"
    return max(0, min(25, s)), note


def score_fundamental(data, nhtsa):
    s    = 13
    drop = (data["week52h"] - data["price"]) / data["week52h"] * 100
    if drop < 10:   s += 5
    elif drop < 25: s += 1
    elif drop < 40: s -= 3
    else:           s -= 6
    if nhtsa: s -= 5
    if data["vol_ratio"] > 1.5 and data["pct_change"] < 0: s -= 3
    elif data["vol_ratio"] > 1.5 and data["pct_change"] > 0: s += 2
    note = f"-{drop:.0f}% from 52W high | vol {data['vol_ratio']:.1f}x"
    return max(0, min(25, s)), note


def score_technical(data):
    s     = 12
    price = data["price"]
    above = sum([price > data["sma20"], price > data["sma50"], price > data["sma200"]])
    s    += (above - 1) * 3
    rsi   = data["rsi"]
    if 45 < rsi < 65:  s += 4
    elif rsi > 70:     s -= 3
    elif rsi < 30:     s += 3
    else:              s -= 2
    if data["macd"] > data["macd_signal"]: s += 4
    else:                                  s -= 3
    bp = data["bb_pos"]
    if bp > 0.8: s -= 2
    elif bp < 0.2: s += 2
    cross = "golden cross" if data["macd"] > data["macd_signal"] else "death cross"
    note = f"RSI {rsi:.0f} | MACD {cross} | {above}/3 MA above"
    return max(0, min(25, s)), note


def score_sentiment(musk_sc, news_sc, cats, risks):
    s  = 12
    s += max(-6, min(6, musk_sc))
    s += max(-4, min(4, news_sc))
    if cats:  s += min(3, len(cats))
    if risks: s -= min(3, len(risks))
    note = f"Musk signal {musk_sc:+d} | news {news_sc:+d}"
    return max(0, min(25, s)), note


def full_score(data, vix, spy_5d, news, musk):
    sm, nm  = score_macro(vix, spy_5d, news["fomc_detected"])
    ss, ns  = score_systemic(vix, news["nhtsa_detected"], news["sentiment_score"])
    sf, nf  = score_fundamental(data, news["nhtsa_detected"])
    st_, nt = score_technical(data)
    se, ne  = score_sentiment(musk["score"], news["sentiment_score"],
                               news["catalysts"], news["risks"])
    return {
        "total"    : sm + ss + sf + st_ + se,
        "macro"    : (sm, nm), "systemic": (ss, ns),
        "fund"     : (sf, nf), "tech"    : (st_, nt),
        "sentiment": (se, ne),
    }


def build_playbook(data, score):
    p    = data["price"]
    atr  = data["atr"]
    s20  = data["sma20"]
    s50  = data["sma50"]
    s200 = data["sma200"]

    s1_raw = max(s200, p - 1.5 * atr)
    s1     = round(min(s1_raw, p - 0.5 * atr), 2)
    s2     = round(min(p - 2.0 * atr, s1 - atr * 0.5), 2)
    r1_raw = min(s20, p + 1.2 * atr)
    r1     = round(max(r1_raw, p + 0.5 * atr), 2)
    r2_raw = min(s50, p + 2.0 * atr)
    r2     = round(max(r2_raw, r1 + atr * 0.3), 2)
    midpoint   = round((s1 + r1) / 2, 2)
    stop_long  = round(s1 - atr * 0.3, 2)
    stop_short = round(r2 + atr * 0.3, 2)
    stop_neut  = round(s1 - atr * 0.2, 2)

    if score >= 60:
        return {
            "bias" : "LONG",
            "entry": f"pullback to ${round(p-0.5*atr,2)}-${round(p-0.2*atr,2)}",
            "stop" : f"${stop_long} (below S1)",
            "t1"   : f"${r1} (R1)", "t2": f"${r2} (R2)",
            "s1":s1,"s2":s2,"r1":r1,"r2":r2,
        }
    elif score >= 45:
        return {
            "bias" : "NEUTRAL",
            "entry": f"buy at ${s1} / sell at ${r1}",
            "stop" : f"long below ${stop_neut} | short above ${stop_short}",
            "t1"   : f"long target ${r1} | short target ${s1}",
            "t2"   : f"mid-range ${midpoint} (partial exit)",
            "s1":s1,"s2":s2,"r1":r1,"r2":r2,
        }
    else:
        return {
            "bias" : "SHORT",
            "entry": f"bounce to ${r1}-${r2}",
            "stop" : f"${stop_short} (above R2)",
            "t1"   : f"${s1} (S1)", "t2": f"${s2} (S2)",
            "s1":s1,"s2":s2,"r1":r1,"r2":r2,
        }


BARS = ["empty","1bar","2bar","3bar","4bar","5bar"]

def pbar(s, mx=25):
    idx = min(5, max(0, round(s / mx * 5)))
    return ["[    ]","[*   ]","[**  ]","[*** ]","[****]","[*****]"][idx]

def direction(t):
    if t >= 70: return "STRONG BULL"
    if t >= 58: return "BULL"
    if t >= 48: return "NEUTRAL-BULL"
    if t >= 38: return "NEUTRAL-BEAR"
    if t >= 28: return "BEAR"
    return "STRONG BEAR"

def probabilities(t):
    bull = max(10, min(85, t))
    neut = max(5, 20 - abs(t - 50))
    bear = 100 - bull - neut
    return bear, bull, neut


def generate_report() -> str:
    now      = datetime.now(LONDON_TZ)
    date_str = now.strftime("%Y-%m-%d %H:%M")
    weekday  = ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"][now.weekday()]

    data = get_tsla_data()
    if not data:
        return "ERROR: Failed to fetch TSLA data. Check yfinance connection."

    vix    = get_vix()
    spy_5d = get_spy_trend()
    news   = analyse_news()
    musk   = get_musk_sentiment_rss()

    sc     = full_score(data, vix, spy_5d, news, musk)
    total  = sc["total"]
    pb     = build_playbook(data, total)
    bear_p, bull_p, neut_p = probabilities(total)

    rsi_lbl  = f"{data['rsi']:.0f} {'OVERBOUGHT' if data['rsi']>70 else 'OVERSOLD' if data['rsi']<30 else 'neutral'}"
    macd_lbl = f"{'golden cross' if data['macd']>data['macd_signal'] else 'death cross'} ({data['macd']:+.1f})"
    vol_lbl  = f"{'HIGH VOL' if data['vol_ratio']>1.5 else 'low vol' if data['vol_ratio']<0.7 else 'normal'} ({data['vol_ratio']:.1f}x)"
    above_ma = sum([data["price"]>data["sma20"], data["price"]>data["sma50"], data["price"]>data["sma200"]])
    bb_pct   = int(data["bb_pos"] * 100)
    bb_lbl   = f"BB {'upper' if data['bb_pos']>0.8 else 'lower' if data['bb_pos']<0.2 else 'mid'} ({bb_pct}%)"

    if musk["snippets"]:
        musk_lines = "\n".join(f"  - {s}" for s in musk["snippets"])
    else:
        musk_lines = "  - No Musk/Tesla signals in last 24h"

    cat_txt  = "\n".join(f"  [+] {c}" for c in news["catalysts"]) or "  No positive catalysts"
    risk_txt = "\n".join(f"  [-] {r}" for r in news["risks"])     or "  No negative events"

    alerts = []
    if news["fomc_detected"]:  alerts.append("FOMC/Fed shock detected")
    if news["nhtsa_detected"]: alerts.append("NHTSA/recall news detected")
    alert_line = "  " + " | ".join(alerts) if alerts else "  No major event alerts"

    report = (
        "TSLA Daily Report | " + date_str + " (" + weekday + ", London)\n"
        "========================\n\n"
        "PRICE\n"
        "  " + data['price_date'] + " close: $" + f"{data['price']:.2f}" + " (latest)\n"
        "  " + data['prev_date'] + " close: $" + f"{data['prev_price']:.2f}" + "  " + ('+' if data['pct_change']>=0 else '') + f"{data['pct_change']:.2f}%\n"
        "  VIX: " + f"{vix:.1f}" + "  |  SPY 5d: " + f"{spy_5d:+.1f}%\n\n"
        "========================\n"
        "SCORE: " + str(total) + "/100  " + direction(total) + "\n"
        "  Bull " + str(bull_p) + "%  |  Bear " + str(bear_p) + "%  |  Neutral " + str(neut_p) + "%\n\n"
        "  Macro      " + pbar(sc['macro'][0]) + "  " + str(sc['macro'][0]) + "/25\n"
        "   -> " + sc['macro'][1] + "\n"
        "  Systemic   " + pbar(sc['systemic'][0]) + "  " + str(sc['systemic'][0]) + "/25\n"
        "   -> " + sc['systemic'][1] + "\n"
        "  Fundamental" + pbar(sc['fund'][0]) + "  " + str(sc['fund'][0]) + "/25\n"
        "   -> " + sc['fund'][1] + "\n"
        "  Technical  " + pbar(sc['tech'][0]) + "  " + str(sc['tech'][0]) + "/25\n"
        "   -> " + sc['tech'][1] + "\n"
        "  Sentiment  " + pbar(sc['sentiment'][0]) + "  " + str(sc['sentiment'][0]) + "/25\n"
        "   -> " + sc['sentiment'][1] + "\n\n"
        "========================\n"
        "TECHNICALS\n"
        "  RSI(14): " + rsi_lbl + "\n"
        "  MACD: " + macd_lbl + "\n"
        "  Volume: " + vol_lbl + "\n"
        "  MA: " + str(above_ma) + "/3 above  |  " + bb_lbl + "\n"
        "  ATR(14): " + f"{data['atr']:.2f}" + "  |  52W " + f"{data['week52h']:.0f}/{data['week52l']:.0f}" + "\n\n"
        "========================\n"
        "KEY LEVELS\n"
        "  R2: $" + str(pb['r2']) + "  (50-SMA=" + f"{data['sma50']:.1f}" + ")\n"
        "  R1: $" + str(pb['r1']) + "  (20-SMA=" + f"{data['sma20']:.1f}" + ")\n"
        "  -- " + data['price_date'] + " close $" + f"{data['price']:.2f}" + " --\n"
        "  S1: $" + str(pb['s1']) + "  (200-SMA=" + f"{data['sma200']:.1f}" + ")\n"
        "  S2: $" + str(pb['s2']) + "  (2xATR)\n\n"
        "========================\n"
        "PLAYBOOK (" + pb['bias'] + ")\n"
        "  Entry:  " + pb['entry'] + "\n"
        "  Stop:   " + pb['stop'] + "\n"
        "  Target1:" + pb['t1'] + "\n"
        "  Target2:" + pb['t2'] + "\n\n"
        "========================\n"
        "MUSK/TESLA SIGNAL: " + f"{musk['score']:+d}" + "/10\n"
        "  [" + musk['source'] + "]\n"
        + musk_lines + "\n\n"
        "========================\n"
        "CATALYSTS & RISKS\n"
        + cat_txt + "\n"
        + risk_txt + "\n\n"
        "ALERTS\n"
        + alert_line + "\n\n"
        "========================\n"
        "For reference only. Not investment advice."
    )

    return report


def send_telegram(text: str) -> tuple:
    token   = get_secret("TELEGRAM_BOT_TOKEN")
    chat_id = get_secret("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False, "Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID"
    try:
        r = requests.post(
            "https://api.telegram.org/bot" + token + "/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
            timeout=15,
        )
        return (True, "OK") if r.status_code == 200 else (False, "HTTP " + str(r.status_code))
    except Exception as e:
        return False, str(e)


def daily_report_job():
    print("[Scheduler] triggered @ " + str(datetime.now(LONDON_TZ)))
    try:
        report  = generate_report()
        ok, msg = send_telegram(report)
        status  = "OK" if ok else "FAILED: " + msg
        ts      = datetime.now(LONDON_TZ).strftime("%Y-%m-%d %H:%M:%S")
        st.session_state["last_report"]      = report
        st.session_state["last_report_time"] = ts
        st.session_state["last_status"]      = status
        print("[Scheduler] " + status)
    except Exception as e:
        print("[Scheduler Error] " + str(e))


@st.cache_resource
def start_scheduler():
    scheduler = BackgroundScheduler(timezone=LONDON_TZ)
    scheduler.add_job(
        daily_report_job,
        trigger=CronTrigger(hour=7, minute=0, timezone=LONDON_TZ),
        id="tsla_daily",
        replace_existing=True,
    )
    scheduler.start()
    print("[Scheduler] started - fires daily 07:00 London")
    return scheduler


def main():
    st.set_page_config(page_title="TSLA Daily Report", page_icon="🚗", layout="centered")

    for k, v in [("last_report",""), ("last_report_time","--"), ("last_status","--")]:
        if k not in st.session_state:
            st.session_state[k] = v

    scheduler = start_scheduler()

    st.title("TSLA Daily Report Scheduler v3")
    st.caption("London time: " + datetime.now(LONDON_TZ).strftime("%Y-%m-%d %H:%M:%S") + "  (no X API required)")

    c1, c2, c3 = st.columns(3)
    c1.metric("Scheduler", "RUNNING" if scheduler.running else "STOPPED")
    c2.metric("Last sent", st.session_state["last_report_time"])
    c3.metric("Status",    st.session_state["last_status"])

    st.divider()

    col_a, col_b, col_c = st.columns(3)
    with col_a:
        if st.button("Send Telegram now", use_container_width=True):
            with st.spinner("Generating..."):
                daily_report_job()
            st.rerun()
    with col_b:
        if st.button("Preview only", use_container_width=True):
            with st.spinner("Generating..."):
                st.session_state["last_report"] = generate_report()
            st.rerun()
    with col_c:
        if st.button("Refresh", use_container_width=True):
            st.rerun()

    if st.session_state["last_report"]:
        st.divider()
        st.subheader("Report preview")
        st.code(st.session_state["last_report"], language=None)

    st.divider()
    for job in scheduler.get_jobs():
        if job.next_run_time:
            nxt = job.next_run_time.astimezone(LONDON_TZ).strftime("%Y-%m-%d %H:%M %Z")
            st.info("Next send: " + nxt)

    with st.expander("Setup"):
        st.markdown(
            "**.streamlit/secrets.toml**\n"
            "```toml\n"
            "TELEGRAM_BOT_TOKEN = \"your_token\"\n"
            "TELEGRAM_CHAT_ID   = \"your_chat_id\"\n"
            "```\n\n"
            "**requirements.txt**\n"
            "```\n"
            "apscheduler>=3.10.0\n"
            "yfinance>=0.2.36\n"
            "feedparser>=6.0.11\n"
            "pytz>=2024.1\n"
            "requests>=2.31.0\n"
            "```\n\n"
            "Get Telegram Chat ID: message @userinfobot\n\n"
            "Prevent sleep: use UptimeRobot to ping your app URL every 5 min (free)"
        )


if __name__ == "__main__":
    main()

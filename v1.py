"""
TSLA 每日早报自动化系统 v3 — 无需 X API 版本
=====================================================
马斯克推文情绪改为：
  • 抓取 Elon Musk 相关 RSS/新闻源
  • 关键词权重评分替代 Twitter API
  • 完全免费，零付费 API 依赖

仅需 Streamlit Secrets:
  TELEGRAM_BOT_TOKEN = "..."
  TELEGRAM_CHAT_ID   = "..."

requirements.txt:
  apscheduler>=3.10.0
  yfinance>=0.2.36
  feedparser>=6.0.11
  requests>=2.31.0
  pytz>=2024.1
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


# ─────────────────────────────────────────────
# 1. Secrets
# ─────────────────────────────────────────────
def get_secret(key: str, default: str = "") -> str:
    try:
        return st.secrets[key]
    except Exception:
        return default


# ─────────────────────────────────────────────
# 2. 价格 & 技术指标
# ─────────────────────────────────────────────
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

    # 取实际交易日期（index 可能是 tz-aware，统一转为日期字符串）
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
    # 限制 0~1，价格跌破下轨时避免负数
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


# ─────────────────────────────────────────────
# 3. 关键词词典
# ─────────────────────────────────────────────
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

# Musk 专属 RSS 源（无需 API）
MUSK_RSS_FEEDS = [
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=TSLA&region=US&lang=en-US",
    "https://electrek.co/feed/",
    "https://www.teslarati.com/feed/",
    "https://cleantechnica.com/feed/",
]
MUSK_SIGNAL_KW = [
    "musk says","musk tweets","musk posts","musk announces","musk confirms",
    "elon says","elon tweets","elon posts","elon announces",
    "musk terafab","musk fsd","musk robotaxi","musk optimus",
    "musk ai","musk tesla","elon tesla",
]

# Tesla RSS 源
TSLA_RSS_FEEDS = [
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=TSLA&region=US&lang=en-US",
    "https://electrek.co/feed/",
    "https://www.teslarati.com/feed/",
]


# ─────────────────────────────────────────────
# 4. 新闻分析（TSLA + FOMC + NHTSA）
# ─────────────────────────────────────────────
TSLA_CORE_KW = ["tesla","tsla","elon musk","musk"]   # 必须直接涉及 TSLA/Musk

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

                # 必须直接提及 Tesla 或 Musk（过滤 Toyota、Rivian 等无关EV新闻）
                if not any(k in tl for k in TSLA_CORE_KW):
                    continue

                seen.add(title)
                headlines.append(title[:110])

                bear = sum(1 for k in BEARISH_KW if k in tl)
                bull = sum(1 for k in BULLISH_KW if k in tl)
                sentiment += bull - bear

                if any(k in tl for k in FOMC_KW):  fomc_hit  = True
                if any(k in tl for k in NHTSA_KW): nhtsa_hit = True

                # 催化剂/风险判断：净多/净空才分类，平局忽略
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


# ─────────────────────────────────────────────
# 5. 马斯克情绪（RSS 关键词替代 X API）
# ─────────────────────────────────────────────
MUSK_BULLISH_SIGNALS = [
    ("fsd v", 3),           # FSD 新版本
    ("full self-driving", 2),
    ("robotaxi", 3),
    ("terafab", 3),
    ("ai6", 2),
    ("optimus", 2),
    ("gigafactory", 1),
    ("record", 2),
    ("ahead of schedule", 3),
    ("milestone", 2),
    ("new model", 2),
    ("refresh", 1),
    ("breakthrough", 2),
    ("autonomy", 2),
]
MUSK_BEARISH_SIGNALS = [
    ("sells tesla", -4),
    ("sold tesla", -4),
    ("stepping down", -5),
    ("doge", -2),
    ("distracted", -2),
    ("protest", -3),
    ("boycott", -3),
    ("investigation", -3),
    ("recall", -3),
    ("lawsuit", -2),
    ("delays", -2),
    ("pushes back", -2),
]


def get_musk_sentiment_rss() -> dict:
    """
    从新闻 RSS 提取马斯克/Tesla 直接相关标题，
    用权重表计算情绪 -10…+10。无需任何 API key。
    """
    score     = 0
    summaries = []
    seen      = set()

    MUSK_DIRECT_KW  = ["musk","elon musk","elon says","elon confirms","elon tweets"]
    COMPETITOR_KW   = ["rivian","waymo","uber","cruise","zoox","baidu","xpeng","nio","byd",
                       "lucid","fisker","polestar","ford ev","gm ev","volkswagen ev"]
    HARD_BEARISH_KW = ["nhtsa","recall","investigation","probe","one step away","crash","death"]

    # 竞争对手威胁信号：融资/扩张对 TSLA 是负面
    COMPETITOR_THREAT_KW = [
        ("invest", -2),       # Uber invest $1B in Rivian
        ("billion", -2),      # $X billion deal
        ("million", -1),      # $X million funding
        ("deploy", -2),       # deploy robotaxis
        ("launch", -1),       # launch new EV
        ("expand", -1),       # expand fleet
        ("partner", -1),      # partnership
        ("deal", -1),         # deal signed
        ("fund", -2),         # funding round
        ("raise", -1),        # raise capital
        ("contract", -1),     # win contract
        ("approval", -2),     # regulatory approval
    ]

    # 竞争对手出问题：对 TSLA 轻微正面
    COMPETITOR_PROBLEM_KW = [
        ("recall", +1),
        ("crash", +1),
        ("accident", +1),
        ("delay", +1),
        ("cancel", +1),
        ("bankrupt", +2),
        ("shutdown", +2),
        ("investigation", +1),
        ("fine", +1),
        ("layoff", +1),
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

                # ── 竞争对手主角新闻（Tesla 未出现）──
                if has_competitor and not is_tesla_news and not is_direct_musk:
                    s = 0
                    for kw, weight in COMPETITOR_THREAT_KW:
                        if kw in tl:
                            s += weight   # 竞争对手扩张 → 负分
                    for kw, weight in COMPETITOR_PROBLEM_KW:
                        if kw in tl:
                            s += weight   # 竞争对手出问题 → 正分
                    if s != 0:
                        score += s
                        tag = "🔴竞争威胁" if s < 0 else "🟡竞品利空"
                        summaries.append(f"[{tag}] {title[:90]}")
                    continue

                # ── Tesla/Musk 直接相关新闻 ──
                # 硬性利空：NHTSA/recall 直接赋负分，不被正词抵消
                if any(k in tl for k in HARD_BEARISH_KW):
                    s = -3
                    score += s
                    summaries.append(f"[⚠️] {title[:90]}")
                    continue

                # 正常加权评分
                s = 0
                for kw, weight in MUSK_BULLISH_SIGNALS:
                    if kw in tl:
                        # robotaxi 若标题主角是竞争对手则不加分
                        if kw == "robotaxi" and has_competitor and not is_tesla_news:
                            continue
                        s += weight
                for kw, weight in MUSK_BEARISH_SIGNALS:
                    if kw in tl:
                        s += weight

                if s != 0:
                    score += s
                    tag = "🟢" if s > 0 else "🔴"
                    summaries.append(f"[{tag}] {title[:90]}")

        except Exception:
            continue

    score = max(-10, min(10, score))
    return {
        "score"   : score,
        "snippets": summaries[:5],
        "source"  : "RSS关键词评分（无需X API）",
    }


# ─────────────────────────────────────────────
# 6. 五维度评分模型
# ─────────────────────────────────────────────
def score_macro(vix, spy_5d, fomc) -> tuple[int, str]:
    s = 12
    if vix < 16:     s += 8
    elif vix < 20:   s += 4
    elif vix < 25:   s += 0
    elif vix < 32:   s -= 5
    else:            s -= 9
    if spy_5d > 2:   s += 5
    elif spy_5d > 0: s += 2
    elif spy_5d > -2:s -= 2
    else:            s -= 5
    if fomc:         s -= 4
    note = f"VIX {vix:.1f} | SPY 5日 {spy_5d:+.1f}%{'  ⚡FOMC冲击' if fomc else ''}"
    return max(0, min(25, s)), note


def score_systemic(vix, nhtsa, news_sent) -> tuple[int, str]:
    s = 13
    if vix > 30:   s -= 7
    elif vix > 25: s -= 4
    elif vix < 18: s += 4
    if nhtsa:      s -= 6
    s += max(-5, min(5, news_sent))
    note = f"{'NHTSA⚠️  ' if nhtsa else ''}新闻情绪 {news_sent:+d}"
    return max(0, min(25, s)), note


def score_fundamental(data, nhtsa) -> tuple[int, str]:
    s    = 13
    drop = (data["week52h"] - data["price"]) / data["week52h"] * 100
    if drop < 10:   s += 5
    elif drop < 25: s += 1
    elif drop < 40: s -= 3
    else:           s -= 6
    if nhtsa: s -= 5
    if data["vol_ratio"] > 1.5 and data["pct_change"] < 0: s -= 3
    elif data["vol_ratio"] > 1.5 and data["pct_change"] > 0: s += 2
    note = f"距52W高 -{drop:.0f}% | 量比 {data['vol_ratio']:.1f}x"
    return max(0, min(25, s)), note


def score_technical(data) -> tuple[int, str]:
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
    note = f"RSI {rsi:.0f} | MACD {'金叉✅' if data['macd']>data['macd_signal'] else '死叉❌'} | {above}/3 MA上方"
    return max(0, min(25, s)), note


def score_sentiment(musk_sc, news_sc, cats, risks) -> tuple[int, str]:
    s  = 12
    s += max(-6, min(6, musk_sc))
    s += max(-4, min(4, news_sc))
    if cats:  s += min(3, len(cats))
    if risks: s -= min(3, len(risks))
    note = f"马斯克信号 {musk_sc:+d} | 新闻 {news_sc:+d}"
    return max(0, min(25, s)), note


def full_score(data, vix, spy_5d, news, musk) -> dict:
    sm, nm = score_macro(vix, spy_5d, news["fomc_detected"])
    ss, ns = score_systemic(vix, news["nhtsa_detected"], news["sentiment_score"])
    sf, nf = score_fundamental(data, news["nhtsa_detected"])
    st_, nt = score_technical(data)
    se, ne = score_sentiment(
        musk["score"], news["sentiment_score"],
        news["catalysts"], news["risks"]
    )
    return {
        "total"    : sm + ss + sf + st_ + se,
        "macro"    : (sm, nm), "systemic": (ss, ns),
        "fund"     : (sf, nf), "tech"    : (st_, nt),
        "sentiment": (se, ne),
    }


# ─────────────────────────────────────────────
# 7. 操作框架
# ─────────────────────────────────────────────
def build_playbook(data, score) -> dict:
    p    = data["price"]
    atr  = data["atr"]
    s20  = data["sma20"]
    s50  = data["sma50"]
    s200 = data["sma200"]

    # ── 支撑位：独立于现价，基于 MA 结构 ──
    # S1：最近的有效支撑（200-SMA 或 1.2×ATR 下方，取较高者，但不超过现价-0.5ATR）
    s1_raw = max(s200, p - 1.5 * atr)
    s1     = round(min(s1_raw, p - 0.5 * atr), 2)   # 确保 S1 低于现价

    # S2：深度支撑（2×ATR 下方，不高于 S1）
    s2     = round(min(p - 2.0 * atr, s1 - atr * 0.5), 2)

    # ── 阻力位：独立于现价，基于 MA 结构 ──
    # R1：最近阻力（20-SMA 或 1×ATR 上方，取较低者，但不低于现价+0.5ATR）
    r1_raw = min(s20, p + 1.2 * atr)
    r1     = round(max(r1_raw, p + 0.5 * atr), 2)   # 确保 R1 高于现价

    # R2：较强阻力（50-SMA 或 1.8×ATR 上方，不低于 R1）
    r2_raw = min(s50, p + 2.0 * atr)
    r2     = round(max(r2_raw, r1 + atr * 0.3), 2)  # 确保 R2 > R1

    # ── 中轴（中性框架用）──
    midpoint = round((s1 + r1) / 2, 2)

    # ── 止损宽度（ATR 比例，中性比偏向性窄）──
    stop_long  = round(s1 - atr * 0.3, 2)   # 多方止损：S1 再下一点
    stop_short = round(r2 + atr * 0.3, 2)   # 空方止损：R2 再上一点
    stop_neut  = round(s1 - atr * 0.2, 2)   # 中性止损：稍宽于 S1

    if score >= 60:
        return {
            "bias" : "多",
            "entry": f"回调至 ${round(p - 0.5*atr, 2)}–${round(p - 0.2*atr, 2)}",
            "stop" : f"${stop_long}（跌破 S1）",
            "t1"   : f"${r1}（R1 阻力）",
            "t2"   : f"${r2}（R2 阻力）",
            "s1":s1,"s2":s2,"r1":r1,"r2":r2,
        }
    elif score >= 45:
        return {
            "bias" : "中性",
            "entry": f"支撑买 ${s1} / 阻力卖 ${r1}",
            "stop" : f"多头跌破 ${stop_neut} | 空头突破 ${stop_short}",
            "t1"   : f"多头目标 ${r1} | 空头目标 ${s1}",
            "t2"   : f"区间中轴 ${midpoint}（获利部分平仓参考）",
            "s1":s1,"s2":s2,"r1":r1,"r2":r2,
        }
    else:
        return {
            "bias" : "空",
            "entry": f"反弹至 ${r1}–${r2} 区间",
            "stop" : f"${stop_short}（突破 R2 止损）",
            "t1"   : f"${s1}（S1 支撑）",
            "t2"   : f"${s2}（S2 深度支撑）",
            "s1":s1,"s2":s2,"r1":r1,"r2":r2,
        }


# ─────────────────────────────────────────────
# 8. 报告组装
# ─────────────────────────────────────────────
BARS = ["▱▱▱▱▱","█▱▱▱▱","██▱▱▱","███▱▱","████▱","█████"]

def pbar(s, mx=25):
    return BARS[min(5, max(0, round(s / mx * 5)))]

def direction(t):
    if t >= 70: return "📈 强烈偏多"
    if t >= 58: return "📈 偏多"
    if t >= 48: return "⚖️ 中性偏多"
    if t >= 38: return "⚖️ 中性偏空"
    if t >= 28: return "📉 偏空"
    return "🔴 强烈偏空"

def probabilities(t):
    bull = max(10, min(85, t))
    neut = max(5, 20 - abs(t - 50))
    bear = 100 - bull - neut
    return bear, bull, neut


def generate_report() -> str:
    now      = datetime.now(LONDON_TZ)
    date_str = now.strftime("%Y年%m月%d日 %H:%M")
    weekday  = ["周一","周二","周三","周四","周五","周六","周日"][now.weekday()]

    # ── 数据收集 ──
    data = get_tsla_data()
    if not data:
        return "⚠️ TSLA 数据获取失败，请检查 yfinance 连接。"

    vix    = get_vix()
    spy_5d = get_spy_trend()
    news   = analyse_news()
    musk   = get_musk_sentiment_rss()   # ← RSS 版，无需 X API

    # ── 评分 ──
    sc     = full_score(data, vix, spy_5d, news, musk)
    total  = sc["total"]
    pb     = build_playbook(data, total)
    bear_p, bull_p, neut_p = probabilities(total)

    # ── 技术信号标签 ──
    rsi_lbl  = f"{data['rsi']:.0f} {'超买⚠️' if data['rsi']>70 else '超卖🔄' if data['rsi']<30 else '中性'}"
    macd_lbl = f"{'金叉✅' if data['macd']>data['macd_signal'] else '死叉❌'} ({data['macd']:+.1f})"
    vol_lbl  = f"{'放量🔥' if data['vol_ratio']>1.5 else '缩量💤' if data['vol_ratio']<0.7 else '正常📊'} ({data['vol_ratio']:.1f}x)"
    above_ma = sum([data["price"]>data["sma20"], data["price"]>data["sma50"], data["price"]>data["sma200"]])
    bb_pct   = int(data["bb_pos"] * 100)   # 0~100%，不会出现负数
    bb_lbl   = f"布林 {'上轨⚠️' if data['bb_pos']>0.8 else '下轨🔄' if data['bb_pos']<0.2 else '中轨'} ({bb_pct}%)"

    # ── 马斯克信号摘要 ──
    if musk["snippets"]:
        musk_lines = "\n".join(f"  • {s}" for s in musk["snippets"])
    else:
        musk_lines = "  • 过去24h 无明显马斯克/Tesla 信号"

    # ── 催化剂/风险 ──
    cat_txt  = "\n".join(f"  🟢 {c}" for c in news["catalysts"]) or "  暂无正面催化剂"
    risk_txt = "\n".join(f"  🔴 {r}" for r in news["risks"])     or "  暂无负面事件"

    # ── 事件警报 ──
    alerts = []
    if news["fomc_detected"]:  alerts.append("🚨 FOMC/Fed 宏观冲击")
    if news["nhtsa_detected"]: alerts.append("⚠️ NHTSA/召回新闻")
    alert_line = "  " + "  |  ".join(alerts) if alerts else "  无重大事件警报"

    report = f"""🚗 *TSLA 每日早报* | {date_str} ({weekday})
━━━━━━━━━━━━━━━━━━━━━━

💵 *价格快照*
  {data['price_date']} 收盘：${data['price']:.2f}（最新交易日）
  {data['prev_date']} 收盘：${data['prev_price']:.2f}  {'+' if data['pct_change']>=0 else ''}{data['pct_change']:.2f}%
  VIX：{vix:.1f}  |  SPY 5日：{spy_5d:+.1f}%

━━━━━━━━━━━━━━━━━━━━━━
📊 *五维度评分：{total}/100*
  {direction(total)}
  多方 {bull_p}%  |  空方 {bear_p}%  |  中性 {neut_p}%

  宏观环境   {pbar(sc['macro'][0])}  {sc['macro'][0]}/25
   └ {sc['macro'][1]}
  系统性风险 {pbar(sc['systemic'][0])}  {sc['systemic'][0]}/25
   └ {sc['systemic'][1]}
  公司基本面 {pbar(sc['fund'][0])}  {sc['fund'][0]}/25
   └ {sc['fund'][1]}
  技术指标   {pbar(sc['tech'][0])}  {sc['tech'][0]}/25
   └ {sc['tech'][1]}
  市场情绪   {pbar(sc['sentiment'][0])}  {sc['sentiment'][0]}/25
   └ {sc['sentiment'][1]}

━━━━━━━━━━━━━━━━━━━━━━
📐 *技术指标*
  RSI(14)：{rsi_lbl}
  MACD：{macd_lbl}
  成交量：{vol_lbl}
  均线：{above_ma}/3 MA上方  |  {bb_lbl}
  ATR(14)：{data['atr']:.2f}  |  52W {data['week52h']:.0f}/{data['week52l']:.0f}

━━━━━━━━━━━━━━━━━━━━━━
🎯 *关键价位*
  阻力 R2：${pb['r2']}  ← 50-SMA=${data['sma50']:.1f}
  阻力 R1：${pb['r1']}  ← 20-SMA=${data['sma20']:.1f}
  ── {data['price_date']} 收盘 ${data['price']:.2f} ──
  支撑 S1：${pb['s1']}  ← 200-SMA=${data['sma200']:.1f}
  支撑 S2：${pb['s2']}  ← 2×ATR下方

━━━━━━━━━━━━━━━━━━━━━━
📋 *今日操作框架（{pb['bias']}方）*
  入场：{pb['entry']}
  止损：{pb['stop']}
  目标1：{pb['t1']}
  目标2：{pb['t2']}

━━━━━━━━━━━━━━━━━━━━━━
🐦 *马斯克/Tesla 市场信号：{musk['score']:+d}/10*
  📡 {musk['source']}
{musk_lines}

━━━━━━━━━━━━━━━━━━━━━━
📰 *催化剂 & 风险事件*
{cat_txt}
{risk_txt}

*事件警报*
{alert_line}

━━━━━━━━━━━━━━━━━━━━━━
⚠️ 仅供参考，不构成投资建议。""".strip()

    return report


# ─────────────────────────────────────────────
# 9. Telegram 发送
# ─────────────────────────────────────────────
def send_telegram(text: str) -> tuple[bool, str]:
    token   = get_secret("TELEGRAM_BOT_TOKEN")
    chat_id = get_secret("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False, "缺少 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID"
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
            timeout=15,
        )
        return (True, "OK") if r.status_code == 200 else (False, f"HTTP {r.status_code}: {r.text[:80]}")
    except Exception as e:
        return False, str(e)


# ─────────────────────────────────────────────
# 10. 定时任务
# ─────────────────────────────────────────────
def daily_report_job():
    print(f"[Scheduler] 触发 @ {datetime.now(LONDON_TZ)}")
    try:
        report  = generate_report()
        ok, msg = send_telegram(report)
        status  = "✅ 成功" if ok else f"❌ {msg}"
        ts      = datetime.now(LONDON_TZ).strftime("%Y-%m-%d %H:%M:%S")
        st.session_state["last_report"]      = report
        st.session_state["last_report_time"] = ts
        st.session_state["last_status"]      = status
        print(f"[Scheduler] {status}")
    except Exception as e:
        print(f"[Scheduler Error] {e}")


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
    print("[Scheduler] 启动 — 每天 07:00 London")
    return scheduler


# ─────────────────────────────────────────────
# 11. Streamlit UI
# ─────────────────────────────────────────────
def main():
    st.set_page_config(page_title="TSLA 每日早报", page_icon="🚗", layout="centered")

    for k, v in [("last_report",""), ("last_report_time","—"), ("last_status","—")]:
        if k not in st.session_state:
            st.session_state[k] = v

    scheduler = start_scheduler()

    st.title("🚗 TSLA 每日早报调度器 v3")
    st.caption(f"伦敦时间：{datetime.now(LONDON_TZ).strftime('%Y-%m-%d %H:%M:%S')}  ·  无需 X API")

    c1, c2, c3 = st.columns(3)
    c1.metric("调度状态", "🟢 运行中" if scheduler.running else "🔴 停止")
    c2.metric("上次发送", st.session_state["last_report_time"])
    c3.metric("状态",     st.session_state["last_status"])

    st.divider()

    col_a, col_b, col_c = st.columns(3)
    with col_a:
        if st.button("📤 发送 Telegram", use_container_width=True):
            with st.spinner("生成报告中…"):
                daily_report_job()
            st.rerun()
    with col_b:
        if st.button("👁️ 仅预览", use_container_width=True):
            with st.spinner("生成报告中…"):
                st.session_state["last_report"] = generate_report()
            st.rerun()
    with col_c:
        if st.button("🔄 刷新", use_container_width=True):
            st.rerun()

    if st.session_state["last_report"]:
        st.divider()
        st.subheader("报告预览")
        st.code(st.session_state["last_report"], language=None)

    st.divider()
    for job in scheduler.get_jobs():
        if job.next_run_time:
            nxt = job.next_run_time.astimezone(LONDON_TZ).strftime("%Y-%m-%d %H:%M %Z")
            st.info(f"⏰ 下次发送：**{nxt}**")

    with st.expander("⚙️ 配置说明（仅需两个 secret）"):
        st.markdown("""
**`.streamlit/secrets.toml`**
```toml
TELEGRAM_BOT_TOKEN = "123456:ABC..."
TELEGRAM_CHAT_ID   = "987654321"
```
_不需要 X_BEARER_TOKEN — 马斯克信号改用 RSS 关键词评分_

**Telegram Chat ID**  → 向 `@userinfobot` 发任意消息

**requirements.txt**
```
apscheduler>=3.10.0
yfinance>=0.2.36
feedparser>=6.0.11
pytz>=2024.1
requests>=2.31.0
```

**防止 Streamlit Cloud 休眠**
用 [UptimeRobot](https://uptimerobot.com) 每5分钟 ping 你的 App URL（免费）
        """)


if __name__ == "__main__":
    main()

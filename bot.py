import os, json, html, re, time
import requests, feedparser
import pandas as pd
import yfinance as yf

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_IDS = [c.strip() for c in os.environ["TELEGRAM_CHAT_ID"].split(",") if c.strip()]
EXTRA_CHAT_IDS = ["6915565405"]  # amico
CHAT_IDS = list(dict.fromkeys(CHAT_IDS + EXTRA_CHAT_IDS))
STATE_FILE = "state.json"

# ====== CONFIGURAZIONE ======
ASSETS = {
    "XAUUSD (Oro)": ("GC=F", 2),
    "USOIL (Spot Crude)": ("CL=F", 2),
    "NATGAS": ("NG=F", 3),
    "US30": ("YM=F", 0),
    "US2000": ("RTY=F", 1),
    "NAS100": ("NQ=F", 1),
    "BTCUSD": ("BTC-USD", 1),
    "ETHUSD": ("ETH-USD", 2),
}
INTERVAL = "15m"
FEEDS = [
    "https://www.fxstreet.com/rss/news",
    "https://www.forexlive.com/feed/news",
    "https://oilprice.com/rss/main",
    "https://www.cnbc.com/id/100003114/device/rss/rss.html",
]
KEYWORDS = {
    "XAU": ["gold", "xau", "bullion", "oro"],
    "OIL": ["crude", "oil prices", "wti", "brent", "opec"],
    "NATGAS": ["natural gas", "natgas", "lng", "gas prices"],
    "US30": ["dow jones", "dow", "us30"],
    "US2000": ["russell 2000", "russell", "small cap", "small caps", "small-cap", "us2000"],
    "NAS100": ["nasdaq", "nas100", "tech stocks"],
    "MACRO": ["fed", "powell", "cpi", "nfp", "payrolls", "non-farm", "nonfarm", "inflation", "fomc", "ecb", "rate cut", "rate hike", "tariff"],
}
MAX_NEWS_PER_RUN = 8
MAX_NEWS_PER_TAG = 2
MAX_AGE_HOURS = 6
# ============================


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {"init": False, "news": [], "signals": {}}


def save_state(state):
    state["news"] = state["news"][-500:]
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def send(text):
    for chat_id in CHAT_IDS:
        try:
            requests.post(
                f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                data={
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=20,
            )
        except Exception as ex:
            print("errore invio a", chat_id, ex)


TAG_TO_ASSET = {
    "XAU": "XAUUSD (Oro)",
    "OIL": "USOIL (Spot Crude)",
    "NATGAS": "NATGAS",
    "US30": "US30",
    "US2000": "US2000",
    "NAS100": "NAS100",
}
MACRO_ASSETS = ["XAU", "US30", "NAS100", "US2000"]
_bias_cache = {}


def levels(df, side, entry, atr_val, w=5):
    """SL dietro l'ultimo swing; TP al prossimo supporto/resistenza.
    Ritorna (sl, tp, rr) oppure None se il rapporto non ha senso."""
    hs = df["High"].values
    ls = df["Low"].values
    n = len(df)
    if side == "BUY":
        sl = float(min(ls[-12:-1])) - 0.2 * atr_val
        cands = [hs[i] for i in range(w, n - 1 - w)
                 if hs[i] == max(hs[i - w:i + w + 1]) and hs[i] > entry]
        tp = (float(min(cands)) - 0.1 * atr_val) if cands else entry + 3 * atr_val
    else:
        sl = float(max(hs[-12:-1])) + 0.2 * atr_val
        cands = [ls[i] for i in range(w, n - 1 - w)
                 if ls[i] == min(ls[i - w:i + w + 1]) and ls[i] < entry]
        tp = (float(max(cands)) + 0.1 * atr_val) if cands else entry - 3 * atr_val
    risk = abs(entry - sl)
    reward = abs(tp - entry)
    if risk <= 0 or reward < risk:
        return None
    return sl, tp, reward / risk


def get_bias(name):
    if name in _bias_cache:
        return _bias_cache[name]
    res = None
    try:
        ticker, dec = ASSETS[name]
        df = yf.download(ticker, period="5d", interval=INTERVAL, progress=False, auto_adjust=True)
        if df is not None:
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            df = df.dropna()
        if df is not None and len(df) >= 60:
            close, high, low = df["Close"], df["High"], df["Low"]
            ema20 = close.ewm(span=20, adjust=False).mean()
            ema50 = close.ewm(span=50, adjust=False).mean()
            tr = pd.concat(
                [high - low, (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1
            ).max(axis=1)
            atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
            c, e20, e50 = float(close.iloc[-2]), ema20.iloc[-2], ema50.iloc[-2]
            side = None
            if e20 > e50 and c > e50:
                side = "BUY"
            elif e20 < e50 and c < e50:
                side = "SELL"
            res = ("NEUTRO", None, None, None, dec)
            if side:
                e = float(close.iloc[-1])
                lv = levels(df, side, e, float(atr.iloc[-2]))
                if lv:
                    res = (side, e, lv[0], lv[1], dec)
    except Exception:
        res = None
    _bias_cache[name] = res
    return res


def match_tags(title):
    t = title.lower()
    tags = []
    for tag, words in KEYWORDS.items():
        if any(re.search(r"\b" + re.escape(w) + r"\b", t) for w in words):
            tags.append(tag)
    return tags


def check_news(state):
    seen = set(state["news"])
    fresh = []
    now = time.time()
    for url in FEEDS:
        try:
            feed = feedparser.parse(url)
        except Exception:
            continue
        for e in feed.entries[:30]:
            link = e.get("link")
            title = e.get("title", "")
            if not link or link in seen:
                continue
            seen.add(link)
            state["news"].append(link)
            pub = e.get("published_parsed")
            if pub and now - time.mktime(pub) > MAX_AGE_HOURS * 3600:
                continue
            tags = match_tags(title)
            if tags:
                fresh.append((title, link, tags))
    if not state["init"]:
        return
    selected, counts = [], {}
    for title, link, tags in fresh:
        if any(counts.get(t, 0) < MAX_NEWS_PER_TAG for t in tags):
            selected.append((title, link, tags))
            for t in tags:
                counts[t] = counts.get(t, 0) + 1
    for title, link, tags in selected[:MAX_NEWS_PER_RUN]:
        label = " ".join("#" + t for t in tags)
        lines = []
        targets = []
        for t in tags:
            for x in (MACRO_ASSETS if t == "MACRO" else [t]):
                if x not in targets:
                    targets.append(x)
        for t in targets:
            name = TAG_TO_ASSET.get(t)
            if name:
                b = get_bias(name)
                if b:
                    side, en, sl, tp, dec = b
                    if side == "NEUTRO":
                        lines.append(f"⚪ {t}: nessun trade chiaro")
                    else:
                        icon = "🟢" if side == "BUY" else "🔴"
                        lines.append(f"{icon} <b>{side} {t}</b>\nEntry: {en:.{dec}f}\nSL: {sl:.{dec}f}\nTP: {tp:.{dec}f}")
        extra = ("\n" + "\n".join(lines)) if lines else ""
        send(f"📰 {label}\n<b>{html.escape(title)}</b>\n{link}{extra}")


def check_signal(name, ticker, decimals, state):
    df = yf.download(ticker, period="5d", interval=INTERVAL, progress=False, auto_adjust=True)
    if df is None or len(df) < 60:
        return
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.dropna()
    if len(df) < 60:
        return
    close, high, low = df["Close"], df["High"], df["Low"]

    ema20 = close.ewm(span=20, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + gain / loss)
    tr = pd.concat(
        [high - low, (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1
    ).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()

    # controlla le ultime 3 candele chiuse (più recente per prima)
    side, i = None, None
    for idx in (-2, -3, -4):
        pp = idx - 1
        up = ema20.iloc[pp] <= ema50.iloc[pp] and ema20.iloc[idx] > ema50.iloc[idx]
        down = ema20.iloc[pp] >= ema50.iloc[pp] and ema20.iloc[idx] < ema50.iloc[idx]
        if up and rsi.iloc[idx] < 70:
            side, i = "BUY", idx
            break
        if down and rsi.iloc[idx] > 30:
            side, i = "SELL", idx
            break
    if not side:
        return
    ts = str(df.index[i])
    last = state["signals"].get(name)
    if last and ts <= last:
        return
    state["signals"][name] = ts
    entry = float(close.iloc[-1])
    lv = levels(df, side, entry, float(atr.iloc[-2]))
    if not lv:
        return  # TP troppo vicino rispetto allo SL: segnale scartato
    sl, tp, rr = lv
    f = lambda x: f"{x:.{decimals}f}"
    msg = (
        f"{'🟢' if side == 'BUY' else '🔴'} <b>{side} {name}</b>\n"
        f"Entry: {f(entry)}\n"
        f"SL: {f(sl)}\n"
        f"TP: {f(tp)}"
    )
    if state["init"]:
        send(msg)


def main():
    state = load_state()
    first = not state["init"]
    check_news(state)
    for name, (ticker, dec) in ASSETS.items():
        try:
            check_signal(name, ticker, dec, state)
        except Exception as ex:
            print(name, "errore:", ex)
    if first:
        state["init"] = True
        send("✅ Bot attivo. Ti scrivo notizie e segnali buy/sell su XAU, NatGas, US30, US2000, NAS100, BTC, ETH.")
    save_state(state)


if __name__ == "__main__":
    main()
               

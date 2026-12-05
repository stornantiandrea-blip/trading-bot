import os, json, html
import requests, feedparser
import pandas as pd
import yfinance as yf

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
STATE_FILE = "state.json"

# ====== CONFIGURAZIONE ======
ASSETS = {
    "XAUUSD (Oro)": ("GC=F", 2),
    "EURUSD": ("EURUSD=X", 5),
    "BTCUSD": ("BTC-USD", 1),
}
INTERVAL = "15m"
FEEDS = [
    "https://www.fxstreet.com/rss/news",
    "https://www.forexlive.com/feed/news",
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
]
KEYWORDS = [
    "fed", "ecb", "bce", "inflation", "cpi", "nfp", "rate", "gold", "oro",
    "bitcoin", "btc", "eurusd", "euro", "dollar", "powell", "lagarde", "etf",
]
MAX_NEWS_PER_RUN = 5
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
    requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={
            "chat_id": CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=20,
    )


def check_news(state):
    seen = set(state["news"])
    fresh = []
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
            if any(k in title.lower() for k in KEYWORDS):
                fresh.append((title, link))
    if not state["init"]:
        return  # primo avvio: segna tutto come già visto senza inviare
    for title, link in fresh[:MAX_NEWS_PER_RUN]:
        send(f"📰 <b>{html.escape(title)}</b>\n{link}")


def check_signal(name, ticker, decimals, state):
    df = yf.download(ticker, period="5d", interval=INTERVAL, progress=False, auto_adjust=True)
    if df is None or len(df) < 60:
        return
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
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

    i, p = -2, -3  # ultima candela chiusa e precedente
    ts = str(df.index[i])
    if state["signals"].get(name) == ts:
        return

    up = ema20.iloc[p] <= ema50.iloc[p] and ema20.iloc[i] > ema50.iloc[i]
    down = ema20.iloc[p] >= ema50.iloc[p] and ema20.iloc[i] < ema50.iloc[i]
    side = None
    if up and rsi.iloc[i] < 70:
        side = "BUY"
    elif down and rsi.iloc[i] > 30:
        side = "SELL"
    if not side:
        return

    state["signals"][name] = ts
    entry = float(close.iloc[i])
    risk = 1.5 * float(atr.iloc[i])
    d = 1 if side == "BUY" else -1
    f = lambda x: f"{x:.{decimals}f}"
    msg = (
        f"{'🟢' if side == 'BUY' else '🔴'} <b>{side} {name}</b> ({INTERVAL})\n"
        f"Entry: {f(entry)}\n"
        f"SL: {f(entry - d * risk)}\n"
        f"TP1: {f(entry + d * risk)}\n"
        f"TP2: {f(entry + d * risk * 2)}\n"
        f"TP3: {f(entry + d * risk * 3)}\n"
        f"RSI: {rsi.iloc[i]:.0f}\n"
        f"⚠️ Non è consulenza finanziaria. Prova prima su demo."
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
        send("✅ Bot attivo. Ti scrivo notizie e segnali buy/sell su XAUUSD, EURUSD, BTCUSD.")
    save_state(state)


if __name__ == "__main__":
    main()
                  

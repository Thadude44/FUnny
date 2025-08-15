
import streamlit as st
import requests, json
import pandas as pd
from datetime import datetime

st.set_page_config(page_title="SAFE-BOOT + GPT-GATED Scanner", layout="wide")

# ---------- helpers ----------
def td_fetch(symbol, interval, outputsize, api_key, timeout=10):
    """Fetch Twelve Data timeseries; return list of dicts or (None, err)."""
    try:
        url = "https://api.twelvedata.com/time_series"
        params = {"symbol": symbol, "interval": interval, "outputsize": outputsize, "apikey": api_key}
        r = requests.get(url, params=params, timeout=timeout)
        r.raise_for_status()
        data = r.json()
        if "values" not in data:
            return None, f"No 'values' in response: {data}"
        return data["values"], None
    except Exception as e:
        return None, str(e)

def gpt_call(payload, api_key, timeout=25, model="gpt-4o-mini"):
    """Send compact snapshot to OpenAI; expect JSON decision."""
    try:
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        system = (
            "You are an intraday FX setup auditor. "
            "You receive compact OHLC arrays (old→new) for M15 and H1 plus a direction hint. "
            "Rules: base signal = M15 aligned with H1 context. "
            "Return ONLY JSON: {"
            "\"approved\":bool,"
            "\"p_rr1\":float,"
            "\"p_rr2\":float,"
            "\"direction\":\"LONG|SHORT\","
            "\"entry\":float,"
            "\"sl\":float,"
            "\"tp1\":float,"
            "\"reason\":string}."
        )
        resp = requests.post("https://api.openai.com/v1/chat/completions",
                             headers=headers,
                             json={
                                 "model": model,
                                 "temperature": 0.0,
                                 "response_format":{"type":"json_object"},
                                 "messages":[
                                     {"role":"system","content":system},
                                     {"role":"user","content":json.dumps(payload, separators=(',',':'))}
                                 ]
                             },
                             timeout=timeout)
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        return json.loads(content), None
    except Exception as e:
        return None, str(e)

def telegram_send(token, chat_id, text):
    if not (token and chat_id): return None
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat_id, "text": text}, timeout=10)
        return r.status_code
    except Exception:
        return None

def slim(series, n):
    """Keep last n bars (datetime, open, high, low, close)."""
    rows = series[-n:]
    out = []
    for d in rows:
        out.append({
            "datetime": d["datetime"],
            "open": float(d["open"]),
            "high": float(d["high"]),
            "low": float(d["low"]),
            "close": float(d["close"]),
        })
    return out

# ---------- sidebar ----------
st.sidebar.header("🔧 Configuration")
TD_KEY   = st.sidebar.text_input("Twelve Data API Key", value=st.secrets.get("TWELVEDATA_API_KEY",""), type="password")
OA_KEY   = st.sidebar.text_input("OpenAI API Key (optional)", value=st.secrets.get("OPENAI_API_KEY",""), type="password")
TG_TOKEN = st.sidebar.text_input("Telegram Bot Token (optional)", value=st.secrets.get("TELEGRAM_BOT_TOKEN",""), type="password")
TG_CHAT  = st.sidebar.text_input("Telegram Chat ID (optional)", value=st.secrets.get("TELEGRAM_CHAT_ID",""))

symbols_default = "EUR/USD, GBP/USD, USD/JPY"
symbols_text = st.sidebar.text_area("Symbols (start with 1–3)", value=symbols_default, height=70)
bars = st.sidebar.slider("Bars per TF sent to GPT", 20, 60, 20, step=10)
thr_rr1 = st.sidebar.slider("Threshold P(win) 1:1", 0.50, 0.95, 0.80, step=0.01)
thr_rr2 = st.sidebar.slider("Threshold P(win) 1:2", 0.50, 0.95, 0.65, step=0.01)

st.sidebar.caption("SAFE-BOOT: no auto-run. Use the buttons below.")

# ---------- page ----------
st.title("🛡 SAFE-BOOT + GPT-GATED Scanner")

c1, c2, c3 = st.columns(3)

with c1:
    if st.button("1) Test Twelve Data"):
        if not TD_KEY:
            st.error("Enter Twelve Data API key in the sidebar.")
        else:
            sym = symbols_text.split(",")[0].strip()
            with st.spinner(f"Testing Twelve Data with {sym} (M15 40 bars)…"):
                data, err = td_fetch(sym, "15min", 40, TD_KEY, timeout=10)
                if err:
                    st.error(f"Twelve Data failed: {err}")
                else:
                    st.success(f"Received {len(data)} bars for {sym}.")
                    st.json(data[-3:])

with c2:
    if st.button("2) Test OpenAI"):
        if not OA_KEY:
            st.warning("No OpenAI key provided — skipped.")
        else:
            with st.spinner("Pinging OpenAI…"):
                payload = {"ping":"hello","ts":str(datetime.utcnow())}
                res, err = gpt_call(payload, OA_KEY, timeout=12)
                if err:
                    st.error(f"OpenAI failed: {err}")
                else:
                    st.success("OpenAI reachable.")
                    st.json(res)

with c3:
    if st.button("3) Run GPT-Gated Scan (tiny)"):
        if not TD_KEY:
            st.error("Enter Twelve Data API key first.")
        elif not OA_KEY:
            st.error("Enter OpenAI API key to use the GPT gate.")
        else:
            symbols = [s.strip() for s in symbols_text.split(",") if s.strip()][:3]
            results = []
            with st.spinner(f"Scanning {', '.join(symbols)} (M15+H1)…"):
                for sym in symbols:
                    try:
                        m15, e1 = td_fetch(sym, "15min", 80, TD_KEY, timeout=10)
                        h1,  e2 = td_fetch(sym, "1h",    120, TD_KEY, timeout=10)
                        if e1 or e2 or not m15 or not h1:
                            results.append({"symbol": sym, "status": f"TD error: {e1 or e2}"}); continue
                        hint = "LONG" if float(m15[-1]["close"]) > float(m15[-1]["open"]) else "SHORT"
                        payload = {
                            "symbol": sym,
                            "direction_hint": hint,
                            "thresholds": {"rr1": float(thr_rr1), "rr2": float(thr_rr2)},
                            "m15": slim(m15, bars),
                            "h1":  slim(h1,  bars)
                        }
                        verdict, gerr = gpt_call(payload, OA_KEY, timeout=18)
                        if gerr:
                            results.append({"symbol": sym, "status": f"GPT error: {gerr}"}); continue
                        approved = verdict.get("approved", False)
                        p1 = verdict.get("p_rr1", 0.0); p2 = verdict.get("p_rr2", 0.0)
                        reason = verdict.get("reason", "n/a")
                        row = {"symbol": sym, "approved": approved, "p1": p1, "p2": p2, "reason": reason}
                        results.append(row)

                        # optional Telegram
                        if approved and ((p1 and p1>=thr_rr1) or (p2 and p2>=thr_rr2)):
                            entry = verdict.get("entry", None); sl = verdict.get("sl", None); tp1 = verdict.get("tp1", None)
                            msg = f"✅ {sym} {verdict.get('direction','?')} | P1:1={p1:.2% if p1 else 0:.2%} | P1:2={p2:.2% if p2 else 0:.2%}\nEntry={entry} SL={sl} TP1={tp1}\nReason: {reason}"
                            telegram_send(TG_TOKEN, TG_CHAT, msg)
                    except Exception as e:
                        results.append({"symbol": sym, "status": f"scan error: {e}"})
            st.write("Results:")
            st.json(results)

st.markdown("---")
st.caption("Once this runs, you can swap in the full-timeframe scanner and increase symbols/bars gradually.")

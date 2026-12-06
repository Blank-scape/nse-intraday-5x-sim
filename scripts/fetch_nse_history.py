import os
import pickle
import yfinance as yf
import pandas as pd

CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "yf_v21_nse5m_cache.pkl")

STOCKS = [
    # IT
    "TCS.NS", "INFY.NS", "HCLTECH.NS", "TECHM.NS", "WIPRO.NS", "LTIM.NS", "PERSISTENT.NS", "COFORGE.NS",
    # BANK & FIN
    "HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", "AXISBANK.NS", "KOTAKBANK.NS", "INDUSINDBK.NS",
    "BAJFINANCE.NS", "BAJAJFINSV.NS", "CHOLAFIN.NS", "SHRIRAMFIN.NS",
    # AUTO (includes >3500 leaders like MARUTI, EICHERMOT, BAJAJ-AUTO, M&M)
    "MARUTI.NS", "M&M.NS", "TATAMOTORS.NS", "BAJAJ-AUTO.NS", "EICHERMOT.NS", "BHARATFORG.NS", "ASHOKLEY.NS",
    # PHARMA
    "SUNPHARMA.NS", "CIPLA.NS", "DRREDDY.NS", "DIVISLAB.NS", "LUPIN.NS", "MAXHEALTH.NS", "AUROPHARMA.NS",
    # METAL
    "TATASTEEL.NS", "HINDALCO.NS", "JSWSTEEL.NS", "VEDL.NS", "NATIONALUM.NS", "JINDALSTEL.NS",
    # ENERGY
    "RELIANCE.NS", "ONGC.NS", "NTPC.NS", "POWERGRID.NS", "COALINDIA.NS", "TATAPOWER.NS", "BPCL.NS", "IOC.NS", "GAIL.NS",
    # FMCG & REALTY & CAPGOODS / CONSUMERS
    "ITC.NS", "HINDUNILVR.NS", "TATACONSUM.NS", "DABUR.NS", "DLF.NS", "GODREJPROP.NS", "LODHA.NS",
    "TRENT.NS", "HAL.NS", "BEL.NS", "LT.NS", "SIEMENS.NS", "INDIGO.NS", "ASIANPAINT.NS"
]

MACRO_AND_INDICES = [
    "^NSEI", "^NSEMDCP50", "^INDIAVIX",
    "^NSEBANK", "^CNXFIN", "^CNXIT", "^CNXAUTO", "^CNXPHARMA", "^CNXMETAL", "^CNXENERGY", "^CNXFMCG", "^CNXREALTY",
    "ES=F", "NQ=F", "BZ=F", "DX-Y.NYB", "INR=X", "^TNX", "^GDAXI", "^FTSE"
]

def main():
    os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
    all_syms = STOCKS + MACRO_AND_INDICES
    print(f"Downloading 45d 5m & 90d 1d for {len(all_syms)} NSE/Macro symbols...")
    data_5m = yf.download(all_syms, period="45d", interval="5m", group_by="ticker", threads=True, progress=False)
    data_1d = yf.download(all_syms, period="90d", interval="1d", group_by="ticker", threads=True, progress=False)

    cache_5m = {}
    cache_1d = {}
    for sym in all_syms:
        try:
            df5 = data_5m[sym].dropna(subset=["Close", "High", "Low", "Open"])
            if not df5.empty:
                if df5.index.tz is None:
                    df5.index = df5.index.tz_localize("UTC").tz_convert("Asia/Kolkata")
                else:
                    df5.index = df5.index.tz_convert("Asia/Kolkata")
                cache_5m[sym] = df5
        except Exception:
            pass
        try:
            df1 = data_1d[sym].dropna(subset=["Close", "High", "Low", "Open"])
            if not df1.empty:
                cache_1d[sym] = df1
        except Exception:
            pass

    with open(CACHE_PATH, "wb") as f:
        pickle.dump({"bars_5m": cache_5m, "bars_1d": cache_1d}, f)
    print(f"Saved 5m={len(cache_5m)} syms, 1d={len(cache_1d)} syms to {CACHE_PATH}")
    if "^NSEI" in cache_5m:
        idx = cache_5m["^NSEI"].index
        print(f"Nifty 5m coverage: {idx.min()} -> {idx.max()}, unique dates={len(pd.Series(idx.date).unique())}")

if __name__ == "__main__":
    main()

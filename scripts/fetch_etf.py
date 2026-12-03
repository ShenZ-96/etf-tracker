import json
import os
import datetime
import requests
import akshare as ak

DATA_FILE = "data.json"

# 6只核心宽基ETF（5只上交所 + 1只深交所）
SSE_ETFS = {
    "sz50": "510050",   # 华夏上证50ETF
    "hs300": "510300",  # 华泰柏瑞沪深300ETF
    "zz500": "510500",  # 南方中证500ETF
    "zz1000": "512100", # 南方中证1000ETF
    "kc50": "588000",   # 华夏科创50ETF
}
SZSE_ETFS = {
    "cyb": "159915",    # 易方达创业板ETF
}

# 7大宽基指数映射（东方财富/AkShare代码）
INDEX_CODES = {
    "sh": "sh000001",     # 上证指数
    "cyb": "sz399006",    # 创业板指
    "sz50": "sh000016",   # 上证50
    "hs300": "sh000300",  # 沪深300
    "zz500": "sh000905",  # 中证500
    "zz1000": "sh000852", # 中证1000
    "kc50": "sh000688",   # 科创50
}

HEADERS_SSE = {
    "Referer": "https://www.sse.com.cn/",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
}

HEADERS_SZSE = {
    "Referer": "https://www.szse.cn/market/product/list/etfList/index.html",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
}


def fetch_sse_shares():
    """直连上交所官方接口获取最新ETF份额（单位：亿份）"""
    url = "https://query.sse.com.cn/commonQuery.do"
    params = {
        "isPagination": "false",
        "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
        "STAT_DATE": "",
    }
    resp = requests.get(url, params=params, headers=HEADERS_SSE, timeout=20)
    resp.raise_for_status()
    rows = resp.json().get("result", [])

    shares = {}
    trade_date = None
    code_to_key = {v: k for k, v in SSE_ETFS.items()}

    for row in rows:
        code = str(row.get("SEC_CODE", "")).strip()
        if code in code_to_key:
            key = code_to_key[code]
            # 上交所返回单位为“万份”，除以 10000 转为“亿份”
            val = float(row.get("TOT_VOL", 0)) / 10000.0
            shares[key] = round(val, 2)
            if not trade_date and row.get("STAT_DATE"):
                d = str(row["STAT_DATE"]).strip()
                trade_date = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d

    return trade_date, shares


def fetch_szse_shares():
    """直连深交所官方接口获取创业板ETF最新份额（单位：亿份）"""
    url = "https://www.szse.cn/api/report/ShowReport/data"
    params = {
        "SHOWTYPE": "JSON",
        "CATALOGID": "1945",
        "TABKEY": "tab1",
        "txtQueryKeyAndCode": "159915",
    }
    resp = requests.get(url, params=params, headers=HEADERS_SZSE, timeout=20)
    resp.raise_for_status()
    data = resp.json()

    shares = {}
    for block in data:
        for row in block.get("data", []):
            code = str(row.get("zqdm", "")).strip()
            if code == "159915":
                # 深交所“当前规模(份)”含千分位逗号，除以 1e8 转为“亿份”
                raw = str(row.get("dqgm", "0")).replace(",", "").strip()
                shares["cyb"] = round(float(raw) / 1e8, 2)
                return shares
    return shares


def fetch_etf_prices():
    """通过 AkShare 获取 6 只核心 ETF 最新收盘价"""
    prices = {}
    all_codes = {**SSE_ETFS, **SZSE_ETFS}
    df = ak.fund_etf_spot_em()
    for key, code in all_codes.items():
        sub = df[df["代码"] == code]
        if not sub.empty:
            prices[key] = round(float(sub.iloc[0]["最新价"]), 4)
    return prices


def fetch_index_closes():
    """通过 AkShare 获取 7 大宽基指数最新收盘点位"""
    indices = {}
    for key, symbol in INDEX_CODES.items():
        try:
            df = ak.stock_zh_index_daily_em(symbol=symbol)
            if not df.empty:
                indices[key] = round(float(df.iloc[-1]["close"]), 2)
        except Exception as e:
            print(f"[Warn] 指数 {key} ({symbol}) 拉取失败: {e}")
    return indices


def load_existing():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"updatedAt": "", "source": "SSE/SZSE + AkShare", "records": []}


def main():
    trade_date, sse_shares = fetch_sse_shares()
    szse_shares = fetch_szse_shares()
    shares = {**sse_shares, **szse_shares}

    if not shares:
        raise RuntimeError("未能从上交所/深交所获取到任何 ETF 份额数据，请检查网络或接口状态。")

    if not trade_date:
        trade_date = datetime.date.today().strftime("%Y-%m-%d")

    prices = fetch_etf_prices()
    indices = fetch_index_closes()

    total_shares = round(sum(shares.values()), 2)
    record = {
        "date": trade_date,
        "shares": shares,
        "totalShares": total_shares,
        "prices": prices,
        "indices": indices,
    }

    db = load_existing()
    records = [r for r in db.get("records", []) if r.get("date") != trade_date]
    records.append(record)
    records.sort(key=lambda x: x["date"])

    db["updatedAt"] = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    db["source"] = "SSE/SZSE Official + AkShare"
    db["records"] = records

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)

    print(f"[OK] 已更新 {trade_date} 真实数据，6只合计份额: {total_shares} 亿份")


if __name__ == "__main__":
    main()

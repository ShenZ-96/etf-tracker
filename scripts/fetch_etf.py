import json
import os
import datetime
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DATA_FILE = "data.json"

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

INDEX_CODES = {
    "sh": "sh000001",     # 上证指数
    "cyb": "sz399006",    # 创业板指
    "sz50": "sh000016",   # 上证50
    "hs300": "sh000300",  # 沪深300
    "zz500": "sh000905",  # 中证500
    "zz1000": "sh000852", # 中证1000
    "kc50": "sh000688",   # 科创50
}

def make_session():
    s = requests.Session()
    retry = Retry(
        total=4,
        backoff_factor=1.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Connection": "keep-alive",
    })
    return s

SESSION = make_session()

def fetch_sse_shares():
    print("[Step 1/3] 正在拉取上交所 5 只 ETF 官方份额...")
    url = "https://query.sse.com.cn/commonQuery.do"
    params = {
        "isPagination": "false",
        "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
        "STAT_DATE": "",
    }
    headers = {"Referer": "https://www.sse.com.cn/"}
    resp = SESSION.get(url, params=params, headers=headers, timeout=25)
    resp.raise_for_status()
    rows = resp.json().get("result", [])

    shares = {}
    trade_date = None
    code_to_key = {v: k for k, v in SSE_ETFS.items()}

    for row in rows:
        code = str(row.get("SEC_CODE", "")).strip()
        if code in code_to_key:
            key = code_to_key[code]
            shares[key] = round(float(row.get("TOT_VOL", 0)) / 10000.0, 2)
            if not trade_date and row.get("STAT_DATE"):
                d = str(row["STAT_DATE"]).strip()
                trade_date = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d

    print(f"  -> 上交所拉取完成 ({trade_date}): {shares}")
    return trade_date, shares

def fetch_szse_shares():
    print("[Step 2/3] 正在拉取深交所创业板 ETF 官方份额...")
    url = "https://www.szse.cn/api/report/ShowReport/data"
    params = {
        "SHOWTYPE": "JSON",
        "CATALOGID": "1945",
        "TABKEY": "tab1",
        "txtQueryKeyAndCode": "159915",
    }
    headers = {"Referer": "https://www.szse.cn/market/product/list/etfList/index.html"}
    resp = SESSION.get(url, params=params, headers=headers, timeout=25)
    resp.raise_for_status()
    data = resp.json()

    shares = {}
    for block in data:
        for row in block.get("data", []):
            if str(row.get("zqdm", "")).strip() == "159915":
                raw = str(row.get("dqgm", "0")).replace(",", "").strip()
                shares["cyb"] = round(float(raw) / 1e8, 2)
                print(f"  -> 深交所拉取完成: {shares}")
                return shares
    print("  -> [Warn] 深交所未返回 159915 数据")
    return shares

def fetch_quotes_tencent():
    print("[Step 3/3] 正在通过腾讯财经拉取 ETF 价格与 7 大指数...")
    etf_map = {f"sh{v}": k for k, v in SSE_ETFS.items()}
    etf_map.update({f"sz{v}": k for k, v in SZSE_ETFS.items()})
    idx_map = {v: k for k, v in INDEX_CODES.items()}

    all_symbols = list(etf_map.keys()) + list(idx_map.keys())
    url = f"https://qt.gtimg.cn/q={','.join(all_symbols)}"
    resp = SESSION.get(url, timeout=20)
    resp.raise_for_status()
    resp.encoding = "gbk"

    prices = {}
    indices = {}
    for line in resp.text.strip().splitlines():
        if "=" not in line:
            continue
        left, right = line.split("=", 1)
        sym = left.replace("v_", "").strip()
        parts = right.strip().strip(';').strip('"').split("~")
        if len(parts) < 4 or not parts[3]:
            continue
        val = float(parts[3])
        if sym in etf_map:
            prices[etf_map[sym]] = round(val, 4)
        elif sym in idx_map:
            indices[idx_map[sym]] = round(val, 2)

    print(f"  -> 价格: {prices}")
    print(f"  -> 指数: {indices}")
    return prices, indices

def load_existing():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"updatedAt": "", "source": "SSE/SZSE + Tencent", "records": []}

def main():
    trade_date, sse_shares = fetch_sse_shares()
    szse_shares = fetch_szse_shares()
    shares = {**sse_shares, **szse_shares}

    if not shares:
        raise RuntimeError("未能获取到任何 ETF 份额数据。")

    if not trade_date:
        trade_date = datetime.date.today().strftime("%Y-%m-%d")

    prices, indices = fetch_quotes_tencent()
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
    db["source"] = "SSE/SZSE Official + Tencent"
    db["records"] = records

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)

    print(f"[OK] 已更新 {trade_date} 真实数据，6只合计份额: {total_shares} 亿份")

if __name__ == "__main__":
    main()

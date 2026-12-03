import json
import os
import datetime
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DATA_FILE = "data.json"

# 6只核心宽基ETF（secid: 1=上交所, 0=深交所）
ETFS = {
    "sz50":   {"code": "510050", "secid": "1.510050", "tx": "sh510050"},
    "hs300":  {"code": "510300", "secid": "1.510300", "tx": "sh510300"},
    "zz500":  {"code": "510500", "secid": "1.510500", "tx": "sh510500"},
    "zz1000": {"code": "512100", "secid": "1.512100", "tx": "sh512100"},
    "cyb":    {"code": "159915", "secid": "0.159915", "tx": "sz159915"},
    "kc50":   {"code": "588000", "secid": "1.588000", "tx": "sh588000"},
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
        total=3,
        backoff_factor=1.2,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
    })
    return s

SESSION = make_session()

def fetch_shares_eastmoney():
    """主源：东方财富单只轻量接口获取最新总份额（单位：亿份）"""
    print("[Step 1/2] 正在通过东方财富轻量接口拉取 6 只 ETF 份额...")
    shares = {}
    url = "https://push2.eastmoney.com/api/qt/stock/get"
    for key, info in ETFS.items():
        try:
            params = {
                "secid": info["secid"],
                "fields": "f57,f58,f84,f85",
            }
            resp = SESSION.get(url, params=params, timeout=15)
            resp.raise_for_status()
            data = resp.json().get("data") or {}
            # f84 为总份额（份），f85 为流通份额（份）
            raw = data.get("f84") or data.get("f85")
            if raw and isinstance(raw, (int, float)) and raw > 0:
                shares[key] = round(float(raw) / 1e8, 2)
                print(f"  -> {key} ({info['code']}): {shares[key]} 亿份")
        except Exception as e:
            print(f"  -> [Warn] 东方财富 {key} 拉取失败: {e}")
    return shares

def fetch_shares_jisilu(missing_keys):
    """备用源：集思录 ETF 列表兜底补齐缺失份额"""
    if not missing_keys:
        return {}
    print(f"[Backup] 尝试通过集思录补齐缺失份额: {missing_keys}")
    shares = {}
    code_to_key = {info["code"]: k for k, info in ETFS.items() if k in missing_keys}
    try:
        url = "https://www.jisilu.cn/data/etf/etf_list/"
        headers = {"Referer": "https://www.jisilu.cn/data/etf/"}
        resp = SESSION.get(url, headers=headers, timeout=20)
        resp.raise_for_status()
        rows = resp.json().get("rows", [])
        for r in rows:
            cell = r.get("cell", {})
            code = str(cell.get("fund_id", "")).strip()
            if code in code_to_key:
                # 集思录 amount 单位为“万份”，除以 10000 转为“亿份”
                amt = cell.get("amount")
                if amt:
                    val = round(float(str(amt).replace(",", "")) / 10000.0, 2)
                    shares[code_to_key[code]] = val
                    print(f"  -> [集思录] {code_to_key[code]} ({code}): {val} 亿份")
    except Exception as e:
        print(f"  -> [Warn] 集思录兜底失败: {e}")
    return shares

def fetch_quotes_tencent():
    """通过腾讯财经拉取 6 只 ETF 最新价与 7 大指数点位"""
    print("[Step 2/2] 正在通过腾讯财经拉取 ETF 价格与 7 大指数...")
    etf_map = {info["tx"]: k for k, info in ETFS.items()}
    idx_map = {v: k for k, v in INDEX_CODES.items()}

    all_symbols = list(etf_map.keys()) + list(idx_map.keys())
    url = f"https://qt.gtimg.cn/q={','.join(all_symbols)}"
    resp = SESSION.get(url, timeout=20)
    resp.raise_for_status()
    resp.encoding = "gbk"

    prices = {}
    indices = {}
    trade_date = None

    for line in resp.text.strip().splitlines():
        if "=" not in line:
            continue
        left, right = line.split("=", 1)
        sym = left.replace("v_", "").strip()
        parts = right.strip().strip(';').strip('"').split("~")
        if len(parts) < 31 or not parts[3]:
            continue
        val = float(parts[3])
        if sym in etf_map:
            prices[etf_map[sym]] = round(val, 4)
        elif sym in idx_map:
            indices[idx_map[sym]] = round(val, 2)
            # 从指数行情第 30 位提取真实交易日期 (YYYYMMDDHHMMSS)
            if not trade_date and len(parts[30]) >= 8 and parts[30][:8].isdigit():
                d = parts[30][:8]
                trade_date = f"{d[:4]}-{d[4:6]}-{d[6:8]}"

    print(f"  -> 交易日: {trade_date} | 价格: {prices}")
    print(f"  -> 指数: {indices}")
    return trade_date, prices, indices

def load_existing():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"updatedAt": "", "source": "Eastmoney/Jisilu + Tencent", "records": []}

def main():
    shares = fetch_shares_eastmoney()
    missing = [k for k in ETFS.keys() if k not in shares]
    if missing:
        shares.update(fetch_shares_jisilu(missing))

    if not shares:
        raise RuntimeError("主源与备用源均未能获取到 ETF 份额，请检查日志。")

    trade_date, prices, indices = fetch_quotes_tencent()
    if not trade_date:
        # 使用北京时间当天作为兜底
        beijing_now = datetime.datetime.utcnow() + datetime.timedelta(hours=8)
        trade_date = beijing_now.strftime("%Y-%m-%d")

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
    db["source"] = "Eastmoney/Jisilu + Tencent"
    db["records"] = records

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)

    print(f"[OK] 已更新 {trade_date} 真实数据，6只合计份额: {total_shares} 亿份")

if __name__ == "__main__":
    main()

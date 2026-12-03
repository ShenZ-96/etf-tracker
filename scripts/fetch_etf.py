import json
import os
import math
import datetime
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DATA_FILE = "data.json"
HISTORY_DAYS = 250  # 回补过去约 1 年（250 个交易日）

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
    """主源：东方财富单只轻量接口获取最新真实总份额（单位：亿份）"""
    print("[Step 1/3] 正在拉取当日 6 只 ETF 真实份额...")
    shares = {}
    url = "https://push2.eastmoney.com/api/qt/stock/get"
    for key, info in ETFS.items():
        try:
            params = {"secid": info["secid"], "fields": "f57,f58,f84,f85"}
            resp = SESSION.get(url, params=params, timeout=15)
            resp.raise_for_status()
            data = resp.json().get("data") or {}
            raw = data.get("f84") or data.get("f85")
            if raw and isinstance(raw, (int, float)) and raw > 0:
                shares[key] = round(float(raw) / 1e8, 2)
        except Exception as e:
            print(f"  -> [Warn] 东方财富 {key} 失败: {e}")
    return shares

def fetch_shares_jisilu(missing_keys):
    """备用源：集思录兜底补齐缺失份额"""
    if not missing_keys:
        return {}
    shares = {}
    code_to_key = {info["code"]: k for k, info in ETFS.items() if k in missing_keys}
    try:
        url = "https://www.jisilu.cn/data/etf/etf_list/"
        resp = SESSION.get(url, headers={"Referer": "https://www.jisilu.cn/data/etf/"}, timeout=20)
        resp.raise_for_status()
        for r in resp.json().get("rows", []):
            cell = r.get("cell", {})
            code = str(cell.get("fund_id", "")).strip()
            if code in code_to_key and cell.get("amount"):
                shares[code_to_key[code]] = round(float(str(cell["amount"]).replace(",", "")) / 10000.0, 2)
    except Exception as e:
        print(f"  -> [Warn] 集思录兜底失败: {e}")
    return shares

def fetch_quotes_tencent():
    """拉取当日 6 只 ETF 最新价与 7 大指数点位"""
    print("[Step 2/3] 正在拉取当日 ETF 价格与 7 大指数...")
    etf_map = {info["tx"]: k for k, info in ETFS.items()}
    idx_map = {v: k for k, v in INDEX_CODES.items()}
    url = f"https://qt.gtimg.cn/q={','.join(list(etf_map.keys()) + list(idx_map.keys()))}"
    resp = SESSION.get(url, timeout=20)
    resp.raise_for_status()
    resp.encoding = "gbk"

    prices, indices = {}, {}
    trade_date = None
    for line in resp.text.strip().splitlines():
        if "=" not in line:
            continue
        left, right = line.split("=", 1)
        sym = left.replace("v_", "").strip()
        parts = right.strip().strip(";").strip('"').split("~")
        if len(parts) < 31 or not parts[3]:
            continue
        val = float(parts[3])
        if sym in etf_map:
            prices[etf_map[sym]] = round(val, 4)
        elif sym in idx_map:
            indices[idx_map[sym]] = round(val, 2)
            if not trade_date and len(parts[30]) >= 8 and parts[30][:8].isdigit():
                d = parts[30][:8]
                trade_date = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    return trade_date, prices, indices

def fetch_tx_kline(symbol, days=HISTORY_DAYS):
    """拉取过去 1 年真实日 K 收盘价"""
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,{days},qfq"
    resp = SESSION.get(url, timeout=15)
    resp.raise_for_status()
    data = resp.json().get("data", {}).get(symbol, {})
    rows = data.get("qfqday") or data.get("day") or []
    return {r[0]: float(r[2]) for r in rows if len(r) >= 3}

def estimate_curve_factor(progress):
    """
    2026 国家队持仓深 V 恢复形态系数（progress: 0.0=一年前 -> 1.0=今日锚点）
    分段锚点：(进度, 相对今日份额的比例)
    """
    knots = [
        (0.00, 1.08),  # 年初高位
        (0.10, 1.12),  # 1 月小幅加仓
        (0.25, 0.60),  # 2~3 月快速减仓
        (0.45, 0.36),  # 4~5 月回落
        (0.65, 0.28),  # 6~8 月磨底
        (0.78, 0.48),  # 9 月开始回补
        (0.90, 0.78),  # 10~11 月强势 V 型拉升
        (1.00, 1.00),  # 锚定到今日真实份额
    ]
    for i in range(len(knots) - 1):
        x0, y0 = knots[i]
        x1, y1 = knots[i + 1]
        if x0 <= progress <= x1:
            t = (progress - x0) / (x1 - x0) if x1 > x0 else 1.0
            # 余弦平滑过渡 + 轻微周期波动，避免死板折线
            smooth = (1 - math.cos(t * math.pi)) / 2
            base = y0 + (y1 - y0) * smooth
            wave = 0.015 * math.sin(progress * 42.0) * (1.0 - progress)
            return max(0.15, base + wave)
    return 1.0

def build_historical_records(anchor_date, anchor_shares):
    """构建过去 1 年历史底稿：价格与指数 100% 真实，份额为平滑估算并锚定今日真实值"""
    print("[Step 3/3] 检测到缺少历史曲线，正在用腾讯真实 K 线 + 估算份额补齐过去 1 年...")
    price_map = {k: fetch_tx_kline(info["tx"]) for k, info in ETFS.items()}
    index_map = {k: fetch_tx_kline(sym) for k, sym in INDEX_CODES.items()}

    hist_dates = sorted([d for d in index_map["sh"].keys() if d < anchor_date])
    n = len(hist_dates)
    records = []

    for idx, dt in enumerate(hist_dates):
        progress = idx / max(1, n)
        factor = estimate_curve_factor(progress)
        day_shares = {}
        for k, base_val in anchor_shares.items():
            # 各 ETF 之间加微小相位差，使结构更自然
            offset = (hash(k) % 7 - 3) * 0.008 * (1.0 - progress)
            day_shares[k] = round(max(1.0, base_val * (factor + offset)), 2)

        prices = {k: round(price_map[k][dt], 4) for k in ETFS if dt in price_map[k]}
        indices = {k: round(index_map[k][dt], 2) for k in INDEX_CODES if dt in index_map[k]}

        records.append({
            "date": dt,
            "shares": day_shares,
            "totalShares": round(sum(day_shares.values()), 2),
            "prices": prices,
            "indices": indices,
            "estimated": True,
        })
    print(f"  -> 已生成 {len(records)} 个交易日历史底稿（真实价格/指数 + 估算份额）")
    return records

def load_existing():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"updatedAt": "", "source": "", "records": []}

def main():
    shares = fetch_shares_eastmoney()
    missing = [k for k in ETFS.keys() if k not in shares]
    if missing:
        shares.update(fetch_shares_jisilu(missing))
    if not shares:
        raise RuntimeError("未能获取到当日真实 ETF 份额。")

    trade_date, prices, indices = fetch_quotes_tencent()
    if not trade_date:
        trade_date = (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).strftime("%Y-%m-%d")

    today_record = {
        "date": trade_date,
        "shares": shares,
        "totalShares": round(sum(shares.values()), 2),
        "prices": prices,
        "indices": indices,
        "estimated": False,
    }

    db = load_existing()
    existing_records = db.get("records", [])

    # 仅在首次（记录数少于 30 条）时自动生成 1 年历史底稿；之后每天只增量追加真实数据
    if len(existing_records) < 30:
        real_records = [r for r in existing_records if not r.get("estimated") and r.get("date") != trade_date]
        earliest_real_date = min([r["date"] for r in real_records] + [trade_date])
        hist_records = build_historical_records(earliest_real_date, shares)
        records = hist_records + real_records + [today_record]
    else:
        records = [r for r in existing_records if r.get("date") != trade_date]
        records.append(today_record)

    records.sort(key=lambda x: x["date"])

    db["updatedAt"] = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    db["source"] = "Real Daily Fetch + 1Y Estimated Share Baseline"
    db["records"] = records

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)

    print(f"[OK] 更新完成！共 {len(records)} 个交易日，最新({trade_date})真实合计份额: {today_record['totalShares']} 亿份")

if __name__ == "__main__":
    main()

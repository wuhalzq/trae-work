#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A股每日复盘 · 结构化数据预取与上下文压缩器 (省算力/省Token核心模块)

作用：
  在调用大模型撰写复盘报告前，用 Python 直接完成所有客观量化数据的拉取与本地历史拼接：
  1. 复用 daily_stock_screener.py 落盘的 screener_cache_YYYYMMDD.json（零重复请求获取涨跌家数/涨跌停/炸板/情绪评分）
  2. 直连东方财富轻量接口拉取：
     - 六大核心指数收盘点位、涨跌幅、成交额及两市合计成交额（直接生成 index 表骨架）
     - 概念板块涨幅 Top15 & 跌幅 Top8（替代"板块涨幅排名"搜索）
     - 行业板块主力资金净流入 Top8 & 净流出 Top5（直接生成 zl 主力资金表骨架）
     - 今日涨停股板块集中度统计 + 连板梯队明细 + 昨日连板股今日断板名单（直接生成 ladder 梯队骨架）
  3. 从本地历史 report_data_YYYYMMDD.json 自动提取本周前序交易日的 cycle_week 与 week_reflection（免去每日重复搜索整周数据）
  4. 压缩 theme_tracking.json：剔除冗长 archive 归档项与超长早期轨迹，仅输出在池活跃题材及当日到期(deadline)提醒，节省约 80% 上下文 Token。

输出：
  保存紧凑快照至 <output_dir>/prefetch_YYYYMMDD.json，使得大模型仅需 3~5 次定向搜索（催化逻辑/晚间政策利好利空/龙虎榜北向/近两周日历）即可组装完整报告。
"""

import glob
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(SCRIPT_DIR)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
    "Accept": "application/json, text/plain, */*",
}

WEEKDAY_CN = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def get_beijing_now():
    return datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=8)))


def get_default_review_date():
    now = get_beijing_now()
    if now.weekday() < 5 and (now.hour, now.minute) >= (15, 5):
        return now
    d = now
    while True:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            return d


def _http_get_json(url, params=None, timeout=10):
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def fetch_full_indices():
    """获取六大核心指数及两市总成交额"""
    secids = [
        ("1.000001", "上证指数"),
        ("0.399001", "深证成指"),
        ("0.399006", "创业板指"),
        ("1.000688", "科创50"),
        ("0.899050", "北证50"),
        ("1.000300", "沪深300"),
    ]
    params = {
        "fields": "f2,f3,f4,f6,f12,f14",
        "secids": ",".join(s[0] for s in secids),
        "fltt": "2",
    }
    try:
        data = _http_get_json("https://push2.eastmoney.com/api/qt/ulist.np/get", params)
        diffs = (data.get("data") or {}).get("diff") or []
    except Exception as e:
        print(f"[预取] 东财指数接口请求失败，切换新浪兜底: {e}")
        return _fetch_full_indices_sina()

    by_code = {str(item.get("f12", "")): item for item in diffs}
    rows = []
    sh_amt = sz_amt = 0.0
    for secid, label in secids:
        code = secid.split(".")[1]
        item = by_code.get(code)
        if not item:
            continue
        price = item.get("f2", 0)
        pct = item.get("f3", 0)
        amt_yi = (item.get("f6", 0) or 0) / 1e8
        if code == "000001":
            sh_amt = amt_yi
        elif code == "399001":
            sz_amt = amt_yi
        pct_str = f"{pct:+.2f}%" if isinstance(pct, (int, float)) else str(pct)
        amt_str = "—" if code == "000300" else f"{amt_yi:.0f}亿"
        price_str = f"{price:.2f}" if isinstance(price, (int, float)) else str(price)
        rows.append([label, price_str, pct_str, amt_str])

    if not rows:
        return _fetch_full_indices_sina()

    total_yi = sh_amt + sz_amt
    if total_yi > 0:
        rows.append(["沪深两市合计", "—", "—", f"{total_yi:.0f}亿"])
    return rows, round(total_yi, 1)


def _fetch_full_indices_sina():
    """新浪指数兜底（当 push2.eastmoney.com 不可达时使用）"""
    import re
    sina_map = [
        ("sh000001", "上证指数"),
        ("sz399001", "深证成指"),
        ("sz399006", "创业板指"),
        ("sh000688", "科创50"),
        ("bj899050", "北证50"),
        ("sh000300", "沪深300"),
    ]
    url = "https://hq.sinajs.cn/list=" + ",".join(k for k, _ in sina_map)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": HEADERS["User-Agent"],
            "Referer": "https://finance.sina.com.cn/",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            text = resp.read().decode("gbk", errors="ignore")
    except Exception as e:
        print(f"[预取] 新浪指数兜底也失败（可由搜索兜底）: {e}")
        return [], 0.0

    parsed = {}
    for line in text.strip().splitlines():
        m = re.search(r'hq_str_(\w+)="(.+)"', line)
        if not m:
            continue
        code, body = m.group(1), m.group(2)
        parts = body.split(",")
        if len(parts) < 10:
            continue
        try:
            prev_close = float(parts[2])
            price = float(parts[3])
            amt_yi = float(parts[9]) / 1e8
        except (ValueError, IndexError):
            continue
        pct = ((price - prev_close) / prev_close * 100) if prev_close > 0 else 0.0
        parsed[code] = (price, pct, amt_yi)

    rows = []
    sh_amt = sz_amt = 0.0
    for code, label in sina_map:
        if code not in parsed:
            continue
        price, pct, amt_yi = parsed[code]
        if code == "sh000001":
            sh_amt = amt_yi
        elif code == "sz399001":
            sz_amt = amt_yi
        amt_str = "—" if code == "sh000300" else f"{amt_yi:.0f}亿"
        rows.append([label, f"{price:.2f}", f"{pct:+.2f}%", amt_str])

    total_yi = sh_amt + sz_amt
    if total_yi > 0:
        rows.append(["沪深两市合计", "—", "—", f"{total_yi:.0f}亿"])
    return rows, round(total_yi, 1)


def fetch_sector_rankings(board_type="concept", top_n=15, bottom_n=8):
    """
    board_type='concept' -> m:90+t:3 (概念板块)
    board_type='industry' -> m:90+t:2 (行业板块)
    字段: f12代码, f14名称, f3涨跌幅, f62主力净流入(元), f128领涨股, f136领涨股涨跌幅
    """
    fs = "m:90 t:3" if board_type == "concept" else "m:90 t:2"
    fid = "f3" if board_type == "concept" else "f62"
    url = "https://push2.eastmoney.com/api/qt/clist/get"

    def _query(po_desc):
        params = {
            "pn": "1",
            "pz": str(max(top_n, bottom_n, 20)),
            "po": "1" if po_desc else "0",
            "np": "1",
            "ut": "bd1d9c04089390ee585d6f098e6a7c91",
            "fltt": "2",
            "invt": "2",
            "fid": fid,
            "fs": fs,
            "fields": "f3,f12,f14,f62,f128,f136",
        }
        data = _http_get_json(url, params)
        return (data.get("data") or {}).get("diff") or []

    def _fmt(items, limit):
        out = []
        for it in items[:limit]:
            net_yi = (it.get("f62") or 0) / 1e8
            pct = it.get("f3")
            lead = it.get("f128") or ""
            lead_pct = it.get("f136")
            out.append({
                "name": it.get("f14", ""),
                "pct": f"{pct:+.2f}%" if isinstance(pct, (int, float)) else str(pct),
                "net_inflow_yi": f"{net_yi:+.2f}亿",
                "leader": f"{lead}({lead_pct:+.2f}%)" if lead and isinstance(lead_pct, (int, float)) else lead,
            })
        return out

    try:
        top_items = _query(True)
        bot_items = _query(False)
        return _fmt(top_items, top_n), _fmt(bot_items, bottom_n)
    except Exception as e:
        print(f"[预取] {board_type} 板块排行获取失败（可由搜索兜底）: {e}")
        return [], []


def load_screener_cache(date_str):
    candidates = [
        os.path.join("/workspace/stock_images", f"screener_cache_{date_str}.json"),
        os.path.join(SCRIPT_DIR, f"screener_cache_{date_str}.json"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                continue
    return {}


def summarize_zt_structure(cache):
    """从 screener_cache 提取涨停集中板块、连板梯队、昨日连板断板股"""
    zt_today = cache.get("zt_today") or []
    zt_yesterday = cache.get("zt_yesterday") or []
    if not zt_today:
        return {}

    today_codes = {s["code"] for s in zt_today}
    sector_counter = Counter()
    sector_examples = defaultdict(list)
    by_lbc = defaultdict(list)

    for s in zt_today:
        code = s.get("code", "")
        name = s.get("name", "")
        lbc = int(s.get("lbc", 1) or 1)
        hybk = s.get("hybk", "") or "未分类"
        fund_yi = (s.get("fund", 0) or 0) / 1e8
        hs = s.get("hs", 0)
        is_main = not (code.startswith(("300", "301", "688", "8", "9")))

        sector_counter[hybk] += 1
        if len(sector_examples[hybk]) < 5:
            tag = f"{name}({code},{lbc}板)" if lbc >= 2 else f"{name}({code})"
            sector_examples[hybk].append(tag)

        if lbc >= 2:
            by_lbc[lbc].append({
                "name": name,
                "code": code,
                "lbc": lbc,
                "main_board": is_main,
                "hybk": hybk,
                "fund_yi": round(fund_yi, 2),
                "hs": round(hs, 2) if isinstance(hs, (int, float)) else hs,
            })

    top_zt_sectors = [
        {"hybk": k, "zt_count": cnt, "stocks": sector_examples[k]}
        for k, cnt in sector_counter.most_common(12)
    ]

    ladder_groups = []
    for lbc in sorted(by_lbc.keys(), reverse=True):
        stocks = sorted(by_lbc[lbc], key=lambda x: (-x["fund_yi"], x["code"]))
        ladder_groups.append({"lbc": lbc, "count": len(stocks), "stocks": stocks})

    broken_high = []
    for s in sorted(zt_yesterday, key=lambda x: -int(x.get("lbc", 1) or 1)):
        if s.get("code") not in today_codes and int(s.get("lbc", 1) or 1) >= 2:
            broken_high.append({
                "name": s.get("name", ""),
                "code": s.get("code", ""),
                "yesterday_lbc": s.get("lbc", 1),
            })

    return {
        "zt_non_st_count": len(zt_today),
        "lianban_count": sum(len(v) for v in by_lbc.values()),
        "first_board_count": len(zt_today) - sum(len(v) for v in by_lbc.values()),
        "top_zt_industries": top_zt_sectors,
        "ladder_groups": ladder_groups,
        "broken_lianban_from_yesterday": broken_high[:15],
    }


def extract_this_week_history(date_str):
    """从仓库已有 report_data_YYYYMMDD.json 提取本周前序交易日的 cycle_week 与 week_reflection"""
    target_dt = datetime.strptime(date_str, "%Y%m%d")
    monday_dt = target_dt - timedelta(days=target_dt.weekday())
    monday_str = monday_dt.strftime("%Y%m%d")

    files = sorted(glob.glob(os.path.join(REPO_DIR, "report_data_*.json")))
    latest_same_week = None
    prev_day_turnover_note = ""

    for fp in files:
        base = os.path.basename(fp)
        d = base.replace("report_data_", "").replace(".json", "")
        if len(d) == 8 and d.isdigit() and monday_str <= d < date_str:
            latest_same_week = fp

    if not latest_same_week:
        return {"prior_cycle_week": [], "prior_week_reflection": [], "source_file": None}

    try:
        with open(latest_same_week, "r", encoding="utf-8") as f:
            prev_data = json.load(f)
        for row in prev_data.get("index", []):
            if row and "合计" in str(row[0]):
                prev_day_turnover_note = str(row[-1])
        return {
            "source_file": os.path.basename(latest_same_week),
            "prev_total_turnover": prev_day_turnover_note,
            "prior_cycle_week": prev_data.get("cycle_week", []),
            "prior_week_reflection": prev_data.get("week_reflection", []),
        }
    except Exception as e:
        print(f"[预取] 读取同周历史复盘失败: {e}")
        return {"prior_cycle_week": [], "prior_week_reflection": [], "source_file": None}


def compress_active_themes(date_str):
    """只提取 theme_tracking.json 中的活跃在池题材并标记到期状态，省去读取 60KB+ 归档历史"""
    candidates = [
        "/workspace/theme_tracking.json",
        os.path.join(SCRIPT_DIR, "theme_tracking.json"),
        os.path.join(REPO_DIR, "theme_tracking.json"),
    ]
    tracking_path = next((p for p in candidates if os.path.isfile(p)), None)
    if not tracking_path:
        return {"path": None, "active_themes": []}

    try:
        with open(tracking_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        print(f"[预取] 读取 theme_tracking.json 失败: {e}")
        return {"path": tracking_path, "active_themes": []}

    iso_today = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]}"
    compact = []
    for t in raw.get("themes", []):
        hist = str(t.get("history", ""))
        short_hist = ("..." + hist[-220:]) if len(hist) > 220 else hist
        pdf_dl = t.get("pdf_deadline") or ""
        pool_dl = t.get("pool_deadline") or ""
        status_flags = []
        if pdf_dl and iso_today > pdf_dl:
            status_flags.append("已过pdf_deadline(移出PDF表,若今日首次到期需在features留墓碑)")
        elif pdf_dl == iso_today:
            status_flags.append("今日为pdf_deadline最后一天")
        if pool_dl and iso_today >= pool_dl:
            status_flags.append("已到pool_deadline(若无二波催化需移入archive并在features留墓碑)")

        compact.append({
            "name": t.get("name", ""),
            "type": t.get("type", ""),
            "start": t.get("start", ""),
            "stage": t.get("stage", ""),
            "recent_history": short_hist,
            "last_today": t.get("today", ""),
            "leader": t.get("leader", ""),
            "tip": t.get("tip", ""),
            "ebb_date": t.get("ebb_date"),
            "pdf_deadline": pdf_dl,
            "pool_deadline": pool_dl,
            "deadline_alert": "；".join(status_flags) if status_flags else "正常在池",
        })

    return {
        "path": tracking_path,
        "updated": (raw.get("meta") or {}).get("updated", ""),
        "evening_search_keywords": (raw.get("meta") or {}).get("evening_search_keywords", []),
        "active_count": len(compact),
        "active_themes": compact,
    }


def main():
    if len(sys.argv) >= 2 and len(sys.argv[1]) == 8 and sys.argv[1].isdigit():
        date_str = sys.argv[1]
        dt = datetime.strptime(date_str, "%Y%m%d")
    else:
        dt = get_default_review_date()
        date_str = dt.strftime("%Y%m%d")

    date_title = f"{dt.strftime('%Y年%m月%d日')} {WEEKDAY_CN[dt.weekday()]}"
    print(f"=== 生成复盘预取快照: {date_title} ({date_str}) ===")

    cache = load_screener_cache(date_str)
    index_rows, total_turnover_yi = fetch_full_indices()
    time.sleep(0.2)
    concept_top, concept_bot = fetch_sector_rankings("concept", top_n=15, bottom_n=8)
    time.sleep(0.2)
    industry_inflow, industry_outflow = fetch_sector_rankings("industry", top_n=8, bottom_n=5)

    zt_struct = summarize_zt_structure(cache)
    week_hist = extract_this_week_history(date_str)
    themes_pool = compress_active_themes(date_str)

    snapshot = {
        "date_str": date_str,
        "date_title": date_title,
        "api_online": bool(index_rows or concept_top or cache),
        "index_table_ready": index_rows,
        "total_turnover_yi": total_turnover_yi,
        "screener_sentiment": cache.get("sentiment") or {},
        "market_breadth": cache.get("breadth") or {},
        "zhaban_count": cache.get("zhaban"),
        "dieting_count": cache.get("dieting"),
        "zt_structure": zt_struct,
        "concept_top15": concept_top,
        "concept_bottom8": concept_bot,
        "industry_inflow_top8": industry_inflow,
        "industry_outflow_top5": industry_outflow,
        "this_week_history": week_hist,
        "active_theme_pool": themes_pool,
    }

    out_dir = "/workspace/stock_images" if (os.path.isdir("/workspace") and os.access("/workspace", os.W_OK)) else SCRIPT_DIR
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"prefetch_{date_str}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=1)

    print(f"✅ 预取快照已保存: {out_path} ({os.path.getsize(out_path)} bytes)")
    print(f"  - 指数数据: {len(index_rows)} 行 | 概念Top15: {len(concept_top)} 项 | 行业资金流: {len(industry_inflow)}+{len(industry_outflow)} 项")
    print(f"  - 选股缓存复用: {'已命中' if cache else '未命中(将由搜索补充)'} | 同周前序历史: {len(week_hist.get('prior_cycle_week', []))} 天")
    print(f"  - 在池活跃题材: {themes_pool.get('active_count', 0)} 个")


if __name__ == "__main__":
    main()

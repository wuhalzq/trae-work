#!/usr/bin/env python3
"""
股票真实概念/题材获取与本地缓存模块
数据源：emweb.securities.eastmoney.com（位于 *.eastmoney.com 白名单内，无需新增域名）
特性：
- 过滤地区、指数成分、财报预增、风格标签等非题材噪声，仅保留真实产业/题材概念
- 磁盘缓存（concept_cache.json，默认 7 天有效），避免重复请求
- 多线程并发预取，2~3 秒完成 100+ 只股票概念补齐
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_PATH = os.path.join(SCRIPT_DIR, "concept_cache.json")
CACHE_TTL_SEC = 7 * 86400

# 过滤非题材类噪声标签（地区/指数/财报/风格/交易特征）
NOISE_KEYWORDS = (
    "板块", "指数", "融资融券", "转融券", "重仓", "减仓", "增仓", "题材股", "趋势股",
    "热股", "昨日", "龙虎榜", "股东", "股权", "新高", "低价", "破净", "高股息",
    "央企", "国企", "回购", "证金", "汇金", "MSCI", "标普", "标准普尔", "富时",
    "深股通", "沪股通", "中证", "深证", "上证", "创业板", "科创板", "百元", "专精特新",
    "预盈", "预亏", "预增", "预减", "业绩", "分红", "高送转", "定增", "ST", "百日",
    "近期", "主力", "机构", "活跃", "龙头", "白马", "蓝筹", "小盘", "中盘", "大盘",
    "微盘", "最近多板", "高市盈率", "低市盈率", "高市净率", "低市净率", "参股", "西部大开发", "长江三角",
    "珠江三角", "京津冀", "一带一路", "贬值受益", "出海", "核准制", "注册制",
    "HS300", "富时罗素", "深成500", "证金", "养老金", "社保", "QFII", "北向",
    "含可转债", "含H股", "含B股", "AB股", "AH股", "破发", "破增发", "次新", "新股",
    "疑似减持", "减持受限", "连续亏损", "亏损", "首亏", "续亏", "扭亏", "微利", "超跌",
    "中报", "季报", "年报", "风险提示", "股权激励", "员工持股",
    "质押", "解禁", "退市", "警示", "高商誉", "绩差", "拟减持", "增持",
)

# 过于宽泛的一级/二级行业名（避免和真实细分概念抢排名）
BROAD_INDUSTRY_NAMES = {
    "计算机", "软件开发", "IT服务Ⅱ", "计算机设备", "其他计算机设备", "横向通用软件",
    "垂直应用软件", "通信", "通信设备", "通信终端及配件", "通信服务",
    "机械设备", "通用设备", "专用设备", "机床工具", "自动化设备", "电机",
    "电子", "半导体", "消费电子", "元件", "光学光电", "电子化学品",
    "汽车", "汽车零部件", "汽车整车", "电力设备", "电池", "光伏设备", "电网设备",
    "医药生物", "化学制药", "医疗服务", "有色金属", "小金属", "贵金属", "工业金属",
    "基础化工", "石油石化", "煤炭", "公用事业", "电力", "房地产", "房地产开发",
    "商贸零售", "食品饮料", "社会服务", "传媒", "国防军工", "建筑装饰", "建筑材料",
    "轻工制造", "家用电器", "纺织服饰", "农林牧渔", "交通运输", "银行", "非银金融",
    "环保", "美容护理", "综合", "钢铁",
}

_MEM_CACHE = None


def _load_cache():
    global _MEM_CACHE
    if _MEM_CACHE is not None:
        return _MEM_CACHE
    if os.path.exists(CACHE_PATH):
        try:
            with open(CACHE_PATH, "r", encoding="utf-8") as f:
                _MEM_CACHE = json.load(f)
                return _MEM_CACHE
        except Exception:
            pass
    _MEM_CACHE = {}
    return _MEM_CACHE


def _save_cache():
    if _MEM_CACHE is None:
        return
    try:
        with open(CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(_MEM_CACHE, f, ensure_ascii=False)
    except Exception:
        pass


def _to_secucode(code):
    c = str(code).strip()
    if c.startswith(("6", "9")):
        return f"SH{c}"
    if c.startswith(("0", "3", "2")):
        return f"SZ{c}"
    return f"BJ{c}"


def _fetch_one(code):
    secucode = _to_secucode(code)
    url = f"https://emweb.securities.eastmoney.com/PC_HSF10/CoreConception/PageAjax?code={secucode}"
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=6).json()
        ssbk = r.get("ssbk", []) or []
        concepts = []
        for x in ssbk:
            name = (x.get("BOARD_NAME") or "").strip()
            btype = str(x.get("BOARD_TYPE", ""))
            if not name or btype in ("1", "2"):
                continue
            if name in BROAD_INDUSTRY_NAMES:
                continue
            if any(k in name for k in NOISE_KEYWORDS):
                continue
            if name not in concepts:
                concepts.append(name)
        return concepts[:15]
    except Exception:
        return []


def prefetch_concepts(codes, max_workers=8):
    """批量预取股票真实概念列表并持久化缓存。"""
    cache = _load_cache()
    now = time.time()
    need = []
    for c in set(codes):
        entry = cache.get(c)
        if not entry or (now - entry.get("ts", 0)) > CACHE_TTL_SEC or not entry.get("concepts"):
            need.append(c)

    if need:
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futs = {ex.submit(_fetch_one, c): c for c in need}
            for fut in as_completed(futs):
                c = futs[fut]
                try:
                    cs = fut.result()
                except Exception:
                    cs = []
                if cs:
                    cache[c] = {"ts": now, "concepts": cs}
        _save_cache()

    def _clean(cs):
        return [x for x in cs if x not in BROAD_INDUSTRY_NAMES and not any(k in x for k in NOISE_KEYWORDS)]

    return {c: _clean(cache.get(c, {}).get("concepts", [])) for c in codes}


def get_stock_concepts(code, fallback_hybk=""):
    cache = _load_cache()
    entry = cache.get(code)
    if entry and entry.get("concepts"):
        return entry["concepts"]
    cs = _fetch_one(code)
    if cs:
        cache[code] = {"ts": time.time(), "concepts": cs}
        _save_cache()
        return cs
    return [fallback_hybk] if fallback_hybk else []


def pick_primary_concept(concepts, hot_score_map, fallback_hybk=""):
    """从股票的多个概念中，选出当前市场最热（hot_score 最高）的主跟随概念。"""
    if not concepts:
        return fallback_hybk or "其他"
    best = max(concepts, key=lambda c: hot_score_map.get(c, 0))
    if hot_score_map.get(best, 0) > 0:
        return best
    return concepts[0] if concepts else (fallback_hybk or "其他")

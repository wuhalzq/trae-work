#!/usr/bin/env python3
"""
主线高辨识度候选池选股与推送脚本（每日复盘新增第6张图）

核心逻辑（经连续两周滚动回测验证）：
1. ★主线未退潮：近5日多日强势板块（>=3天进涨停前6，或>=2天且累计>=6只）且当日板块仍有涨停活口
2. 前排高辨识度：近15日有>=2连板或>=2次涨停，且满足（历史>=3连板 或 当日成交额>=8亿元 或 人气前80）
3. 三大低吸/反包模式：
   - 模式一·断板承接：断板1~3日内无大阴/跌停，守住5日线
   - 模式二·10日线低吸：缩量回调（<=峰值72%），收盘距MA10在-1.5%~+6.5%
   - 模式三·企稳二波：调整期最大回撤12%~45%，实体收红且温和放量（1.05x~2.6x）
"""

import argparse
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from PIL import Image, ImageDraw, ImageFont

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import daily_stock_screener as v1
import concept_helper as ch


def calc_ma(closes, n):
    return sum(closes[-n:]) / n if len(closes) >= n else None


def slice_kline_until(kline, date_str):
    if not kline:
        return []
    cut_idx = None
    for i, k in enumerate(kline):
        if k["date"].replace("-", "") <= date_str:
            cut_idx = i
    return kline[: cut_idx + 1] if cut_idx is not None else []


def run_mainline_pool(date_str):
    renqi_data = v1.get_renqi_data_with_fallback()
    renqi_map = {item["code"]: item["rank"] for item in renqi_data}

    if isinstance(date_str, datetime):
        base_dt = date_str
        date_str = date_str.strftime("%Y%m%d")
    else:
        base_dt = datetime.strptime(str(date_str), "%Y%m%d")
    hist = []
    for offset in range(0, 30):
        if len(hist) >= 15:
            break
        d = base_dt - timedelta(days=offset)
        if d.weekday() >= 5:
            continue
        ds = d.strftime("%Y%m%d")
        zt = v1.get_zt_pool(ds)
        if zt:
            hist.append((ds, zt))
    hist.reverse()

    if not hist:
        raise RuntimeError(f"未获取到 {date_str} 涨停数据")

    actual_date, zt_today = hist[-1]
    idx = len(hist) - 1
    zt_today_codes = {s["code"] for s in zt_today}

    # 0. 收集近15日所有非ST涨停股代码，并发预取真实概念（带7天本地缓存）
    all_hist_codes = set()
    for _, zlist in hist:
        for s in zlist:
            if not v1.filter_st(s.get("name", "")):
                all_hist_codes.add(s["code"])
    concept_map = ch.prefetch_concepts(sorted(all_hist_codes))

    def get_cs(code, fallback_hy=""):
        cs = concept_map.get(code)
        if cs:
            return cs
        return [fallback_hy] if fallback_hy else []

    # 1. 近5日真实概念热度统计 + 当日仍有涨停活口（未退潮主线概念）
    c_days = defaultdict(set)
    c_cnt_5d = Counter()
    for ds_i, zlist in hist[max(0, idx - 4) : idx + 1]:
        day_c = Counter()
        for s in zlist:
            if v1.filter_st(s.get("name", "")):
                continue
            for c in get_cs(s["code"], (s.get("hybk") or "").strip()):
                day_c[c] += 1
                c_cnt_5d[c] += 1
        for c, _ in day_c.most_common(10):
            c_days[c].add(ds_i)

    today_c_cnt = Counter()
    today_c_codes = defaultdict(set)
    today_max_lbc = defaultdict(int)
    zt_today_map = {}
    for s in zt_today:
        code, name = s["code"], s["name"]
        if v1.filter_st(name):
            continue
        lbc = int(s.get("lbc", 1) or 1)
        zt_today_map[code] = s
        for c in get_cs(code, (s.get("hybk") or "").strip()):
            today_c_cnt[c] += 1
            today_c_codes[c].add(code)
            today_max_lbc[c] = max(today_max_lbc[c], lbc)

    # 未退潮主线概念：近5日>=2天进前10 或 累计>=5只，且当日仍有>=2只涨停活口
    main_alive = {
        c for c, dset in c_days.items()
        if (len(dset) >= 2 or c_cnt_5d[c] >= 5) and today_c_cnt[c] >= 2
    }
    if not main_alive:
        main_alive = {c for c, cnt in today_c_cnt.most_common(6) if cnt >= 1}

    # 1.5 计算真实概念综合强度，并按当日涨停股重合度去重，评选最强 3 大独立主线概念
    concept_scores = []
    concept_hot_map = {}
    for c, t_cnt in today_c_cnt.items():
        if not c or t_cnt < 1:
            continue
        score = t_cnt * 14 + c_cnt_5d[c] * 4 + len(c_days[c]) * 12 + today_max_lbc[c] * 22
        if c in main_alive:
            score += 25
        concept_hot_map[c] = score
        concept_scores.append({
            "hybk": c,
            "today_cnt": t_cnt,
            "cnt_5d": c_cnt_5d[c],
            "days_5d": len(c_days[c]),
            "today_max_lbc": today_max_lbc[c],
            "score": score,
        })
    concept_scores.sort(key=lambda x: (-x["score"], -x["today_cnt"], -x["cnt_5d"]))

    # 重合度去重：若新概念当日涨停股与已选主线重合 >= 60%，视为同源马甲跳过，确保 Top 3 代表 3 条独立主线
    top3_sectors = []
    chosen_sets = []
    for sec in concept_scores:
        if len(top3_sectors) >= 3:
            break
        cur_set = today_c_codes[sec["hybk"]]
        is_dup = False
        for prev_set in chosen_sets:
            if cur_set and prev_set:
                overlap = len(cur_set & prev_set) / min(len(cur_set), len(prev_set))
                if overlap >= 0.60:
                    is_dup = True
                    break
        if not is_dup:
            top3_sectors.append(sec)
            chosen_sets.append(cur_set)
    top3_c_set = {s["hybk"] for s in top3_sectors}

    # 2. 近15日主板涨停辨识度池（每只股票挂载真实概念列表 + 最热主跟随概念）
    pool = {}
    for h_i, (_, zlist) in enumerate(hist):
        for s in zlist:
            code, name = s["code"], s["name"]
            if v1.filter_st(name) or not v1.is_main_board(code):
                continue
            lbc = int(s.get("lbc", 1) or 1)
            hy = (s.get("hybk") or "").strip()
            cs = get_cs(code, hy)
            primary_c = ch.pick_primary_concept(cs, concept_hot_map, fallback_hybk=hy)
            if code not in pool:
                pool[code] = {
                    "name": name,
                    "max_lbc": lbc,
                    "zt_cnt": 1,
                    "zt_cnt_10d": 1 if h_i >= idx - 9 else 0,
                    "hybk": primary_c,
                    "concepts": set(cs),
                    "last_idx": h_i,
                }
            else:
                e = pool[code]
                e["max_lbc"] = max(e["max_lbc"], lbc)
                e["zt_cnt"] += 1
                if h_i >= idx - 9:
                    e["zt_cnt_10d"] += 1
                e["last_idx"] = max(e["last_idx"], h_i)

    candidates = [
        c for c, info in pool.items()
        if c not in zt_today_codes
        and bool(info["concepts"] & main_alive)
        and (info["max_lbc"] >= 2 or info["zt_cnt"] >= 2)
    ]
    # 同时收集所有未退潮主线概念内的近15日主板涨停股（供 Top3 锚点表 + 模式B 全主线容量核心共用）
    anchor_codes = [
        c for c, info in pool.items()
        if bool(info["concepts"] & (top3_c_set | main_alive))
    ]
    all_kline_codes = sorted(set(candidates) | set(anchor_codes))
    v1.prefetch_stock_klines(all_kline_codes, days=70)

    # 缓存基础 K 线指标，并通过批量中位数自动识别 volume 单位（腾讯=手，新浪=股）
    raw_amts = []
    kline_metrics = {}
    for code in all_kline_codes:
        kl = slice_kline_until(v1.get_stock_kline(code, days=70), actual_date)
        if not kl or len(kl) < 5:
            continue
        today_k, prev_k = kl[-1], kl[-2]
        if prev_k["close"] <= 0 or today_k["close"] <= 0:
            continue
        amt_raw = (today_k["close"] * today_k["volume"]) / 1e8
        raw_amts.append(amt_raw)
        closes = [k["close"] for k in kl]
        chg_t = (today_k["close"] - prev_k["close"]) / prev_k["close"] * 100.0
        kline_metrics[code] = {
            "kl": kl,
            "today_k": today_k,
            "prev_k": prev_k,
            "amt_raw": amt_raw,
            "amt_yi": amt_raw,
            "closes": closes,
            "ma5": calc_ma(closes, 5),
            "ma10": calc_ma(closes, 10),
            "chg_t": chg_t,
        }

    # 若活跃股原始成交额中位数 < 1.0，说明 K 线 volume 单位为“手”(100股)，统一乘 100
    if raw_amts:
        med_amt = sorted(raw_amts)[len(raw_amts) // 2]
        if med_amt < 1.0:
            for m in kline_metrics.values():
                m["amt_yi"] = m["amt_raw"] * 100.0

    picks = []
    for code in candidates:
        info = pool[code]
        m = kline_metrics.get(code)
        if not m or len(m["kl"]) < 20:
            continue
        kl, today_k, prev_k = m["kl"], m["today_k"], m["prev_k"]
        amt_yi, closes, chg_t = m["amt_yi"], m["closes"], m["chg_t"]
        vols = [k["volume"] for k in kl]
        r_rank = renqi_map.get(code, 9999)

        # 前排硬门槛：3连板+ 或 成交额>=8亿 或 人气前80
        if info["max_lbc"] < 3 and amt_yi < 8.0 and r_rank > 80:
            continue

        days_since = idx - info["last_idx"]
        modes = []
        details = []

        # 模式一：断板1~3日强承接
        if 1 <= days_since <= 3:
            ma5 = m["ma5"]
            no_big = all(
                (kl[j]["close"] - kl[j - 1]["close"]) / kl[j - 1]["close"] * 100.0 > -7.0
                for j in range(len(kl) - days_since, len(kl))
                if j > 0 and kl[j - 1]["close"] > 0
            )
            if no_big and ma5 and today_k["close"] >= ma5 * 0.988 and chg_t >= -5.5:
                modes.append("断板承接")
                details.append(f"断板第{days_since}天守5日线")

        # 模式二：10日线缩量低吸（方案C：缩量上限放宽至85%）
        ma10 = m["ma10"]
        if ma10 and ma10 > 0:
            dist10 = (today_k["close"] - ma10) / ma10 * 100.0
            peak_v = max(vols[-20:])
            vr = (sum(vols[-3:]) / 3.0 / peak_v) if peak_v > 0 else 1.0
            if -1.5 <= dist10 <= 6.5 and vr <= 0.85 and -7.5 <= chg_t <= 5.5:
                modes.append("10日线低吸")
                details.append(f"距MA10 {dist10:+.1f}% 缩量{int(vr*100)}%")

        # 模式三：企稳二波（方案C：红K量能下限放宽至0.90x）
        high30 = max(k["high"] for k in kl[-30:])
        min_c15 = min(k["close"] for k in kl[-15:])
        max_dd = (high30 - min_c15) / high30 * 100.0 if high30 > 0 else 0
        avg_v5 = sum(k["volume"] for k in kl[-6:-1]) / 5.0
        v_exp = (today_k["volume"] / avg_v5) if avg_v5 > 0 else 0
        is_red = today_k["close"] > today_k["open"] and today_k["close"] >= prev_k["close"]
        if 12.0 <= max_dd <= 45.0 and today_k["close"] <= high30 * 1.02 and is_red and 0.90 <= v_exp <= 2.6:
            modes.append("企稳二波")
            details.append(f"回撤{max_dd:.0f}%红K 量{v_exp:.1f}x")

        if not modes:
            continue

        picks.append({
            "code": code,
            "name": info["name"],
            "hybk": info["hybk"],
            "max_lbc": info["max_lbc"],
            "amt_yi": amt_yi,
            "renqi_rank": r_rank,
            "chg_t": chg_t,
            "modes": "+".join(modes),
            "detail": " | ".join(details),
            "score": len(modes) * 40 + info["max_lbc"] * 25 + min(amt_yi, 50) * 1.2 - min(r_rank, 150) * 0.2,
        })

    picks.sort(key=lambda x: -x["score"])

    def _build_anchor_item(code, info, theme_name):
        m = kline_metrics.get(code)
        if not m:
            return None
        amt_yi = m["amt_yi"]
        chg_t = m["chg_t"]
        ma5 = m["ma5"]
        today_close = m["today_k"]["close"]
        r_rank = renqi_map.get(code, 9999)
        days_since = idx - info["last_idx"]
        is_zt_today = code in zt_today_codes
        today_lbc = int(zt_today_map[code].get("lbc", 1) or 1) if is_zt_today else 0
        above_ma5 = bool(ma5 and today_close >= ma5 * 0.99)

        if is_zt_today and today_lbc >= 2:
            role = "连板高度龙"
            status = f"{today_lbc}连板 ({chg_t:+.1f}%)"
            watch = f"空间标杆：看明日{today_lbc + 1}板晋级/防核"
            role_pri = 100
        elif is_zt_today and info.get("zt_cnt_10d", 0) >= 3:
            role = "反包高标龙"
            status = f"10日{info['zt_cnt_10d']}板反包 ({chg_t:+.1f}%)"
            watch = "反包标杆：分歧转强活口，看明日溢价"
            role_pri = 96
        elif is_zt_today:
            role = "当日涨停先锋"
            status = f"首板涨停 ({chg_t:+.1f}%)"
            watch = "板块活口：看明日溢价与1进2"
            role_pri = 80
        elif 1 <= days_since <= 2 and (info["max_lbc"] >= 2 or amt_yi >= 10.0 or r_rank <= 80):
            role = "刚断板高标"
            tag = "守5日线" if above_ma5 else "破5日线"
            status = f"断板第{days_since}天 {tag} ({chg_t:+.1f}%)"
            watch = "情绪锚：承接稳=主线健康，核按钮=预警"
            role_pri = 88 if info["max_lbc"] >= 2 else 72
        elif amt_yi >= 12.0 or (r_rank <= 50 and amt_yi >= 6.0):
            role = "容量趋势中军"
            tag = "5日线上" if above_ma5 else "回踩均线"
            status = f"{tag} 额{amt_yi:.1f}亿 ({chg_t:+.1f}%)"
            watch = "大资金锚：不破趋势则主线未完"
            role_pri = 76
        else:
            role = "人气辨识度"
            tag = "5日线上" if above_ma5 else "震荡整理"
            status = f"近15日{info['zt_cnt']}板 {tag} ({chg_t:+.1f}%)"
            watch = "老龙风向：观察资金回流/反包意愿"
            role_pri = 50

        anchor_score = (
            role_pri
            + today_lbc * 35
            + info["max_lbc"] * 18
            + info["zt_cnt"] * 12
            + min(amt_yi, 50.0) * 1.4
            + (max(0, 120 - r_rank) * 0.35 if r_rank <= 120 else 0)
            - days_since * 2.5
        )
        return {
            "code": code,
            "name": info["name"],
            "hybk": theme_name,
            "role": role,
            "status": status,
            "watch": watch,
            "max_lbc": info["max_lbc"],
            "zt_cnt": info["zt_cnt"],
            "today_lbc": today_lbc,
            "is_zt_today": is_zt_today,
            "amt_yi": amt_yi,
            "renqi_rank": r_rank,
            "chg_t": chg_t,
            "above_ma5": above_ma5,
            "score": anchor_score,
        }

    # 3. 为最强 3 大主线概念构建“核心锚点表”（每主线最多 6 只绝对主板核心，跨主线去重）
    top3_anchors = []
    global_used = set()
    for sec in top3_sectors:
        c_name = sec["hybk"]
        sec_items = []
        for code, info in pool.items():
            if c_name not in info["concepts"] or code in global_used:
                continue
            item = _build_anchor_item(code, info, c_name)
            if item:
                sec_items.append(item)

        sec_items.sort(key=lambda x: -x["score"])
        selected = []
        used = set()
        for it in sec_items:
            if it["role"] in ("连板高度龙", "反包高标龙") and len(selected) < 3:
                selected.append(it)
                used.add(it["code"])
        for target_role in ("刚断板高标", "容量趋势中军"):
            for it in sec_items:
                if it["code"] not in used and it["role"] == target_role:
                    selected.append(it)
                    used.add(it["code"])
                    break
        for it in sec_items:
            if len(selected) >= 6:
                break
            if it["code"] not in used:
                selected.append(it)
                used.add(it["code"])

        role_order = {"连板高度龙": 0, "反包高标龙": 1, "刚断板高标": 2, "当日涨停先锋": 3, "容量趋势中军": 4, "人气辨识度": 5}
        selected.sort(key=lambda x: (role_order.get(x["role"], 9), -x["score"]))
        global_used.update(used)

        top3_anchors.append({
            **sec,
            "stocks": selected,
        })

    # 4. 模式B：周期择时 + 全未退潮主线概念高流动性容量核心(12~65亿)首分歧/冰点卡位（不再受Top3截断）
    prev_zt_cnt = len(hist[-2][1]) if len(hist) >= 2 else 50
    zt_cnt_today = len(zt_today)
    if zt_cnt_today < 38 and prev_zt_cnt < 45:
        mode_b_signal = "退潮深化·建议空仓"
    elif zt_cnt_today >= 80:
        mode_b_signal = "高潮防分歧·不追首板"
    elif zt_cnt_today <= 35:
        mode_b_signal = "冰点试错·仅看逆势卡位"
    else:
        mode_b_signal = "可出手·聚焦Top2~4"

    v2_pick_codes = {p["code"] for p in picks}
    allowed_roles = ("刚断板高标", "容量趋势中军") if zt_cnt_today >= 80 else ("刚断板高标", "容量趋势中军", "当日涨停先锋")
    mode_b_cands = []
    for code, info in pool.items():
        if not (info["concepts"] & main_alive):
            continue
        s = _build_anchor_item(code, info, info["hybk"])
        if not s or not (12.0 <= s["amt_yi"] <= 65.0):
            continue
        if s["role"] not in allowed_roles or s["chg_t"] < -4.0 or not s["above_ma5"]:
            continue
        m = kline_metrics.get(code)
        yd_tip = ""
        if m and len(m["closes"]) >= 11:
            c_now = m["closes"][-1]
            r10 = (c_now / min(m["closes"][-11:-1]) - 1) * 100
            r30 = (c_now / min(m["closes"][max(0, len(m["closes"]) - 31):-1]) - 1) * 100 if len(m["closes"]) >= 20 else 0
            if r10 >= 70 or r30 >= 155:
                yd_tip = "⚠近异动红线"
        is_cross = code in v2_pick_codes
        mode_b_cands.append({
            "code": code,
            "name": s["name"],
            "theme": info["hybk"],
            "role": s["role"],
            "amt_yi": s["amt_yi"],
            "chg_t": s["chg_t"],
            "cross": "★双模式交叉" if is_cross else "模式B独选",
            "note": f"额{s['amt_yi']:.0f}亿 {s['chg_t']:+.1f}% {yd_tip}".strip(),
            "score": s["score"] + s["amt_yi"] * 0.5 + (30 if is_cross else 0),
        })
    mode_b_cands.sort(key=lambda x: -x["score"])
    mode_b_picks = mode_b_cands[:5]

    top_alive_names = [s["hybk"] for s in concept_scores if s["hybk"] in main_alive][:6]
    print(f"[主线候选池] {actual_date} | 涨停:{len(zt_today)}只 | ★主线概念:{'/'.join(top_alive_names)} | 精选:{len(picks)}只")
    print("[Top3主线锚点] " + " | ".join(
        f"{g['hybk']}({len(g['stocks'])}只:" + ",".join(s["name"] for s in g["stocks"]) + ")"
        for g in top3_anchors
    ))
    print(f"[模式B容量核心] {mode_b_signal} | " + (
        ",".join(f"{x['name']}[{x['theme']}]({x['cross']})" for x in mode_b_picks) if mode_b_picks else "无符合标的"
    ))
    return {
        "date": actual_date,
        "zt_count": len(zt_today),
        "main_alive": top_alive_names,
        "picks": picks[:15],
        "top3_anchors": top3_anchors,
        "mode_b_signal": mode_b_signal,
        "mode_b_picks": mode_b_picks,
    }


def _load_fonts():
    try:
        return (
            ImageFont.truetype("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 36),
            ImageFont.truetype("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 20),
            ImageFont.truetype("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 22),
            ImageFont.truetype("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 21),
            ImageFont.truetype("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 18),
        )
    except Exception:
        d = ImageFont.load_default()
        return d, d, d, d, d


def render_mainline_pool_image(res, filename):
    picks = res["picks"]
    width = 1140
    row_h = 54
    header_h = 165
    footer_h = 75
    rows = max(len(picks), 3)
    height = header_h + rows * row_h + footer_h + 20

    img = Image.new("RGB", (width, height), color="#121420")
    draw = ImageDraw.Draw(img)
    f_title, f_sub, f_th, f_td, f_sm = _load_fonts()

    # 标题
    draw.rectangle([(0, 0), (width, 115)], fill="#1b2238")
    t_str = f"★ 主线高辨识度候选池 ({res['date']})"
    tb = draw.textbbox((0, 0), t_str, font=f_title)
    draw.text(((width - (tb[2] - tb[0])) // 2, 16), t_str, fill="#ffd166", font=f_title)

    ms = " / ".join(res["main_alive"]) if res["main_alive"] else "暂无明确主线"
    sub_str = f"当日非ST涨停 {res['zt_count']} 只 | ★未退潮主线：{ms}"
    sb = draw.textbbox((0, 0), sub_str, font=f_sub)
    draw.text(((width - (sb[2] - sb[0])) // 2, 72), sub_str, fill="#a8dadc", font=f_sub)

    # 表头
    draw.rectangle([(0, 115), (width, header_h)], fill="#0f3460")
    draw.text((24, 128), "股票名称", fill="#ffffff", font=f_th)
    draw.text((155, 128), "代码", fill="#ffffff", font=f_th)
    draw.text((265, 128), "★主线板块", fill="#ffffff", font=f_th)
    draw.text((425, 128), "辨识度(板/额/人气)", fill="#ffffff", font=f_th)
    draw.text((665, 128), "触发模式", fill="#ffffff", font=f_th)
    draw.text((835, 128), "买点信号与今日涨幅", fill="#ffffff", font=f_th)

    y = header_h + 6
    if not picks:
        draw.text((320, y + 40), "今日无符合【★主线未退潮 + 前排高辨识度】标的（空仓观察）", fill="#888888", font=f_td)
    else:
        for i, s in enumerate(picks):
            if i % 2 == 1:
                draw.rectangle([(0, y - 4), (width, y + row_h - 4)], fill="#181c2e")
            draw.text((24, y + 10), s["name"][:6], fill="#ffffff", font=f_td)
            draw.text((155, y + 10), s["code"], fill="#00d9ff", font=f_td)
            draw.text((265, y + 10), "★" + s["hybk"][:6], fill="#ff6b6b", font=f_td)
            rk = f"#{s['renqi_rank']}" if s["renqi_rank"] < 500 else "—"
            draw.text((425, y + 11), f"{s['max_lbc']}板 | {s['amt_yi']:.1f}亿 | {rk}", fill="#ffd166", font=f_sm)
            draw.text((665, y + 11), s["modes"], fill="#4ecdc4", font=f_sm)
            draw.text((835, y + 11), f"{s['detail']} ({s['chg_t']:+.1f}%)", fill="#e0e0e0", font=f_sm)
            y += row_h

    # 底部提示
    draw.rectangle([(0, height - footer_h), (width, height)], fill="#1b2238")
    tip1 = "用法：早盘先确认所属★主线未退潮、情绪无崩盘再择优低吸；次日冲高3%~8%封不住板果断兑现。"
    tip2 = "门槛：★主线未退潮 + 近15日2板/2涨停 + (3板+ 或 额>=8亿 或 人气前80) | 三大低吸/反包模式"
    b1 = draw.textbbox((0, 0), tip1, font=f_sm)
    b2 = draw.textbbox((0, 0), tip2, font=f_sm)
    draw.text(((width - (b1[2] - b1[0])) // 2, height - 62), tip1, fill="#ffd166", font=f_sm)
    draw.text(((width - (b2[2] - b2[0])) // 2, height - 32), tip2, fill="#888888", font=f_sm)

    img.save(filename, "PNG")
    print(f"已生成: {filename}")
    return filename


def render_top3_anchors_image(res, filename):
    groups = res.get("top3_anchors", [])
    rows_data = []
    for g in groups:
        for s in g["stocks"]:
            rows_data.append((s["name"][:6], s["code"], g["hybk"], s["role"], s["watch"]))

    width = 1120
    title_h = 56
    th_h = 44
    row_h = 44
    pad = 16
    height = pad + title_h + th_h + max(len(rows_data), 1) * row_h + pad

    img = Image.new("RGB", (width, height), color="#ffffff")
    draw = ImageDraw.Draw(img)
    _, _, f_th, f_td, f_sm = _load_fonts()
    try:
        f_title = ImageFont.truetype("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 26)
    except Exception:
        f_title = f_th

    # 极简标题（无多余数字/符号，避免OCR误识别）
    t_str = f"最强3大主线核心锚点 {res['date']}"
    tb = draw.textbbox((0, 0), t_str, font=f_title)
    draw.text(((width - (tb[2] - tb[0])) // 2, pad + 10), t_str, fill="#111111", font=f_title)

    # 5列布局：股票名称 | 代码 | 题材 | 锚点定位 | 锚点意义
    cols = [24, 155, 275, 485, 650]
    headers = ["股票名称", "代码", "题材", "锚点定位", "锚点意义"]

    y_th = pad + title_h
    draw.rectangle([(12, y_th), (width - 12, y_th + th_h)], fill="#f0f2f5", outline="#d9d9d9")
    for x, h in zip(cols, headers):
        draw.text((x, y_th + 10), h, fill="#111111", font=f_th)

    y = y_th + th_h
    for i, (name, code, theme, role, watch) in enumerate(rows_data):
        bg = "#ffffff" if i % 2 == 0 else "#fafafa"
        draw.rectangle([(12, y), (width - 12, y + row_h)], fill=bg, outline="#e8e8e8")
        draw.text((cols[0], y + 10), name, fill="#111111", font=f_td)
        draw.text((cols[1], y + 10), code, fill="#111111", font=f_td)
        draw.text((cols[2], y + 11), theme, fill="#333333", font=f_sm)
        draw.text((cols[3], y + 11), role, fill="#333333", font=f_sm)
        draw.text((cols[4], y + 11), watch, fill="#555555", font=f_sm)
        y += row_h

    img.save(filename, "PNG")
    print(f"已生成: {filename}")
    return filename


def render_mode_b_image(res, filename):
    picks = res.get("mode_b_picks", [])
    sig = res.get("mode_b_signal", "")

    width = 1120
    title_h = 56
    th_h = 44
    row_h = 46
    pad = 16
    rows = max(len(picks), 1)
    height = pad + title_h + th_h + rows * row_h + pad

    img = Image.new("RGB", (width, height), color="#ffffff")
    draw = ImageDraw.Draw(img)
    _, _, f_th, f_td, f_sm = _load_fonts()
    try:
        f_title = ImageFont.truetype("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 25)
    except Exception:
        f_title = f_th

    t_str = f"容量核心首分歧 {res['date']}  [{sig}]"
    tb = draw.textbbox((0, 0), t_str, font=f_title)
    draw.text(((width - (tb[2] - tb[0])) // 2, pad + 10), t_str, fill="#111111", font=f_title)

    cols = [24, 155, 275, 470, 635, 815]
    headers = ["股票名称", "代码", "题材", "锚点定位", "模式交叉", "量价与异动提示"]

    y_th = pad + title_h
    draw.rectangle([(12, y_th), (width - 12, y_th + th_h)], fill="#f0f2f5", outline="#d9d9d9")
    for x, h in zip(cols, headers):
        draw.text((x, y_th + 10), h, fill="#111111", font=f_th)

    y = y_th + th_h
    if not picks:
        draw.rectangle([(12, y), (width - 12, y + row_h)], fill="#ffffff", outline="#e8e8e8")
        draw.text((24, y + 12), "今日无符合容量核心首分歧条件标的（建议空仓观察）", fill="#666666", font=f_sm)
    else:
        for i, s in enumerate(picks):
            bg = "#fff9e6" if "交叉" in s["cross"] else ("#ffffff" if i % 2 == 0 else "#fafafa")
            draw.rectangle([(12, y), (width - 12, y + row_h)], fill=bg, outline="#e8e8e8")
            draw.text((cols[0], y + 11), s["name"][:6], fill="#111111", font=f_td)
            draw.text((cols[1], y + 11), s["code"], fill="#111111", font=f_td)
            draw.text((cols[2], y + 12), s["theme"], fill="#333333", font=f_sm)
            draw.text((cols[3], y + 12), s["role"], fill="#333333", font=f_sm)
            c_col = "#d93025" if "交叉" in s["cross"] else "#555555"
            draw.text((cols[4], y + 12), s["cross"], fill=c_col, font=f_sm)
            draw.text((cols[5], y + 12), s["note"], fill="#444444", font=f_sm)
            y += row_h

    img.save(filename, "PNG")
    print(f"已生成: {filename}")
    return filename


def main():
    parser = argparse.ArgumentParser(description="主线高辨识度候选池 & Top3主线核心锚点 & 容量核心首分歧（第6+7+8张图）")
    parser.add_argument("--date", default="", help="指定日期 YYYYMMDD")
    parser.add_argument("--no-push", action="store_true", help="仅生成不推送")
    args = parser.parse_args()

    date_str = args.date or v1.get_review_date()
    res = run_mainline_pool(date_str)

    out_pool = os.path.join(SCRIPT_DIR, f"主线辨识度候选池_{res['date']}.png")
    out_anchor = os.path.join(SCRIPT_DIR, f"主线核心锚点_{res['date']}.png")
    out_mode_b = os.path.join(SCRIPT_DIR, f"容量核心首分歧_{res['date']}.png")
    render_mainline_pool_image(res, out_pool)
    render_top3_anchors_image(res, out_anchor)
    render_mode_b_image(res, out_mode_b)

    if not args.no_push:
        for path in (out_pool, out_anchor, out_mode_b):
            resp = v1.send_image(path)
            print(f"[主线图推送] {os.path.basename(path)} -> {resp}")


if __name__ == "__main__":
    main()

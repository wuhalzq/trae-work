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

    # 1. 近5日多日强势主线 + 当日仍有涨停活口（未退潮）
    sec_days = defaultdict(set)
    sec_cnt = Counter()
    for ds_i, zlist in hist[max(0, idx - 4) : idx + 1]:
        day_c = Counter()
        for s in zlist:
            hy = (s.get("hybk") or "").strip()
            if hy and not v1.filter_st(s.get("name", "")):
                day_c[hy] += 1
                sec_cnt[hy] += 1
        for hy, _ in day_c.most_common(6):
            sec_days[hy].add(ds_i)

    today_sec = Counter((s.get("hybk") or "").strip() for s in zt_today if not v1.filter_st(s.get("name", "")))
    # 方案D：近5日>=2天进前6 或 累计>=4只涨停，且当日仍有涨停活口（纳入新主线/次主线）
    main_alive = {
        hy for hy, dset in sec_days.items()
        if (len(dset) >= 2 or sec_cnt[hy] >= 4) and today_sec[hy] >= 1
    }

    # 2. 近15日主板涨停辨识度池
    pool = {}
    for h_i, (_, zlist) in enumerate(hist):
        for s in zlist:
            code, name = s["code"], s["name"]
            if v1.filter_st(name) or not v1.is_main_board(code):
                continue
            lbc = int(s.get("lbc", 1) or 1)
            hy = (s.get("hybk") or "").strip()
            if code not in pool:
                pool[code] = {"name": name, "max_lbc": lbc, "zt_cnt": 1, "hybk": hy, "last_idx": h_i}
            else:
                e = pool[code]
                e["max_lbc"] = max(e["max_lbc"], lbc)
                e["zt_cnt"] += 1
                if not e["hybk"] and hy:
                    e["hybk"] = hy
                e["last_idx"] = max(e["last_idx"], h_i)

    candidates = [
        c for c, info in pool.items()
        if c not in zt_today_codes
        and info["hybk"] in main_alive
        and (info["max_lbc"] >= 2 or info["zt_cnt"] >= 2)
    ]
    v1.prefetch_stock_klines(candidates, days=70)

    picks = []
    for code in candidates:
        info = pool[code]
        kl = slice_kline_until(v1.get_stock_kline(code, days=70), actual_date)
        if not kl or len(kl) < 20:
            continue
        today_k, prev_k = kl[-1], kl[-2]
        if prev_k["close"] <= 0 or today_k["close"] <= 0:
            continue

        amt_yi = (today_k["close"] * today_k["volume"]) / 1e8
        if amt_yi < 0.05:
            amt_yi *= 100.0
        r_rank = renqi_map.get(code, 9999)

        # 前排硬门槛：3连板+ 或 成交额>=8亿 或 人气前80
        if info["max_lbc"] < 3 and amt_yi < 8.0 and r_rank > 80:
            continue

        closes = [k["close"] for k in kl]
        vols = [k["volume"] for k in kl]
        chg_t = (today_k["close"] - prev_k["close"]) / prev_k["close"] * 100.0
        days_since = idx - info["last_idx"]

        modes = []
        details = []

        # 模式一：断板1~3日强承接
        if 1 <= days_since <= 3:
            ma5 = calc_ma(closes, 5)
            no_big = all(
                (kl[j]["close"] - kl[j - 1]["close"]) / kl[j - 1]["close"] * 100.0 > -7.0
                for j in range(len(kl) - days_since, len(kl))
                if j > 0 and kl[j - 1]["close"] > 0
            )
            if no_big and ma5 and today_k["close"] >= ma5 * 0.988 and chg_t >= -5.5:
                modes.append("断板承接")
                details.append(f"断板第{days_since}天守5日线")

        # 模式二：10日线缩量低吸（方案C：缩量上限放宽至85%）
        ma10 = calc_ma(closes, 10)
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
    print(f"[主线候选池] {actual_date} | 涨停:{len(zt_today)}只 | ★主线:{'/'.join(sorted(main_alive))} | 精选:{len(picks)}只")
    return {
        "date": actual_date,
        "zt_count": len(zt_today),
        "main_alive": sorted(main_alive),
        "picks": picks[:15],
    }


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

    try:
        f_title = ImageFont.truetype("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 36)
        f_sub = ImageFont.truetype("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 20)
        f_th = ImageFont.truetype("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 22)
        f_td = ImageFont.truetype("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 22)
        f_sm = ImageFont.truetype("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 19)
    except Exception:
        f_title = f_sub = f_th = f_td = f_sm = ImageFont.load_default()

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


def main():
    parser = argparse.ArgumentParser(description="主线高辨识度候选池（每日复盘第6张图）")
    parser.add_argument("--date", default="", help="指定日期 YYYYMMDD")
    parser.add_argument("--no-push", action="store_true", help="仅生成不推送")
    args = parser.parse_args()

    date_str = args.date or v1.get_review_date()
    res = run_mainline_pool(date_str)
    out_path = os.path.join(SCRIPT_DIR, f"主线辨识度候选池_{res['date']}.png")
    render_mainline_pool_image(res, out_path)

    if not args.no_push:
        resp = v1.send_image(out_path)
        print(f"[主线候选池推送] {os.path.basename(out_path)} -> {resp}")


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""盯盘 · 剧烈波动第一时间提醒
=================================
解决的是「不想时刻盯盘，但真动起来要马上知道」。

## 为什么阈值是这几个数字

2026-12-11 用 BTC/ETH 近 4000 根 1 分钟 K 线实测（66 小时）：

    3 分钟涨跌幅    P50=0.10%  P90=0.27%  P99=0.64%  P99.9=1.46%  最大 1.68%
    |涨跌| ≥0.8%   →  5.0 次/天
    |涨跌| ≥1.0%   →  2.5 次/天
    |涨跌| ≥1.5%   →  1.1 次/天
    |涨跌| ≥2.0%   →  0 次/天（三天一次都没出现）

所以：
    1.2%  急动   —— 一天 1~2 次，是「真有事」的水平
    2.0%  暴动   —— 闹钟级，穿透静音
    0.8%  不动   —— 那是日常呼吸，推了只会让人麻木
阈值定低了最坏：一天几十条，人会直接忽略推送，工具等于废掉。

## 为什么要看量能

同样的 1%，放量和缩量是两回事。放量 4 倍以上的 1.2% 是真有人在下单；
缩量磨出来的 1.2% 经常十分钟后自己走回去。所以推送里必须带量能倍数。

## 为什么要单独认「插针」

1 分钟里振幅 1.2% 以上、但收回来几乎没动 —— 这是流动性猎杀，不是趋势。
对做趋势的人来说，插针恰恰是反向信号（打完就回）。混在「急跌」里推，
会让人在最坏的位置追进去。所以插针单独一档、文案也不同。

## 数据源

data-api.binance.vision —— 币安官方公开数据端点，不按地区封锁。
（api.binance.com 会挡美国 IP，而 GitHub 的机器就在美国。）
"""

import json
import time
import urllib.request
from datetime import datetime, timezone

import breakout as BO

BASE = "https://data-api.binance.vision"
SYMS = ("BTCUSDT", "ETHUSDT")
NAME = {"BTCUSDT": "BTC", "ETHUSDT": "ETH"}

# 阈值（百分比）。改这里就能调灵敏度，别的不用动。
TH_MOVE3 = 1.2        # 3 分钟涨跌 → 急动
TH_MOVE3_HOT = 2.0    # 3 分钟涨跌 → 暴动（闹钟）
TH_MOVE15 = 2.5       # 15 分钟涨跌 → 加速
TH_WICK = 1.2         # 1 分钟振幅 ≥ 这个值才可能是插针
WICK_BACK = 0.35      # 且收盘回到起点 ±这个范围内 → 判定插针
VOL_X = 4.0           # 量能倍数（当前分钟 vs 前 20 分钟均量）

COOL_SEC = 20 * 60    # 同标的同方向同档位，20 分钟内不重复推

# 「差一点」档：0.7%~1.0% 的放量单边。实测 BTC 0.63 条/天 + ETH 0.88 条/天，
# 合并后一天约 1 条 —— 用静默通知发，不响铃不亮屏，你翻手机才看得到。
WEAK_MIN = 0.70
WEAK_VX = 3.0
WEAK_COOL = 30 * 60

_OPENER = None


def _get(url, timeout=12):
    global _OPENER
    if _OPENER is None:
        _OPENER = urllib.request.build_opener()
    with _OPENER.open(urllib.request.Request(
            url, headers={"User-Agent": "radar-price"}), timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def klines(sym, limit=22, timeout=12):
    """最近 limit 根 1 分钟 K 线。最后一根是正在走的那根（实时更新）。"""
    u = "%s/api/v3/klines?symbol=%s&interval=1m&limit=%d" % (BASE, sym, limit)
    rows = _get(u, timeout=timeout)
    return [{"t": int(k[0]), "o": float(k[1]), "h": float(k[2]),
             "l": float(k[3]), "c": float(k[4]), "v": float(k[5])}
            for k in rows]


def ticker24(sym, timeout=12):
    """24 小时统计：涨跌幅、最高最低。只用来给推送补上下文。"""
    d = _get("%s/api/v3/ticker/24hr?symbol=%s" % (BASE, sym), timeout=timeout)
    return {"chg": float(d["priceChangePercent"]),
            "high": float(d["highPrice"]), "low": float(d["lowPrice"]),
            "last": float(d["lastPrice"])}


def judge(ks, t24):
    """看这一组 K 线有没有值得叫醒人的事。返回 dict 或 None。

    返回的 level: 0=别推 1=正常推 2=闹钟级
    """
    if len(ks) < 17:
        return None
    cur = ks[-1]["c"]
    last = ks[-1]
    r3 = (cur / ks[-4]["c"] - 1) * 100
    r15 = (cur / ks[-16]["c"] - 1) * 100
    # 量能：正在走的这根，按已过时间折算成整分钟，避免开盘 5 秒就被判缩量
    elapsed = max(5.0, min(60.0, (time.time() * 1000 - last["t"]) / 1000.0))
    vol_now = last["v"] * (60.0 / elapsed)
    base_v = [k["v"] for k in ks[-21:-1]]
    avg = sum(base_v) / len(base_v) if base_v else 0
    volx = (vol_now / avg) if avg > 0 else 0

    wick = (last["h"] - last["l"]) / cur * 100 if cur else 0
    back = abs(cur / last["o"] - 1) * 100 if last["o"] else 99

    # 插针优先：先判它，否则会被「急跌/急涨」抢走
    if wick >= TH_WICK and back <= WICK_BACK:
        return {"kind": "插针", "level": 1, "dir": 0, "r3": r3, "r15": r15,
                "wick": wick, "volx": volx, "cur": cur, "t24": t24}

    for th, lvl, kind in ((TH_MOVE3_HOT, 2, "暴动"),
                          (TH_MOVE3, 1, "急动")):
        if abs(r3) >= th:
            return {"kind": kind, "level": lvl, "dir": 1 if r3 > 0 else -1,
                    "r3": r3, "r15": r15, "wick": wick, "volx": volx,
                    "cur": cur, "t24": t24}

    if abs(r15) >= TH_MOVE15:
        return {"kind": "加速", "level": 1, "dir": 1 if r15 > 0 else -1,
                "r3": r3, "r15": r15, "wick": wick, "volx": volx,
                "cur": cur, "t24": t24}
    return None


def _fmt_price(p):
    if p >= 1000:
        return "{:,.0f}".format(p)
    if p >= 10:
        return "{:,.2f}".format(p)
    return "{:,.4f}".format(p)


def compose(sym, ev):
    """拼成一条能直接看懂的推送。"""
    nm = NAME.get(sym, sym)
    t24 = ev["t24"] or {}
    cur = ev["cur"]
    if ev["kind"] == "插针":
        title = "🪡 %s 插针 %.2f%%（1分钟）" % (nm, ev["wick"])
        body = ("刚打了一根长影线又收回来了 —— 这是流动性猎杀，不是趋势。\n"
                "现价 %s" % _fmt_price(cur))
    else:
        word = "急涨" if ev["dir"] > 0 else "急跌"
        if ev["kind"] == "加速":
            word = "加速上涨" if ev["dir"] > 0 else "加速下跌"
        if ev["kind"] == "暴动":
            word = "暴涨" if ev["dir"] > 0 else "暴跌"
        span = "15分钟" if ev["kind"] == "加速" else "3分钟"
        pct = ev["r15"] if ev["kind"] == "加速" else ev["r3"]
        icon = "🚀" if ev["dir"] > 0 else "⚡"
        title = "%s %s %s %+.2f%%（%s）" % (icon, nm, word, pct, span)
        body = "%s → %s\n" % (_fmt_price(cur / (1 + pct / 100)), _fmt_price(cur))
        body += "量能 %.1f× 常态" % ev["volx"]
        if t24.get("chg") is not None:
            body += " · 24h %+.2f%%" % t24["chg"]
        # 离 24 小时高/低点多远 —— 判断「还有多少空间」最直观的一眼
        if t24.get("low") and t24.get("high") and cur:
            if ev["dir"] < 0:
                d = (cur / t24["low"] - 1) * 100
                body += "\n距 24h 低点 +%.2f%%" % d
            else:
                d = (t24["high"] / cur - 1) * 100
                body += "\n距 24h 高点 -%.2f%%" % d
    body += " · " + datetime.now().strftime("%H:%M")
    return title, body


def weak(sym, ks):
    """够不上响铃，但确实是放量单边走 —— 静默留个痕，别让你错过前半段。

    为什么要这一档：1.0% 那条线是按「一天 1~2 次」定的，代价是 0.9% 的
    放量砸盘会被吞掉（12-11 15:48 那波就是这样，BTC 0.89% / ETH 0.85%）。
    降到 0.8% 会吵，所以改成「不响铃、但留一条」。
    """
    if len(ks) < 140:
        return None
    seg = ks[-11:]
    c0, c1 = seg[0]["c"], seg[-1]["c"]
    mv = (c1 - c0) / c0 * 100
    if not (WEAK_MIN <= abs(mv) < BO.BURST_MIN):
        return None
    path = sum(abs(seg[j]["c"] - seg[j-1]["c"]) for j in range(1, len(seg))) / c0 * 100
    if not path or abs(mv) / path < BO.EFF_MIN:
        return None
    recent = sum(k["v"] for k in ks[-10:]) / 10
    base = sum(k["v"] for k in ks[-130:-10]) / 120
    vx = recent / base if base else 0
    if vx < WEAK_VX:
        return None
    rng = ks[-70:-10]
    hi = max(k["h"] for k in rng)
    lo = min(k["l"] for k in rng)
    d = 1 if c1 > hi else (-1 if c1 < lo else 0)
    if not d:
        return None
    return {"dir": d, "move": mv, "vx": vx, "eff": abs(mv) / path,
            "edge": hi if d > 0 else lo}


def watch(st, cfg, seconds=240, step=12, log=print):
    """在 Actions 那一轮的空档里连续盯 seconds 秒，每 step 秒看一次。

    为什么塞在这里：workflow 每轮末尾本来就有 240 秒在干等（用来压节奏）。
    把这段白等的时间变成盯盘窗口，延迟从 5 分钟降到十几秒，一分钱不多花。
    """
    import radar_core as R

    if not st.get("pw_ready"):
        st["pw_ready"] = True
        st["pw_cool"] = {}
        log("  [盯盘] 首轮只建基线，不推送")
        return 0

    cool = dict(st.get("pw_cool") or {})
    pushed = 0
    t24_cache, t24_at = {}, 0
    end = time.time() + seconds
    rounds = 0

    while time.time() < end:
        rounds += 1
        # 本轮先攒着不发：BTC 和 ETH 九成时候是同一波行情，各响一次等于刷屏。
        batch = []
        for sym in SYMS:
            try:
                # 要 300 根（5 小时）：启动判定要看 4 小时有没有横着
                ks = klines(sym, limit=300)
            except Exception as e:
                log("  [盯盘] %s 取价失败 %s" % (sym, str(e)[:50]))
                continue
            now = time.time()
            if now - t24_at > 60:
                for s2 in SYMS:
                    try:
                        t24_cache[s2] = ticker24(s2)
                    except Exception:
                        t24_cache.setdefault(s2, {})
                t24_at = now
            # ① 急动 / 插针：只看最后 20 分钟
            ev = judge(ks[-22:], t24_cache.get(sym) or {})
            if ev:
                key = "%s|%s|%s" % (sym, ev["kind"], ev["dir"])
                if cool.get(key, 0) <= now:
                    title, body = compose(sym, ev)
                    batch.append({
                        "kind": ev["kind"], "dir": ev["dir"], "level": ev["level"],
                        "sym": sym, "title": title, "body": body, "key": key,
                        "amp": abs(ev.get("r3") or ev.get("r15") or 0), "tag": "行情",
                    })
            else:
                # 「差一点」：不响铃，静默留一条，免得你错过前半段
                wk = weak(sym, ks)
                if wk:
                    wkey = "%s|弱|%d" % (sym, wk["dir"])
                    if cool.get(wkey, 0) <= now:
                        nmw = NAME.get(sym, sym)
                        batch.append({
                            "kind": "弱信号", "dir": wk["dir"], "level": 0,
                            "sym": sym, "key": wkey, "amp": abs(wk["move"]),
                            "tag": "行情", "weak": True,
                            "title": "👀 %s 在动，还没到线（10分钟 %s%.2f%%）"
                                     % (nmw, "+" if wk["dir"] > 0 else "-", abs(wk["move"])),
                            "body": ("现价 %s · 前 1 小时%s %s\n"
                                     "量能 %.1f× · 效率 %.2f（单边，不是来回震）\n"
                                     "到 %.2f%% 我就正式叫你。"
                                     % (_fmt_price(ks[-1]["c"]),
                                        "上沿" if wk["dir"] > 0 else "下沿",
                                        _fmt_price(wk["edge"]), wk["vx"], wk["eff"],
                                        BO.BURST_MIN)),
                        })

            # ② 平静后启动 / 回踩：要看 4 小时，用完整 K 线
            try:
                for be in BO.check(sym, ks, st):
                    batch.append({
                        "kind": be["kind"], "dir": be["dir"], "level": be["level"],
                        "sym": sym, "title": be["title"], "body": be["body"],
                        "key": "%s|%s|%s" % (sym, be["kind"], be["dir"]),
                        "amp": abs(be.get("move") or 0), "tag": "启动",
                    })
            except Exception:
                import traceback
                log("  [启动] 异常：%s" % traceback.format_exc()[-300:])

        # ---------- 统一发送：同 kind 同方向的多品种合成一条 ----------
        # 本轮只要有真信号，弱信号就全丢掉 —— 反正已经喊你来看盘了
        if any(not it.get("weak") for it in batch):
            batch = [it for it in batch if not it.get("weak")]
        groups = {}
        for it in batch:
            # 回踩不合并：每个品种进场价/止损都不一样，合并会误导
            gk = (it["kind"], it["sym"]) if it["kind"] == "回踩" else (it["kind"], it["dir"])
            groups.setdefault(gk, []).append(it)
        for gk, items in groups.items():
            items.sort(key=lambda x: -x["amp"])
            main = items[0]
            title, body = main["title"], main["body"]
            if len(items) > 1:
                nm_main = NAME.get(main["sym"], main["sym"])
                nm_all = "+".join(NAME.get(i["sym"], i["sym"]) for i in items)
                title = title.replace(nm_main, nm_all, 1)
                body += "\n另外 " + " · ".join(
                    "%s 同向，%.2f%%" % (NAME.get(o["sym"], o["sym"]), o["amp"])
                    for o in items[1:]) + "（同步行情，一起看）"
            if main.get("weak"):
                lvl, snd = "passive", ""      # 静默：不响铃不亮屏，翻手机才看到
            else:
                lvl = "timeSensitive" if main["level"] == 2 else "active"
                snd = "alarm" if main["level"] == 2 else "bell"
            ok, msg = R.bark_push(cfg, title, body, lvl, snd, main["tag"], None, False)
            now2 = time.time()
            for it in items:
                cool[it["key"]] = now2 + (WEAK_COOL if it.get("weak") else COOL_SEC)
            log("  [盯盘] %s %s%s -> %s"
                % ("+".join(i["sym"] for i in items), main["kind"],
                   "（合并 %d 个品种）" % len(items) if len(items) > 1 else "",
                   "成功" if ok else str(msg)[:40]))
            if ok:
                pushed += 1

        st["pw_cool"] = {k: v for k, v in cool.items() if v > time.time()}
        time.sleep(step)

    log("  [盯盘] 本轮盯了 %.0f 秒 / %d 次采样，推送 %d 条"
        % (seconds, rounds, pushed))
    return pushed

# -*- coding: utf-8 -*-
"""「平静后启动 → 冲一波 → 回踩」探测器。

他要的不是「跌 1.2% 就响」，而是这种：
    横盘几个小时没动静 → 突然放量、往一个方向冲几个点 → 回撤一小截
然后在这一小截回撤里找进场点。这是两种完全不同的信号，所以单独一套状态机。

标定依据（BTC/ETH 各 41.7 天 5 分钟线，2026-12-11 实测）：
    4 小时区间 ≤1.2% 之后 2 小时内走 ≥2%  → BTC 0.24 次/天、ETH 0.29 次/天
    放宽到 ≤1.5%                          → 约 0.4 次/天（两天一次）
    这类启动的幅度中位 2.9~3.7%，回撤中位 67~78%
    → 所以「回踩再进」不是保守，是必须：多数启动会吐回去一半以上。

状态机（每个品种一份，存在 state 的 bo 里）：
    idle → armed（识别到压缩） → impulse（放量突破） → pullback（回踩到区间）
         ↘ 假突破：跌回区间内，静默复位，不吵人
"""
import time

# ---------- 阈值（都能改，改完跑 自检-启动.py） ----------
QUIET_H = 4.0        # 压缩观察窗口：4 小时
QUIET_MAX = 1.4      # 4 小时最高最低差 ≤ 这个百分比 → 认定「横着」
QUIET_MIN_H = 1.5    # 至少要横够 1.5 小时才算数（太短的不算压缩）
BRK_MIN = 0.35       # 越过区间边界 ≥ 这个百分比 → 突破
VOL_X = 2.5          # 突破那几分钟量能 ≥ 常态这么多倍
CONFIRM = 1.5        # 从边界算起 ≥ 这个幅度 → 算「真启动」（写进回踩推送里）
PULL_MIN, PULL_MAX = 0.25, 0.60   # 回撤占整段的比例落在这个区间 → 回踩到位
REARM_MIN = 60 * 60  # 一波结束后多久才能重新武装（秒）
DONE_MIN = 180 * 60  # 启动后这么久还没回踩 → 放弃这波（秒）
RANGE_TTL = 6 * 3600  # 武装超过 6 小时还没突破 → 用新区间重算（防用上辈子的价）

NAME = {"BTCUSDT": "BTC", "ETHUSDT": "ETH", "SOLUSDT": "SOL", "BNBUSDT": "BNB"}


def _fmt(p):
    return "{:,.0f}".format(p) if p >= 1000 else ("%.2f" % p)


def _volx(ks, n=3):
    """最近 n 分钟的量能，相对之前 60 分钟均值。"""
    if len(ks) < 30:
        return 0.0
    recent = sum(k["v"] for k in ks[-n:]) / n
    base = sum(k["v"] for k in ks[-63:-3]) / 60.0
    return (recent / base) if base > 0 else 0.0


def _same_dir(ks, d, n=3):
    """最近 n 根 1 分钟是不是都朝同一方向（判断「跳得快」）。"""
    if len(ks) < n + 1:
        return 0
    c = 0
    for i in range(len(ks) - n, len(ks)):
        step = ks[i]["c"] - ks[i - 1]["c"]
        if step * d > 0:
            c += 1
    return c


def squeeze(ks, now=None):
    """过去 QUIET_H 小时的区间宽度。返回 (宽度%, 实际小时数) 或 None。"""
    bars = int(QUIET_H * 60)
    if len(ks) < bars // 2:
        return None
    seg = ks[-bars:]
    hi = max(k["h"] for k in seg)
    lo = min(k["l"] for k in seg)
    cur = seg[-1]["c"]
    if cur <= 0:
        return None
    hours = (seg[-1]["t"] - seg[0]["t"]) / 3600000.0
    return (hi - lo) / cur * 100, hours, hi, lo


def check(sym, ks, st):
    """喂一次最新 K 线，返回要推送的事件列表（可能为空）。

    st 是整个 state（会往里写 bo 字段），这样跨轮次能记住「已经武装了」。

    ⚠️ 关键设计：区间一旦武装就**冻结**，不能每次采样都刷新。
    否则价格往上冲的时候 hi 跟着抬，up_edge 永远比现价高 —— 突破永远不触发。
    这是 2026-12-11 自检抓出来的真 bug，写在这里防复发。
    """
    out = []
    if len(ks) < 60:
        return out
    bo = st.setdefault("bo", {})
    s = bo.setdefault(sym, {})
    now = time.time()
    cur = ks[-1]["c"]
    nm = NAME.get(sym, sym)
    phase = s.get("phase") or "idle"

    sq = squeeze(ks)
    if not sq:
        return out
    width, hours, hi, lo = sq

    # ---------- 1. 武装：横够了才记区间 ----------
    if phase in ("idle", "done"):
        if s.get("done_at") and now - s["done_at"] < REARM_MIN:
            return out
        if hours >= QUIET_MIN_H and width <= QUIET_MAX:
            s.update({"phase": "armed", "hi": hi, "lo": lo,
                      "quiet": width, "quiet_h": hours, "armed_at": now})
            phase = "armed"
        else:
            return out

    # ---------- 2. 突破：拿冻结的边界比 ----------
    if phase == "armed":
        d = 0
        if cur >= s["hi"] * (1 + BRK_MIN / 100.0):
            d = 1
        elif cur <= s["lo"] * (1 - BRK_MIN / 100.0):
            d = -1
        if d:
            vx = _volx(ks)
            if vx >= VOL_X and _same_dir(ks, d, 2) >= 2:
                s.update({"phase": "impulse", "dir": d,
                          "edge": s["hi"] if d > 0 else s["lo"],
                          "peak": cur, "peak_at": now, "t0": now,
                          "volx": vx, "brk_px": cur})
                pct = (cur / s["edge"] - 1) * 100 * d
                out.append({
                    "kind": "启动", "dir": d, "level": 1,
                    "title": "%s %s 启动 · %s突破" % ("🚀" if d > 0 else "🔻", nm,
                                                  "向上" if d > 0 else "向下"),
                    "body": ("横盘 %.1f 小时（区间只有 %.2f%%）后放量走出来了\n"
                             "突破 %s → 现价 %s（%.2f%%）\n"
                             "量能 %.1f× 常态\n"
                             "别追，等回踩。回踩到位我再叫你。"
                             % (s["quiet_h"], s["quiet"], _fmt(s["edge"]), _fmt(cur),
                                pct, vx)),
                })
            else:
                # 破了但没量 —— 慢慢磨上去的不算启动，区间作废重来
                s["phase"] = "idle"
                s["done_at"] = now
            return out
        # 没破：区间被撑得太宽 → 作废；横太久 → 用新区间重算一次
        if width > QUIET_MAX * 1.2:
            s["phase"] = "idle"
            s["done_at"] = now
        elif now - s.get("armed_at", now) > RANGE_TTL:
            s.update({"hi": hi, "lo": lo, "quiet": width,
                      "quiet_h": hours, "armed_at": now})
        return out

    # ---------- 3. 冲高：记极值 ----------
    if phase == "impulse":
        d = s["dir"]
        if (cur - s["peak"]) * d > 0:
            s["peak"], s["peak_at"] = cur, now
        edge = s["edge"]
        amp = abs(s["peak"] - edge) / edge * 100
        s["amp"] = amp

        # 假突破：价格又缩回区间里 → 静默复位，不吵
        back_in = (cur < edge) if d > 0 else (cur > edge)
        if back_in:
            s["phase"] = "idle"
            s["done_at"] = now
            return out

        # 一直不回踩，太久就放弃
        if now - s["t0"] > DONE_MIN:
            s["phase"] = "idle"
            s["done_at"] = now
            return out

        # ---------- 4. 回踩到位 ----------
        span = s["peak"] - edge
        if span > 0 and amp >= CONFIRM:
            retr = (s["peak"] - cur) / span * d
            # 回踩方向：多头就是价格回落；用绝对比例判断
            retr = abs(s["peak"] - cur) / abs(span)
            going_back = (s["peak"] - cur) * d > 0
            if going_back and PULL_MIN <= retr <= PULL_MAX:
                vx = _volx(ks)
                stop = edge
                risk = abs(cur - stop) / cur * 100
                tgt1 = s["peak"]
                tgt2 = s["peak"] + span * d
                s["phase"] = "done"
                s["done_at"] = now
                out.append({
                    "kind": "回踩", "dir": d, "level": 2,
                    "title": "%s %s 回踩到位（回撤 %.0f%%）" % ("🎯", nm, retr * 100),
                    "body": ("冲到 %s（+%.2f%%）后回撤 %.0f%%，现在 %s\n"
                             "参考进场 %s · 止损 %s（-%.2f%%）\n"
                             "第一目标 %s · 第二目标 %s\n"
                             "量能 %.1f× 常态 —— 缩量回踩才是好的，放量回踩别接。"
                             % (_fmt(s["peak"]), s["amp"], retr * 100, _fmt(cur),
                                _fmt(cur), _fmt(stop), risk,
                                _fmt(tgt1), _fmt(tgt2), vx)),
                })
        return out

    # ---------- 5. 冷却后重新武装 ----------
    if phase in ("idle", "done") and s.get("done_at"):
        if now - s["done_at"] < REARM_MIN:
            return out
    return out


def reset(st, sym=None):
    """调试/测试用：清掉状态。"""
    if sym:
        st.get("bo", {}).pop(sym, None)
    else:
        st["bo"] = {}

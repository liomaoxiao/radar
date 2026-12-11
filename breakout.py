# -*- coding: utf-8 -*-
"""「短时爆发 → 冲一波 → 回踩」探测器。

## 他要的到底是什么

2026-12-11 他纠正过一次方向：第一版用「横盘 4 小时」当条件，他说太久了，
「基本上每天都有的这个行情…ETH 不会一直在 6-10 个点重复震荡，
我要的是短时间波动快放量那种，不是来回震的」。

所以判据从「横了很久」改成三件事同时成立：

    净位移   10 分钟里净走了多少（≥1.0%）
    效率     净位移 ÷ 总行程        —— 专治来回震：震荡时 0.2~0.3，单边冲才 0.6+
    量能     最近 10 分钟均量 ÷ 前 2 小时均量（≥2.5×）
    突破     现价必须越过前 1 小时的区间上/下沿（在区间里弹的不算）

## 标定（BTC/ETH 各 25 天、36000 根 1 分钟线，2026-12-11 实测）

    普通档 10m 净≥1.0% + 效率≥0.60 + 量能≥2.5× + 破前 1h 区间 → 每品种约 2.3 次/天，幅度中位 1.4%
    精锐档 10m 净≥0.8% + 效率≥0.80 + 量能≥3.5× + 破前 1h 区间 → 每品种约 1.2 次/天
    两档取并集                                              → 合计约 5.0 次/天（合并 BTC/ETH 后 3~4 条）

精锐档是 2026-12-11 加的：他看了 15:48 那波「BTC -0.89% / ETH -0.85%，
效率 1.00、量能 4.4~10 倍」的完美单边砸盘，说「这个幅度也可以」。
整体降门槛会把来回震的放进来（单档 0.85% → 5.7 次/天，多出来的多是磨人的），
所以改成「幅度可以让，效率和量能不能让」——9 天实测只多 4 条，全是干净单边。

对照：不加「效率」和「破区间」这两条，纯按位移算，会多出三成是来回震的假信号。

## 状态机

    idle ──爆发──> impulse（记峰值）──回撤 25~55%──> 推「回踩到位」──> done
                      └─ 缩回区间内：静默复位，不吵
                      └─ 90 分钟还没回踩：放弃
"""
import time

# ---------- 阈值 ----------
N = 10                # 观察窗口：10 分钟
BURST_MIN = 1.0       # 净位移 ≥ 这个百分比才算「冲起来」（普通档）
EFF_MIN = 0.60        # 净位移 / 总行程 ≥ 这个 → 是单边不是震荡
VOL_X = 2.5           # 量能倍数

# 触发档位：任一条成立就推。
# 2026-12-11 他补了一句「0.89% 的放量砸这个幅度也可以」——
# 那次是效率 1.00、量能 4.4~10 倍的完美单边，只差 0.1 个点没到 1.0 就漏了。
# 与其把主门槛整体下调（会把来回震的也放进来），不如加一条「精锐档」：
# 幅度可以小一点，但必须是真单边（效率≥0.80）且真放量（≥3.5×）。
PATHS = (
    (1.00, 0.60, 2.5),   # 普通档：够一个点，方向够单边
    (0.80, 0.80, 3.5),   # 精锐档：不到一个点，但干净利落 + 放量
)

BURST_HOT = 1.8       # 净位移 ≥ 这个 → 闹钟级
EFF_HOT = 0.70        # 大爆发要求的效率更高
VOL_X_HOT = 3.5       # 大爆发要求的量能
RANGE_MIN = 60        # 前 1 小时区间（不含最近 N 分钟）
PULL_MIN, PULL_MAX = 0.25, 0.55   # 回撤占整段的比例
PULL_AMP_MIN = 0.8    # 整段至少这么大幅度才谈得上回踩进场
DONE_MIN = 90 * 60    # 爆发后这么久还没回踩 → 放弃
REARM_MIN = 30 * 60   # 一波结束后多久才能再来

NAME = {"BTCUSDT": "BTC", "ETHUSDT": "ETH", "SOLUSDT": "SOL", "BNBUSDT": "BNB"}


def _fmt(p):
    return "{:,.0f}".format(p) if p >= 1000 else ("%.2f" % p)


def measure(ks, n=N):
    """算这一瞬间的爆发指标。数据不够返回 None。"""
    if len(ks) < n + 140:
        return None
    seg = ks[-(n + 1):]
    c0, c1 = seg[0]["c"], seg[-1]["c"]
    if c0 <= 0:
        return None
    move = (c1 - c0) / c0 * 100.0
    path = sum(abs(seg[j]["c"] - seg[j - 1]["c"]) for j in range(1, len(seg)))
    path = path / c0 * 100.0
    eff = (abs(move) / path) if path > 0 else 0.0

    recent = sum(k["v"] for k in ks[-n:]) / float(n)
    base_seg = ks[-(n + 120):-n]
    base = sum(k["v"] for k in base_seg) / float(len(base_seg)) if base_seg else 0.0
    vx = (recent / base) if base > 0 else 0.0

    rng = ks[-(n + RANGE_MIN):-n]
    hi = max(k["h"] for k in rng)
    lo = min(k["l"] for k in rng)
    width = (hi - lo) / c1 * 100.0
    return {"move": move, "eff": eff, "vx": vx, "hi": hi, "lo": lo,
            "width": width, "cur": c1, "bars": n}


def check(sym, ks, st):
    """喂一次最新 K 线，返回要推送的事件列表（可能为空）。"""
    out = []
    m = measure(ks)
    if not m:
        return out
    bo = st.setdefault("bo", {})
    s = bo.setdefault(sym, {})
    now = time.time()
    nm = NAME.get(sym, sym)
    phase = s.get("phase") or "idle"
    # 兼容旧版残留：v1（横盘 4 小时那版）会往 state 里写 "armed"。
    # 新状态机没有这个分支，不清理的话会永远卡在 armed、一条都不推 —— 完美静默。
    if phase not in ("idle", "done", "impulse"):
        s.clear()
        phase = "idle"
        s["phase"] = "idle"
    cur = m["cur"]

    # ---------- 1. 爆发 ----------
    if phase in ("idle", "done"):
        if s.get("done_at") and now - s["done_at"] < REARM_MIN:
            return out
        up = cur > m["hi"]
        dn = cur < m["lo"]
        # 档位逐条比对，谁先满足用谁（精锐档门槛低，往往先命中 → 报得更早）
        hit = None
        for mn, ef, vx in PATHS:
            if abs(m["move"]) >= mn and m["eff"] >= ef and m["vx"] >= vx:
                hit = (mn, ef, vx)
                break
        if (up or dn) and hit:
            d = 1 if up else -1
            hot = (abs(m["move"]) >= BURST_HOT and m["eff"] >= EFF_HOT
                   and m["vx"] >= VOL_X_HOT)
            edge = m["hi"] if d > 0 else m["lo"]
            s.update({"phase": "impulse", "dir": d, "edge": edge,
                      "peak": cur, "peak_at": now, "t0": now,
                      "amp": abs(cur - edge) / edge * 100,
                      "move": m["move"], "eff": m["eff"], "vx": m["vx"],
                      "path": hit[0]})
            out.append({
                "kind": "爆发", "dir": d, "level": 2 if hot else 1,
                "move": m["move"], "eff": m["eff"], "vx": m["vx"],
                "path": hit[0],
                "title": "%s %s %s %.2f%%（10分钟）"
                         % ("🚨" if hot else ("🚀" if d > 0 else "🔻"), nm,
                            "急拉" if d > 0 else "急砸", abs(m["move"])),
                "body": ("现价 %s · 前 1 小时%s %s（区间 %.2f%%）\n"
                         "10 分钟走了 %.2f%% · 量能 %.1f× · 效率 %.2f\n"
                         "（效率越接近 1 越是单边，来回震的只有 0.2~0.3）\n"
                         "%s"
                         % (_fmt(cur), "上沿" if d > 0 else "下沿",
                            _fmt(m["hi"] if d > 0 else m["lo"]), m["width"],
                            abs(m["move"]), m["vx"], m["eff"],
                            ("别追高。等回踩 %.0f~%.0f%% 我再叫你。" % (PULL_MIN * 100, PULL_MAX * 100))
                            if d > 0 else
                            ("别急着抄底。等反抽 %.0f~%.0f%% 我再叫你。" % (PULL_MIN * 100, PULL_MAX * 100)))),
            })
        return out

    # ---------- 2. 冲高：记峰值，等回踩 ----------
    if phase == "impulse":
        d = s["dir"]
        if (cur - s["peak"]) * d > 0:
            s["peak"], s["peak_at"] = cur, now
        edge = s["edge"]
        span = abs(s["peak"] - edge)
        s["amp"] = span / edge * 100

        # 缩回区间里 → 假爆发，静默复位
        if (d > 0 and cur < edge) or (d < 0 and cur > edge):
            s["phase"] = "idle"
            s["done_at"] = now
            return out

        # 太久不回踩 → 放弃
        if now - s["t0"] > DONE_MIN:
            s["phase"] = "idle"
            s["done_at"] = now
            return out

        # ---------- 3. 回踩到位 ----------
        if span > 0 and s["amp"] >= PULL_AMP_MIN:
            back = (s["peak"] - cur) * d > 0        # 正在往回走
            retr = abs(s["peak"] - cur) / span
            if back and PULL_MIN <= retr <= PULL_MAX:
                stop = edge
                risk = abs(cur - stop) / cur * 100
                tgt2 = s["peak"] + span * d
                s["phase"] = "done"
                s["done_at"] = now
                out.append({
                    "kind": "回踩", "dir": d, "level": 1,
                    "title": "🎯 %s %s（%s %.0f%%）"
                             % (nm, "回踩到位" if d > 0 else "反抽到位",
                                "回撤" if d > 0 else "反弹", retr * 100),
                    "body": ("刚才 10 分钟%s了 %.2f%%，%s %s\n"
                             "现在%s %.0f%% 到 %s，量能 %.1f×\n"
                             "参考进场 %s · 止损 %s（-%.2f%%）\n"
                             "第一目标 %s（%s）· 第二目标 %s\n"
                             "%s"
                             % ("拉" if d > 0 else "砸", abs(s.get("move", 0)),
                                "冲到" if d > 0 else "砸到", _fmt(s["peak"]),
                                "回撤" if d > 0 else "反抽", retr * 100, _fmt(cur),
                                m["vx"], _fmt(cur), _fmt(stop), risk,
                                _fmt(s["peak"]), "前高" if d > 0 else "前低", _fmt(tgt2),
                                "缩量回踩才接；放量砸回来的别接。" if d > 0
                                else "缩量反抽才接；放量拉回去的别接。")),
                })
        return out

    return out


def reset(st, sym=None):
    if sym:
        st.get("bo", {}).pop(sym, None)
    else:
        st["bo"] = {}

# -*- coding: utf-8 -*-
"""启动/回踩探测器自检。跑法：python 自检-启动.py"""
import sys
import time as _real_time

import breakout as BO

N = [0]
BAD = [0]


def chk(name, cond, detail=""):
    N[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        BAD[0] += 1
        print("  FAIL %s   %s" % (name, detail))


class FakeTime:
    """把 breakout 里的 time.time() 固定住，好模拟「过了多久」。"""
    def __init__(self, t):
        self.t = t

    def time(self):
        return self.t


NOW = 1_800_000_000.0
BO.time = FakeTime(NOW)


def mk(closes, vols=None):
    """按收盘价序列造 1 分钟 K 线，最后一根是「刚走完」的。"""
    ks = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        ks.append({"t": int((NOW - (len(closes) - 1 - i) * 60) * 1000),
                   "o": o, "h": max(o, c), "l": min(o, c), "c": c,
                   "v": (vols[i] if vols else 1.0)})
    return ks


def flat(n=240, px=100.0, jitter=0.4):
    """n 根横盘：在 px±jitter 之间来回。"""
    out = []
    for i in range(n):
        out.append(px + (jitter if i % 2 else -jitter))
    return out


print("一、压缩识别")
st = {}
ks = mk(flat())
ev = BO.check("BTCUSDT", ks, st)
s = st["bo"]["BTCUSDT"]
chk("横盘 4 小时 → 进入武装状态", s.get("phase") == "armed", s)
chk("没突破不推东西", ev == [], ev)
sq = BO.squeeze(ks)
chk("区间宽度算得对（约 0.8%）", sq and abs(sq[0] - 0.8) < 0.05, sq)
chk("横盘时长约 4 小时", sq and abs(sq[1] - 3.98) < 0.1, sq)

print("二、横得不够久不算压缩")
st2 = {}
ks2 = mk(flat(n=60))          # 只有 1 小时
BO.check("BTCUSDT", ks2, st2)
chk("1 小时横盘不武装", st2["bo"]["BTCUSDT"].get("phase") in (None, "idle"),
    st2.get("bo"))

print("三、突破必须放量")
st3 = {}
BO.check("BTCUSDT", mk(flat()), st3)          # 先武装
closes = flat() + [100.5, 100.7, 100.9]
ks3 = mk(closes, vols=[1.0] * 240 + [1.0, 1.0, 1.0])   # 量能没起来
BO.check("BTCUSDT", ks3, st3)
chk("量能不足 → 不认突破（区间作废）", st3["bo"]["BTCUSDT"].get("phase") == "idle",
    st3["bo"]["BTCUSDT"])

print("四、放量突破 → 推「启动」")
st4 = {}
BO.check("BTCUSDT", mk(flat()), st4)          # 先武装：区间冻结在 99.6~100.4
closes = flat() + [100.5, 100.8, 101.0]
ks4 = mk(closes, vols=[1.0] * 240 + [9.0, 10.0, 10.0])
evs = BO.check("BTCUSDT", ks4, st4)
s4 = st4["bo"]["BTCUSDT"]
chk("状态进入 impulse", s4.get("phase") == "impulse", s4)
chk("推了 1 条启动", len(evs) == 1 and evs[0]["kind"] == "启动", evs)
if evs:
    chk("标题带方向", "向上突破" in evs[0]["title"], evs[0]["title"])
    chk("正文写了横盘多久", "横盘" in evs[0]["body"], evs[0]["body"])
    chk("正文写了量能倍数", "量能" in evs[0]["body"], evs[0]["body"])
    chk("正文劝他别追", "别追" in evs[0]["body"], evs[0]["body"])

print("五、假突破：缩回区间里 → 静默复位，不吵")
st5 = {"bo": {"BTCUSDT": {"phase": "impulse", "dir": 1, "edge": 100.4,
                          "peak": 101.0, "peak_at": NOW, "t0": NOW,
                          "amp": 0.6, "quiet": 0.8, "quiet_h": 4.0}}}
ks5 = mk(flat(240) + [100.2, 100.1])
evs5 = BO.check("BTCUSDT", ks5, st5)
chk("跌回区间 → phase 复位", st5["bo"]["BTCUSDT"].get("phase") == "idle",
    st5["bo"]["BTCUSDT"])
chk("复位时不推消息", evs5 == [], evs5)

print("六、回踩到位 → 推「回踩」，带止损与目标")
st6 = {"bo": {"BTCUSDT": {"phase": "impulse", "dir": 1, "edge": 100.4,
                          "peak": 102.2, "peak_at": NOW, "t0": NOW,
                          "amp": 1.79, "quiet": 0.8, "quiet_h": 4.0}}}
# 从 102.2 回撤到 101.48 —— 占整段（1.8）的 40%
ks6 = mk(flat(240) + [102.2, 101.9, 101.6, 101.48])
evs6 = BO.check("BTCUSDT", ks6, st6)
chk("推了 1 条回踩", len(evs6) == 1 and evs6[0]["kind"] == "回踩", evs6)
if evs6:
    b = evs6[0]["body"]
    chk("标题写了回撤比例", "回撤" in evs6[0]["title"], evs6[0]["title"])
    chk("正文有参考进场", "参考进场" in b, b)
    chk("正文有止损", "止损" in b, b)
    chk("正文有目标", "目标" in b, b)
    chk("回踩是闹钟级", evs6[0]["level"] == 2, evs6[0])
chk("推完进 done，不重复推", st6["bo"]["BTCUSDT"].get("phase") == "done",
    st6["bo"]["BTCUSDT"])

print("七、回撤太浅不推")
st7 = {"bo": {"BTCUSDT": {"phase": "impulse", "dir": 1, "edge": 100.4,
                          "peak": 102.2, "peak_at": NOW, "t0": NOW,
                          "amp": 1.79, "quiet": 0.8, "quiet_h": 4.0}}}
ks7 = mk(flat(240) + [102.2, 102.15, 102.1])   # 只回撤 6%
evs7 = BO.check("BTCUSDT", ks7, st7)
chk("回撤 6% 不推", evs7 == [], evs7)

print("八、幅度不够（没到 1.5%）不认回踩")
st8 = {"bo": {"BTCUSDT": {"phase": "impulse", "dir": 1, "edge": 100.4,
                          "peak": 101.0, "peak_at": NOW, "t0": NOW,
                          "amp": 0.6, "quiet": 0.8, "quiet_h": 4.0}}}
ks8 = mk(flat(240) + [101.0, 100.8])
evs8 = BO.check("BTCUSDT", ks8, st8)
chk("只涨 0.6% 就回撤 → 不推", evs8 == [], evs8)

print("九、向下启动同样能认")
st9 = {}
BO.check("ETHUSDT", mk(flat()), st9)          # 先武装
closes = flat() + [99.5, 99.2, 99.0]
ks9 = mk(closes, vols=[1.0] * 240 + [9.0, 10.0, 10.0])
evs9 = BO.check("ETHUSDT", ks9, st9)
chk("向下突破推 1 条", len(evs9) == 1 and evs9[0]["dir"] == -1, evs9)
if evs9:
    chk("标题写「向下突破」", "向下突破" in evs9[0]["title"], evs9[0]["title"])

print("十、一直不回踩 → 超时放弃，不推")
st10 = {"bo": {"BTCUSDT": {"phase": "impulse", "dir": 1, "edge": 100.4,
                           "peak": 103.0, "peak_at": NOW, "t0": NOW - 4 * 3600,
                           "amp": 2.6, "quiet": 0.8, "quiet_h": 4.0}}}
ks10 = mk(flat(240) + [103.0, 102.98])
evs10 = BO.check("BTCUSDT", ks10, st10)
chk("超过 3 小时没回踩 → 复位且不推", evs10 == [] and
    st10["bo"]["BTCUSDT"].get("phase") == "idle", st10["bo"]["BTCUSDT"])

print("十一、真实数据冒烟（联网，失败跳过）")
try:
    import price_watch as PW
    ks_real = PW.klines("BTCUSDT", limit=300)
    st11 = {}
    out = BO.check("BTCUSDT", ks_real, st11)
    sq = BO.squeeze(ks_real)
    chk("真实 300 根能解析", len(ks_real) == 300, len(ks_real))
    chk("真实区间宽度在合理范围", sq and 0 < sq[0] < 20, sq)
    chk("真实数据不抛异常", isinstance(out, list), type(out))
    print("     当前真实区间 %.2f%% / %.1f 小时，状态 %s"
          % (sq[0], sq[1], st11["bo"]["BTCUSDT"].get("phase")))
except Exception as e:
    print("  skip 联网失败：%s" % str(e)[:60])

print("\n" + "=" * 50)
print("  启动探测器自检：%d 通过 / %d 失败" % (N[0] - BAD[0], BAD[0]))
print("=" * 50)
sys.exit(1 if BAD[0] else 0)

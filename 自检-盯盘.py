# -*- coding: utf-8 -*-
"""盯盘模块自检 —— 阈值、插针识别、冷却、文案。

重点不是「跑通」，而是「判对」：把不该推的推了，人会麻木；
该推的没推，等于白做。所以每条断言都对着一个真实场景。
"""
import sys
import time

import price_watch as PW

OK = FAIL = 0


def chk(name, cond, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  ✓ %s" % name)
    else:
        FAIL += 1
        print("  ✗ %s  %s" % (name, extra))


def mk(closes, vol=1.0, last_wick=None):
    """造 22 根 1 分钟 K 线。

    最后一根的时间设成「刚好走完」（now-60s），这样量能倍率不会被
    「正在走的那根只成交了 10 秒」放大，测试结果才稳定。
    """
    now = int(time.time() * 1000)
    ks = []
    n = len(closes)
    for i, c in enumerate(closes):
        t = now - (n - i) * 60000
        o = closes[i - 1] if i else c
        h = max(o, c)
        l = min(o, c)
        ks.append({"t": t, "o": o, "h": h, "l": l, "c": c, "v": vol})
    if last_wick:
        ks[-1]["h"], ks[-1]["l"] = last_wick
    return ks


def flat_then(last_c, pre=100.0, n=22):
    """前 n-1 根平盘，最后一根到 last_c。这样 ks[-4] 正好是 pre。"""
    return [pre] * (n - 1) + [last_c]


T24 = {"chg": -3.2, "high": 48000.0, "low": 46000.0, "last": 46700.0}

print("一、判据")
ev = PW.judge(mk(flat_then(100.0)), T24)
chk("平盘不推", ev is None, ev)

ev = PW.judge(mk(flat_then(100.2)), T24)
chk("0.2% 日常波动不推", ev is None, ev)

ev = PW.judge(mk(flat_then(100.8)), T24)
chk("0.8% 不推（一天 5 次，推了会麻木）", ev is None, ev)

ev = PW.judge(mk(flat_then(101.3)), T24)
chk("1.3% 判急动", ev and ev["kind"] == "急动" and ev["dir"] == 1, ev)

ev = PW.judge(mk(flat_then(98.7)), T24)
chk("1.3% 下跌判急跌方向", ev and ev["kind"] == "急动" and ev["dir"] == -1, ev)

ev = PW.judge(mk(flat_then(102.3)), T24)
chk("2.3% 判暴动 + 闹钟级", ev and ev["kind"] == "暴动" and ev["level"] == 2, ev)

print("二、插针（振幅大但收回来）")
ks = mk(flat_then(100.1))
ks[-1]["h"], ks[-1]["l"] = 101.6, 99.9
ev = PW.judge(ks, T24)
chk("振幅 1.7% 收回 0.1% → 判插针", ev and ev["kind"] == "插针", ev)
chk("插针不按方向推（dir=0）", ev and ev["dir"] == 0, ev)

ks2 = mk(flat_then(101.5))
ks2[-1]["h"], ks2[-1]["l"] = 101.6, 99.9
ev2 = PW.judge(ks2, T24)
chk("振幅大但收在高位 → 不算插针，算急涨", ev2 and ev2["kind"] == "急动", ev2)

print("三、加速（3 分钟没动，15 分钟动了）")
# 前面 7 根在 97.4，之后爬到 100，最后 3 分钟基本平 —— 这才是「慢涨积累」
cl = [97.4] * 7 + [100.0] * 14 + [100.1]
ev = PW.judge(mk(cl), T24)
chk("15 分钟 2.8% 判加速", ev and ev["kind"] == "加速", ev)
chk("加速时 3 分钟幅度很小（不是急动）", ev and abs(ev["r3"]) < 0.5, ev and ev["r3"])

print("四、量能")
ks = mk(flat_then(101.3), vol=1.0)
ks[-1]["v"] = 5.0
ev = PW.judge(ks, T24)
chk("放量 5× 能算出来", ev and 4.0 < ev["volx"] < 6.0, ev and ev["volx"])

print("五、文案")
title, body = PW.compose("BTCUSDT", {
    "kind": "急动", "dir": -1, "r3": -1.42, "r15": -1.9, "wick": 0.2,
    "volx": 4.8, "cur": 46036.0, "t24": T24})
chk("标题带方向与幅度", "急跌" in title and "1.42" in title, title)
chk("正文带量能", "量能" in body and "4.8" in body, body)
chk("正文带 24h 涨跌", "24h" in body, body)
chk("下跌时给「距低点」而不是高点", "低点" in body, body)

title2, body2 = PW.compose("BTCUSDT", {
    "kind": "插针", "dir": 0, "r3": 0.1, "r15": 0.1, "wick": 1.7,
    "volx": 2.0, "cur": 46700.0, "t24": T24})
chk("插针文案明确说「不是趋势」", "不是趋势" in body2, body2)

print("六、watch 循环与冷却")
PW.klines = lambda sym, **kw: mk(flat_then(101.3), vol=6.0)
PW.ticker24 = lambda sym, **kw: T24
sent = []
import radar_core as R
R.bark_push = lambda *a, **k: (sent.append(a[1]), (True, ""))[1]

_orig_syms = PW.SYMS
PW.SYMS = ("BTCUSDT",)          # 只看一个标的，免得 ETH 那条混进计数
st = {"pw_ready": True, "pw_cool": {}}
n = PW.watch(st, {"bark_key": "x"}, seconds=3, step=1, log=lambda *a: None)
chk("同一波异动只推 1 条（冷却生效）", n == 1, "实际 %d 条" % n)
chk("冷却表写进了 state", bool(st.get("pw_cool")), st.get("pw_cool"))
PW.SYMS = _orig_syms

st2 = {}
n2 = PW.watch(st2, {"bark_key": "x"}, seconds=1, step=1, log=lambda *a: None)
chk("首轮只建基线、不推送", n2 == 0 and st2.get("pw_ready") is True, n2)

print("\n七、BTC/ETH 同向 → 合成一条（实测九成行情是同一波，各响一次等于刷屏）")
sent2 = []
R.bark_push = lambda *a, **k: (sent2.append((a[1], a[2])), (True, ""))[1]

PW.klines = lambda sym, **kw: mk(flat_then(101.3), vol=6.0)      # 两个品种都向上冲
st7 = {"pw_ready": True, "pw_cool": {}}
n7 = PW.watch(st7, {"bark_key": "x"}, seconds=1, step=1, log=lambda *a: None)
chk("同向只推 1 条（不是 2 条）", n7 == 1, "实际 %d 条" % n7)
chk("标题合并成 BTC+ETH", bool(sent2) and "BTC+ETH" in sent2[0][0], sent2[0][0] if sent2 else None)
chk("正文点出另一个品种也同向", bool(sent2) and "另外" in sent2[0][1],
    sent2[0][1][-60:] if sent2 else None)
chk("两个品种都进了冷却（下轮不再重复推）",
    len([k for k in st7.get("pw_cool", {}) if "BTCUSDT" in k or "ETHUSDT" in k]) >= 2,
    st7.get("pw_cool"))

print("\n八、方向相反 → 必须分开推 2 条")
sent3 = []
R.bark_push = lambda *a, **k: (sent3.append(a[1]), (True, ""))[1]
def _mk2(sym, **kw):
    if sym == "BTCUSDT":
        return mk(flat_then(101.3), vol=6.0)                       # 上冲
    return mk([100.0] * 19 + [98.9, 98.8, 98.7], vol=6.0)          # 下砸
PW.klines = _mk2
st8 = {"pw_ready": True, "pw_cool": {}}
n8 = PW.watch(st8, {"bark_key": "x"}, seconds=1, step=1, log=lambda *a: None)
chk("一上一下 → 推 2 条", n8 == 2, "实际 %d 条" % n8)

def _quiet(n=290, px=100.0, amp=0.4):
    """前 n 根在 px±amp 之间来回（死水）。"""
    return [px + (amp if i % 2 else -amp) for i in range(n)]

def _ramp(a, b, n):
    return [a + (b - a) * (i + 1) / n for i in range(n)]

def _mkv(closes, vols):
    ks = mk(closes)
    for i, v in enumerate(vols):
        ks[i]["v"] = v
    return ks

print("\n九、「差一点」（0.7~1.0% 但不够精锐）→ 静默提示，不响铃")
calls = []
R.bark_push = lambda *a, **k: (calls.append({"title": a[1], "body": a[2],
                                             "lvl": a[3], "snd": a[4]}), (True, ""))[1]
PW.SYMS = ("BTCUSDT",)
PW.klines = lambda sym, **kw: _mkv(_quiet() + _ramp(100.4, 101.15, 10), [1.0] * 290 + [6.0] * 10)   # 0.75% 放量破区间
st9 = {"pw_ready": True, "pw_cool": {}}
n9 = PW.watch(st9, {"bark_key": "x"}, seconds=1, step=1, log=lambda *a: None)
chk("0.75% 放量 → 推 1 条", n9 == 1, "实际 %d" % n9)
chk("level=passive（不响铃不亮屏）", bool(calls) and calls[-1]["lvl"] == "passive",
    calls[-1] if calls else None)
chk("sound 为空（完全静音）", bool(calls) and calls[-1]["snd"] == "", calls[-1] if calls else None)
chk("标题明说「还没到线」", bool(calls) and "还没到线" in calls[-1]["title"],
    calls[-1]["title"] if calls else None)

print("\n九之二、0.86% 但效率 1.00 + 量能 3.8× → 精锐档，正常响铃")
calls.clear()
# 12-11 15:48 那波的真实形状：差 0.11 个点没到普通档，但干净得像刀切
PW.klines = lambda sym, **kw: _mkv(_quiet() + _ramp(100.4, 101.26, 10), [1.0] * 290 + [3.8] * 10)
st9b = {"pw_ready": True, "pw_cool": {}}
n9b = PW.watch(st9b, {"bark_key": "x"}, seconds=1, step=1, log=lambda *a: None)
chk("0.86% 干净单边 → 推 1 条", n9b == 1, "实际 %d" % n9b)
chk("不是 passive（这个要响）", bool(calls) and calls[-1]["lvl"] != "passive",
    calls[-1] if calls else None)
chk("标题是「急拉」不是「还没到线」",
    bool(calls) and "急拉" in calls[-1]["title"] and "还没到线" not in calls[-1]["title"],
    calls[-1]["title"] if calls else None)

print("\n十、不够 0.7% 或没破区间 → 连静默都不发")
calls.clear()
PW.klines = lambda sym, **kw: _mkv(_quiet() + _ramp(100.4, 100.9, 10), [1.0] * 290 + [6.0] * 10)    # 只涨 0.5%
st10 = {"pw_ready": True, "pw_cool": {}}
n10 = PW.watch(st10, {"bark_key": "x"}, seconds=1, step=1, log=lambda *a: None)
chk("0.5% → 不推", n10 == 0, "实际 %d" % n10)

print("\n十一、本轮已有真信号 → 弱信号全丢掉（不重复打扰）")
calls.clear()
def _mk3(sym, **kw):
    if sym == "BTCUSDT":
        return _mkv(_quiet() + _ramp(100.4, 101.8, 10), [1.0] * 290 + [9.0] * 10)   # 1.4% 强
    return _mkv(_quiet() + _ramp(100.4, 101.15, 10), [1.0] * 290 + [6.0] * 10)  # 0.75% 弱
PW.SYMS = _orig_syms
PW.klines = _mk3
st11 = {"pw_ready": True, "pw_cool": {}}
n11 = PW.watch(st11, {"bark_key": "x"}, seconds=1, step=1, log=lambda *a: None)
chk("只推 1 条（强的那条）", n11 == 1, "实际 %d" % n11)
chk("不是 passive（是真信号）", bool(calls) and calls[-1]["lvl"] != "passive",
    calls[-1]["lvl"] if calls else None)

print("\n" + "=" * 50)
print("  盯盘自检：%d 通过 / %d 失败" % (OK, FAIL))
print("=" * 50)
sys.exit(1 if FAIL else 0)

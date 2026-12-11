# -*- coding: utf-8 -*-
"""爆发/回踩探测器自检。跑法：python 自检-启动.py"""
import sys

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
    def __init__(self, t):
        self.t = t

    def time(self):
        return self.t


NOW = 1_800_000_000.0
BO.time = FakeTime(NOW)


def mk(closes, vols=None):
    ks = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        ks.append({"t": int((NOW - (len(closes) - 1 - i) * 60) * 1000),
                   "o": o, "h": max(o, c), "l": min(o, c), "c": c,
                   "v": (vols[i] if vols else 1.0)})
    return ks


def quiet(n=290, px=100.0, amp=0.4):
    """前 n 根在 px±amp 之间来回（死水）。"""
    return [px + (amp if i % 2 else -amp) for i in range(n)]


def ramp(start, end, steps):
    return [start + (end - start) * (i + 1) / steps for i in range(steps)]


print("一、来回震：净走 1.2% 但效率只有 0.33 → 不推")
ks = mk(quiet() + [100.4, 101.2, 100.6, 101.4, 100.8, 101.6, 100.9, 101.7, 101.0, 101.8, 101.9],
        vols=[1.0] * 290 + [8.0] * 11)
m = BO.measure(ks)
st = {}
ev = BO.check("BTCUSDT", ks, st)
chk("算出的效率确实低", m["eff"] < 0.6, "eff=%.2f" % m["eff"])
chk("效率低 → 不推", ev == [], ev)

print("二、死水不动 → 不推")
ks2 = mk(quiet())
ev2 = BO.check("BTCUSDT", ks2, {})
chk("横着不推", ev2 == [], ev2)

print("三、放量单边冲 1.3% 且破前 1 小时区间 → 推「爆发」")
closes = quiet() + ramp(100.4, 101.7, 10)
ks3 = mk(closes, vols=[1.0] * 290 + [9.0] * 10)
st3 = {}
ev3 = BO.check("BTCUSDT", ks3, st3)
s3 = st3["bo"]["BTCUSDT"]
chk("指标对得上", abs(BO.measure(ks3)["move"] - 1.29) < 0.05,
    "move=%.2f" % BO.measure(ks3)["move"])
chk("推了 1 条", len(ev3) == 1 and ev3[0]["kind"] == "爆发", ev3)
chk("进入 impulse", s3.get("phase") == "impulse", s3)
if ev3:
    t, b = ev3[0]["title"], ev3[0]["body"]
    chk("标题写明 10 分钟与幅度", "10分钟" in t and "%" in t, t)
    chk("正文写了前 1 小时区间", "前 1 小时" in b, b)
    chk("正文写了量能", "量能" in b, b)
    chk("正文写了效率（用来解释不是震荡）", "效率" in b, b)
    chk("正文劝他别追", "别追" in b, b)
    chk("普通爆发不是闹钟级", ev3[0]["level"] == 1, ev3[0])

print("四、量能不足 → 不推")
ks4 = mk(quiet() + ramp(100.4, 101.7, 10), vols=[1.0] * 300)
ev4 = BO.check("BTCUSDT", ks4, {})
chk("没量不推", ev4 == [], ev4)

print("五、在区间里弹（没越界）→ 不推")
wide = [98.0 + (4.0 if i % 2 else 0) for i in range(290)]     # 前 1 小时区间 98~102
ks5 = mk(wide + ramp(99.0, 100.6, 10), vols=[1.0] * 290 + [9.0] * 10)
m5 = BO.measure(ks5)
ev5 = BO.check("BTCUSDT", ks5, {})
chk("位移够但没破区间", abs(m5["move"]) > 1.0 and m5["cur"] < m5["hi"],
    "move=%.2f cur=%.1f hi=%.1f" % (m5["move"], m5["cur"], m5["hi"]))
chk("没越界不推", ev5 == [], ev5)

print("六、向下爆发 → 推「急砸」")
ks6 = mk(quiet() + ramp(99.6, 98.3, 10), vols=[1.0] * 290 + [9.0] * 10)
st6 = {}
ev6 = BO.check("ETHUSDT", ks6, st6)
chk("向下也推 1 条", len(ev6) == 1 and ev6[0]["dir"] == -1, ev6)
if ev6:
    chk("标题是急砸", "急砸" in ev6[0]["title"], ev6[0]["title"])

print("七、大爆发（1.9% + 效率高 + 量能 4 倍）→ 闹钟级")
ks7 = mk(quiet() + ramp(100.4, 102.3, 10), vols=[1.0] * 290 + [12.0] * 10)
ev7 = BO.check("BTCUSDT", ks7, {})
chk("推 1 条且是闹钟级", len(ev7) == 1 and ev7[0]["level"] == 2, ev7)
if ev7:
    chk("标题带 🚨", "🚨" in ev7[0]["title"], ev7[0]["title"])

print("八、回踩到位 → 推「回踩」，带止损与目标")
st8 = {"bo": {"BTCUSDT": {"phase": "impulse", "dir": 1, "edge": 100.4,
                          "peak": 102.0, "peak_at": NOW, "t0": NOW,
                          "amp": 1.59, "move": 1.3, "eff": 0.9, "vx": 6.0}}}
ks8 = mk(quiet() + [102.0, 101.7, 101.4, 101.3])
ev8 = BO.check("BTCUSDT", ks8, st8)
chk("推了 1 条回踩", len(ev8) == 1 and ev8[0]["kind"] == "回踩", ev8)
if ev8:
    b = ev8[0]["body"]
    chk("标题写了回撤比例", "回撤" in ev8[0]["title"], ev8[0]["title"])
    chk("有参考进场", "参考进场" in b, b)
    chk("有止损", "止损" in b, b)
    chk("有两个目标", "第一目标" in b and "第二目标" in b, b)
    chk("提醒缩量才接", "缩量" in b, b)
chk("推完进 done", st8["bo"]["BTCUSDT"].get("phase") == "done", st8["bo"]["BTCUSDT"])

print("九、回撤太浅（6%）→ 不推")
st9 = {"bo": {"BTCUSDT": {"phase": "impulse", "dir": 1, "edge": 100.4,
                          "peak": 102.0, "peak_at": NOW, "t0": NOW,
                          "amp": 1.59, "move": 1.3, "eff": 0.9, "vx": 6.0}}}
ks9 = mk(quiet() + [102.0, 101.95, 101.9])
chk("回撤 6% 不推", BO.check("BTCUSDT", ks9, st9) == [], "")

print("十、缩回区间里 → 假爆发，静默复位")
st10 = {"bo": {"BTCUSDT": {"phase": "impulse", "dir": 1, "edge": 100.4,
                           "peak": 101.6, "peak_at": NOW, "t0": NOW,
                           "amp": 1.2, "move": 1.1, "eff": 0.8, "vx": 5.0}}}
ks10 = mk(quiet() + [101.6, 101.0, 100.3])
ev10 = BO.check("BTCUSDT", ks10, st10)
chk("缩回区间 → 复位且不推", ev10 == [] and
    st10["bo"]["BTCUSDT"].get("phase") == "idle", st10["bo"]["BTCUSDT"])

print("十一、90 分钟不回踩 → 放弃")
st11 = {"bo": {"BTCUSDT": {"phase": "impulse", "dir": 1, "edge": 100.4,
                           "peak": 103.0, "peak_at": NOW, "t0": NOW - 2 * 3600,
                           "amp": 2.6, "move": 2.0, "eff": 0.9, "vx": 8.0}}}
ks11 = mk(quiet() + [103.0, 102.98])
ev11 = BO.check("BTCUSDT", ks11, st11)
chk("超时复位且不推", ev11 == [] and st11["bo"]["BTCUSDT"].get("phase") == "idle",
    st11["bo"]["BTCUSDT"])

print("十三、旧版残留 armed 能自愈（不然后永远卡死）")
st13 = {"bo": {"BTCUSDT": {"phase": "armed", "hi": 100.4, "lo": 99.6,
                           "quiet": 0.8, "quiet_h": 4.0}}}
ks13 = mk(quiet() + ramp(100.4, 101.7, 10), vols=[1.0] * 290 + [9.0] * 10)
ev13 = BO.check("BTCUSDT", ks13, st13)
chk("armed 残留被清掉", st13["bo"]["BTCUSDT"].get("phase") != "armed",
    st13["bo"]["BTCUSDT"])
chk("清理后照常能触发", len(ev13) == 1 and ev13[0]["kind"] == "爆发", ev13)

print("十二、真实数据冒烟（联网，失败跳过）")
try:
    import price_watch as PW
    ks_r = PW.klines("BTCUSDT", limit=300)
    m_r = BO.measure(ks_r)
    st_r = {}
    out_r = BO.check("BTCUSDT", ks_r, st_r)
    chk("真实 300 根能算指标", m_r is not None, m_r)
    chk("真实位移是有限数", abs(m_r["move"]) < 50, m_r)
    chk("真实数据不抛异常", isinstance(out_r, list), type(out_r))
    print("     此刻真实：10 分钟 %+.2f%% · 效率 %.2f · 量能 %.2f× · 前1h区间 %.2f%%"
          % (m_r["move"], m_r["eff"], m_r["vx"], m_r["width"]))
except Exception as e:
    print("  skip 联网失败：%s" % str(e)[:60])

print("十四、急砸文案不能用上涨那套（回放 12-10 时发现的）")
st14 = {}
ks14 = mk(quiet() + ramp(99.6, 98.2, 10), vols=[1.0] * 290 + [9.0] * 10)
ev14 = BO.check("ETHUSDT", ks14, st14)
b14 = ev14[0]["body"] if ev14 else ""
chk("急砸说「抄底」不说「别追高」", "抄底" in b14 and "别追高" not in b14, b14[-40:])
chk("急砸说「反抽」不说「回踩」", "反抽" in b14 and "回踩" not in b14, b14[-40:])

print("十五、反抽到位文案：标题说反抽，目标说前低")
st15 = {"bo": {"ETHUSDT": {"phase": "impulse", "dir": -1, "edge": 99.6,
                           "peak": 98.2, "peak_at": NOW, "t0": NOW,
                           "amp": 1.41, "move": -1.4, "eff": 0.8, "vx": 4.0}}}
ks15 = mk(quiet() + ramp(99.6, 98.2, 10) + [98.6, 98.75, 98.85],
          vols=[1.0] * 290 + [9.0] * 10 + [2.0, 2.0, 2.0])
ev15 = BO.check("ETHUSDT", ks15, st15)
chk("标题是「反抽到位」", bool(ev15) and "反抽到位" in ev15[0]["title"],
    ev15[0]["title"] if ev15 else None)
chk("目标说「前低」不说「前高」", bool(ev15) and "前低" in ev15[0]["body"]
    and "前高" not in ev15[0]["body"], ev15[0]["body"][-60:] if ev15 else None)

print("\n" + "=" * 50)
print("  爆发探测器自检：%d 通过 / %d 失败" % (N[0] - BAD[0], BAD[0]))
print("=" * 50)
sys.exit(1 if BAD[0] else 0)

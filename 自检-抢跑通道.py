# -*- coding: utf-8 -*-
"""
自检：抢发通道（@DeItaone / @TreeNewsFeed）+ SEC 8-K + 美股时段行

守住三条：
  1. 抢发通道只放「硬事件」，日常宏观闲聊一条都不许漏过去（否则刷屏）
  2. 8-K 只用 CIK 匹配（公司改名不影响），首轮不补发存量，失败不丢
  3. 推送末尾那行时段必须算对 —— 尤其是周末和「维护休市」那 1 小时

跑法：python 自检-抢跑通道.py
"""
import sys
from datetime import datetime, timezone, timedelta

sys.path.insert(0, ".")
import radar_core as R
import gh_radar as G

OK = FAIL = 0
BAD = []
BJT = timezone(timedelta(hours=8))


def ck(name, cond, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  ✓ %s" % name)
    else:
        FAIL += 1
        BAD.append("%s  %s" % (name, extra))
        print("  ✗ %s  %s" % (name, extra))


def sec(t):
    print("\n" + t)


# ============================================================
sec("一、抢发过滤：该推的必须推")
# ============================================================
MUST = [
    ("JUST IN: Russia declares war on NATO", "critical"),
    ("Israel launches airstrike on Iran nuclear facility", "critical"),
    ("Binance halts withdrawals amid exploit, $700M drained", "critical"),
    ("Tether depegs after reserve disclosure", "critical"),
    ("OFAC sanctions three crypto mixers", "timeSensitive"),
    ("Nvidia CEO Jensen Huang resigns, shares plunge 8%", "timeSensitive"),
    ("Tesla downgraded to sell at Morgan Stanley", "timeSensitive"),
    ("Apple to acquire AI startup for $3 billion", "timeSensitive"),
    ("MicroStrategy buys another 10,000 bitcoin", "timeSensitive"),
    ("SEC approves spot Ethereum ETF", "timeSensitive"),
    ("Stocks plunge as Nasdaq enters correction", "timeSensitive"),
    ("Credit Suisse says it will cut 9,000 jobs, stock slumps", "timeSensitive"),
]
for t, want in MUST:
    go, level, why = G.squawk_hit(t)
    ck("推[%s] %s" % (want[:5], t[:52]), go and level == want,
       "go=%s level=%s" % (go, level))

# ============================================================
sec("二、抢发过滤：闲聊/日常/已预期数据 一条都不许推")
# ============================================================
QUIET = [
    "* * * * * FED'S POWELL: WE ARE NOT ON A PRESET COURSE",
    "Good morning everyone, coffee time",
    "Beautiful sunset in Rome today",
    "Bitcoin is up 2% today",
    "Trump says he had a great meeting, very productive",
    "SEC approves new rule on disclosure forms",
    "US CPI comes in at 3.2% vs 3.1% expected",
    "Ethereum transaction fees hit 3-month low",
    "Thanks to everyone who joined the space tonight",
    "Solana announces new developer grant program",
]
for t in QUIET:
    go, level, why = G.squawk_hit(t)
    ck("不推 %s" % t[:52], not go, "却判 %s/%s" % (go, level))

# ============================================================
sec("三、SEC 8-K：只认 CIK，首轮建基线，不补发存量")
# ============================================================
ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
 <title>Latest Filings</title>
 <entry>
  <title>8-K - NVIDIA CORP (0001045810) (Filer)</title>
  <link rel="alternate" href="https://www.sec.gov/Archives/edgar/data/1045810/000104581026000001/doc.htm"/>
  <updated>2026-12-09T01:30:00-05:00</updated>
 </entry>
 <entry>
  <title>8-K - SOME RANDOM MICRO CAP (0009999999) (Filer)</title>
  <link rel="alternate" href="https://www.sec.gov/Archives/edgar/data/999999/000999999026000002/doc.htm"/>
  <updated>2026-12-09T01:20:00-05:00</updated>
 </entry>
 <entry>
  <title>8-K - TESLA, INC. (0001318605) (Filer)</title>
  <link rel="alternate" href="https://www.sec.gov/Archives/edgar/data/1318605/000131860526000003/doc.htm"/>
  <updated>2026-12-09T01:10:00-05:00</updated>
 </entry>
</feed>
"""

ATOM_NEW = ATOM.replace(
    "000104581026000001", "000104581026000009").replace(
    "8-K - NVIDIA CORP", "8-K - NVIDIA CORP").replace(
    "000131860526000003", "000131860526000008")

sent = []


def fake_push(cfg, title, body, level="active", sound="bell", group="", url=None,
              footer=True):
    sent.append({"title": title, "body": body, "level": level,
                 "group": group, "url": url})
    return True, "ok"


real_push = R.bark_push
real_fetch = R.fetch
R.bark_push = fake_push
G_CFG_KEY = G.CFG.get("bark_key")
G.CFG["bark_key"] = "test"

try:
    # --- 首轮：只建基线 ---
    R.fetch = lambda *a, **k: ATOM.encode("utf-8")
    st = {"edgar_seen": [], "edgar_ready": False}
    n = G.edgar_round(st)
    ck("首轮不推", n == 0, "推了 %d" % n)
    ck("首轮建了基线", st["edgar_ready"] is True)
    ck("两条关注名单已入去重表", len(st["edgar_seen"]) == 2,
       st["edgar_seen"])
    ck("非关注名单被忽略",
       all("999999" not in x for x in st["edgar_seen"]), st["edgar_seen"])

    # --- 第二轮：同一份 feed，不能重复推 ---
    sent.clear()
    n = G.edgar_round(st)
    ck("同一份 feed 不重推", n == 0, "推了 %d" % n)

    # --- 第三轮：两份都换了 accession（等于两家都交了新 8-K）---
    R.fetch = lambda *a, **k: ATOM_NEW.encode("utf-8")
    sent.clear()
    n = G.edgar_round(st)
    ck("新 8-K 都推出来", n == 2, "n=%d" % n)
    ck("标题带代码", bool(sent) and "NVDA" in sent[0]["title"], sent and sent[0]["title"])
    ck("正文说明为什么快", bool(sent) and "8-K" in sent[0]["body"])
    ck("带原文链接", bool(sent) and "sec.gov" in (sent[0]["url"] or ""))
    ck("两家都在去重表里", len(st["edgar_seen"]) == 4, len(st["edgar_seen"]))

    # --- 抓取失败：不许崩，也不许吞掉基线 ---
    R.fetch = lambda *a, **k: None
    n = G.edgar_round(st)
    ck("抓取失败安全返回", n == 0)
finally:
    R.bark_push = real_push
    R.fetch = real_fetch
    G.CFG["bark_key"] = G_CFG_KEY or ""

# ============================================================
sec("四、抢发通道：基线/去重/失败不丢")
# ============================================================
POSTS = [
    {"id": "2130000000000000010", "text": "Good morning everyone", "ts": 1765300000000},
    {"id": "2130000000000000020", "text": "Nvidia CEO resigns, shares plunge 9%", "ts": 1765300100000},
]
POSTS_NEW = [
    {"id": "2130000000000000020", "text": "Nvidia CEO resigns, shares plunge 9%", "ts": 1765300100000},
    {"id": "2130000000000000030", "text": "JUST IN: Binance halts withdrawals after exploit", "ts": 1765300200000},
]


def fake_multi(handle, timeout=18, targets=None):
    return (POSTS_NEW if handle == "DeItaone" else []), "mock"


real_multi = G.jina_posts_multi
R.bark_push = fake_push
G.CFG["bark_key"] = "test"
try:
    G.jina_posts_multi = lambda h, timeout=18, targets=None: (POSTS, "mock")
    st = {"sq_seen": [], "sq_max": {}}
    sent.clear()
    n = G.squawk_round(st)
    ck("首轮只建水位不推", n == 0, "推了 %d" % n)
    ck("水位记到最新一条", st["sq_max"].get("DeItaone") == "2130000000000000020",
       st["sq_max"])

    G.jina_posts_multi = fake_multi
    st.pop("sq_baseline", None)
    sent.clear()
    n = G.squawk_round(st)
    ck("只推新增的硬事件", n == 1, "推了 %d" % n)
    ck("推的是 halts withdrawals", bool(sent) and "halts withdrawals" in sent[0]["body"],
       sent and sent[0]["body"][:60])
    ck("闲聊没推", all("Good morning" not in s["body"] for s in sent))
    ck("硬事件用 critical", bool(sent) and sent[0]["level"] == "critical",
       sent and sent[0]["level"])

    sent.clear()
    n = G.squawk_round(st)
    ck("重复轮不重推", n == 0, "推了 %d" % n)
finally:
    G.jina_posts_multi = real_multi
    R.bark_push = real_push

# ============================================================
sec("五、美股时段行：算得对")
# ============================================================
# 2026-12 冬令时：北京 = 美东 + 13h
CASES = [
    ("2026-12-09T02:30:00+00:00", "夜盘"),      # 北京 10:30 = 美东 21:30
    ("2026-12-09T06:00:00+00:00", "夜盘"),      # 北京 14:00 = 美东 01:00
    ("2026-12-09T14:30:00+00:00", "常规"),      # 北京 22:30 = 美东 09:30
    ("2026-12-09T18:00:00+00:00", "常规"),      # 北京 02:00 = 美东 13:00
    ("2026-12-10T00:30:00+00:00", "盘后"),      # 北京 08:30 = 美东 19:30
    ("2026-12-10T01:00:00+00:00", "维护休市"),  # 北京 09:00 = 美东 20:00
    ("2026-12-12T03:00:00+00:00", "周末休市"),
    ("2026-12-13T12:00:00+00:00", "周末休市"),  # 周日早上
    ("2026-12-14T02:00:00+00:00", "夜盘"),      # 周日 21:00 开盘
]
for u, want in CASES:
    s = R.us_session(datetime.fromisoformat(u))
    ck("%s -> %s" % (u[5:16], want), s["phase"] == want, s["phase"])

# 流动性等级要与时段匹配
LIQ = {"night": "薄", "pre": "中", "regular": "厚", "post": "中",
       "halt": "无", "weekend": "无"}
for k, v in LIQ.items():
    ck("流动性 %s=%s" % (k, v), R.US_PHASES[k][1] == v)

# 休息中必须给出「距开盘」
s = R.us_session(datetime.fromisoformat("2026-12-10T01:30:00+00:00"))
ck("维护中距开盘 30m", "30m" in s["label"], s["label"])
s = R.us_session(datetime.fromisoformat("2026-12-12T03:00:00+00:00"))
ck("周末距开盘含天数", "d" in s["label"], s["label"])
# 交易中必须给出「距常规」
s = R.us_session(datetime.fromisoformat("2026-12-09T06:00:00+00:00"))
ck("夜盘距常规 8h30m", "8h30m" in s["label"], s["label"])

# DST 校验
ck("7 月是夏令时 -4", R._us_offset_hours(datetime(2026, 7, 15, tzinfo=timezone.utc)) == -4)
ck("12 月是冬令时 -5", R._us_offset_hours(datetime(2026, 12, 15, tzinfo=timezone.utc)) == -5)
ck("3 月第二个周日之前仍 -5",
   R._us_offset_hours(datetime(2026, 3, 7, tzinfo=timezone.utc)) == -5)
ck("3 月第二个周日之后 -4",
   R._us_offset_hours(datetime(2026, 3, 10, tzinfo=timezone.utc)) == -4)

# ============================================================
sec("六、推送正文：时段行在，且校验码仍在最后")
# ============================================================
body = R.push_body({"bark_sig": "雷达盾-7K3M"}, "测试正文", True)
ck("正文含 ⏱ 时段行", "⏱" in body, body)
ck("校验码仍在最后一行", body.strip().split("\n")[-1].startswith("🛡"), body)
ck("行情行在校验码之前", body.index("⏱") < body.index("🛡"))
b2 = R.push_body({"bark_sig": "雷达盾-7K3M"}, "运维消息", False)
ck("footer=False 时不加时段行", "⏱" not in b2, b2)

# 主流程必须挂上这两个新环节
import inspect
src = inspect.getsource(G.main)
ck("main 里挂了 8-K", "edgar_round" in src)
ck("main 里挂了抢发", "squawk_round" in src)

print("\n" + "=" * 60)
print("通过 %d / %d" % (OK, OK + FAIL))
if BAD:
    print("\n失败项：")
    for b in BAD:
        print("  - " + b)
print("=" * 60)
sys.exit(0 if FAIL == 0 else 1)

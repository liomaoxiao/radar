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
import json
import time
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
sec("三、syndication 解析：从 __NEXT_DATA__ 里挖推文")
# ============================================================
# 样本照真实结构写：X 给嵌入式时间线用的 JSON，推文本体在
# entries[].content.tweet 里，字段是 id_str / full_text / created_at。
SAMPLE = (
    '<html><body><script id="__NEXT_DATA__" type="application/json">'
    '{"props":{"pageProps":{"timeline":{"entries":['
    '{"type":"tweet","content":{"tweet":{"id_str":"1866000000000000001",'
    '"full_text":"JUST IN: Binance halts withdrawals after exploit",'
    '"created_at":"2026-12-09T02:30:00.000Z","favorite_count":1280,'
    '"retweet_count":300,"reply_count":44,"quote_count":12,'
    '"user":{"screen_name":"DeItaone","name":"Walter Bloomberg"}}}},'
    '{"type":"tweet","content":{"tweet":{"id_str":"1866000000000000002",'
    '"full_text":"RT @someone: hello there","created_at":"2026-12-09T02:25:00.000Z",'
    '"favorite_count":3,"user":{"screen_name":"DeItaone","name":"Walter Bloomberg"},'
    '"retweeted_status":{"id_str":"1"}}}}'
    ']}}}}</script></body></html>'
)
_p = G.parse_syndication(SAMPLE, "DeItaone")
ck("挖出 2 条", len(_p) == 2, len(_p))
ck("带真实点赞数（旧的 markdown 路永远是 0）", bool(_p) and _p[0]["likes"] == 1280,
   _p and _p[0]["likes"])
ck("ts 是毫秒", bool(_p) and _p[0]["ts"] > 10 ** 12, _p and _p[0]["ts"])
ck("转推被标出来", any(p["is_rt"] for p in _p))
ck("按时间倒序", bool(_p) and _p[0]["ts"] >= _p[-1]["ts"])
ck("没有 __NEXT_DATA__ 返回空", G.parse_syndication("<html></html>") == [])
ck("非法 JSON 不崩", G.parse_syndication(
    '<script id="__NEXT_DATA__">{not json</script>') == [])

# 兜底顺序：syndication 不通时必须退回 markdown，不能整轮空手
# UserTweets 的 GraphQL 回包结构（照真实形状缩样）
UT = {
    "data": {"user": {"result": {"timeline_v2": {"timeline": {"instructions": [
        {"type": "TimelineAddEntries", "entries": [
            {"entryId": "tweet-1866000000000000001",
             "content": {"itemContent": {"tweet_results": {"result": {
                 "__typename": "Tweet",
                 "rest_id": "1866000000000000001",
                 "legacy": {
                     "full_text": "JUST IN: Binance halts withdrawals after exploit",
                     "created_at": "Wed Dec 09 02:30:00 +0000 2026",
                     "favorite_count": 1280, "retweet_count": 300,
                     "reply_count": 44, "quote_count": 12}}}}}},
            {"entryId": "tweet-1866000000000000002",
             "content": {"itemContent": {"tweet_results": {"result": {
                 "__typename": "Tweet",
                 "rest_id": "1866000000000000002",
                 "legacy": {
                     "full_text": "RT @someone: hello there",
                     "created_at": "Wed Dec 09 02:25:00 +0000 2026",
                     "favorite_count": 3,
                     "retweeted_status_id_str": "999"}}}}}},
            {"entryId": "cursor-bottom", "content": {"cursorType": "Bottom"}},
        ]},
    ]}}}}}
}
_u = G.parse_usertweets(UT, "DeItaone")
ck("gql 挖出 2 条（光标不算）", len(_u) == 2, len(_u))
ck("gql 带真实点赞数", bool(_u) and _u[0]["likes"] == 1280, _u and _u[0]["likes"])
ck("gql 时间解析对（毫秒）", bool(_u) and _u[0]["ts"] > 10 ** 12, _u and _u[0]["ts"])
ck("gql 转推标记", any(p["is_rt"] for p in _u))
ck("gql 按时间倒序", bool(_u) and _u[0]["ts"] >= _u[-1]["ts"])
ck("gql 空回包不崩", G.parse_usertweets({}, "x") == [])

# 降级顺序：镜像 -> gql -> syndication -> markdown
_ox, _os2, _om2 = G.x_timeline, G.syndication_posts, G.jina_posts_multi
_oxm = G.XM.timeline
try:
    # 镜像通：后面几级一个都不许碰。gql 是热度序，混进来会把旧推送进时间线
    G.XM.timeline = lambda h, **kw: (
        [{"id": "9", "text": "m", "ts": 9, "likes": 5}], "teapawt 1条")
    G.x_timeline = lambda h, count=40: ([], "不该被调用")
    G.syndication_posts = lambda h, timeout=45: ([], "不该被调用")
    G.jina_posts_multi = lambda h, timeout=25, targets=None: ([], "不该被调用")
    _pm, _ = G.twitter_posts("DeItaone")
    ck("镜像通时直接用，不打 gql/代理", len(_pm) == 1 and _pm[0]["id"] == "9", _pm)

    G.XM.timeline = lambda h, **kw: ([], "镜像全挂")
    G.x_timeline = lambda h, count=40: ([{"id": "0", "text": "z", "ts": 3}], "gql ok")
    G.syndication_posts = lambda h, timeout=45: ([], "不该被调用")
    G.jina_posts_multi = lambda h, timeout=25, targets=None: ([], "不该被调用")
    _p0, _ = G.twitter_posts("DeItaone")
    ck("镜像挂、gql 通时用 gql", len(_p0) == 1 and _p0[0]["id"] == "0", _p0)

    G.x_timeline = lambda h, count=40: ([], "gql 空")
    G.syndication_posts = lambda h, timeout=45: (
        [{"id": "2", "text": "y", "ts": 2}], "synd ok")
    _p2, _ = G.twitter_posts("DeItaone")
    ck("gql 空时 syndication 顶上", len(_p2) == 1 and _p2[0]["id"] == "2", _p2)

    G.syndication_posts = lambda h, timeout=45: ([], "jina 限流")
    G.jina_posts_multi = lambda h, timeout=25, targets=None: (
        [{"id": "1", "text": "x", "ts": 1}], "md ok")
    _p1, _d1 = G.twitter_posts("DeItaone")
    ck("前两条都挂时走 markdown", len(_p1) == 1 and _p1[0]["id"] == "1", _d1)

    G.jina_posts_multi = lambda h, timeout=25, targets=None: ([], "md 空")
    _pn, _dn = G.twitter_posts("DeItaone")
    ck("全挂时返回空且带诊断", _pn == [] and _dn, _dn)
finally:
    G.x_timeline, G.syndication_posts, G.jina_posts_multi = _ox, _os2, _om2
    G.XM.timeline = _oxm


# ============================================================
sec("四、SEC 8-K：只认 CIK，首轮建基线，不补发存量")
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
                 "sound": sound, "group": group, "url": url})
    return True, "ok"


real_edgar = G._edgar_filings
real_push = R.bark_push
G_CFG_KEY = G.CFG.get("bark_key")
R.bark_push = fake_push
G.CFG["bark_key"] = "test"

# EDGAR 现在是逐家查 data.sec.gov（走 jina 代理），测试里直接给假数据，
# 不然每跑一次自检就要真的去打十几次网络请求。
FILINGS = {
    "0001045810": [   # NVDA
        {"form": "8-K", "date": "2026-12-08", "acc": "0001045810-26-000001",
         "doc": "nvda-8k.htm", "items": "5.02"},
        {"form": "4", "date": "2026-12-08", "acc": "0001045810-26-000002",
         "doc": "xslF345.xml", "items": ""},
    ],
    "0001318605": [   # TSLA
        {"form": "8-K", "date": "2026-12-07", "acc": "0001318605-26-000001",
         "doc": "tsla-8k.htm", "items": "2.02"},
    ],
}
ONLY_FORM4 = [{"form": "4", "date": "2026-12-08", "acc": "x-1", "doc": "y.xml", "items": ""}]

try:
    G._edgar_filings = lambda cik, timeout=45: list(FILINGS.get(cik, ONLY_FORM4))
    st = {"edgar_seen": [], "edgar_checked": {}, "runs": 0}
    n = G.edgar_round(st)
    ck("首轮不推存量", n == 0, "推了 %d" % n)
    ck("本轮查的每家都登记为已接入",
   len(st["edgar_checked"]) == G.EDGAR_BATCH, list(st["edgar_checked"]))
    ck("两家 8-K 进了去重表", len(st["edgar_seen"]) == 2, st["edgar_seen"])

    sent.clear()
    n = G.edgar_round(st)
    ck("同一份不重推", n == 0, "推了 %d" % n)

    # NVDA 交了新的 8-K（Item 5.02 = 高管变动）
    FILINGS["0001045810"] = [
        {"form": "8-K", "date": "2026-12-09", "acc": "0001045810-26-000099",
         "doc": "nvda-8k-new.htm", "items": "5.02"},
    ] + [r for r in FILINGS["0001045810"]]
    sent.clear()
    n = G.edgar_round(st)
    ck("新 8-K 推出来", n == 1, "n=%d" % n)
    ck("标题带代码", bool(sent) and "NVDA" in sent[0]["title"], sent and sent[0]["title"])
    ck("标题带 Item 释义", bool(sent) and "高管" in sent[0]["title"],
       sent and sent[0]["title"])
    ck("5.02 用闹钟音效", bool(sent) and sent[0].get("sound") == "alarm",
       sent and sent[0].get("sound"))
    ck("正文带原始文件链接",
       bool(sent) and "sec.gov/Archives" in (sent[0]["url"] or ""),
       sent and sent[0]["url"])

    # 抓取全挂：不许崩，不许把已有的去重记录搞乱
    before = len(st["edgar_seen"])
    G._edgar_filings = lambda cik, timeout=45: None
    ck("抓取失败安全返回", G.edgar_round(st) == 0)
    ck("失败不动去重表", len(st["edgar_seen"]) == before)
finally:
    G._edgar_filings = real_edgar

# ============================================================
sec("五、抢发通道：基线/去重/失败不丢")
# ============================================================
# 时间戳取「刚刚」：抢发通道现在有年龄上限（超过 45 分钟的快讯直接丢），
# 测试数据要是钉死在某个常量上，几年后跑起来就全被判过期了。
NOWMS = int(time.time() * 1000)
POSTS = [
    {"id": "2130000000000000010", "text": "Good morning everyone", "ts": NOWMS - 180000},
    {"id": "2130000000000000020", "text": "Nvidia CEO resigns, shares plunge 9%", "ts": NOWMS - 120000},
]
POSTS_NEW = [
    {"id": "2130000000000000020", "text": "Nvidia CEO resigns, shares plunge 9%", "ts": NOWMS - 120000},
    {"id": "2130000000000000030", "text": "JUST IN: Binance halts withdrawals after exploit", "ts": NOWMS - 60000},
]
# 三小时前的硬事件：内容够格，但抢发推它没有意义（价差早没了）
STALE = [
    {"id": "2130000000000000020", "text": "Nvidia CEO resigns, shares plunge 9%", "ts": NOWMS - 120000},
    {"id": "2130000000000000040", "text": "JUST IN: Tether depegs as reserves questioned", "ts": NOWMS - 3 * 3600 * 1000},
]


def fake_multi(handle, timeout=45, md_fallback=True, **kw):
    return (POSTS_NEW if handle == "DeItaone" else []), "mock"


real_multi = G.twitter_posts
real_tg = G.tg_posts
# TG 那条默认返回空：这里只验 X 侧的水位/去重，别真去打 t.me
G.tg_posts = lambda ch, timeout=20: ([], "mock 空")
R.bark_push = fake_push
G.CFG["bark_key"] = "test"
try:
    G.twitter_posts = lambda h, timeout=45, md_fallback=True, **kw: (POSTS, "mock")
    st = {"sq_seen": [], "sq_max": {}}
    sent.clear()
    n = G.squawk_round(st)
    ck("首轮只建水位不推", n == 0, "推了 %d" % n)
    ck("水位记到最新一条", st["sq_max"].get("DeItaone") == "2130000000000000020",
       st["sq_max"])

    G.twitter_posts = fake_multi
    st.pop("sq_baseline", None)
    sent.clear()
    n = G.squawk_round(st)
    ck("只推新增的硬事件", n == 1, "推了 %d" % n)
    ck("推的是 halts withdrawals", bool(sent) and "halts withdrawals" in sent[0]["body"],
       sent and sent[0]["body"][:60])
    ck("闲聊没推", all("Good morning" not in s["body"] for s in sent))
    ck("硬事件用 critical", bool(sent) and sent[0]["level"] == "critical",
       sent and sent[0]["level"])

    # 三小时前的硬事件：内容够格，但抢发推它没意义 —— 价差早被别人吃完了
    st["sq_max"]["DeItaone"] = "2130000000000000020"
    st.pop("sq_baseline", None)
    G.twitter_posts = lambda h, timeout=45, md_fallback=True, **kw: (
        STALE if h == "DeItaone" else [], "mock")
    sent.clear()
    n = G.squawk_round(st)
    ck("过期快讯不推", n == 0, "推了 %d" % n)
    ck("过期快讯照样推进水位", st["sq_max"].get("DeItaone") == "2130000000000000040",
       st["sq_max"].get("DeItaone"))
    G.twitter_posts = fake_multi

    sent.clear()
    n = G.squawk_round(st)
    ck("重复轮不重推", n == 0, "推了 %d" % n)
finally:
    G.twitter_posts = real_multi
    R.bark_push = real_push

# ============================================================
sec("六、美股时段行：算得对")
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
sec("七、推送正文：时段行在，且校验码仍在最后")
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

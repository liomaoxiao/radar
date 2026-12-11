# -*- coding: utf-8 -*-
"""
特别关注（熬鹰资本）离线自检
=============================
不联网、不发真推送。用真实抓下来的 X 主页 markdown 当样本，
把最容易出错的几种情况全过一遍：

  · 首轮不能把主页上现存的旧推一口气全推出来
  · 8 月的置顶帖 ID 比最新推小 —— 永远不能被当成新推
  · 新推必须不看分数全送，点通知能跳原推
  · 推送失败不能推进水位（下一轮要能补发，不能漏）
  · 一轮里冒出很多条时，剩下的要留给下一轮，不能丢
"""
import os
import time
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import gh_radar as G

FIXTURE = os.path.join(ROOT, ".workbuddy", "tests", "aoying_home.md")
PAGE = open(FIXTURE, "rb").read() if os.path.exists(FIXTURE) else b""

PASS = [0]
FAIL = []


def ck(cond, label):
    if cond:
        PASS[0] += 1
    else:
        FAIL.append(label)
        print("  [FAIL] " + label)


class FakeResp:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.data


# ---- 1. 真实页面解析 ----
_real_urlopen = G.urllib.request.urlopen
G.urllib.request.urlopen = lambda req, timeout=None: FakeResp(PAGE)
POSTS = G.jina_posts(G.VIP_HANDLE)
G.urllib.request.urlopen = _real_urlopen

ck(len(POSTS) >= 5, "真实页面能解析出至少 5 条推文")
PIDS = [int(p["id"]) for p in POSTS]
ck(2091778918810612183 in PIDS, "8 月置顶帖在解析结果里")
ck(2130169661602119981 in PIDS, "最新那条推在解析结果里")
ck(max(PIDS) == 2130169661602119981, "最新推的 ID 是最大的（雪花 ID 单调）")
ck(any("过去一个月左右" in p["text"] for p in POSTS), "正文解析到了中文内容")
ck(any("Show more" in p["text"] for p in POSTS), "原始正文确实带着 Show more 噪声")

clean = G.vip_clean(next(p["text"] for p in POSTS
                        if "过去一个月左右" in p["text"]))
ck("Show more" not in clean, "vip_clean 去掉 Show more")
ck("View media" not in clean, "vip_clean 去掉 View media")
ck("过去一个月左右" in clean, "vip_clean 保留正文")
ck(not clean.rstrip().endswith("18K"), "vip_clean 去掉末尾互动数字")
ck(G.vip_clean("Show more  View media  257 50 966 2.1M") == "",
   "纯噪声正文会被洗成空（走「只有图片」兜底）")

# ---- 1b. 多入口兜底 + 放宽域名 ----
ck(len(G.JINA_TARGETS) >= 3, "特别关注配了多个入口")
tw_page = PAGE.replace(b"https://x.com/thankUcrypto/status/",
                       b"https://twitter.com/thankUcrypto/status/")
ck(len(G.parse_jina_text(tw_page.decode("utf-8", "ignore"), G.VIP_HANDLE)) >= 5,
   "twitter.com 写法的链接也能解析（不同缓存版本）")
_real_fetch = G.jina_fetch


def fake_fetch(target, timeout=25):
    if target.startswith("https://x.com/") and "?" not in target:
        return "Title: login\n\nLog in Sign up\n"   # 模拟被挡成登录墙
    return PAGE.decode("utf-8", "ignore")


G.jina_fetch = fake_fetch
got, diag = G.jina_posts_multi(G.VIP_HANDLE)
G.jina_fetch = _real_fetch
ck(len(got) >= 5, "第一个入口被挡时，备用入口能补上")
ck("0条" in diag and "条" in diag, "诊断信息记录了哪个入口失败、哪个成功")
G.jina_fetch = lambda t, timeout=25: "login wall, no tweets"
got2, diag2 = G.jina_posts_multi(G.VIP_HANDLE)
G.jina_fetch = _real_fetch
ck(got2 == [] and "0条" in diag2, "所有入口都挂时返回空并留下诊断")

# 关键：不能「第一个入口有推文就收工」—— 别的入口缓存可能更新
FRESH = "2130999999999999999"
_extra = ("\n*   [](https://x.com/thankUcrypto/status/%s)"
          "  [1m](https://x.com/thankUcrypto/status/%s)"
          "   刚刚发的一条全新推文内容测试  \n" % (FRESH, FRESH))


def fake_fetch2(target, timeout=25):
    base = PAGE.decode("utf-8", "ignore")
    return base + _extra if target.startswith("https://twitter.com/") else base


G.jina_fetch = fake_fetch2
got3, _ = G.jina_posts_multi(G.VIP_HANDLE)
G.jina_fetch = _real_fetch
ck(FRESH in [p["id"] for p in got3], "某个入口先刷新时，新推不会被漏掉")
ck(len(got3) >= 6, "合并所有入口后推文变多，且按 ID 去重")

# ---- 2. 推送 mock ----
PUSHES = []
FAIL_NEXT = [False]


def fake_push(cfg, title, body, level="active", sound="bell", group="", url=None):
    PUSHES.append({"title": title, "body": body, "level": level,
                   "sound": sound, "group": group, "url": url})
    if FAIL_NEXT[0]:
        return False, "mock fail"
    return True, "ok"


G.R.bark_push = fake_push
G.CFG["proxy"] = "off"
CUR = [POSTS]
G.jina_posts_multi = lambda handle, timeout=20, targets=None: (CUR[0], "mock")
# vip_round 现在走 twitter_posts（syndication 优先），两个都 mock 掉，
# 不然自检会真的去打 r.jina.ai，跑一次要等半分钟还看天气。
G.twitter_posts = lambda handle, timeout=45, md_fallback=True, **kw: (CUR[0], "mock")

# 仓库根目录有生产用的 VIP_FLOOR（钉住一个真实推文 ID），
# 自检里用的都是合成 ID，全都比它小 —— 不屏蔽的话每个用例都会被地板挡住。
# 9.9 单独指到临时文件去测地板本身。
G.VIP_FLOOR_FILE = os.path.join(HERE, "_no_such_floor")


def state():
    return {"news_seen": [], "kol_seen": [], "cal_done": [],
            "baseline": True, "runs": 9}


def post(iid, text="测试新推正文", is_rt=False, ts=None):
    # 默认给「刚刚」：默认值一旦是几天前，积压保护会把正常用例也拦掉，
    # 测试就变成了在测那条保护本身。要测积压，显式传 ts。
    return {"id": str(iid), "text": text,
            "ts": ts or int(time.time() * 1000), "likes": 0, "rts": 0,
            "author": G.VIP_HANDLE, "is_rt": is_rt, "is_reply": False}


# ---- 3. 首轮基线 ----
st = state()
n = G.vip_round(st)
ck(n == 1, "首轮只发 1 条（确认通知）")
ck(len(PUSHES) == 1, "首轮没有推任何历史推文")
ck("已开始盯" in PUSHES[0]["title"], "首轮发的是「已开始盯」确认")
ck(st.get("vip_ready") is True, "首轮置 vip_ready")
ck(st.get("vip_max_id") == "2130169661602119981", "水位定在当前最新推")
ck(len(st["kol_seen"]) == 5, "5 条 ID 都进了全局去重表")

# ---- 4. 没有新推：安静 ----
G.vip_round(st)
ck(len(PUSHES) == 1, "没有新推时不发任何通知")
ck(st["vip_max_id"] == "2130169661602119981", "没有新推时水位不动")

# ---- 5. 一条新推：不看分数全送 ----
NEW = 2130200000000000000
CUR[0] = POSTS + [post(NEW, "刚发的：现货加了一笔，没碰合约。")]
n = G.vip_round(st)
ck(n == 1, "新推推 1 条")
p = PUSHES[-1]
ck("熬鹰资本" in p["title"] and "新推" in p["title"], "标题是「熬鹰资本 · 新推」")
ck("现货加了一笔" in p["body"], "正文是原文，没被打分逻辑掐掉")
ck(str(NEW) in (p["url"] or ""), "通知带原推链接（点了直接跳 X）")
ck(p["group"] == "熬鹰资本", "通知单独分组")
ck(p["level"] == "timeSensitive", "即时送达但不穿透静音")
ck(st["vip_max_id"] == str(NEW), "水位推进到新推")

# ---- 6. 置顶旧推 + 更小的历史 ID 永远不推 ----
CUR[0] = POSTS + [post(NEW), post(2090000000000000000, "很久以前的旧推")]
before = len(PUSHES)
n = G.vip_round(st)
ck(n == 0 and len(PUSHES) == before, "比水位小的旧推不推（哪怕没见过）")

# ---- 7. 推送失败：不推进水位，下一轮补发 ----
NEXT = 2130300000000000000
CUR[0] = POSTS + [post(NEW), post(NEXT, "这条第一次推送失败")]
FAIL_NEXT[0] = True
before = len(PUSHES)
n = G.vip_round(st)
ck(n == 0, "推送失败时返回 0")
ck(st["vip_max_id"] == str(NEW), "推送失败时水位不推进")
ck(len(PUSHES) == before + 1, "失败也确实尝试过一次")
FAIL_NEXT[0] = False
n = G.vip_round(st)
ck(n == 1, "下一轮补发成功")
ck(st["vip_max_id"] == str(NEXT), "补发成功后水位才推进")

# ---- 8. 一轮冒出 8 条：分两轮推完，不丢 ----
BASE = 2130400000000000000
EIGHT = [post(BASE + i * 10, "第 %d 条" % (i + 1)) for i in range(8)]
CUR[0] = EIGHT
n1 = G.vip_round(st)
ck(n1 == 5, "单轮最多 5 条，防刷屏")
ck(st["vip_max_id"] == str(BASE + 40), "水位停在第 5 条")
n2 = G.vip_round(st)
ck(n2 == 3, "下一轮把剩下 3 条补完")
ck(st["vip_max_id"] == str(BASE + 70), "水位最终推到最大 ID")
n3 = G.vip_round(st)
ck(n3 == 0, "第三轮不再重复推")
ck(len([x for x in PUSHES if "第 " in x["body"]]) == 8, "8 条一条不多一条不少")

# ---- 8b. 水位存坏之后的陈年积压：只补最新 2 条，不许刷屏 ----
# 真实场景：水位卡在 8 月置顶帖，接上正确数据源后一下子冒出 18 条，
# 全是两三天前的。一条条补，手机会连炸十几条，而且补的还是最旧的。
st2 = state()
st2["vip_ready"] = True
st2["vip_max_id"] = str(2130500000000000000)
OLDTS = int((time.time() - 3 * 86400) * 1000)
CUR[0] = [post(2130500000000000000 + i * 10, "陈年积压 %d" % (i + 1), ts=OLDTS)
          for i in range(10)]
before = len(PUSHES)
n4 = G.vip_round(st2)
ck(n4 == 2, "积压只补最新 2 条（不是 5 条）")
ck(len(PUSHES) - before == 2, "手机只多 2 条通知")
ck(st2["vip_max_id"] == str(2130500000000000090), "水位推到最新，下次不再补")
CUR[0] = POSTS
bodies = [x["body"] for x in PUSHES if "第 " in x["body"]]
ck([b.split("第 ")[1][0] for b in bodies] == list("12345678"),
   "按时间顺序推（旧的先到）")

# ---- 9. 转推 / 纯图 / 抓不到 ----
RT = BASE + 1000
CUR[0] = [post(RT, "RT @someone: 转一条", is_rt=True)]
n = G.vip_round(st)
ck(n == 1 and "转推" in PUSHES[-1]["title"], "转推照样推，标题标「转推」")
CUR[0] = [post(RT + 10, "Show more  View media  1 2 3 4.5K")]
n = G.vip_round(st)
ck(n == 1 and "只有图片" in PUSHES[-1]["body"], "纯图推文走兜底文案")

old_max = st["vip_max_id"]
CUR[0] = []
n = G.vip_round(st)
ck(n == 0, "抓不到推文时不崩、返回 0")
ck(st["vip_max_id"] == old_max, "抓不到推文时水位不动（不会误判成新推）")

# ---- 9.5 通道连续抓不到 → 主动断线提醒（不能静默） ----
st["vip_fail"] = 0
st["vip_alert_at"] = 0
PUSHES.clear()
CUR[0] = []
for _ in range(G.VIP_FAIL_ROUNDS - 1):
    G.vip_round(st)
ck(len(PUSHES) == 0, "刚断的几轮先不打扰（防抖动误报）")
n = G.vip_round(st)
ck(n == 1 and len(PUSHES) == 1, "连续失败到阈值会主动推一条断线提醒")
ck("通道" in PUSHES[0]["title"], "提醒标题写明是通道问题，不是「他没发推」")
ck("不会丢" in PUSHES[0]["body"] and "补推" in PUSHES[0]["body"],
   "提醒里说清这期间的推文不会丢")
ck(st["vip_max_id"] == old_max, "断线提醒绝不能推进水位")
PUSHES.clear()
G.vip_round(st)
ck(len(PUSHES) == 0, "同一故障 6 小时内不重复提醒")
CUR[0] = [post(int(st["vip_max_id"]) + 10, "通道恢复了")]
G.vip_round(st)
ck(st["vip_fail"] == 0, "通道恢复后失败计数清零")
ck(st["vip_last_ok"] > 0, "记下最近一次成功抓到推文的时间")

# ---- 9.6 断太久才恢复：不许把旧推一股脑补发 ----
# 通道从「拿不到」变成「拿到 100 条」的那一刻，如果照 ID 升序补，
# 手机会炸出一堆几小时前最旧的推 —— 这是体验最差的一种失败。
st = state()
st["vip_ready"] = True
st["vip_max_id"] = "2130000000000000000"
st["vip_last_ok"] = int(time.time()) - 3 * 3600     # 三小时前
PUSHES.clear()
CUR[0] = [post(2130000000000000001), post(2130000000000000002)]
n = G.vip_round(st)
ck(n == 1 and len(PUSHES) == 1, "断 3 小时恢复：只发一条（实际 %d 条）" % len(PUSHES))
ck(bool(PUSHES) and "恢复" in PUSHES[0]["title"],
   "发的是「通道恢复」而不是旧推")
ck(st["vip_max_id"] == "2130000000000000002",
   "水位直接跳到最新，旧推不补（实际 %s）" % st["vip_max_id"])

# 断得不久（5 分钟）属正常抖动 -> 照常补发
st = state()
st["vip_ready"] = True
st["vip_max_id"] = "2130000000000000000"
st["vip_last_ok"] = int(time.time()) - 300
PUSHES.clear()
CUR[0] = [post(2130000000000000001), post(2130000000000000002)]
n = G.vip_round(st)
ck(n == 2 and len(PUSHES) == 2, "断 5 分钟恢复：正常补发（实际 %d）" % n)

# ---- 9.7 水位虚高（比最新推还大）：先别动，别被滞后源来回拽 ----
# 这个坑是真实踩到的：jina 时代从正文里抠出来的 id 偶尔是错的，
# 存进 state 就成了一个永远追不上的水位 —— 之后每轮都是「待推 0 条」，
# 日志看起来一切正常，实际一条都不会推。这是最难发现的一类失败。
# 但「一看见就重置」同样是坑：滞后源（gql 只给热门时间线）每轮都会让
# 水位看起来「虚高」，重置它等于把已经推过的又推一遍。所以改成
# 「先不动 + 记账，连续 12 轮才重新对齐」。
st = state()
st["vip_ready"] = True
st["vip_max_id"] = "9999999999999999999"
st["vip_last_ok"] = int(time.time()) - 60
PUSHES.clear()
CUR[0] = [post(2130000000000000001), post(2130000000000000002)]
n = G.vip_round(st)
ck(n == 0, "水位虚高：本轮不推（实际 %d 条）" % n)
ck(st["vip_max_id"] == "9999999999999999999",
   "水位虚高：不往下拽（旧版就是这里被拽回去的）")
ck(st.get("vip_old_src") == 1, "记下「源比水位旧」的次数")

for _ in range(11):
    G.vip_round(st)
ck(st["vip_max_id"] == "2130000000000000002",
   "连续 12 轮才重新对齐（实际 %s）" % st["vip_max_id"])
ck(len(PUSHES) == 0, "重新对齐那轮也不补发（实际 %d 条）" % len(PUSHES))

# 下一轮他真的发了新推 -> 必须能推出来
CUR[0] = [post(2130000000000000002), post(2130000000000000003, "新的一条")]
PUSHES.clear()
n = G.vip_round(st)
ck(n == 1 and len(PUSHES) == 1, "对齐后新推能正常推出（实际 %d）" % n)

# ---- 9.8 源在「新鲜」和「滞后」之间来回翻：同一条推只能响一次 ----
# 真实故障（2026-12-11）：gql 给的是热门时间线，最新停在 8 月置顶帖；
# RSC/syndication 偶尔吐几条真推。两边的「最新 ID」差三个月，
# 水位被拽下去又抬上来，同两条推每 5 分钟推一遍，手机被刷屏。
st = state()
st["vip_ready"] = True
st["vip_max_id"] = "2091778918810612183"      # 卡在 8 月置顶帖
st["vip_last_ok"] = int(time.time()) - 60
PUSHES.clear()
PIN = post(2091778918810612183, "8 月的置顶帖",
           ts=int((time.time() - 86400 * 90) * 1000))
FRESH2 = [post(2131208354546815160, "真·新推 A", ts=int((time.time() - 600) * 1000)),
          post(2131209836625039560, "真·新推 B", ts=int((time.time() - 60) * 1000))]
STALE = [PIN] + [post(2090000000000000000 + i, "旧的热门", ts=int((time.time() - 86400 * 30) * 1000))
                 for i in range(102)]
for _ in range(4):
    CUR[0] = FRESH2 + [PIN]          # 新鲜源
    G.vip_round(st)
    CUR[0] = STALE                   # 滞后源（gql）
    G.vip_round(st)
ck(len(PUSHES) == 2, "来回翻 4 轮，同两条只推一次（实际 %d 次）" % len(PUSHES))
ck(st["vip_max_id"] == "2131209836625039560", "水位停在新推上，没被拽回去")

# ---- 9.9 地板文件：手工钉住「到此为止」 ----
# 为什么要它：state.json 在 Actions 缓存里，改代码碰不到。
# 水位被拽回去过一次，不钉地板就得再被推一遍。
import tempfile
fl = tempfile.NamedTemporaryFile("w", delete=False, suffix=".floor")
fl.write("2131209836625039560\n")
fl.close()
_old_floor = G.VIP_FLOOR_FILE
G.VIP_FLOOR_FILE = fl.name
st = state()
st["vip_ready"] = True
st["vip_max_id"] = "2091778918810612183"
st["vip_last_ok"] = int(time.time()) - 60
PUSHES.clear()
CUR[0] = FRESH2 + [PIN]
G.vip_round(st)
ck(len(PUSHES) == 0, "地板以上没有新推 → 一条都不推（实际 %d）" % len(PUSHES))
ck(st["vip_max_id"] == "2131209836625039560", "地板被写进水位")
CUR[0] = [post(2131300000000000000, "地板之后的第一条真推")]
n = G.vip_round(st)
ck(n == 1, "地板之后的真新推照常推（实际 %d）" % n)
G.VIP_FLOOR_FILE = _old_floor
os.unlink(fl.name)

# ---- 10. main 确实挂上了这一环 ----
src = open(os.path.join(HERE, "gh_radar.py"), "r", encoding="utf-8").read()
ck("(\"特别关注\", vip_round)" in src, "main 的循环里挂了特别关注")
ck(src.count("def vip_round(st)") == 1, "vip_round 只定义一次")

print("\n" + "=" * 50)
print("  特别关注自检：%d 通过 / %d 失败" % (PASS[0], len(FAIL)))
if FAIL:
    for f in FAIL:
        print("   × " + f)
print("=" * 50)
sys.exit(1 if FAIL else 0)

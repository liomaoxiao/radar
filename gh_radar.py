# -*- coding: utf-8 -*-
"""
消息雷达 · GitHub Actions 版

和电脑上那版的关系：
  · 抓取、打分、聚类、日历 —— 全部复用 消息雷达.py 里现成的函数，逻辑一模一样
  · 重写的只有「运行外壳」：不常驻、不开网页，跑一轮就退出
  · 去重状态存在 state.json，由 workflow 提交回仓库

GitHub 的服务器在美国，所以：
  · 币安 API 拿不到（美国 IP 被 451 拒绝）→ 价格监控在云端不启用
  · Coinbase / 各家 RSS / X 都正常
"""
import os
import re
import sys
import json
import time
import gzip
import importlib
import traceback
import urllib.request
import urllib.parse
from html import unescape as _unescape
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import xmirror as XM          # X 镜像通道（拿「最新」的唯一免费办法）

# 中文侧：金十 + 中英对照 + 「中文圈跟进没」。
# 单独 try 一层：万一哪天文件没传上去 / 传错版本，宁可少一个中文源，
# 也不能让整个雷达起不来 —— 主通道（新闻、抢发、8-K）才是命根子。
try:
    import zh_hub as ZH
except Exception as _ze:
    ZH = None
    print("[warn] zh_hub 没加载上（金十/翻译/窗口标签会关闭）：%s" % _ze)

# xmirror 的实例健康记忆挂在这上面，由 main() 注入本轮 state，
# 这样「哪个域名好用」能跨轮记住，不用每轮重新撞一遍墙。
XM_ST = {}

# 核心模块在云端用英文文件名（radar_core.py），
# 避免中文文件名在 GitHub / Ubuntu 上引起编码问题。
# 本地那份 消息雷达.py 内容完全一致，改任意一份都请同步另一份。
try:
    R = importlib.import_module("radar_core")
except Exception:
    R = importlib.import_module("消息雷达")

try:
    KOL = importlib.import_module("kol")
except Exception as _e:
    KOL = None
    print("[warn] kol 模块没加载上：%s" % _e)

BJT = timezone(timedelta(hours=8))
STATE_PATH = os.path.join(HERE, "state.json")

MAX_NEWS_SEEN = 1200      # 记住最近多少条新闻指纹
MAX_KOL_SEEN = 800        # 记住最近多少条推文 id


def env_int(key, default):
    try:
        return int(os.environ.get(key, default))
    except Exception:
        return default


CFG = {
    # 云端不设这个变量 → 直连；本地联调时设成 http://127.0.0.1:7897
    "proxy": (os.environ.get("RADAR_PROXY") or "off").strip(),
    "bark_key": (os.environ.get("BARK_KEY") or "").strip(),
    # 校验暗号：每条真推送都带，你认这个码，没有/不对的一律当假的。
    # 存在 Secret 里，API 读不到明文；改 workflow 才能套出来 —— 所以 PAT 必须删。
    "bark_sig": (os.environ.get("BARK_SIG") or "").strip(),
    "bark_server": "https://api.day.app",
    "push_enabled": True,
    "push_min_score": env_int("PUSH_MIN", 55),
    "push_critical_score": env_int("PUSH_CRIT", 75),
    # 大事件地板分（见 radar_core.IMPACT_RULES）：
    #   全球级无视门槛直接推，行业级抬到刚过线，保证「CEO 出事 / 大地震 / 空难」
    #   这种即使一个币圈关键词都没命中，也进得来。
    "push_impact_global": env_int("PUSH_IMPACT_G", 82),
    "push_impact_sector": env_int("PUSH_IMPACT_S", 58),
    "kol_push_min": env_int("KOL_MIN", 60),
    # 多久没推过就发一条「还活着」的静音通知；设 0 关闭
    "heartbeat_hours": env_int("HEARTBEAT_HOURS", 12),
}

MAX_PUSH_PER_ROUND = 3      # 一轮最多推几条，防止刷屏


# ============================================================
# 特别关注：熬鹰资本（X @thankUcrypto）
# ------------------------------------------------------------
# 跟「大V」板块的区别：大V是分数够才推，这里是「只要他发就推」。
#
# 为什么用推文 ID 比大小来判新旧，而不是看时间戳：
#   X 的推文 ID 是雪花 ID，数值随时间单调递增，跟置顶、编辑、时区都无关。
#   实测他主页第一条是 8 月的置顶帖（ID 2091…），比最新推（2130…）小一截，
#   若按「这轮没见过就推」，置顶帖每次页面变动都会被当成新推；
#   比大小则天然排除，而且 jina 只给相对时间（24m / 15h），本来就不精确。
# ============================================================
VIP_HANDLE = "thankUcrypto"
VIP_NAME = "熬鹰资本"
VIP_MAX_PUSH = 5          # 单轮上限，防缓存异常把手机刷爆（正常一轮 0~1 条）
VIP_GAP_SILENT = 2 * 3600  # 断这么久才恢复的，只报「回来了」，不补发旧推
# 水位修好/首次接上正确数据源之后，第一轮面对的是「一坨陈年积压」。
# 一条条按 ID 补发是最差的选择：手机连炸十几条几天前的旧推，还占推送配额。
# 判据看时间不看条数 —— 低频号 3 条也是积压，高频号 20 条可能才一小时。
VIP_BACKLOG_MAX = 2       # 认定是积压时，一轮只补最新这几条
VIP_BACKLOG_AGE = 3 * 3600
# 推过的推文 ID，最近这么多个。这是最后一道防线：
# 不管水位怎么跳、源怎么翻，同一条推文这辈子只推一次。
# 2026-12-11 加：那天 afternoon 同一个 ID 每 5 分钟推一遍，就是水位在
# 「新鲜源 / 滞后源」之间来回被拽导致的。
VIP_SENT_MAX = 200
VIP_FLOOR_FILE = os.path.join(HERE, "VIP_FLOOR")
VIP_FAIL_ROUNDS = 12      # 连续 12 轮（约 50 分钟）抓不到推文 → 推一条断线提醒
VIP_FAIL_COOLDOWN = 6 * 3600   # 同一个故障 6 小时内只提醒一次，不刷屏

_RE_VIP_NOISE = re.compile(
    r"\b(Show more|View media|Pinned|Translate|Show this thread)\b", re.I)
# 末尾那串 "257 50 966 2.1M" 是点赞/回复/转发/曝光数，不是正文
_RE_VIP_TAIL = re.compile(
    r"\s+\d[\d,.]*[KMB]?(?:\s+\d[\d,.]*[KMB]?)+\s*$")
# 整条只剩互动数字 = 纯图/纯视频推文，正文为空
_RE_VIP_ALLNUM = re.compile(r"^(?:\d[\d,.]*[KMB]?\s*)+$")


def vip_clean(t, limit=420):
    """阅读代理会把 Show more、图片链接文字、末尾互动数字一起塞进正文，这里洗掉。"""
    t = _RE_VIP_NOISE.sub("", t or "")
    t = re.sub(r"\s+", " ", t).strip()
    if _RE_VIP_ALLNUM.match(t):
        return ""
    t = _RE_VIP_TAIL.sub("", t).strip()
    return t[:limit]


# ============================================================
# 日志脱敏
# 仓库是公开的 —— Actions 日志全世界都能看。
# 万一某条异常信息把推送密钥带进日志，等于把钥匙挂在门口。
# 所以在输出流这一层做替换：无论谁 write，密钥都变成 ***。
# （只在模块内覆盖 print 是不够的 —— traceback 走的是 stderr。）
# ============================================================
_SENSITIVE = [(CFG["bark_key"] or "").strip(), (CFG["bark_sig"] or "").strip()]


class _Scrubber:
    def __init__(self, stream):
        self._s = stream

    def write(self, data):
        try:
            for sec in _SENSITIVE:
                if sec and len(sec) >= 6 and sec in data:
                    data = data.replace(sec, "***")
        except Exception:
            pass
        return self._s.write(data)

    def __getattr__(self, name):
        return getattr(self._s, name)


if any(sec and len(sec) >= 6 for sec in _SENSITIVE):
    sys.stdout = _Scrubber(sys.stdout)
    sys.stderr = _Scrubber(sys.stderr)


# ============================================================
# 状态读写
# ============================================================
def load_state():
    s = {}
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            s = json.load(f) or {}
    except Exception:
        s = {}
    s.setdefault("news_seen", [])
    s.setdefault("kol_seen", [])
    s.setdefault("cal_done", [])
    s.setdefault("baseline", False)
    s.setdefault("runs", 0)
    s.setdefault("vip_fail", 0)        # 连续抓不到推文的轮数
    s.setdefault("vip_alert_at", 0)    # 上次断线提醒时间
    s.setdefault("vip_last_ok", 0)     # 上次成功抓到推文的时间
    s.setdefault("edgar_seen", [])     # 已推过的 8-K（按 accession 链接去重）
    s.setdefault("edgar_ready", False) # 8-K 是否已建基线
    s.setdefault("sq_seen", [])        # 已处理过的抢发推文 ID
    s.setdefault("sq_max", {})         # 每个抢发账号的水位（handle -> 最新 ID）
    s.setdefault("sq_ready", False)
    return s


def save_state(s):
    # 裁剪历史，避免文件越滚越大
    if len(s["news_seen"]) > MAX_NEWS_SEEN:
        s["news_seen"] = s["news_seen"][-MAX_NEWS_SEEN:]
    if len(s["kol_seen"]) > MAX_KOL_SEEN:
        s["kol_seen"] = s["kol_seen"][-MAX_KOL_SEEN:]
    if len(s["cal_done"]) > 400:
        s["cal_done"] = s["cal_done"][-400:]
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)


# ============================================================
# 一、新闻：并发抓 9 个源 → 聚类 → 打分 → 推送
# ============================================================
def fetch_sources():
    res = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(R.fetch, s["url"], CFG): s for s in R.SOURCES}
        for f in as_completed(futs):
            s = futs[f]
            try:
                data = f.result()
            except Exception:
                data = None
            res[s["id"]] = {
                "src": s,
                "ok": bool(data),
                "items": R.parse_rss(data, s) if data else [],
            }
    return res


def build_events(fetched, seen):
    """把抓到的条目聚成事件，打分。返回未推送过的事件列表。"""
    all_items = []
    for sid, r in fetched.items():
        for it in r["items"]:
            title = it.get("title") or ""
            if len(title) < 8:
                continue
            it["src"] = r["src"]["name"]
            it["src_id"] = sid
            it["src_weight"] = r["src"]["weight"]
            it["_toks"] = R.tokenize(title)
            it["_ents"] = R.entities(title)
            it["_fp"] = R.fingerprint(title)
            if it.get("pub"):
                age = (datetime.now(timezone.utc) - it["pub"]).total_seconds()
                # GitHub 每 15 分钟跑一次，12 小时的窗口足够，且不会捞进旧闻
                if age > 12 * 3600:
                    continue
            all_items.append(it)

    clusters = R.cluster_items(all_items)
    out = []
    for c in clusters:
        its = sorted(c["items"], key=lambda x: -x["src_weight"])
        lead = its[0]
        fp = lead["_fp"]
        if fp in seen:
            continue

        srcs = []
        for x in its:
            if x["src"] not in srcs:
                srcs.append(x["src"])
        nsrc = len(srcs)

        # 分数用最高权重源的代表标题算，方向修正要看全部标题
        a = R.analyze(lead["title"])
        for x in its[1:]:
            extra = R.analyze(x["title"])
            for ov in extra["overrides"]:
                if ov["adj"]:
                    a["dir_raw"] += ov["adj"]
                a["overrides"].append(ov)

        # 大事件识别：任一标题命中都算，取最严重的那条
        # 这一步的意义是「就算一个币圈关键词都没命中，只要是全球级/行业级大事，也推」
        sev, assets, inote = R.impact_of(lead["title"])
        for x in its[1:]:
            s2, a2, n2 = R.impact_of(x["title"])
            if s2 is not None and (sev is None or s2 < sev):
                sev, assets, inote = s2, a2, n2

        score = R.final_score(max(x["src_weight"] for x in its),
                              a["score_raw"], nsrc)
        # 地板分：全球级压过一切门槛，行业级抬到刚过线
        if sev == 0:
            score = max(score, CFG["push_impact_global"])
        elif sev == 1:
            score = max(score, CFG["push_impact_sector"])
        dlabel, dclass = R.direction_label(a["dir_raw"], nsrc, score)

        theme = ""
        if a["hits"]:
            theme = sorted(a["hits"], key=lambda h: -h["w"])[0]["cat"]
        elif sev is not None:
            theme = "全球事件" if sev == 0 else "行业事件"

        out.append({
            "fp": fp,
            "title": lead["title"],
            "score": score,
            "dir": dlabel,
            "dir_class": dclass,
            "srcs": srcs,
            "nsrc": nsrc,
            "hits": a["hits"],
            "theme": theme,
            "link": lead["link"],
            "urgent": a["urgent"] or sev == 0,
            "sev": sev,
            "assets": assets,
            "inote": inote,
            "pub": (lead["pub"].astimezone(BJT).strftime("%m-%d %H:%M")
                    if lead.get("pub") else ""),
        })

    out.sort(key=lambda x: (-x["score"], -x["nsrc"]))
    return out


def news_round(st):
    seen = set(st["news_seen"])
    fetched = fetch_sources()
    ok = sum(1 for r in fetched.values() if r["ok"])
    total = len(fetched)
    print("  新闻源：%d/%d 抓取成功" % (ok, total))

    evs = build_events(fetched, seen)

    # 不管推不推，都记为已见 —— 否则下一轮同一条还会来
    for ev in evs:
        if ev["fp"] not in st["news_seen"]:
            st["news_seen"].append(ev["fp"])

    if not st["baseline"]:
        print("  首轮建基线，不推送（本次记录 %d 条）" % len(evs))
        return 0

    pushed = 0
    for ev in evs:
        if pushed >= MAX_PUSH_PER_ROUND:
            break
        if ev["score"] < CFG["push_min_score"] and ev.get("sev") is None:
            continue

        icon = {"偏空": "🔴", "偏多": "🟢"}.get(ev["dir"], "⚪")
        if ev.get("sev") == 0:
            # 全球级：地板分已把它抬到门槛之上，这里只负责压过别的推送
            head = "🚨 全球级大事 · %d 家验证" % ev["nsrc"]
            level, sound = "critical", "alarm"
        elif ev.get("sev") == 1:
            head = "⚠️ 行业级事件 · %d 家验证" % ev["nsrc"]
            level, sound = "timeSensitive", "bell"
        elif ev["score"] >= CFG["push_critical_score"]:
            head = "%s %d分 · %s · %d 家验证" % (icon, ev["score"], ev["dir"], ev["nsrc"])
            level, sound = "critical", "alarm"
        else:
            head = "%s %d分 · %s · %d 家验证" % (icon, ev["score"], ev["dir"], ev["nsrc"])
            level, sound = "timeSensitive", "bell"

        lines = [ev["title"]]
        # 英文源（美联储 / SEC / The Block…）的标题直接给中文读者看是半截的，
        # 标题下面补一行译文，位置不动 —— 原文仍是主体。
        _zl = zh_line(ev["title"])
        if _zl:
            lines += ["", _zl]
        # 大事件必须带「砸到谁」—— 只报事件不说影响面，等于没说
        if ev.get("assets"):
            lines.append("")
            lines.append("🎯 影响：" + ev["assets"])
            if ev.get("inote"):
                lines.append(ev["inote"])
        if ev["nsrc"] > 1:
            lines.append("")
            lines.append("来源：" + "、".join(ev["srcs"][:5]))
        if ev["hits"]:
            hits = "、".join("%s+%d" % (h["cat"], h["w"])
                            for h in sorted(ev["hits"], key=lambda x: -x["w"])[:3])
            lines.append("命中：" + hits)
        if ev["pub"]:
            lines.append("发布：%s（北京）" % ev["pub"])
        if ev["link"]:
            lines.append(ev["link"])

        body = "\n".join(lines)[:600]
        okk, msg = R.bark_push(CFG, head, body, level, sound, "消息雷达", None)
        print("  推送 [%d] %s -> %s" % (ev["score"], ev["title"][:40],
                                        "成功" if okk else "失败:" + str(msg)[:60]))
        if okk:
            pushed += 1
    return pushed


# ============================================================
# 二、大V：只抓 S 级（4 个），控制请求量
# ============================================================
# 备用通道的来历（实测，不是猜的）：
#   GitHub 的机器在美国，x.com 对它直接回 HTTP 403 —— IP 封锁，改请求头没用。
#   实测能通的是 r.jina.ai（免费网页阅读代理，无需 key）：
#   给它 x.com 的主页，它回 markdown，一条推文一行，长这样：
#     *   [](https://x.com/名字/status/ID)  [1h](…/status/ID)   正文…
#   推文 ID 是真的（跟直连通道是同一套 ID，去重不会乱），
#   时间是相对值（1h / 2d）或日期（Jan 5, 2025）。
#   拿不到点赞/转发数 —— 打分会略保守，但「谁说了什么」是准的。
JINA_ROOT = "https://r.jina.ai/"
JINA_BASE = JINA_ROOT + "https://x.com/"      # 兼容旧调用
# 同一个主页，换入口常常能命中不同缓存。
# 2026-12-08 实测：x.com 那条被 X 挡成登录墙（无推文条目）时，
# twitter.com / mobile.x.com 两个入口仍能吐出完整时间线。
# 所以特别关注不把命押在一条上，依次试，谁出推文用谁。
JINA_TARGETS = (
    "https://x.com/{h}",
    "https://twitter.com/{h}",
    "https://mobile.x.com/{h}",
    "https://x.com/{h}?lang=zh",
)
JINA_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 放宽到两种链接写法 —— 不同缓存版本吐出来的域名不一样，写死 x.com 会全漏
_RE_TWEET = re.compile(
    r"^\s*\*\s+\[\]\(https://(?:x|twitter)\.com/[A-Za-z0-9_]+/status/(\d{6,25})\)", re.M)
_RE_TIMEMK = re.compile(
    r"\[([^\]]{1,30})\]\(https://(?:x|twitter)\.com/[A-Za-z0-9_]+/status/\d{6,25}\)")
_RE_IMG = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_RE_MDL = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def _md_plain(s):
    s = _RE_IMG.sub("", s)
    s = _RE_MDL.sub(r"\1", s)      # 保留链接文字 —— $SOL / #Kraken 这些信号就在文字里
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _rel_ms(tok, now):
    """'1h' / '2d' / 'now' / 'Jan 5, 2025' -> 毫秒时间戳（取不到就 0）"""
    tok = (tok or "").strip()
    m = re.match(r"^(\d+)\s*([smhd])\b", tok)
    if m:
        sec = {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
        return int((now - int(m.group(1)) * sec) * 1000)
    if tok.lower() == "now":
        return int(now * 1000)
    for fmt in ("%b %d, %Y", "%b %d"):
        try:
            dt = datetime.strptime(tok, fmt)
            if fmt == "%b %d":
                dt = dt.replace(year=datetime.now(BJT).year)
            return int(dt.timestamp() * 1000)
        except Exception:
            pass
    return 0


def jina_fetch(target, timeout=25):
    """取一个入口的 markdown 原文。"""
    req = urllib.request.Request(
        JINA_ROOT + target,
        headers={"User-Agent": JINA_UA, "Accept": "text/plain,*/*"})
    last = None
    for i in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception as e:
            last = e
            if i == 0:
                time.sleep(1)
    raise Exception("jina 不通：%s" % str(last)[:70])


def parse_jina_text(txt, handle, now=None):
    """把阅读代理返回的 markdown 解析成推文列表。"""
    now = now or time.time()
    marks = list(_RE_TWEET.finditer(txt))
    posts = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(txt)
        blk = txt[m.end():end]
        tm = _RE_TIMEMK.search(blk)
        if not tm:
            continue
        text = _md_plain(blk[tm.end():])
        if len(text) < 8:
            continue
        posts.append({
            "id": m.group(1),
            "text": text[:1200],
            "ts": _rel_ms(tm.group(1), now),
            "likes": 0, "rts": 0, "replies": 0, "quotes": 0,
            "author": handle,
            "is_rt": text.startswith("RT @"),
            "is_reply": False,
        })
    posts.sort(key=lambda p: -p["ts"])
    return posts


def jina_posts(handle, timeout=30):
    """走阅读代理拿推文（大V板块用，单入口就够）。"""
    return parse_jina_text(
        jina_fetch(JINA_TARGETS[0].format(h=handle), timeout), handle)


def jina_posts_multi(handle, timeout=20, targets=None):
    """
    特别关注专用：把几个入口全试一遍，合并去重后返回。

    不「第一个有推文就收工」是有原因的：每个入口的缓存新旧不一样，
    先返回的可能是半小时前的旧快照，而另一条入口已经刷出他的新推了。
    全试完再合并，谁先刷新都能被看见 —— 这是压低延迟最有效的一招。

    targets 可以只给前两个入口 —— 抢发通道有两个账号要抓，
    四个入口全跑一遍会把单轮拖到两分钟以上。

    返回 (posts, diag)。diag 会进云端日志 —— 通道全挂那天，
    看一眼日志就知道是「登录墙」还是「网络不通」，不用猜。
    """
    merged = {}
    diag = []
    for tpl in (targets or JINA_TARGETS):
        target = tpl.format(h=handle)
        try:
            txt = jina_fetch(target, timeout)
        except Exception as e:
            diag.append("%s -> %s" % (target[:44], str(e)[:55]))
            continue
        posts = parse_jina_text(txt, handle)
        if posts:
            for p in posts:
                merged[p["id"]] = p
            diag.append("%s -> %d 条" % (target[:44], len(posts)))
        else:
            head = re.sub(r"\s+", " ", txt[:160]).strip()
            diag.append("%s -> %dB/0条 [%s]" % (target[:44], len(txt), head[:60]))
    out = sorted(merged.values(), key=lambda p: -p["ts"])
    return out, " | ".join(diag)


# ============================================================
# X 抓取：syndication 是唯一稳的路（2026-12-09 实测定案）
# ============================================================
#
# 为什么放弃「x.com + 阅读代理」：
#   ① x.com 直连：GitHub 美国 IP 一律 403
#   ② 阅读代理把 x.com 转成 markdown：只剩头像和简介，推文列表被登录墙挡掉
#      （实测 DeItaone 1752B / 熬鹰 2133B，正文一个字都没有）
#   ③ 于是「能不能拿到推文」全看代理缓存里有没有旧快照 —— 时有时无，
#      昨天的 5 条今天变 0 条，就是这么来的
#
# 现在走的路：
#   syndication.twitter.com/srv/timeline-profile/screen-name/{handle}
#   这是 X 给「嵌入式时间线小组件」用的公开接口，SSR 出来的 HTML 里
#   直接带 __NEXT_DATA__，完整推文 JSON 就在里面（全文、时间、点赞数都有）。
#   直连它会被 429（GitHub 共享 IP 被限流），让 r.jina.ai 的 IP 去打就绕开了。
#   实测：DeItaone 197KB/100 条，zachxbt 547KB/106 条。
#
# 关键：必须带 x-respond-with: html。不加这个，jina 会转成 markdown，
# __NEXT_DATA__ 又被丢掉，等于白抓。

SYND_TPL = ("https://r.jina.ai/https://syndication.twitter.com"
            "/srv/timeline-profile/screen-name/%s")
_RE_NEXT_DATA = re.compile(
    r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)

# ---- 直连 x.com 的 GraphQL（guest token，不需要任何账号）----
# 为什么不全靠 jina：jina 免费额度很紧（实测一轮打 9 次就开始回 171 字节的
# 拒绝响应），而雷达 4~5 分钟一轮、一轮要抓四五个账号，几小时就把额度烧穿。
# x.com 自己的 guest 接口不经过 jina，没有那层限流，体检实测 UserTweets
# 一次返回 282KB，够用。queryId 是硬编码的，X 改版会失效 ——
# 所以下面 twitter_posts 里 jina 那条路必须保留，作为 queryId 失效时的兜底。
X_BEARER = ("AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D"
            "1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA")
X_QID_USER = "sLVLhk0bGj3MVFEKTdax1w"      # UserByScreenName
X_QID_TWEETS = "E3opETHurmVJflFsUBVuUQ"    # UserTweets
X_FEATURES = json.dumps({
    "rpc_timeline_view_enabled": True,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "articles_preview_enabled": True,
    "longform_notetweets_consumption_enabled": True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
    "view_counts_everywhere_api_enabled": True,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
}, separators=(",", ":"))
_X_GUEST = {"tok": "", "exp": 0}
_X_UID = {}


def _x_api_headers(guest):
    return {"Authorization": "Bearer " + X_BEARER,
            "x-guest-token": guest,
            "Accept": "application/json",
            "Referer": "https://x.com/",
            "x-twitter-active-user": "yes",
            "x-twitter-client-language": "en"}


def x_guest(force=False):
    now = time.time()
    if not force and _X_GUEST["tok"] and _X_GUEST["exp"] > now:
        return _X_GUEST["tok"]
    txt = _http_get("https://api.twitter.com/1.1/guest/activate.json",
                    {"Authorization": "Bearer " + X_BEARER,
                     "Content-Type": "application/json"},
                    method="POST", data=b"", timeout=25, retries=1)
    tok = (json.loads(txt) or {}).get("guest_token") or ""
    if not tok:
        raise Exception("没拿到 guest_token")
    _X_GUEST["tok"], _X_GUEST["exp"] = tok, now + 1500
    return tok


def x_uid(handle):
    """handle -> 数字 ID。进程内缓存，一轮里同一个账号只查一次。"""
    key = handle.lower()
    if key in _X_UID:
        return _X_UID[key]
    import urllib.parse as up
    vars_ = json.dumps({"screen_name": handle}, separators=(",", ":"))
    url = ("https://x.com/i/api/graphql/%s/UserByScreenName?variables=%s&features=%s"
           % (X_QID_USER, up.quote(vars_), up.quote("{}")))
    d = json.loads(_http_get(url, _x_api_headers(x_guest()), timeout=25, retries=1))
    res = ((d.get("data") or {}).get("user") or {}).get("result") or {}
    uid = res.get("rest_id") or ""
    if uid:
        _X_UID[key] = uid
    return uid


def parse_usertweets(data, handle=""):
    """从 UserTweets 的 GraphQL 回包里挖推文。

    回包结构是 instructions[] -> entries[] -> content，
    有帖子、有对话线程（module）、有光标（cursor），层级每版都变。
    所以还是老办法：递归找「同时带 rest_id 和 legacy.full_text」的对象，
    这是推文本体，远比记路径稳。
    """
    found = {}

    def walk(o):
        if isinstance(o, dict):
            leg = o.get("legacy")
            rid = o.get("rest_id")
            if isinstance(leg, dict) and rid and leg.get("full_text"):
                if str(rid) not in found:
                    found[str(rid)] = leg
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)

    out = []
    for rid, leg in found.items():
        txt = (leg.get("full_text") or "").strip()
        if len(txt) < 2:
            continue
        ts = 0
        try:
            ts = int(datetime.strptime(
                leg.get("created_at", ""), "%a %b %d %H:%M:%S %z %Y"
            ).timestamp() * 1000)
        except Exception:
            pass
        out.append({
            "id": rid,
            "text": txt[:1200],
            "ts": ts,
            "likes": int(leg.get("favorite_count") or 0),
            "rts": int(leg.get("retweet_count") or 0),
            "replies": int(leg.get("reply_count") or 0),
            "quotes": int(leg.get("quote_count") or 0),
            "author": handle,
            "author_name": "",
            "followers": 0,
            "is_rt": bool(leg.get("retweeted_status_result")
                          or leg.get("retweeted_status_id_str"))
                    or txt.startswith("RT @"),
            "is_reply": bool(leg.get("in_reply_to_status_id_str")),
        })
    out.sort(key=lambda p: -p["ts"])
    return out


def x_timeline(handle, count=40):
    """直连 x.com 拿一条时间线。返回 (posts, diag)，失败抛异常。"""
    import urllib.parse as up
    uid = x_uid(handle)
    if not uid:
        raise Exception("UserByScreenName 没拿到 ID")
    vars_ = json.dumps({"userId": uid, "count": count,
                        "includePromotedContent": False,
                        "withQuickPromoteEligibilityTweetFields": False,
                        "withVoice": False, "withV2Timeline": True},
                       separators=(",", ":"))
    url = ("https://x.com/i/api/graphql/%s/UserTweets?variables=%s&features=%s"
           % (X_QID_TWEETS, up.quote(vars_), up.quote(X_FEATURES)))
    txt = _http_get(url, _x_api_headers(x_guest()), timeout=30, retries=1)
    posts = parse_usertweets(json.loads(txt), handle)
    return posts, "gql %dKB/%d条" % (len(txt) // 1024, len(posts))


def _http_get(url, headers=None, timeout=45, retries=2, backoff=2,
              method="GET", data=None):
    """带自定义头的请求，自动解 gzip。失败抛异常，不静默返回空。"""
    h = {"User-Agent": "Mozilla/5.0 (compatible; MessageRadar/1.0)",
         "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
    if headers:
        h.update(headers)
    last = ""
    for i in range(retries + 1):
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(url, headers=h,
                                           method=method, data=data),
                    timeout=timeout) as r:
                raw = r.read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return raw.decode("utf-8", "ignore")
        except Exception as e:
            last = "%s %s" % (type(e).__name__, str(e)[:70])
            if i < retries:
                time.sleep(backoff)
    raise Exception(last or "unknown")


def parse_syndication(html, handle=""):
    """从 syndication 页的 __NEXT_DATA__ 里挖推文。

    不写死路径 —— 递归找「同时带 full_text 和 id」的对象。
    X 改版只会动外层包装，这两个字段是推文本体，几年没变过。
    返回字段与 parse_jina_text 对齐（ts 是毫秒），下游不用改。
    """
    m = _RE_NEXT_DATA.search(html)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except Exception:
        return []

    found = {}

    def walk(o):
        if isinstance(o, dict):
            ft = o.get("full_text")
            if isinstance(ft, str) and ft.strip():
                tid = o.get("id_str")
                if not tid and o.get("id") is not None:
                    tid = str(o["id"])
                if tid and tid not in found:
                    found[tid] = o
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)

    out = []
    for tid, t in found.items():
        txt = (t.get("full_text") or "").strip()
        if len(txt) < 2:
            continue
        ts = 0
        ca = t.get("created_at") or ""
        try:
            ts = int(datetime.strptime(ca[:19], "%Y-%m-%dT%H:%M:%S")
                     .replace(tzinfo=timezone.utc).timestamp() * 1000)
        except Exception:
            pass
        u = t.get("user") or {}
        out.append({
            "id": tid,
            "text": txt[:1200],
            "ts": ts,
            "likes": int(t.get("favorite_count") or 0),
            "rts": int(t.get("retweet_count") or 0),
            "replies": int(t.get("reply_count") or 0),
            "quotes": int(t.get("quote_count") or 0),
            "author": u.get("screen_name") or handle,
            "author_name": u.get("name") or "",
            "followers": int(u.get("followers_count") or 0),
            "is_rt": bool(t.get("retweeted_status")) or txt.startswith("RT @"),
            "is_reply": bool(t.get("in_reply_to_status_id_str")),
        })
    out.sort(key=lambda p: -p["ts"])
    return out


def syndication_posts(handle, timeout=45):
    """抓一个账号的推文，返回 (posts, diag)。"""
    try:
        html = _http_get(SYND_TPL % handle,
                         {"x-respond-with": "html"}, timeout=timeout)
    except Exception as e:
        return [], "syndication 不通：%s" % str(e)[:80]
    posts = parse_syndication(html, handle)
    if posts:
        return posts, "syndication %dKB/%d条" % (len(html) // 1024, len(posts))
    return [], "syndication %dB/0条" % len(html)


def twitter_posts(handle, timeout=45, md_fallback=True, use_jina=True,
                  prefer_syn=False):
    """X 推文统一入口。

    ① 镜像（teapawt 系，Nitter 同构）—— 首选，也是目前唯一真正能用的
       X 对未登录访客只给「热门样本」，这是熬鹰 / DeItaone 通道
       「抓得到但抓到的全是旧推」的根因。公开镜像站走的是它自己的
       session，返给的是严格时间序，还带推文 ID、精确到分钟、
       点赞/转推/浏览。实测 2026-12-09：@unusual_whales 延迟 32 分钟，
       @elonmusk 延迟 2 小时 —— 够用了。

    ② 网页 RSC（x.com 主页 HTML 里的一手数据）—— 镜像站是别人的服务，
       会被 429 限流（2026-12-11 实测 11 个域名全挂，X 通道整整哑了一天）。
       这一路不靠任何第三方，0.8 秒能拿回最新 5~6 条，是真正的底线。

    ③ gql：条数多、带点赞，但时间线按热度排（DeItaone 最新停在 2025-11，
       100 条横跨 2021~2025）。不能拿它定水位。

    ④ syndication：时间序，但对大号只给热门；吃 jina 额度。垫底。
    """
    diags = []

    # ① 镜像 —— 一页 20 条足够，直接用，不跟 gql 混。
    # 混进来反而把半年前的推塞进时间线，水位判断会被这些旧 ID 搅乱。
    try:
        m, dm = XM.timeline(handle, st=XM_ST, timeout=min(timeout, 20),
                            cfg=CFG)
        if m:
            return m, "镜像 " + dm
        diags.append("镜像 " + dm)
    except Exception as e:
        diags.append("镜像 %s" % str(e)[:70])

    # ② 网页 RSC（x.com 主页一手抓）—— 镜像站被限流时唯一还活着的一路。
    # 2026-12-11 实测：镜像 11 个域名全 429，而这一路 0.8 秒拿回最新 5~6 条，
    # @unusual_whales 只慢 8 分钟。它不需要 cookie / key，也不看别人脸色。
    try:
        w, dw = XM.timeline_web(handle, timeout=min(timeout, 20), cfg=CFG)
        if w:
            return w, " | ".join(diags + [dw])
        diags.append(dw)
    except Exception as e:
        diags.append("网页 %s" % str(e)[:60])

    posts = []

    if prefer_syn and use_jina:
        s, why = syndication_posts(handle, timeout=timeout)
        diags.append(why)
        if s:
            posts = list(s)

    try:
        g, d = x_timeline(handle, count=40)
        diags.append(d)
        if g:
            have = set(str(p["id"]) for p in posts)
            posts += [p for p in g if str(p["id"]) not in have]
    except Exception as e:
        diags.append("gql %s" % str(e)[:60])

    if posts:
        return posts, " | ".join(x for x in diags if x)

    # 两路都空：再各降一级
    if not prefer_syn and use_jina:
        s, why = syndication_posts(handle, timeout=timeout)
        diags.append(why)
        if s:
            return s, " | ".join(x for x in diags if x)

    if use_jina and md_fallback:
        try:
            posts2, d2 = jina_posts_multi(handle, timeout=min(timeout, 25))
            diags.append(d2[-120:])
            if posts2:
                return posts2, " | ".join(x for x in diags if x)
        except Exception as e:
            diags.append("md %s" % str(e)[:50])
    return [], " | ".join(x for x in diags if x)


def kol_round(st):
    if not KOL:
        return 0
    try:
        px = (CFG.get("proxy") or "").strip()
        # "off" / 空 都表示直连；云端本来就是直连
        KOL.set_proxy("" if px.lower() in ("", "off") else px)
    except Exception:
        pass

    seen = set(st["kol_seen"])
    now = time.time()
    pushed = 0
    ok_n = 0
    fails = {}

    # 每轮只抓 2 个 S 级，按轮次轮转。
    # 4 个全抓在云端会让单次运行拖到 2 分钟以上，没必要 —— 15 分钟后还会再来一轮。
    all_s = [k for k in KOL.KOLS if k.get("tier") == "S"]
    if not all_s:
        return 0
    start = int(st.get("runs", 0)) % len(all_s)
    targets = [all_s[(start + i) % len(all_s)] for i in range(min(2, len(all_s)))]
    print("  大V 目标：%d 个 %s" % (len(targets), [k["h"] for k in targets]))

    for k in targets:
        posts, why = [], ""
        px = (CFG.get("proxy") or "").strip()
        # 直连只在配了代理（本机联调）时试；云端直连 x.com 必 403，白等 15 秒
        if px.lower() not in ("", "off"):
            try:
                html = KOL.fetch_profile_html(k["h"], timeout=15, retries=1)
                posts = KOL.parse_tweets(html)
                if not posts:
                    why = "直连能连上但解析不到推文"
            except Exception as e:
                why = "直连 " + str(e)[:40]

        if not posts:
            # twitter_posts = 直连 gql → syndication → markdown，三级自己降级。
            # gql 那条带真实点赞数，「扩散」这项打分才算得出来。
            posts, why2 = twitter_posts(k["h"], timeout=40)
            why = (why + "；" + why2) if why else why2
            if posts:
                print("  %s 走 gql，拿到 %d 条" % (k["h"], len(posts)))

        if not posts:
            fails[k["h"]] = why[:90]
            continue
        ok_n += 1

        for p in posts:
            tid = str(p["id"])
            if tid in seen:
                continue
            seen.add(tid)
            st["kol_seen"].append(tid)

            age = (now - p["ts"] / 1000.0) if p.get("ts") else 999999
            a = KOL.analyze_post(p["text"], k, p.get("likes", 0),
                                 p.get("is_rt", False), p.get("is_reply", False), age)

            if not st["baseline"] or pushed >= MAX_PUSH_PER_ROUND:
                continue
            if age > 6 * 3600:
                continue

            want, level, sound = KOL.push_plan(
                a["score"], a.get("project_risk", False), CFG["kol_push_min"])
            if not want:
                continue

            head = "🐦 %s · %d分 %s" % (k["name"], a["score"], a["dir"])
            _kt = KOL.clean_text(p["text"], 220)
            lines = [_kt]
            _zl = zh_line(_kt)
            if _zl:
                lines += ["", _zl]
            if a.get("coins"):
                lines.append("涉及：" + "/".join(a["coins"][:5]))
            if a.get("reasons"):
                lines.append("依据：" + "、".join(a["reasons"][:4]))
            lines.append(KOL.tweet_url(k["h"], tid))
            body = "\n".join(lines)[:600]

            okk, msg = R.bark_push(CFG, head, body, level, sound, "大V动态", None)
            print("  推送大V %s [%d] -> %s" % (k["h"], a["score"],
                                              "成功" if okk else "失败"))
            if okk:
                pushed += 1

    print("  大V：%d 成功 / %d 失败 %s" % (ok_n, len(fails), list(fails.keys())[:4]))
    # 失败原因必须打出来 —— 云端日志是唯一能查的地方，
    # 只报「失败」不报「为什么」，出问题就只能瞎猜。
    for hh, why in fails.items():
        print("     %s 失败原因：%s" % (hh, why))
    return pushed


def vip_down_alert(st):
    """
    阅读通道连续多轮抓不到推文时，主动推一条提醒。

    为什么必须有：手机上「他没发推」和「X 通道被挡了」长得一模一样，
    不提醒就只能干等，还以为工具坏没坏都分不清。
    水位（vip_max_id）此时不动，通道一恢复，这期间的推文会自动补上。
    """
    st["vip_fail"] = int(st.get("vip_fail", 0)) + 1
    n = st["vip_fail"]
    now = int(time.time())
    if n < VIP_FAIL_ROUNDS:
        return 0
    if now - int(st.get("vip_alert_at", 0) or 0) < VIP_FAIL_COOLDOWN:
        return 0
    mins = int(n * 4.3)          # 一轮约 4.3 分钟，只用于给用户一个大概体感
    okk, msg = R.bark_push(
        CFG,
        "⚠️ 熬鹰通道可能断了",
        "连续 %d 轮（约 %d 分钟）没抓到 @%s 的推文。\n"
        "雷达本身还在按点跑，多半是 X 的免登录阅读通道被挡。\n\n"
        "这期间他发的新推不会丢：水位没动，通道一恢复就会补推。\n"
        "想看细节：GitHub → Actions → 通道体检 → Run workflow。\n"
        "（同一故障 6 小时内只提醒这一次）" % (n, mins, VIP_HANDLE),
        "active", "bell", VIP_NAME, None)
    print("  [特别关注] 断线提醒 -> %s" % ("成功" if okk else "失败 " + str(msg)[:50]))
    if okk:
        st["vip_alert_at"] = now
        return 1
    # 连 Bark 也挂了：一小时后再试，别每 5 分钟打一次接口
    st["vip_alert_at"] = now - VIP_FAIL_COOLDOWN + 3600
    return 0


def vip_round(st):
    """熬鹰资本：每发一条新推就直接推手机，不看分数、不筛内容、不设冷却。"""
    posts, why, diag = [], "", ""
    # GitHub 在美国，x.com 直连必回 403 —— 走 syndication，拿不到再退代理。
    # prefer_syn：syndication（严格时间序）打头，gql 只用来补条数和点赞数。
    # 不这么排的话，gql 的「热度时间线」会把水位顶在一个旧 ID 上，
    # 待推恒为 0，日志还看着一切正常。
    try:
        posts, diag = twitter_posts(VIP_HANDLE, timeout=45, prefer_syn=True)
        if not posts:
            print("  [特别关注] 通道体检：%s" % diag[:520])
    except Exception as e:
        why = "通道异常 " + str(e)[:70]
    if not posts and CFG["proxy"].lower() not in ("", "off"):
        # 只有本机联调（配了代理）才值得再试直连；云端不浪费这一趟
        try:
            if KOL:
                posts = KOL.parse_tweets(
                    KOL.fetch_profile_html(VIP_HANDLE, timeout=15, retries=1))
        except Exception as e2:
            why += "；直连 " + str(e2)[:45]
    if not posts:
        print("  [特别关注] 本轮没抓到推文：%s" % (why[:130] or "所有入口都没吐出推文"))
        return vip_down_alert(st)
    _prev_ok = int(st.get("vip_last_ok") or 0)   # 先记下「上次成功」是多久前
    st["vip_fail"] = 0                 # 通道正常，失败计数清零
    st["vip_last_ok"] = int(time.time())
    print("  [特别关注] @%s 抓到 %d 条（%s）"
          % (VIP_HANDLE, len(posts), diag[-160:]))

    # 记进全局去重表：普通大V板块就别把同一条再按分数推一遍了
    seen = set(st["kol_seen"])
    ids = []
    for p in posts:
        tid = str(p["id"])
        if tid not in seen:
            seen.add(tid)
            st["kol_seen"].append(tid)
        try:
            ids.append((int(tid), p))
        except (ValueError, TypeError):
            continue
    if not ids:
        return 0
    ids.sort(key=lambda x: x[0])          # 旧的先推，顺序不会倒
    top = ids[-1][0]

    # 第一次接入：只建基线，不把主页上现存的旧推一口气全推出来。
    # 顺便发一条确认，手机上立刻能看见「已经盯上了」。
    if not st.get("vip_ready"):
        st["vip_max_id"] = str(top)
        st["vip_ready"] = True
        okk, msg = R.bark_push(
            CFG, "✅ 已开始盯 %s" % VIP_NAME,
            "X @%s 已接入消息雷达。\n"
            "从现在起他每发一条新推，都会直接推到你手机 —— "
            "不看分数、不筛内容、不管是不是闲聊。\n"
            "（已有的旧推不补发）" % VIP_HANDLE,
            "active", "bell", VIP_NAME, None)
        print("  [特别关注] 基线已建，最新推文 ID %d；确认通知 -> %s"
              % (top, "成功" if okk else "失败 " + str(msg)[:50]))
        return 1 if okk else 0

    base = int(st.get("vip_max_id") or 0)
    now_ts = int(time.time())
    # 地板：仓库根目录 VIP_FLOOR 里写一个推文 ID，小于等于它的一律不再推。
    # 为什么需要：state.json 存在 Actions 缓存里，改代码碰不到它。
    # 水位被「滞后源」拽回去之后，光靠改代码没法把已经推过的那几条补进
    # vip_sent —— 那就得再被推一遍。这个文件就是用来手工钉住「到此为止」的。
    if os.path.exists(VIP_FLOOR_FILE):
        try:
            floor = int(open(VIP_FLOOR_FILE, encoding="utf-8").read().strip() or 0)
        except Exception:
            floor = 0
        if floor > base:
            print("  [特别关注] 地板 %d 高于水位 %d，按地板算" % (floor, base))
            base = floor
            st["vip_max_id"] = str(floor)
    # 推过的 ID（最近 VIP_SENT_MAX 个）—— 防重推的最后一道防线
    sent = [str(x) for x in (st.get("vip_sent") or [])]
    sent_set = set(sent)

    # 水位比「这一轮看到的最新一条」还大，有两种可能：
    #   ① 这个源本身滞后 —— gql 给的是「热门时间线」，最新停在几个月前的置顶帖；
    #   ② 水位真的存坏了。
    # 原来的处理是一律判成 ②：「重置为最新」。结果碰上 ① 就把水位往回拽，
    # 下一轮换成新鲜源，那几条「最新的」又被当成新的推一遍 —— 5 分钟循环一次，
    # 手机被同一条推文刷屏（2026-12-11 就是这样）。
    # 现在的处理：水位不动，本轮当「没有新推」，只记次数。
    if base > top:
        n_old = int(st.get("vip_old_src") or 0) + 1
        st["vip_old_src"] = n_old
        if n_old < 12:
            print("  [特别关注] 水位 %d 比这一轮最新 %d 还大 —— 源滞后（第 %d 次），本轮跳过"
                  % (base, top, n_old))
            return 0
        # 连续 12 轮（约 1 小时）都这样，才怀疑水位真坏了。
        # 即便如此也不会重推 —— 推过的 ID 全在 vip_sent 里。
        print("  [特别关注] 连续 %d 轮源都滞后，把水位拉回到 %d 重新对齐"
              % (n_old, top))
        base = top
        st["vip_max_id"] = str(top)
    st["vip_old_src"] = 0

    print("  [特别关注] 共 %d 条（ID %d~%d），水位 %d，待推 %d 条"
          % (len(ids), ids[0][0], top, base,
             sum(1 for iid, _ in ids if iid > base)))

    # 通道断了很久才恢复时，主页上攒了一堆没见过的推。
    # 这时候补发是最差的选择：手机会一次炸出几条几小时前的旧消息，
    # 而且按 ID 升序补，补的还是最旧的那几条。直接跳到最新，只报一句「回来了」。
    if _prev_ok and (now_ts - _prev_ok) > VIP_GAP_SILENT:
        missed = sum(1 for iid, _ in ids if iid > base)
        st["vip_max_id"] = str(top)
        st["vip_last_ok"] = now_ts
        okk, msg = R.bark_push(
            CFG, "🔄 %s 通道恢复" % VIP_NAME,
            "X 通道断了一阵刚恢复。这期间他发了 %d 条，不补发了"
            "（补过来也全是几小时前的旧推，看了没用）。\n"
            "从现在起的新推照常推送。" % missed,
            "active", "bell", VIP_NAME, None)
        print("  [特别关注] 断开 %d 分钟刚恢复，跳过补发，水位推到 %d"
              % ((now_ts - _prev_ok) // 60, top))
        return 1 if okk else 0

    pushed = 0
    skip = set(st.get("demo_ids") or [])   # 「手动推几条」已经推过的，别再推一遍

    # 积压保护：待推一大坨、而且最老那条已经是几小时前的
    # → 这不是「刚断了一会」，是水位本身坏了（或者刚接上正确的数据源）。
    # 只补最新两条，其余算过期直接跳过，不刷屏。
    pending = [(iid, p) for iid, p in ids
               if iid > base and str(iid) not in skip and str(iid) not in sent_set]
    if len(pending) > VIP_BACKLOG_MAX:
        oldest = pending[0][1].get("ts") or 0
        if oldest and (now_ts - oldest / 1000) > VIP_BACKLOG_AGE:
            dropped = len(pending) - VIP_BACKLOG_MAX
            base = pending[-VIP_BACKLOG_MAX - 1][0]
            st["vip_max_id"] = str(base)
            # 丢掉的那些也记进「推过」，否则水位一旦被往回拽，它们会原地复活
            for iid, _ in pending[:dropped]:
                if str(iid) not in sent_set:
                    sent_set.add(str(iid))
                    sent.append(str(iid))
            st["vip_sent"] = sent[-VIP_SENT_MAX:]
            print("  [特别关注] 积压 %d 条，最老的已是 %.1f 小时前 —— "
                  "只补最新 %d 条，其余 %d 条算过期（水位 %d）"
                  % (len(pending), (now_ts - oldest / 1000) / 3600,
                     VIP_BACKLOG_MAX, dropped, base))

    for iid, p in ids:
        if iid <= base:
            continue                       # 旧推 / 置顶帖，跳过
        if str(iid) in skip:
            base = iid                     # 演示时推过了：不重复，但水位照样前进
            if str(iid) not in sent_set:
                sent_set.add(str(iid))
                sent.append(str(iid))
            continue
        if str(iid) in sent_set:
            base = iid                     # 之前推过（水位被拽回去过）：绝不重推
            continue
        if pushed >= VIP_MAX_PUSH:
            break                          # 剩下的留给下一轮，不丢
        text = vip_clean(p.get("text", ""))
        if not text:
            text = "（这条只有图片或视频，点开看）"
        ts = p.get("ts") or 0
        when = (datetime.fromtimestamp(ts / 1000.0, BJT).strftime("%m-%d %H:%M")
                if ts else "刚刚")
        kind = "转推" if p.get("is_rt") else "新推"
        body = en_body(text, ts, "🕐 %s · 点通知打开原推" % when)
        url = (KOL.tweet_url(VIP_HANDLE, str(iid)) if KOL else
               "https://x.com/%s/status/%s" % (VIP_HANDLE, iid))
        okk, msg = R.bark_push(CFG, "🦅 %s · %s" % (VIP_NAME, kind),
                               body, "timeSensitive", "bell", VIP_NAME, url)
        print("  [特别关注] 推文 %d -> %s"
              % (iid, "成功" if okk else "失败 " + str(msg)[:50]))
        if not okk:
            # 失败就不推进水位，下一轮从这条开始重试 —— 宁可晚到，不漏
            break
        pushed += 1
        base = iid                         # 只按「成功推过的」推进水位
        sent_set.add(str(iid))
        sent.append(str(iid))
        st["vip_sent"] = sent[-VIP_SENT_MAX:]

    st["vip_max_id"] = str(base)
    st["vip_sent"] = sent[-VIP_SENT_MAX:]
    return pushed


# ============================================================
# 手动推几条（验证「到底能不能推出来」）
# ------------------------------------------------------------
# 为什么要有这个：
#   正式轮次只推「水位之后的新推」——水位正常时，一轮就是 0 条，
#   想确认通道好不好，就只能干等。这个开关让你随时点一次看真实效果。
#
# 怎么用：
#   仓库根目录改一个 DEMO_N 文件，内容是「条数:标记」，比如 5:1209a
#   下一轮跑到这里，就把熬鹰最新 5 条原样推手机，并记住这个标记。
#   同一个标记只推一次；想再看一次，把标记改掉（1209a → 1209b）。
#
# 为什么不碰 vip_max_id：
#   这是「演示」，不是「消费消息」。水位一动不动，
#   正式轮次该推什么还推什么，两边互不干扰。
# ============================================================
def demo_push(st):
    """样例推送：仓库根目录的 DEMO_PUSH 里写一行 JSON，下一轮原样推到你手机。

    为什么另开一个开关：DEMO_N 推的是熬鹰的推文，X 那条通道在 GitHub 上
    被 403 挡着，想确认「消息长什么样 / 通道通不通」就没辙了。
    这个不依赖任何外部源，纯粹验证 Bark 通道和排版。

    格式（一行一条，tag 用来防重复）：
        {"tag":"1211a","level":"active","sound":"bell","title":"…","body":"…"}
    level: active（响一声）/ timeSensitive（穿透静音）/ passive（静默）
    """
    path = os.path.join(HERE, "DEMO_PUSH")
    if not os.path.exists(path):
        return 0
    done = list(st.get("demo_push_done") or [])
    pushed = 0
    try:
        lines = open(path, "r", encoding="utf-8").read().splitlines()
    except Exception:
        return 0
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            it = json.loads(line)
        except Exception:
            print("  [样例] 这行不是 JSON，跳过：%s" % line[:40])
            continue
        tag = str(it.get("tag") or "").strip()
        if not tag or tag in done:
            continue
        lvl = it.get("level") or "active"
        snd = it.get("sound")
        if snd is None:
            snd = "alarm" if lvl == "timeSensitive" else ("bell" if lvl == "active" else "")
        okk, msg = R.bark_push(CFG, it.get("title") or "样例", it.get("body") or "",
                               lvl, snd, "消息雷达", None, False)
        print("  [样例] %s -> %s" % (tag, "成功" if okk else "失败 " + str(msg)[:50]))
        if okk:
            pushed += 1
            done.append(tag)
            st["demo_push_done"] = done[-50:]
            save_state(st)
    return pushed


def demo_round(st):
    path = os.path.join(HERE, "DEMO_N")
    if not os.path.exists(path):
        return 0
    try:
        raw = open(path, "r", encoding="utf-8").read().strip()
    except Exception:
        return 0
    if not raw:
        return 0
    n_s, _, tag = raw.partition(":")
    try:
        n = max(1, min(10, int(n_s or "5")))
    except ValueError:
        n = 5
    tag = (tag or raw).strip()
    if st.get("demo_tag") == tag:
        print("  [手动] 标记 %s 已经推过了，跳过" % tag)
        return 0

    posts, diag = twitter_posts(VIP_HANDLE, timeout=45, prefer_syn=True)
    print("  [手动] 标记 %s，抓 %d 条（%s）" % (tag, len(posts), diag[-200:]))
    if not posts:
        return 0

    rows = []
    for p in posts:
        try:
            rows.append((int(p["id"]), p))
        except (ValueError, TypeError, KeyError):
            continue
    if not rows:
        return 0
    rows.sort(key=lambda x: x[0])
    picked = rows[-n:]
    print("  [手动] 最新 ID %d，推 %d 条（%d~%d）"
          % (rows[-1][0], len(picked), picked[0][0], picked[-1][0]))

    pushed = 0
    done_ids = []
    for iid, p in picked:
        text = vip_clean(p.get("text", ""))
        if not text:
            text = "（这条只有图片或视频，点开看）"
        ts = p.get("ts") or 0
        when = (datetime.fromtimestamp(ts / 1000.0, BJT).strftime("%m-%d %H:%M")
                if ts else "刚刚")
        kind = "转推" if p.get("is_rt") else "新推"
        okk, msg = R.bark_push(
            CFG, "🦅 %s · %s" % (VIP_NAME, kind),
            en_body(text, ts, "🕐 %s · 点通知打开原推" % when),
            "timeSensitive", "bell", VIP_NAME,
            "https://x.com/%s/status/%s" % (VIP_HANDLE, iid))
        print("  [手动] 推文 %d -> %s"
              % (iid, "成功" if okk else "失败 " + str(msg)[:50]))
        if okk:
            pushed += 1
            done_ids.append(str(iid))
        time.sleep(1.2)

    st["demo_tag"] = tag
    # 记下来推过哪几条：正式轮次补推时按这个跳过，不会推两遍
    if done_ids:
        old = list(st.get("demo_ids") or [])
        st["demo_ids"] = (old + done_ids)[-50:]
    save_state(st)
    print("  [手动] 完成 %d / %d 条" % (pushed, len(picked)))
    return pushed


# ============================================================
# 四、SEC 8-K 直读（「CEO 出事」最快的源）
# ------------------------------------------------------------
# 为什么不看新闻看 8-K：
#   8-K 是联邦法定的「重大事项披露」，公司必须在 4 个工作日内交。
#   CEO/CFO 离职是 Item 5.02，破产是 1.03，重大协议是 1.01 —— 全在里面。
#   新闻稿本质上是记者读完 8-K 再写的，所以 8-K 永远比新闻早，
#   而且是原文，不会出现「据知情人士」这种二手说法。
#
# 为什么只盯一个名单：
#   全市场一天几百份 8-K，绝大多数是「修订章程」「年度股东大会结果」这类噪音。
#   盯 11 家对我们有用的公司，一周也就几份，一条都不用筛，全推。
#
# 接口说明：getcurrent + output=atom 是 EDGAR 的「最新提交」实时流，
#   标题格式固定为「8-K - NVIDIA CORP (0001045810) (Filer)」，
#   括号里那串 10 位数字就是 CIK —— 拿它匹配，比匹配公司名可靠
#   （公司会改名，CIK 不会）。
# ============================================================
EDGAR_WATCH = [
    # (代码, 中文名, CIK)
    ("NVDA", "英伟达", "0001045810"),
    ("TSLA", "特斯拉", "0001318605"),
    ("AAPL", "苹果", "0000320193"),
    ("MSFT", "微软", "0000789019"),
    ("GOOGL", "谷歌", "0001652044"),
    ("META", "Meta", "0001326801"),
    ("AMZN", "亚马逊", "0001018724"),
    ("COIN", "Coinbase", "0001679788"),
    ("MSTR", "Strategy(微策略)", "0001050446"),
    ("HOOD", "Robinhood", "0001783879"),
    ("TSM", "台积电", "0001046179"),
]
# SEC 直连被 GitHub 的 IP 段整体封了 —— data.sec.gov / efts.sec.gov /
# browse-edgar / company_tickers 全是 403，换成合规 UA 也一样（2026-12-09 实测）。
# 改让 r.jina.ai 代打 data.sec.gov 的 submissions JSON：
# 一家一个文件，含最近 1000 份 filing，form 类型和 8-K 的 items 编号都在里面。
# 实测 NVDA 拿到 1000 条、TSLA 1001 条，159KB，一次就通。
EDGAR_JSON = "https://r.jina.ai/https://data.sec.gov/submissions/CIK%s.json"
EDGAR_BATCH = 2              # 每轮查几家；jina 免费额度很紧，多查必撞 401
EDGAR_MAX_PUSH = 3           # 单轮上限，防某天集体披露把手机刷爆

# 8-K 的 Item 编号 = 这件事到底是什么。新闻稿只能猜，这个不会错。
ITEM_DESC = {
    "1.01": "签订重大协议",
    "1.02": "终止重大协议",
    "1.03": "破产 / 接管",
    "2.01": "完成收购或处置",
    "2.02": "业绩与财务数据",
    "2.03": "新增重大财务义务",
    "2.04": "触发加速到期",
    "2.05": "退出 / 重组成本",
    "2.06": "重大资产减值",
    "3.01": "退市警告",
    "3.02": "未注册证券销售",
    "3.03": "证券持有人权利变更",
    "4.01": "更换审计师",
    "4.02": "此前财报不可靠",
    "5.01": "控制权变更",
    "5.02": "高管 / 董事变动",
    "5.03": "章程或财年变更",
    "7.01": "自愿披露（FD）",
    "8.01": "其他重大事件",
}
# 这几项是「一把手出事 / 要死了」那一类，标题和音效都要区别对待
ITEM_HOT = {"1.03", "2.06", "3.01", "4.02", "5.01", "5.02"}


def _edgar_filings(cik, timeout=45):
    """拿一家公司的 recent filings。失败返回 None（下一轮再来）。

    jina 免费版会间歇性回 401（额度抖动，不是封号），隔几秒重试一次通常就好。
    """
    last_err = ""
    for attempt in range(2):
        try:
            txt = _http_get(EDGAR_JSON % cik, timeout=timeout, retries=0)
        except Exception as e:
            last_err = str(e)[:80]
            if "401" in last_err and attempt == 0:
                time.sleep(3)
                continue
            break
        i = txt.find('{"cik"')
        if i < 0:
            last_err = "返回里没有 JSON 主体（%dB）" % len(txt)
            break
        try:
            obj, _ = json.JSONDecoder().raw_decode(txt[i:])
        except Exception as e:
            last_err = "JSON 解析失败 %s" % str(e)[:50]
            break
        rec = ((obj.get("filings") or {}).get("recent")) or {}
        forms = rec.get("form") or []
        dates = rec.get("filingDate") or []
        accs = rec.get("accessionNumber") or []
        docs = rec.get("primaryDocument") or []
        its = rec.get("items") or []
        out = []
        for k in range(len(forms)):
            out.append({
                "form": forms[k],
                "date": dates[k] if k < len(dates) else "",
                "acc": accs[k] if k < len(accs) else "",
                "doc": docs[k] if k < len(docs) else "",
                "items": its[k] if k < len(its) else "",
            })
        return out
    print("  [8-K] CIK%s 抓取失败：%s" % (cik, last_err))
    return None


def _edgar_link(cik, acc, doc):
    if not acc:
        return ""
    return "https://www.sec.gov/Archives/edgar/data/%s/%s/%s" % (
        cik.lstrip("0"), acc.replace("-", ""), doc or "")


def edgar_round(st):
    """8-K 直读。

    为什么值得单独一环：8-K 是公司按法律必须交的原始文件，
    CEO 离职(5.02)、破产(1.03)、重大协议(1.01) 都写在里面，
    新闻稿是记者读完它才写的 —— 所以它永远更早。而且 items 编号
    直接说明这是哪一类事，不用猜、不会被标题党带偏。

    11 家全查太费（jina 有限速），每轮查 4 家按轮次错开，
    11 轮一个循环 —— 也就是 11 轮里每家都会被查到 4 次，
    平均 15~20 分钟覆盖一遍。8-K 是「4 个工作日内」的法定披露，
    这个频率完全够。
    """
    seen = set(st.setdefault("edgar_seen", []))
    checked = st.setdefault("edgar_checked", {})
    n = len(EDGAR_WATCH)
    start = (int(st.get("runs", 0)) * EDGAR_BATCH) % n
    batch = [EDGAR_WATCH[(start + i) % n] for i in range(min(EDGAR_BATCH, n))]

    pushed = 0
    ok_n = 0
    for tk, nm, cik in batch:
        time.sleep(0.8)            # 别把 jina 免费版的每分钟配额撞穿
        rows = _edgar_filings(cik)
        if rows is None:
            time.sleep(1.5)        # 失败多半是限流，隔一下再打下一家
            continue
        ok_n += 1
        eightk = [r for r in rows if r["form"].upper().startswith("8-K")]
        first_time = tk not in checked
        checked[tk] = int(time.time())
        if first_time:
            # 第一次看这家：存量全记 seen，一份都不补发
            for r in eightk:
                key = r["acc"] or (tk + "|" + r["date"])
                if key not in seen:
                    seen.add(key)
                    st["edgar_seen"].append(key)
            print("  [8-K] %s 首次接入，记下 %d 份存量（不补发）" % (tk, len(eightk)))
            continue

        for r in eightk:
            if pushed >= EDGAR_MAX_PUSH:
                break
            key = r["acc"] or (tk + "|" + r["date"])
            if key in seen:
                continue
            codes = [c.strip() for c in (r["items"] or "").split(",") if c.strip()]
            desc = "、".join("%s %s" % (c, ITEM_DESC.get(c, "")) for c in codes).strip()
            hot = any(c in ITEM_HOT for c in codes)
            link = _edgar_link(cik, r["acc"], r["doc"])
            body = "\n".join([
                "📄 %s %s 递交 8-K（法定重大事项披露）" % (tk, nm),
                ("🏷 " + desc) if desc else "",
                ("📅 " + r["date"]) if r["date"] else "",
                "",
                "为什么快：这是公司自己交的原始文件，新闻稿是记者读完它才写的。",
                link,
            ]).strip()
            okk, msg = R.bark_push(
                CFG,
                "📄 %s · %s" % (tk, desc[:24] or "8-K 披露"),
                body,
                "timeSensitive" if hot else "active",
                "alarm" if hot else "bell",
                "SEC 8-K", link or None)
            print("  [8-K] %s %s -> %s" % (tk, (desc or r["date"])[:36],
                                           "成功" if okk else "失败 " + str(msg)[:50]))
            if not okk:
                break                  # 失败不记 seen，下一轮重试
            seen.add(key)
            st["edgar_seen"].append(key)
            pushed += 1

    print("  [8-K] 查 %d 家（%s）成功 %d，推送 %d"
          % (len(batch), ",".join(t[0] for t in batch), ok_n, pushed))

    # 别让列表无限长
    if len(st["edgar_seen"]) > 900:
        st["edgar_seen"] = st["edgar_seen"][-600:]
    return pushed


# ============================================================
# 五、抢发通道：@DeItaone / @TreeNewsFeed
# ------------------------------------------------------------
# 这两个号的价值只有一个字：快。
#   @DeItaone（Walter Bloomberg）—— 财经圈公认最快的免费头条号。
#     注意它是个人号，不是彭博官方；抢发彭博头条的准确度很高，但偶尔也会抢错标题。
#   @TreeNewsFeed（Tree News）—— 币圈最快，经常比交易所公告还早。
#
# 但「快」的另一面是「一天几十上百条」。全推就是刷屏，所以设两道门：
#   1) ULTRA：战争/核/政变/破产/违约/暂停提现/被黑/脱锚 —— 命中就推，这类不常见
#   2) HARD：辞职/降级/起诉/并购/清算/暴跌 —— 还必须同时提到具体资产才推
# 两条都不中 -> 一条都不推（每天大量宏观闲聊就死在这一步）
# ============================================================
# ------------------------------------------------------------
# 英文快讯的正文：原文在上，中文在下
# ------------------------------------------------------------
def zh_line(text):
    """英文 → 「🀄 中文」这一行；翻不出来就返回空串。

    新闻标题和大V推文用这个，不用 en_body 那套完整版：
    它们本来就有自己的正文结构（影响、来源、命中），
    只需要在标题下面补一行中文，不要重排。
    """
    if ZH is None:
        return ""
    try:
        zh = ZH.en2zh(text, CFG)
    except Exception:
        zh = ""
    return ("🀄 " + zh) if zh else ""


def en_body(text, ts, tail="", with_window=False):
    """英文快讯 → 给中文读者看的正文。

    形态是固定的：**上面英文原文，下面中文**。
      · 原文一字不改 —— 它既是你「抢先」的证据，也是对译文的底本；
      · 中文只做辅助阅读，翻不出来就只给英文（宁可难读，不可慢）；
      · with_window=True 再补一行「中文圈跟没跟进」，
        这是抢发通道唯一真正值钱的附加信息：**还有没有人不知道**。

    翻译耗时 0.5~1 秒，一轮最多两三条，不心疼。
    但它绝不能阻塞推送：任何异常都退化成「只有英文」。
    """
    body = (text or "").strip()
    try:
        zh = ZH.en2zh(body, CFG) if ZH else ""
    except Exception:
        zh = ""
    if zh:
        body += "\n\n🀄 " + zh
    if with_window and ZH is not None:
        items = ZH.jin10_cached()
        if items:
            try:
                wt, _w = ZH.window_tag(text, ts, items)
                if wt:
                    body += "\n" + wt
            except Exception:
                pass
        else:
            body += "\n🇨🇳 中文侧暂不可用（金十没抓到，本轮不判窗口）"
    if tail:
        body += "\n\n" + tail
    return body


# ============================================================
# 五、金十快讯（中文侧）
# ------------------------------------------------------------
# 两个身份，同一份数据：
#   ① 你的一条中文快讯源 —— 中文财经里最快的一档，实测 1 分钟内上页；
#   ② 「中文圈知道了没有」的标尺 —— 别的源推给你时，用它量窗口还剩多少。
#
# 为什么不能只信金十自己的 important 标记：
#   实测它标 important=1 的大半是国内期货盯盘（沪银、PX、食糖），
#   跟美股 / 加密没关系。所以筛选走的是「黑天鹅规则 + 财经日程」，
#   跟国内期货那条线彻底分开。
# ============================================================
def jin10_round(st):
    if ZH is None:
        print("  [金十] 模块没加载上，跳过")
        return 0
    items = ZH.jin10_cached()
    if not items:
        print("  [金十] 抓不到（%s）" % (ZH.jin10_error() or "未知原因"))
        return 0

    if not st.get("j10_ready"):
        st["j10_ready"] = True
        st["j10_seen"] = [it["id"] for it in items[:60]]
        print("  [金十] 建基线 %d 条（最新 %s）"
              % (len(items), time.strftime("%H:%M:%S",
                                           time.localtime(items[0]["ts"]))))
        # 不在这一环里 save_state：main 每跑完一步就落盘，
        # 各 round 自己写盘会和它抢，也把「单独测一轮」变得没法测。
        return 0

    seen = set(st.setdefault("j10_seen", []))
    now = time.time()
    # 积压保护：一轮冒出十几条新的（比如刚恢复）时，只推最新的，
    # 其余直接消费掉 —— 一堆一小时前的快讯连炸手机毫无意义。
    fresh = [it for it in items if it["id"] not in seen]
    if len(fresh) > 8:
        print("  [金十] 积压 %d 条，只处理最新 3 条" % len(fresh))
        for it in fresh[3:]:
            seen.add(it["id"])
        fresh = fresh[:3]

    pushed = 0
    for it in fresh:
        if pushed >= ZH.J10_MAX_PUSH:
            break
        if it["ts"] and now - it["ts"] > ZH.J10_MAX_AGE:
            seen.add(it["id"])            # 太老，消费掉不推
            continue
        # 判断和正文都用清洗后的文本（金十长稿里夹着 <b>、<font class=...>，
        # 不清洗直接进通知，手机上一堆尖括号）
        clean = ZH.j10_clean(it["text"])
        go, lv, why, assets, note = ZH.j10_worth(it["text"])
        if not go:
            seen.add(it["id"])
            continue

        when = (datetime.fromtimestamp(it["ts"], BJT).strftime("%m-%d %H:%M")
                if it["ts"] else "刚刚")
        body = clean
        if len(body) > ZH.J10_BODY_MAX:
            body = body[:ZH.J10_BODY_MAX].rstrip() + "…"
        if assets:
            body += "\n\n📌 " + assets
        if note:
            body += "\n" + note[:120]
        body += "\n\n🇨🇳 金十 · %s" % when
        title = "🇨🇳 金十 · %s" % ("突发" if lv == "critical" else "快讯")
        okk, msg = R.bark_push(CFG, title, body, lv,
                               "alarm" if lv == "critical" else "bell",
                               "金十中文", None)
        print("  [金十] %s [%s] -> %s"
              % (it["text"][:34], why, "成功" if okk else "失败 " + str(msg)[:40]))
        seen.add(it["id"])
        if okk:
            pushed += 1

    st["j10_seen"] = list(seen)[-400:]
    return pushed


SQUAWK = [
    ("DeItaone", "Walter Bloomberg", "财经", "x"),
    ("tree_news", "Tree News", "币圈", "tg"),
]

# ------------------------------------------------------------
# TG 通道：t.me/s/{channel} 是 Telegram 的「公开频道预览页」——
# 不用登录、不用 API、不用 token，返回服务端渲染好的 HTML。
#
# 为什么必须有它：X 对**未登录游客**只给「热门」时间线。
# 实测（2026-12-09）：@DeItaone 的 gql / syndication 都是同一批 100 条，
# 最新一条停在 2025-11-13，最老到 2021-01；@TreeNewsFeed 21 条横跨 38 天。
# 拿它定水位，待推恒为 0 —— 通道「通着」，但永远看不到新东西。
#
# Tree News 在 TG 上是原生发布，经常比 X 还早几分钟，
# 而且 t.me/s/ 从 GitHub 的机器能直连（实测 t.me/s/tree_news 20 条，
# 最后一条就在几小时前）。所以币圈这条直接换 TG，绕开登录墙。
# ------------------------------------------------------------
_RE_TG_POST = re.compile(r'data-post="([^/"]+)/(\d+)"(.*?)(?=data-post="|$)', re.S)
_RE_TG_TEXT = re.compile(
    r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', re.S)
_RE_TG_TIME = re.compile(r'<time[^>]+datetime="([^"]+)"')
_RE_TG_TAG = re.compile(r"<[^>]+>")


def tg_posts(channel, timeout=20):
    """抓 TG 公开频道。返回结构与 X 的 posts 对齐（id/ts/text/is_rt/likes）。"""
    page = _http_get("https://t.me/s/%s" % channel, timeout=timeout, retries=1)
    out = []
    for m in _RE_TG_POST.finditer(page):
        mid, body = m.group(2), m.group(3)
        tm = _RE_TG_TEXT.search(body)
        if not tm:
            continue                       # 纯图片/视频消息，没正文
        raw = tm.group(1).replace("<br/>", "\n").replace("<br>", "\n")
        txt = _unescape(_RE_TG_TAG.sub("", raw)).strip()
        if not txt:
            continue
        ts = 0
        ttm = _RE_TG_TIME.search(body)
        if ttm:
            try:
                dt = datetime.strptime(ttm.group(1)[:19], "%Y-%m-%dT%H:%M:%S")
                ts = int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)
            except Exception:
                ts = 0
        out.append({"id": mid, "ts": ts, "text": txt, "is_rt": False, "likes": 0})
    return out

SQUAWK_MAX_PUSH = 2
SQUAWK_GAP_SILENT = 3600  # 断 1 小时以上才恢复的，积压快讯直接跳过（过期就没价值）
# 单条快讯的年龄上限。抢发的全部价值就是「比新闻早几分钟」，
# 一条几小时前的头条推过来，价差早没了，只是噪音。
SQUAWK_MAX_AGE = 45 * 60
SQUAWK_ULTRA = re.compile(
    r"declares? war|invasion|nuclear (strike|attack|leak|plant)|airstrike|missile|"
    r"martial law|\bcoup\b|"
    r"bankrupt|insolven|default|bailout|"
    r"halt(s|ed|ing)? (trading|withdrawals?|deposits?)|"
    r"withdrawals? (halt|suspend|freeze|paused)|"
    r"emergency (rate |meeting|action)|inter-?meeting|"
    r"hack(ed|ing)?|exploit(ed)?|drained|"
    r"de-?peg|depeg|"
    r"\bOFAC\b|sanction",
    re.I)
SQUAWK_HARD = re.compile(
    r"resign|steps? down|stepping down|ousted|fired|"
    r"downgrade|upgrade|"
    r"cut(s)? (its )?forecast|guidance|"
    r"approv|reject|denied|delay|"
    r"investigat|probe|lawsuit|sue[sd]?|indict|charged|"
    r"stake|acquire|acquisition|merger|takeover|buyout|"
    r"\bbuys?\b|\bbought\b|purchas|"
    r"liquidat|plunge|surge|soar|slump|crash|record (high|low)",
    re.I)
# 标的词：只认「能直接对应到可交易东西」的词 + 巨头名。
# 加巨头名是因为「Apple 收购某 AI 公司」这种标题里不会出现 stock/shares，
# 但它对 AAPL 是实打实的重大事项。
SQUAWK_ASSET = re.compile(
    r"bitcoin|btc|ethereum|\beth\b|crypto|stablecoin|usdt|usdc|solana|"
    r"stock|stocks|shares|equit|s&p|nasdaq|dow|futures|"
    r"bond|yield|treasury|dollar|gold|oil|copper|"
    r"fed\b|rate (cut|hike)|"
    r"apple|microsoft|nvidia|tesla|amazon|meta|google|alphabet|openai|"
    r"boeing|binance|coinbase|microstrategy|strategy inc|blackrock|"
    r"jpmorgan|goldman|morgan stanley|citigroup|berkshire|"
    r"\$[A-Z]{2,5}\b|nyse|etf",
    re.I)


def squawk_hit(text):
    """返回 (要不要推, 等级, 理由)。None 等级表示不推。"""
    if SQUAWK_ULTRA.search(text):
        hot = re.search(r"war|nuclear|military|strike|bankrupt|insolven|default|"
                        r"hack|exploit|drained|de-?peg", text, re.I)
        return True, ("critical" if hot else "timeSensitive"), "硬事件"
    if SQUAWK_HARD.search(text) and SQUAWK_ASSET.search(text):
        return True, "timeSensitive", "动作+标的"
    return False, None, ""


def squawk_round(st):
    seen = set(st.setdefault("sq_seen", []))
    base = st.setdefault("sq_max", {})
    if not st.get("sq_ready"):
        st["sq_ready"] = True
        st["sq_baseline"] = True          # 本轮只记水位，不推存量

    pushed = 0
    for handle, name, tag, plat in SQUAWK:
        if pushed >= SQUAWK_MAX_PUSH:
            break
        if plat == "tg":
            try:
                posts = tg_posts(handle, timeout=25)
                diag = "tg %d 条" % len(posts)
            except Exception as e:
                print("  [抢发] %s tg 异常：%s" % (handle, str(e)[:70]))
                continue
        else:
            try:
                posts, diag = twitter_posts(handle, timeout=40, prefer_syn=True)
            except Exception as e:
                print("  [抢发] @%s 异常：%s" % (handle, str(e)[:70]))
                continue
        if not posts:
            print("  [抢发] %s 没抓到（%s）" % (handle, diag[-110:]))
            continue

        ids = []
        for p in posts:
            try:
                ids.append((int(p["id"]), p))
            except (ValueError, TypeError):
                continue
        if not ids:
            continue
        ids.sort(key=lambda x: x[0])
        last = max(int(base.get(handle) or 0), 0)
        newest = ids[-1][0]
        # 同上：水位跑到最新一条前面去，只可能是存坏了，静默失效最难查
        if last > newest:
            print("  [抢发] @%s 水位 %d 比最新 %d 还大，重置"
                  % (handle, last, newest))
            last = newest
            base[handle] = str(newest)
        prev_ok = int(st.get("sq_last_ok") or 0)
        st["sq_last_ok"] = int(time.time())

        if st.get("sq_baseline") or last == 0:
            base[handle] = str(ids[-1][0])
            print("  [抢发] @%s 建基线 %s" % (handle, base[handle]))
            continue

        # 断开太久才恢复：积压的快讯已经没有时效价值了，直接跳到最新。
        # 抢发通道的意义是「比新闻早几分钟」，补一条三小时前的头条没有任何用。
        if prev_ok and (int(time.time()) - prev_ok) > SQUAWK_GAP_SILENT:
            base[handle] = str(ids[-1][0])
            print("  [抢发] @%s 断开 %d 分钟刚恢复，跳过积压"
                  % (handle, (int(time.time()) - prev_ok) // 60))
            continue

        # 可观测性：这一行就是「通道到底通不通」的答案。
        # 抓到的条数、最新 ID、水位、还有几条没看过 —— 缺了它，
        # 「安静」和「死了」在日志里长得一模一样。
        print("  [抢发] @%s 抓 %d 条（%s），最新 %s，水位 %s，待看 %d"
              % (handle, len(ids), diag[-90:], newest, last,
                 sum(1 for i, _ in ids if i > last)))

        got = 0
        for iid, p in ids:
            if pushed >= SQUAWK_MAX_PUSH:
                break
            if iid <= last:
                continue
            # 太老的快讯直接消费掉：抢发的意义是抢在新闻前面那几分钟，
            # 一条两小时前的头条，推过来只是噪音。
            _ts0 = p.get("ts") or 0
            if _ts0 and (time.time() - _ts0 / 1000) > SQUAWK_MAX_AGE:
                seen.add(str(iid))
                base[handle] = str(max(int(base.get(handle) or 0), iid))
                continue
            text = vip_clean(p.get("text", ""))
            if not text or str(iid) in seen:
                base[handle] = str(max(int(base.get(handle) or 0), iid))
                continue
            go, level, why = squawk_hit(text)
            if not go:
                seen.add(str(iid))
                base[handle] = str(max(int(base.get(handle) or 0), iid))
                continue

            ts = p.get("ts") or 0
            when = (datetime.fromtimestamp(ts / 1000.0, BJT).strftime("%m-%d %H:%M")
                    if ts else "刚刚")
            body = en_body(text, ts, "⚡ %s · %s · %s" % (name, tag, when),
                           with_window=True)
            url = ("https://t.me/%s/%s" % (handle, iid) if plat == "tg"
                   else "https://x.com/%s/status/%s" % (handle, iid))
            okk, msg = R.bark_push(CFG, "⚡ 抢发 · %s" % name, body,
                                   level, "alarm" if level == "critical" else "bell",
                                   "抢发", url)
            print("  [抢发] @%s %s [%s] -> %s"
                  % (handle, text[:32], why,
                     "成功" if okk else "失败 " + str(msg)[:40]))
            if not okk:
                break
            seen.add(str(iid))
            base[handle] = str(max(int(base.get(handle) or 0), iid))
            pushed += 1
            got += 1
        if got == 0:
            # 没有新推也要推进水位（否则旧推会一直被当成新的重扫）
            base[handle] = str(max(int(base.get(handle) or 0), ids[-1][0]))

    st.pop("sq_baseline", None)
    if len(st["sq_seen"]) > 800:
        st["sq_seen"] = st["sq_seen"][-500:]
    return pushed


# ============================================================
# 六、日历：T-24h / T-2h / T-15m
# ============================================================
def cal_round(st):
    now = datetime.now(BJT)
    evs = R.calendar_events(days=7)

    # 同一时刻撞车只提醒影响最大的
    best = {}
    for e in evs:
        kk = e["at"].strftime("%Y%m%d%H%M")
        if kk not in best or e["impact"] > best[kk]["impact"]:
            best[kk] = e

    done = set(st["cal_done"])
    pushed = 0
    for e in best.values():
        dt = (e["at"] - now).total_seconds()
        if dt < 0 or dt > 24 * 3600:
            continue

        stage = None
        for secs, sid, label, level, sound in R.CAL_STAGES:
            if dt <= secs:
                if (e["id"] + "|" + sid) in done:
                    break
                stage = (sid, label, level, sound)
                break
        if not stage:
            continue

        sid, label, level, sound = stage
        if e["impact"] <= 1:
            if sid != "15m":
                continue
            if 0 <= e["at"].hour < 7:
                continue

        icon = R.CAL_KINDS.get(e["kind"], "•")
        stars = "★" * e["impact"] + "☆" * (3 - e["impact"])
        if sid == "24h":
            label = "今天" if e["at"].date() == now.date() else "明天"
        head = "%s %s %s · %s" % (icon, label, e["at"].strftime("%H:%M"),
                                  e["title"][:26])
        body = "%s  %s" % (stars, e["title"])
        if e.get("coins"):
            body += "\n涉及：" + e["coins"]
        if e.get("note"):
            body += "\n" + e["note"][:150]

        if e["impact"] >= 3:
            level, sound = "critical", "alarm"
        elif e["impact"] == 2:
            level, sound = "timeSensitive", "bell"
        else:
            level, sound = "active", "bell"

        okk, _ = R.bark_push(CFG, head, body, level, sound, "事件日历", None)
        if okk:
            st["cal_done"].append(e["id"] + "|" + sid)
            pushed += 1
            print("  推送日历 %s %s" % (label, e["title"][:30]))
    return pushed


# ============================================================
def main():
    t0 = time.time()
    if not CFG["bark_key"]:
        print("[error] 没有配置 BARK_KEY，仓库 Secrets 里设一个")
        return 2

    st = load_state()
    global XM_ST
    XM_ST = st              # xmirror 用它记「哪个镜像域名还活着 / 谁在冷却」
    was_baseline = not bool(st.get("baseline"))   # 本轮是不是「首轮建基线」
    st["runs"] = int(st.get("runs", 0)) + 1
    print("=" * 56)
    print("  消息雷达 · 云端版  第 %d 轮  %s" % (
        st["runs"], datetime.now(BJT).strftime("%Y-%m-%d %H:%M:%S")))
    print("=" * 56)

    total = 0
    # 顺序有讲究：金十必须排在抢发前面。
    # 抢发每条都要拿金十量「中文圈跟没跟进」，先跑它还能顺手把数据抓一次，
    # 后面直接吃缓存 —— 反过来就是每轮多 3 个请求、多花 2 秒。
    for name, fn in (("日历", cal_round), ("新闻", news_round),
                     ("金十", jin10_round),
                     ("8-K", edgar_round), ("抢发", squawk_round),
                     ("大V", kol_round), ("特别关注", vip_round),
                     ("手动", demo_round), ("样例", demo_push)):
        try:
            total += fn(st) or 0
        except Exception:
            print("  [%s] 异常：\n%s" % (name, traceback.format_exc()[-600:]))
        # 每完成一步就落盘：万一后面某步超时被杀，前面的成果不白跑
        st["last_run"] = int(time.time())
        save_state(st)

    # 基线只能在整个首轮「全部跑完之后」才置位。
    # 原先写在循环里 —— 日历一跑完就置了 True，等轮到新闻时它已经
    # 以为「不是第一轮」，于是把几百条存量旧闻当新消息，一口气推满 3 条。
    # 首轮的正确语义是：只记、不推。
    if not st["baseline"]:
        st["baseline"] = True
        print("  （首轮已完成，基线已建立；下一轮开始正常推送）")
        save_state(st)

    print("--- 本轮推送 %d 条，用时 %.1f 秒 ---" % (total, time.time() - t0))

    # ---------- 盯盘：把末尾那几分钟白等变成实时窗口 ----------
    # 放在所有通道之后：它要占掉几分钟，不能把新闻/金十挤掉。
    # 延迟从「5 分钟一轮」降到十几秒，靠的是 workflow 末尾本来就有一段
    # 用来压节奏的空等 —— 那段时间原来什么都没干。
    if os.environ.get("PRICE_WATCH", "1") != "0":
        try:
            import price_watch as PW
            total += PW.watch(
                st, CFG,
                seconds=int(os.environ.get("PW_SECONDS", "225")),
                step=int(os.environ.get("PW_STEP", "12")),
                log=print) or 0
            save_state(st)
        except Exception:
            print("  [盯盘] 异常：\n%s" % traceback.format_exc()[-400:])

    if total > 0:
        st["last_alert"] = int(time.time())
        save_state(st)
    elif not was_baseline:
        # 「它还活着吗」—— 长时间一条都不推时，主动报个平安。
        # 用 passive 级别：不进通知中心弹窗、不响铃，只在通知列表里躺着。
        gap = time.time() - float(st.get("last_alert", 0) or 0)
        if CFG["heartbeat_hours"] > 0 and gap > CFG["heartbeat_hours"] * 3600:
            okk, msg = R.bark_push(
                CFG,
                "✅ 雷达在跑 · 暂无大事",
                "已经 %d 小时没有值得推的消息了。\n"
                "这台机器一直在按点抓新闻和推特，"
                "有够格的消息才吵你，没有就安静。\n\n"
                "（这条每 %d 小时最多一条，用来让你确认它没死）"
                % (int(gap / 3600), CFG["heartbeat_hours"]),
                "passive", None, "消息雷达", None, False)
            print("  心跳推送 -> %s" % ("成功" if okk else "失败:" + str(msg)[:60]))
            if okk:
                st["last_alert"] = int(time.time())
            else:
                # 失败别每轮都重试（5 分钟一轮会打烂推送接口），一小时后再说
                st["last_alert"] = int(time.time()) - max(0, CFG["heartbeat_hours"] - 1) * 3600
            save_state(st)
    else:
        # 首轮刚建完基线，把计时起点定在现在，别一上来就说「已经两万小时没消息」
        st["last_alert"] = int(time.time())
        save_state(st)

    return 0


if __name__ == "__main__":
    sys.exit(main())

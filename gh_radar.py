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
import importlib
import traceback
import urllib.request
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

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
        try:
            html = KOL.fetch_profile_html(k["h"], timeout=15, retries=1)
            posts = KOL.parse_tweets(html)
            if not posts:
                why = "直连能连上但解析不到推文"
        except Exception as e:
            why = "直连 " + str(e)[:40]

        if not posts:
            # GitHub 在美国，x.com 直接 403（IP 封锁）—— 换阅读代理再试一次。
            # 这条路径拿不到点赞数，但推文 ID 与正文是真的，去重和打分照常。
            try:
                posts = jina_posts(k["h"])
                if posts:
                    print("  %s 直连不行（%s），改走阅读代理，拿到 %d 条"
                          % (k["h"], why, len(posts)))
            except Exception as e2:
                fails[k["h"]] = "%s；代理 %s" % (why, str(e2)[:55])
                continue

        if not posts:
            fails[k["h"]] = why + "；代理也没拿到推文"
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
            lines = [KOL.clean_text(p["text"], 220)]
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
    # GitHub 在美国，x.com 直连必回 403 —— 走阅读代理，多入口依次试。
    try:
        posts, diag = jina_posts_multi(VIP_HANDLE)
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
    pushed = 0
    for iid, p in ids:
        if iid <= base:
            continue                       # 旧推 / 置顶帖，跳过
        if pushed >= VIP_MAX_PUSH:
            break                          # 剩下的留给下一轮，不丢
        text = vip_clean(p.get("text", ""))
        if not text:
            text = "（这条只有图片或视频，点开看）"
        ts = p.get("ts") or 0
        when = (datetime.fromtimestamp(ts / 1000.0, BJT).strftime("%m-%d %H:%M")
                if ts else "刚刚")
        kind = "转推" if p.get("is_rt") else "新推"
        body = "%s\n\n🕐 %s · 点通知打开原推" % (text, when)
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

    st["vip_max_id"] = str(base)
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
EDGAR_FEED = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent"
              "&type=8-K&company=&dateb=&owner=include&count=100&output=atom")
# SEC 明确要求客户端自报身份，用浏览器 UA 会被判成滥用直接 403
EDGAR_UA = ("MessageRadar/1.0 (personal market news monitor; "
            "https://github.com/liomaoxiao/radar)")
_CIK_MAP = {cik: (tk, nm) for tk, nm, cik in EDGAR_WATCH}
_RE_CIK = re.compile(r"\((\d{10})\)")
_RE_8K_HEAD = re.compile(r"^\s*8-K\s*-\s*", re.I)
EDGAR_MAX_PUSH = 3           # 单轮上限，防某天集体披露把手机刷爆


def edgar_round(st):
    raw = R.fetch(EDGAR_FEED, CFG, timeout=20, ua=EDGAR_UA)
    if not raw:
        # SEC 偶发 503/限流，不是故障，下一轮再来
        print("  [8-K] 抓取失败，下一轮重试")
        return 0
    items = R.parse_rss(raw, {"name": "SEC EDGAR", "lang": "en", "kind": "rss"})
    seen = set(st.setdefault("edgar_seen", []))

    hits = []
    for it in items:
        title = it.get("title") or ""
        m = _RE_CIK.search(title)
        if not m or m.group(1) not in _CIK_MAP:
            continue
        key = it.get("link") or (title + "|" + str(it.get("pub")))
        if key in seen:
            continue
        hits.append((key, _CIK_MAP[m.group(1)], title, it))

    print("  [8-K] 最新提交 %d 份，命中关注名单 %d 份" % (len(items), len(hits)))

    # 首轮只建基线：EDGAR 的「最新提交」里躺着几十份存量，不能一口气全推
    if not st.get("edgar_ready"):
        for key, _, _, _ in hits:
            if key not in seen:
                st["edgar_seen"].append(key)
        st["edgar_ready"] = True
        print("  [8-K] 首轮建基线，不补发存量")
        return 0

    pushed = 0
    for key, (tk, nm), title, it in hits:
        if pushed >= EDGAR_MAX_PUSH:
            break
        clean = _RE_8K_HEAD.sub("", title).strip()
        when = (it["pub"].astimezone(BJT).strftime("%m-%d %H:%M")
                if it.get("pub") else "")
        body = "\n".join([
            "📄 %s %s 递交 8-K（法定重大事项披露）" % (tk, nm),
            clean,
            "",
            "为什么快：8-K 是公司必须交的原始文件 —— CEO 离职(5.02)、破产(1.03)、"
            "重大协议(1.01) 都写在这里，新闻稿是记者读完它才写的。",
            ("⏰ %s（北京）" % when) if when else "",
            it.get("link") or "",
        ]).strip()
        okk, msg = R.bark_push(CFG, "📄 %s · 8-K 披露" % tk, body,
                               "timeSensitive", "bell", "SEC 8-K",
                               it.get("link") or None)
        print("  [8-K] %s %s -> %s" % (tk, clean[:36],
                                       "成功" if okk else "失败 " + str(msg)[:50]))
        if not okk:
            break                      # 失败不记 seen，下一轮重试
        st["edgar_seen"].append(key)
        seen.add(key)
        pushed += 1

    # 别让列表无限长
    if len(st["edgar_seen"]) > 600:
        st["edgar_seen"] = st["edgar_seen"][-400:]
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
SQUAWK = [
    ("DeItaone", "Walter Bloomberg", "财经"),
    ("TreeNewsFeed", "Tree News", "币圈"),
]
SQUAWK_MAX_PUSH = 2          # 单轮上限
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
    for handle, name, tag in SQUAWK:
        if pushed >= SQUAWK_MAX_PUSH:
            break
        try:
            posts, diag = jina_posts_multi(handle, timeout=18,
                                           targets=JINA_TARGETS[:2])
        except Exception as e:
            print("  [抢发] @%s 异常：%s" % (handle, str(e)[:70]))
            continue
        if not posts:
            print("  [抢发] @%s 没抓到（%s）" % (handle, diag[-110:]))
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

        if st.get("sq_baseline") or last == 0:
            base[handle] = str(ids[-1][0])
            print("  [抢发] @%s 建基线 %s" % (handle, base[handle]))
            continue

        got = 0
        for iid, p in ids:
            if pushed >= SQUAWK_MAX_PUSH:
                break
            if iid <= last:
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
            body = "%s\n\n⚡ %s · %s · %s" % (text, name, tag, when)
            url = "https://x.com/%s/status/%s" % (handle, iid)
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
    was_baseline = not bool(st.get("baseline"))   # 本轮是不是「首轮建基线」
    st["runs"] = int(st.get("runs", 0)) + 1
    print("=" * 56)
    print("  消息雷达 · 云端版  第 %d 轮  %s" % (
        st["runs"], datetime.now(BJT).strftime("%Y-%m-%d %H:%M:%S")))
    print("=" * 56)

    total = 0
    for name, fn in (("日历", cal_round), ("新闻", news_round),
                     ("8-K", edgar_round), ("抢发", squawk_round),
                     ("大V", kol_round), ("特别关注", vip_round)):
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

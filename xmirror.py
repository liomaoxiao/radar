# -*- coding: utf-8 -*-
"""X 前端镜像通道（Nitter 系 / teapawt 系）—— 拿「最新」的唯一免费办法。

## 为什么要这一层

X 对**未登录访客**的时间线只给「热门样本」，不给时间序。这是根因：
熬鹰（@thankUcrypto）和 @DeItaone 的通道日志一直是
「抓到 100 条 / 水位 2130… / 待推 0 条」，看着健康，实际抓到的是几个月前的推。
gql 和 syndication 是同一批数据，怎么降级都没用。

Nitter 类的公开镜像站走的是**自己的 session token**，给的是严格时间序的
服务端渲染 HTML，里面带：推文 ID、精确到分钟的时间、正文、点赞/转推/浏览数。
curl 直接就能读，不用登录、不用 cookie、不用 key。

## 实测（2026-12-09）

teapawt.org 抓到 @DeItaone 11 小时内的推文（Jensen Huang 被起诉那波），
时间戳 title="Dec 8, 2026 · 6:11 PM UTC"，ID 2130364638382432336。

## 结构（标准 Nitter，teapawt 与之同构）

<div class="timeline-item author-XXX" data-username="XXX">
  <a class="tweet-link" href="/XXX/status/2130364413530018130#m"></a>
  <div class="tweet-body">
    <span class="tweet-date"><a href="…#m" title="Dec 8, 2026 · 6:11 PM UTC">12h</a></span>
    <div class="tweet-content media-body" dir="auto">正文</div>
    <div class="tweet-stats">
      <span class="tweet-stat">…icon-comment… 25</span>
      <a … /retweets>…icon-retweet… 24</a>
      <a … /quotes>…icon-quote… 6</a>
      <span>…icon-heart… 286</span>
      <span>…icon-views… 141,202</span>
    </div>
  </div>
</div>
"""

import gzip
import io
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 实例池。2026-12-09 在 GitHub Actions（美国 IP）上实测的结果：
#   · teapawt 系（含 nitter.cf，官方说同站）：20 条，给的是严格时间序，0.4~0.6 秒
#   · 原生 nitter 实例：403 / 429 / Cloudflare challenge / 返回空壳，基本全军覆没
# 所以 teapawt 系排前面，原生实例只当「万一哪天镜像站集体出事」的垫背，
# 代价只是失败那一次多等几秒超时。
INSTANCES = [
    "teapawt.org",
    "nitter.cf",
    "teapawt.net",
    "teapaw.org",
    "nitter.mie.foundation",     # 同一份数据源，备用域名
    "nitter.perennialte.ch",
    "shitter.thepixora.com",
    "nitter.netbub.com",
    "nitter.r4fo.com",
    "nitter.tiekoetter.com",
    "xnologin.com",
]

COOL_SEC = 45 * 60          # 某个域名挂了，45 分钟内不再试它
ACCEPT_MIN = 2              # 一条都没解析出来就当这站不可用

_MON = {m: i + 1 for i, m in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}


def _num(s):
    """'149,307' -> 149307，'1.2K' -> 1200，'3M' -> 3000000"""
    s = (s or "").strip().replace(",", "").replace("\u00a0", "")
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*([KMB])?$", s, re.I)
    if not m:
        return 0
    v = float(m.group(1))
    k = (m.group(2) or "").upper()
    if k == "K":
        v *= 1e3
    elif k == "M":
        v *= 1e6
    elif k == "B":
        v *= 1e9
    return int(v)


def _when(title):
    """'Dec 8, 2026 · 6:11 PM UTC' -> 毫秒时间戳。

    Nitter 各家的 title 格式不完全一样，所以用宽松正则：
    月日年必填，时分和 AM/PM 可选，时区忽略（一律按 UTC 算，
    差几小时不影响水位比较，只影响显示的「刚才」）。
    """
    if not title:
        return 0
    m = re.search(r"([A-Z][a-z]{2})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})"
                  r"(?:\s*[\u00b7\u2022\|-]\s*(\d{1,2}):(\d{2})\s*(AM|PM)?)?",
                  title, re.I)
    if not m:
        return 0
    mon = _MON.get(m.group(1)[:3].title())
    if not mon:
        return 0
    hh = int(m.group(4) or 0)
    mi = int(m.group(5) or 0)
    ap = (m.group(6) or "").upper()
    if ap == "PM" and hh < 12:
        hh += 12
    elif ap == "AM" and hh == 12:
        hh = 0
    try:
        dt = datetime(int(m.group(3)), mon, int(m.group(2)),
                      hh, mi, tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return 0


def _text(chunk):
    m = re.search(r'<div class="tweet-content[^"]*"[^>]*>(.*?)</div>',
                  chunk, re.S)
    if not m:
        return ""
    s = m.group(1)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = (s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
          .replace("&quot;", '"').replace("&#39;", "'").replace("&apos;", "'")
          .replace("&nbsp;", " "))
    s = re.sub(r"<[^>]+>", "", s)          # 上一步可能还原出裸标签
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def _stat(chunk, icon):
    """从 icon-xxx 后面紧邻的位置取数字。Nitter 各版把数字放在 span 后面。"""
    m = re.search(r'icon-%s"[^>]*>\s*</span>\s*([0-9][0-9,\.]*\s*[KMB]?)'
                  % icon, chunk)
    return _num(m.group(1)) if m else 0


def parse(html, handle=""):
    """把一页 Nitter HTML 解析成 posts 列表（字段与 twitter_posts 对齐）。"""
    if not html or "timeline-item" not in html:
        return []
    out, seen = [], set()
    for chunk in html.split('<div class="timeline-item')[1:]:
        chunk = '<div class="timeline-item' + chunk

        m = re.search(r'class="tweet-link"[^>]*href="[^"]*?/status/(\d+)', chunk)
        if not m:
            m = re.search(r'/status/(\d+)', chunk[:600])
        if not m:
            continue
        iid = m.group(1)
        if iid in seen:
            continue

        # 置顶帖不进时间线水位：它可能是几个月前的，混进来会把水位打回过去
        if 'class="pinned"' in chunk[:400] or ">Pinned<" in chunk[:900]:
            continue

        txt = _text(chunk)
        if len(txt) < 2 and "icon-heart" not in chunk:
            continue

        mw = re.search(r'class="tweet-date"><a[^>]*title="([^"]*)"', chunk)
        ts = _when(mw.group(1)) if mw else 0

        seen.add(iid)
        out.append({
            "id": iid,
            "text": txt[:1200],
            "ts": ts,
            "likes": _stat(chunk, "heart"),
            "rts": _stat(chunk, "retweet"),
            "replies": _stat(chunk, "comment"),
            "quotes": _stat(chunk, "quote"),
            "views": _stat(chunk, "views"),
            "author": handle,
            "is_rt": ('class="retweet-header"' in chunk
                      or txt.startswith("RT @")),
        })
    return out


def _get(host, handle, timeout=15, cfg=None):
    """抓一页。SSL 偶发 EOF（实测同一域名这次挂下次好），所以重试一次。

    cfg 与 radar_core 一致：{"proxy": "http://127.0.0.1:7897"} 或 "off"。
    """
    url = "https://%s/%s" % (host, handle.lstrip("@"))
    proxy = ((cfg or {}).get("proxy") or "").strip()
    if proxy and proxy.lower() != "off":
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last = None
    for i in range(2):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "gzip",
            })
            with opener.open(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
                return raw.decode("utf-8", "ignore")
        except Exception as e:
            last = e
            if i == 0:
                time.sleep(0.8)
    raise last


def order(st, host):
    """返回本轮的尝试顺序：上次成功的排第一，冷却中的排最后。"""
    dead = (st or {}).get("xm_dead") or {}
    now = int(time.time())
    ok = (st or {}).get("xm_ok") or ""
    pool = [h for h in INSTANCES]
    head = [ok] if ok in pool else []
    rest = [h for h in pool if h not in head]
    alive = [h for h in rest if dead.get(h, 0) < now]
    cold = [h for h in rest if dead.get(h, 0) >= now]
    return head + alive + cold


def timeline(handle, st=None, timeout=15, tries=4, cfg=None):
    """抓一个账号的最新时间线。返回 (posts, 诊断字符串)。

    posts 按 ID 升序（旧 -> 新），与其它通道一致。
    任何一个实例成功就返回，不做多源合并 —— 合并会把旧数据又混进来，
    正是之前水位卡死的成因。
    """
    st = st if st is not None else {}
    dead = dict(st.get("xm_dead") or {})
    now = int(time.time())
    log, got = [], []
    for host in order(st, handle)[:tries]:
        t0 = time.time()
        try:
            html = _get(host, handle, timeout=timeout, cfg=cfg)
        except Exception as e:
            log.append("%s 失败(%s)" % (host, str(e)[:40]))
            dead[host] = now + COOL_SEC
            continue
        posts = parse(html, handle)
        if len(posts) < ACCEPT_MIN:
            log.append("%s 只解析到 %d 条" % (host, len(posts)))
            dead[host] = now + COOL_SEC
            continue
        dead.pop(host, None)
        st["xm_ok"] = host
        newest = max((p["ts"] for p in posts if p["ts"]), default=0)
        age = (now - newest // 1000) if newest else 0
        log.append("%s %d条 %.1fs 最新%d分钟前"
                   % (host, len(posts), time.time() - t0, age // 60))
        got = posts
        break

    st["xm_dead"] = dead
    if not got:
        return [], "镜像全挂：" + " | ".join(log[:5])

    got.sort(key=lambda p: int(p["id"]))
    return got, " | ".join(log)


if __name__ == "__main__":
    import sys
    h = sys.argv[1] if len(sys.argv) > 1 else "DeItaone"
    saved = {}
    ps, d = timeline(h, saved)
    print("handle=%s 条数=%d" % (h, len(ps)))
    print("诊断:", d)
    for p in ps[-6:]:
        t = (datetime.fromtimestamp(p["ts"] / 1000, timezone.utc)
             .strftime("%m-%d %H:%M") if p["ts"] else "??")
        print("  %s %s 赞%-6d 阅%-8d %s"
              % (p["id"], t, p["likes"], p["views"], p["text"][:70]))

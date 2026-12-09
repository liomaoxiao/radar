# -*- coding: utf-8 -*-
"""
通道体检 2：jina 抓 X 已经拿不到时间线了，SEC 直连被 GitHub IP 段封了（403）。
这一轮专门找替代路：

X 侧候选：FxTwitter / VxTwitter（第三方免费 API）、Nitter 各镜像、RSSHub 公共实例、
          syndication 变体
SEC 侧候选：jina 代理 SEC、GlobeNewswire / BusinessWire / PR Newswire（公司公告第一落点）
"""
import os, sys, time, json, re
import urllib.request, urllib.error

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")
UA_SEC = "MessageRadar/1.0 (liomaoxiao@users.noreply.github.com)"


def hit(name, url, ua=UA, headers=None, timeout=30, show=200):
    h = {"User-Agent": ua, "Accept": "*/*"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            dt = time.time() - t0
            body = raw
            if raw[:2] == b"\x1f\x8b":
                import gzip
                try:
                    body = gzip.decompress(raw)
                except Exception:
                    pass
            snip = re.sub(r"\s+", " ", body.decode("utf-8", "ignore"))[:show]
            print("[OK  ] %-24s %3d %7dB %5.1fs  %s" % (name, r.status, len(raw), dt, snip))
            return True
    except urllib.error.HTTPError as e:
        dt = time.time() - t0
        try:
            snip = re.sub(r"\s+", " ", e.read().decode("utf-8", "ignore"))[:120]
        except Exception:
            snip = ""
        print("[HTTP] %-24s %3d %7s %5.1fs  %s" % (name, e.code, "-", dt, snip))
    except Exception as e:
        print("[ERR ] %-24s --- %7s %5.1fs  %s" % (name, "-", time.time() - t0, str(e)[:110]))
    return False


def sec(t):
    print("\n" + "=" * 72)
    print(t)
    print("=" * 72)


def main():
    print("UTC", time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime()))

    sec("一、X 时间线候选（第三方免费 API —— 最优先验证）")
    for h in ("DeItaone", "thankUcrypto"):
        print("\n-- %s --" % h)
        hit("fxtwitter", "https://api.fxtwitter.com/" + h, headers={"Accept": "application/json"})
        hit("vxtwitter", "https://api.vxtwitter.com/" + h, headers={"Accept": "application/json"})
        hit("jina-on-fx", "https://r.jina.ai/https://api.fxtwitter.com/" + h)
        hit("syndication-retry", "https://syndication.twitter.com/srv/timeline-profile/screen-name/%s?showReplies=false" % h)
        hit("cdn-syndication", "https://cdn.syndication.twimg.com/timeline/profile?screen_name=" + h)
        time.sleep(1)

    sec("二、X 镜像 / Nitter 存活探测")
    for h in ("DeItaone",):
        for nm, u in (
            ("nitter.net", "https://nitter.net/%s/rss" % h),
            ("nitter.tiekoetter", "https://nitter.tiekoetter.com/%s/rss" % h),
            ("nitter.privacydev", "https://nitter.privacydev.net/%s/rss" % h),
            ("lightbrd", "https://lightbrd.com/" + h),
            ("twiiit", "https://twiiit.com/" + h),
            ("rsshub-rssforever", "https://rsshub.rssforever.com/twitter/user/" + h),
            ("rsshub-pseudoyu", "https://rsshub.pseudoyu.com/twitter/user/" + h),
            ("nitter-poast", "https://nitter.poast.org/%s/rss" % h),
        ):
            hit(nm, u)

    sec("三、SEC 绕行")
    hit("jina-sec-browse", "https://r.jina.ai/https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb=&owner=include&count=10&output=atom", timeout=60, show=300)
    hit("jina-sec-data", "https://r.jina.ai/https://data.sec.gov/submissions/CIK0001045810.json", timeout=60, show=300)
    time.sleep(2)

    sec("四、公司公告第一落点（替代 SEC 的可行路）")
    hit("GlobeNewswire", "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies")
    hit("BusinessWire", "https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJeEFw%3D")
    hit("PRNewswire", "https://www.prnewswire.com/rss/news-releases-list.rss")
    hit("SEC-API-free", "https://api.sec-api.io/filings/8-K?token=demo", headers={"Accept": "application/json"})

    print("\n体检 2 结束")


if __name__ == "__main__":
    main()

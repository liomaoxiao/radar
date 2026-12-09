# -*- coding: utf-8 -*-
"""
通道体检：在 GitHub Actions 的真实网络环境里，把 X 抓取和 SEC 的每条备选路
都打一遍，输出「通/不通 + 字节数 + 开头片段」。

为什么要单独跑：这台机器（中国 IP + 代理不通）测不了 x.com 和 sec.gov，
改代码只能盲改。用云端当试验台，一次拿到全部真相，不用猜。
"""
import os, sys, time, json, re

UA_SEC = "MessageRadar/1.0 (liomaoxiao@users.noreply.github.com)"
UA_X = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"

import urllib.request, urllib.error

def hit(name, url, ua=UA, headers=None, timeout=30, method="GET", data=None):
    h = {"User-Agent": ua, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h, method=method, data=data)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            dt = time.time() - t0
            snippet = re.sub(r"\s+", " ", body.decode("utf-8", "ignore"))[:220]
            print("[OK  ] %-18s %3d %6dB %5.1fs  %s" % (name, r.status, len(body), dt, snippet))
            return body
    except urllib.error.HTTPError as e:
        dt = time.time() - t0
        try:
            snippet = re.sub(r"\s+", " ", e.read().decode("utf-8", "ignore"))[:220]
        except Exception:
            snippet = ""
        print("[HTTP] %-18s %3d %6s %5.1fs  %s" % (name, e.code, "-", dt, snippet))
    except Exception as e:
        dt = time.time() - t0
        print("[ERR ] %-18s --- %6s %5.1fs  %s" % (name, "-", dt, str(e)[:120]))
    return None


def section(t):
    print("\n" + "=" * 70)
    print(t)
    print("=" * 70)


def main():
    now = int(time.time())
    print("环境：", sys.version.split()[0], "| UTC now", time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime()))

    section("一、X 时间线：哪条路真能拿到推文")
    for handle in ("DeItaone", "thankUcrypto", "TreeNewsFeed"):
        print("\n-- %s --" % handle)
        hit("syndication", "https://syndication.twitter.com/srv/timeline-profile/screen-name/" + handle,
            headers={"Accept": "text/html,application/xhtml+xml"})
        hit("jina-x", "https://r.jina.ai/https://x.com/" + handle)
        hit("jina-twitter", "https://r.jina.ai/https://twitter.com/" + handle)
        hit("jina-bust", "https://r.jina.ai/https://x.com/%s?t=%d" % (handle, now))
        hit("xcancel", "https://xcancel.com/" + handle)
        hit("nitter-poast", "https://nitter.poast.org/" + handle)
        hit("rsshub", "https://rsshub.app/twitter/user/" + handle)
        time.sleep(1)

    section("二、SEC：8-K 走哪条路")
    ciks = {"NVDA": "0001045810", "TSLA": "0001318605", "COIN": "0001679788"}
    for tk, cik in ciks.items():
        hit("data.sec.gov " + tk, "https://data.sec.gov/submissions/CIK" + cik + ".json",
            ua=UA_SEC, headers={"Accept-Encoding": "gzip, deflate"})
        time.sleep(0.4)
    hit("efts 全文搜索", "https://efts.sec.gov/LATEST/search-index?q=%22Item%205.02%22&forms=8-K",
        ua=UA_SEC, headers={"Accept": "application/json"})
    hit("browse-edgar atom", "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb=&owner=include&count=10&output=atom",
        ua=UA_SEC)
    hit("browse-edgar 首页", "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&count=5",
        ua=UA_SEC)
    hit("sec 公司列表", "https://www.sec.gov/files/company_tickers.json", ua=UA_SEC)

    section("三、现成的新闻源：新增 4 个是否真通")
    for n, u in (
        ("GN-world", "https://news.google.com/rss/headlines/section/topic/WORLD?hl=en-US&gl=US&ceid=US:en"),
        ("GN-biz", "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en"),
        ("GN-tech", "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en"),
        ("BBC-world", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    ):
        hit(n, u)

    print("\n体检结束")


if __name__ == "__main__":
    main()

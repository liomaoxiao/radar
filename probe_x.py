# -*- coding: utf-8 -*-
"""
上线前真跑：用线上真实网络验证，**不推送任何消息**。

  0. 抢发通道专项：DeItaone 为什么「抓到 100 条却最新是去年」
  1. 直连 x.com 的 guest GraphQL
  3. jina 限流探底
  4. SEC 8-K 逐家查
"""
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, ".")
import gh_radar as G

BJT = timezone(timedelta(hours=8))


def fmt_ts(ts):
    if not ts:
        return "?"
    return datetime.fromtimestamp(ts / 1000.0, BJT).strftime("%Y-%m-%d %H:%M")


def part0():
    print("=========== 0. 抢发通道专项（先看这个） ===========")
    for h in ("DeItaone", "TreeNewsFeed"):
        t0 = time.time()
        try:
            posts, diag = G.x_timeline(h, count=40)
        except Exception as e:
            print("  %-14s gql 异常：%s" % (h, str(e)[:110]))
            continue
        print("  %-14s %4.1fs %3d 条 %s" % (h, time.time() - t0, len(posts), diag))
        for p in posts[:3]:
            print("      %s  %s" % (fmt_ts(p.get("ts")),
                                    p["text"][:56].replace("\n", " ")))
        if posts:
            print("      最新=%s  最老=%s" % (fmt_ts(posts[0].get("ts")),
                                             fmt_ts(posts[-1].get("ts"))))

    print("\n  --- v1.1 statuses/user_timeline（严格时间序，还开着就用它）---")
    try:
        tok = G.x_guest()
        for h in ("DeItaone", "TreeNewsFeed"):
            url = ("https://api.twitter.com/1.1/statuses/user_timeline.json"
                   "?screen_name=%s&count=20&tweet_mode=extended"
                   "&exclude_replies=false&include_rts=true" % h)
            try:
                txt = G._http_get(url, G._x_api_headers(tok), timeout=25, retries=1)
                arr = json.loads(txt)
                if isinstance(arr, list):
                    print("  %-14s v1.1 %d 条" % (h, len(arr)))
                    for it in arr[:3]:
                        print("      %s  %s" % (
                            it.get("created_at", "?"),
                            (it.get("full_text") or "")[:56].replace("\n", " ")))
                else:
                    print("  %-14s v1.1 非数组：%s" % (h, str(arr)[:90]))
            except Exception as e:
                print("  %-14s v1.1 失败：%s" % (h, str(e)[:120]))
            time.sleep(1)
    except Exception as e:
        print("  v1.1 整段失败：%s" % str(e)[:120])

    print("\n  --- 阅读代理补最新（熬鹰靠它，看现在还通不通）---")
    for h in ("DeItaone", "thankUcrypto"):
        t0 = time.time()
        try:
            p, d = G.jina_posts_multi(h, timeout=25, targets=G.JINA_TARGETS[:1])
            print("  %-14s %4.1fs %2d 条 | %s" % (h, time.time() - t0, len(p), d[-140:]))
            for x in p[:2]:
                print("      %s  %s" % (fmt_ts(x.get("ts")),
                                        x["text"][:56].replace("\n", " ")))
        except Exception as e:
            print("  %-14s 失败：%s" % (h, str(e)[:120]))


def part_tg():
    """备选通道：Telegram 公开频道预览页（不用登录，Actions 能访问）。
    Tree News 在 TG 上是原生发布，比 X 还早；Walter Bloomberg 看有没有人转。"""
    print("\n\n=========== TG 公开频道（X 拿不到真时间序时的备选） ===========")
    for ch in ("TreeNewsFeed", "walterbloomberg", "WalterBloombergNews",
               "DeItaone", "tree_news"):
        url = "https://t.me/s/%s" % ch
        try:
            html = G._http_get(url, timeout=20, retries=1)
        except Exception as e:
            print("  %-20s 打不开：%s" % (ch, str(e)[:90]))
            continue
        msgs = html.count('class="tgme_widget_message_text')
        times = re.findall(r'datetime="([0-9T:+\-]+)"', html)
        title = ""
        m = re.search(r'<meta property="og:title" content="([^"]*)"', html)
        if m:
            title = m.group(1)[:40]
        print("  %-20s %6dB  消息 %3d 条  最后 %s  [%s]"
              % (ch, len(html), msgs, (times[-1] if times else "-"), title))


def main():
    part0()
    part_tg()

    print("\n=========== 1. 直连 x.com 的 guest GraphQL ===========")
    try:
        tok = G.x_guest()
        print("  guest_token 拿到：%s…" % tok[:10])
    except Exception as e:
        print("  guest_token 失败：%s" % str(e)[:120])
        return

    for h in ("thankUcrypto", "DeItaone", "TreeNewsFeed"):
        t0 = time.time()
        try:
            posts, diag = G.x_timeline(h, count=30)
        except Exception as e:
            print("  %-14s 异常 %s" % (h, str(e)[:110]))
            time.sleep(1)
            continue
        print("  %-14s %4.1fs  %3d 条  %s" % (h, time.time() - t0, len(posts), diag))
        for p in posts[:3]:
            print("      likes=%-6d %s" % (p["likes"], p["text"][:70].replace("\n", " ")))
        time.sleep(1)

    print("\n=========== 3. jina 限流探底（连打 4 次 syndication） ===========")
    for i in range(4):
        t0 = time.time()
        posts, diag = G.syndication_posts("thankUcrypto", timeout=30)
        print("  第 %d 次 %4.1fs %3d 条  %s" % (i + 1, time.time() - t0, len(posts), diag))
        time.sleep(2)

    print("\n=========== 4. SEC 8-K（前 3 家） ===========")
    for tk, nm, cik in G.EDGAR_WATCH[:3]:
        t0 = time.time()
        rows = G._edgar_filings(cik, timeout=45)
        if rows is None:
            print("  %-6s 抓取失败" % tk)
            time.sleep(1)
            continue
        e8 = [r for r in rows if r["form"].upper().startswith("8-K")]
        print("  %-6s %4.1fs  %4d 份 filing / %d 份 8-K" % (
            tk, time.time() - t0, len(rows), len(e8)))
        for r in e8[:2]:
            codes = [c.strip() for c in (r["items"] or "").split(",") if c.strip()]
            desc = "、".join("%s %s" % (c, G.ITEM_DESC.get(c, "")) for c in codes)
            print("         %s  %s" % (r["date"], (desc or "(无 items)")[:50]))
        time.sleep(1)

    print("\n=========== 5. 美股时段行 ===========")
    print("  " + G.R.market_footer())

    # 前面四段都在证明「X 官方/半官方通道只给热门旧数据」，
    # 这一段是解法：公开 Nitter 镜像走的是自己的 session，给严格时间序。
    print("\n=========== 6. X 镜像实例（拿「最新」的唯一免费办法） ===========")
    try:
        import probe_mirror
        probe_mirror.main()
    except Exception as e:
        print("  镜像体检异常：%s" % str(e)[:200])


main()

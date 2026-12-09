# -*- coding: utf-8 -*-
"""
上线前真跑：用线上真实网络验证，**不推送任何消息**。

  1. 直连 x.com 的 guest GraphQL（这是新的主通道）
  2. 三级降级 twitter_posts 的实际结果
  3. jina 到底从第几次开始限流（刚才 171B 的元凶）
  4. SEC 8-K 逐家查
"""
import sys
import time

sys.path.insert(0, ".")
import gh_radar as G


def main():
    print("=========== 1. 直连 x.com 的 guest GraphQL ===========")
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

    print("\n=========== 2. 三级降级 twitter_posts ===========")
    for h in ("thankUcrypto", "DeItaone"):
        t0 = time.time()
        p, d = G.twitter_posts(h, timeout=45)
        print("  %-14s %4.1fs  %d 条 | %s" % (h, time.time() - t0, len(p), d[:260]))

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


main()

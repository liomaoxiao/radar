# -*- coding: utf-8 -*-
"""
上线前真跑一遍：用线上真实网络验证两条新通道，**不推送任何消息**。

  1. syndication 抓真账号（熬鹰 / DeItaone / Tree / zachxbt）
  2. twitter_posts 统一入口（含 markdown 兜底）
  3. SEC 8-K 逐家查（前 4 家）
  4. 美股时段行

这一步过了才算改对。只看断言没有用 —— 断言用的是假数据。
"""
import sys
import time

sys.path.insert(0, ".")
import gh_radar as G


def main():
    print("=========== 1. syndication 抓真账号 ===========")
    total = 0
    for h in ("thankUcrypto", "DeItaone", "TreeNewsFeed", "zachxbt"):
        t0 = time.time()
        try:
            posts, diag = G.syndication_posts(h, timeout=45)
        except Exception as e:
            print("  %-14s 异常 %s" % (h, str(e)[:80]))
            continue
        total += len(posts)
        print("  %-14s %4.1fs  %3d 条  %s" % (h, time.time() - t0, len(posts), diag))
        for p in posts[:2]:
            print("      [id…%s] likes=%-6d %s" % (
                str(p["id"])[-6:], p["likes"],
                p["text"][:72].replace("\n", " ")))
        time.sleep(1)

    print("\n=========== 2. twitter_posts 统一入口 ===========")
    t0 = time.time()
    p, d = G.twitter_posts("thankUcrypto", timeout=45)
    print("  %4.1fs  %d 条 | %s" % (time.time() - t0, len(p), d[:220]))

    print("\n=========== 3. SEC 8-K 逐家查 ===========")
    for tk, nm, cik in G.EDGAR_WATCH[:4]:
        t0 = time.time()
        rows = G._edgar_filings(cik, timeout=45)
        if rows is None:
            print("  %-6s 抓取失败" % tk)
            continue
        e8 = [r for r in rows if r["form"].upper().startswith("8-K")]
        print("  %-6s %4.1fs  共 %4d 份 filing，其中 8-K %d 份" % (
            tk, time.time() - t0, len(rows), len(e8)))
        for r in e8[:2]:
            codes = [c.strip() for c in (r["items"] or "").split(",") if c.strip()]
            desc = "、".join("%s %s" % (c, G.ITEM_DESC.get(c, "")) for c in codes)
            print("         %s  %-40s %s" % (r["date"], (desc or "(无 items)")[:40],
                                             G._edgar_link(cik, r["acc"], r["doc"])[:78]))
        time.sleep(0.6)

    print("\n=========== 4. 美股时段行 ===========")
    print("  " + G.R.market_footer())

    print("\n结论：syndication 合计 %d 条" % total)


main()

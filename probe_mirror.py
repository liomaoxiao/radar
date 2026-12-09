# -*- coding: utf-8 -*-
"""X 镜像实例体检 —— 在 GitHub 那台机器上跑，因为本机在国内连不出去。

逐个试 xmirror.INSTANCES，打印：HTTP 状态、耗时、解析条数、最新一条距今多久。
目的是从一堆 nitter 镜像里挑出「美国 IP 能直连、且给的是最新时间序」的几个。
"""

import sys
import time
import traceback
from datetime import datetime, timezone

import xmirror as X

HANDLES = ["DeItaone", "thankUcrypto"]
tries = 14


def fmt(ts):
    if not ts:
        return "??"
    return datetime.fromtimestamp(ts / 1000, timezone.utc).strftime("%m-%d %H:%M")


def main():
    print("=" * 62)
    print("X 镜像实例体检  共 %d 个实例 / %d 个账号" % (len(X.INSTANCES), len(HANDLES)))
    print("=" * 62)

    now = time.time()
    alive = []
    for host in X.INSTANCES:
        t0 = time.time()
        line = "%-28s" % host
        try:
            html = X._get(host, HANDLES[0], timeout=18)
        except Exception as e:
            print(line + " 挂  %5.1fs  %s" % (time.time() - t0, str(e)[:60]))
            continue
        dt = time.time() - t0
        posts = X.parse(html, HANDLES[0])
        if not posts:
            print(line + " 无内容 %5.1fs  %dB" % (dt, len(html)))
            continue
        newest = max((p["ts"] for p in posts if p["ts"]), default=0)
        age = (now - newest / 1000) / 60 if newest else 99999
        flag = "OK " if age < 180 else "旧 "
        print(line + " %s %5.1fs %2d条 最新%s (%d分钟前) 赞%d"
              % (flag, dt, len(posts), fmt(newest), age, posts[-1]["likes"]))
        if age < 180:
            alive.append((age, host, dt))

    print("-" * 62)
    print("可用（最新 < 3 小时）:", len(alive))
    for age, host, dt in sorted(alive):
        print("   %-28s 最新 %4d 分钟前  延迟 %.1fs" % (host, age, dt))

    if not alive:
        print("一个可用的都没有 —— 镜像全线阵亡，得换付费 API")
        return

    best = sorted(alive)[0][1]
    print("-" * 62)
    print("用 %s 试第二个账号：" % best)
    for h in HANDLES[1:]:
        try:
            html = X._get(best, h, timeout=18)
            posts = X.parse(html, h)
            newest = max((p["ts"] for p in posts if p["ts"]), default=0)
            print("  @%-14s %2d条 最新 %s" % (h, len(posts), fmt(newest)))
            for p in posts[-2:]:
                print("      %s %s" % (fmt(p["ts"]), p["text"][:64]
                                       .replace("\n", " ")))
        except Exception as e:
            print("  @%s 失败：%s" % (h, str(e)[:80]))

    print("=" * 62)
    print("结论写成这样，直接填进 xmirror.INSTANCES 前几位：")
    print(", ".join('"%s"' % h for _a, h, _d in sorted(alive)[:5]))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)

# -*- coding: utf-8 -*-
"""
通道体检 3：
1) X —— syndication 直连 429 是 IP 限流，试试让 jina 的 IP 去打；
   fxtwitter 只有用户信息、没有时间线，得另想办法。
2) SEC —— jina 代理 data.sec.gov 已确认能拿到 159KB 完整 JSON，验证结构能否直接解析。
"""
import time, json, re, gzip
import urllib.request, urllib.error

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")


def get(url, timeout=60, ua=UA):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, raw, time.time() - t0, None
    except urllib.error.HTTPError as e:
        try:
            b = e.read()
        except Exception:
            b = b""
        return e.code, b, time.time() - t0, "http"
    except Exception as e:
        return None, b"", time.time() - t0, str(e)[:100]


def report(name, url, probe=None):
    st, raw, dt, err = get(url)
    if st is None:
        print("[ERR ] %-26s %5.1fs  %s" % (name, dt, err))
        return b""
    body = raw
    if raw[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(raw)
        except Exception:
            pass
    txt = body.decode("utf-8", "ignore")
    print("[%s] %-26s %3d %7dB %5.1fs" % ("OK  " if st == 200 else "HTTP", name, st, len(raw), dt))
    if probe:
        probe(txt)
    else:
        print("       " + re.sub(r"\s+", " ", txt)[:200])
    return body


def sec(t):
    print("\n" + "=" * 74)
    print(t)
    print("=" * 74)


def show_tweets(txt):
    """syndication 页面里找推文痕迹"""
    n = txt.count("full_text") + txt.count("TimelineTweet") + txt.count("tweet")
    print("       长度 %d | 含 __NEXT_DATA__: %s | tweet 痕迹: %d" % (
        len(txt), "__NEXT_DATA__" in txt, n))
    m = re.findall(r'"full_text"\s*:\s*"(.{20,120}?)"', txt)
    if m:
        for s in m[:3]:
            print("       推文> " + s[:110])
    else:
        print("       片段> " + re.sub(r"\s+", " ", txt)[:220])


def show_fx(txt):
    print("       片段> " + re.sub(r"\s+", " ", txt)[:400])


def sec_json_probe(txt):
    """jina 包了 markdown，把 JSON 主体挖出来看结构"""
    i = txt.find('{"cik"')
    if i < 0:
        print("       没找到 JSON 主体；片段> " + re.sub(r"\s+", " ", txt)[:200])
        return
    # 尝试从 i 开始解析
    dec = json.JSONDecoder()
    try:
        obj, end = dec.raw_decode(txt[i:])
    except Exception as e:
        print("       JSON 解析失败: %s | 片段> %s" % (str(e)[:60], txt[i:i+200]))
        return
    print("       解析成功：entity=%s cik=%s" % (obj.get("name"), obj.get("cik")))
    rec = obj.get("filings", {}).get("recent", {})
    forms = rec.get("form", [])
    dates = rec.get("filingDate", [])
    accs = rec.get("accessionNumber", [])
    docs = rec.get("primaryDocument", [])
    print("       filings.recent 共 %d 条；form 字段前 8 个：%s" % (len(forms), forms[:8]))
    print("       最近 3 条：")
    for k in range(min(3, len(forms))):
        print("         %s | %s | %s | %s" % (forms[k], dates[k], accs[k], docs[k] if k < len(docs) else ""))


def main():
    print("UTC", time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime()))

    sec("一、让 jina 的 IP 去打 syndication（绕开 429）")
    for h in ("DeItaone", "thankUcrypto", "TreeNewsFeed"):
        report("jina+syndication " + h,
               "https://r.jina.ai/https://syndication.twitter.com/srv/timeline-profile/screen-name/" + h,
               show_tweets)
        time.sleep(1)

    sec("二、syndication 其他变体（直连）")
    report("synd-withTweets", "https://syndication.twitter.com/srv/timeline-profile/screen-name/DeItaone?withTweets=true&showReplies=false", show_tweets)
    report("tweet-result", "https://cdn.syndication.twimg.com/tweet-result?id=1866000000000000000&lang=en", show_fx)

    sec("三、第三方镜像")
    report("twstalker", "https://twstalker.com/DeItaone", show_tweets)
    report("jina+twstalker", "https://r.jina.ai/https://twstalker.com/DeItaone", show_tweets)
    report("fxtwitter-status", "https://api.fxtwitter.com/thankUcrypto/status/1866000000000000000", show_fx)

    sec("四、SEC 结构验证（jina 代理 data.sec.gov）")
    report("jina+data.sec NVDA", "https://r.jina.ai/https://data.sec.gov/submissions/CIK0001045810.json", sec_json_probe)
    time.sleep(1)
    report("jina+data.sec TSLA", "https://r.jina.ai/https://data.sec.gov/submissions/CIK0001318605.json", sec_json_probe)

    print("\n体检 3 结束")


if __name__ == "__main__":
    main()

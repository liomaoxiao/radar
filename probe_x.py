# -*- coding: utf-8 -*-
"""
通道体检 4 —— 专攻 X。三条路一次打穿：
  A. jina 用 x-respond-with: html 拿 syndication 的原始 HTML（里面有 __NEXT_DATA__）
  B. X 的 guest token 机制（activate.json + GraphQL UserByScreenName / UserTweets）
  C. jina 对热门账号 vs 冷门账号的实际差别（判断是"缓存运气"还是"普遍不行"）
外加：Google News when:1h 作为「抢发」的免费替代。
"""
import time, json, re, gzip
import urllib.request, urllib.error, urllib.parse

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")
BEARER = ("AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D"
          "1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA")


def req(url, headers=None, timeout=45, method="GET", data=None):
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
    if headers:
        h.update(headers)
    r = urllib.request.Request(url, headers=h, method=method, data=data)
    t0 = time.time()
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, raw, time.time() - t0, None, dict(resp.headers)
    except urllib.error.HTTPError as e:
        try:
            b = e.read()
        except Exception:
            b = b""
        return e.code, b, time.time() - t0, "http", dict(e.headers or {})
    except Exception as e:
        return None, b"", time.time() - t0, str(e)[:100], {}


def dec(raw):
    if raw[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(raw)
        except Exception:
            return raw
    return raw


def sec(t):
    print("\n" + "=" * 74)
    print(t)
    print("=" * 74)


def main():
    print("UTC", time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime()))

    # ---------- A ----------
    sec("A. jina 返回原始 HTML（x-respond-with: html）打 syndication")
    for h in ("DeItaone", "zachxbt"):
        url = "https://r.jina.ai/https://syndication.twitter.com/srv/timeline-profile/screen-name/" + h
        st, raw, dt, err, hd = req(url, {"x-respond-with": "html"})
        body = dec(raw).decode("utf-8", "ignore")
        nxt = "__NEXT_DATA__" in body
        ft = len(re.findall(r'"full_text"', body))
        print("[%-4s] %-14s %3s %7dB %5.1fs NEXT_DATA=%s full_text=%d" % (
            "OK" if st == 200 else "HTTP", h, st, len(raw), dt, nxt, ft))
        if ft:
            for m in re.findall(r'"full_text"\s*:\s*"(.{15,110}?)"', body)[:3]:
                print("       推文> " + m[:100])
        else:
            print("       片段> " + re.sub(r"\s+", " ", body)[:170])
        time.sleep(1)

    # ---------- B ----------
    sec("B. guest token 路线")
    st, raw, dt, err, _ = req("https://api.twitter.com/1.1/guest/activate.json",
                              {"Authorization": "Bearer " + BEARER, "Content-Type": "application/json"},
                              method="POST", data=b"")
    print("[%-4s] activate          %3s %6dB %5.1fs  %s" % (
        "OK" if st == 200 else "ERR", st, len(raw), dt, re.sub(r"\s+", " ", raw.decode("utf-8", "ignore"))[:150]))
    guest = None
    if st == 200:
        try:
            guest = json.loads(raw.decode()).get("guest_token")
        except Exception:
            pass

    if guest:
        print("       拿到 guest_token: %s..." % guest[:12])
        QIDS = {
            "UserByScreenName": ["sLVLhk0bGj3MVFEKTdax1w", "1VOOyvKkiI3FMmkeDNxM9A", "qW5u-DAuXpMEG0nnrzvKdA"],
            "UserTweets": ["E3opETHurmVJflFsUBVuUQ", "V7H0Ap3_Hh2FyS75OCDO3Q", "E2UBr5s8TdxB5E9Fzs1bJg"],
        }
        for qname, qids in QIDS.items():
            for qid in qids:
                if qname == "UserByScreenName":
                    vars_ = json.dumps({"screen_name": "DeItaone"}, separators=(",", ":"))
                    feats = "{}"
                else:
                    vars_ = json.dumps({"userId": "2704294333", "count": 20, "includePromotedContent": False,
                                        "withQuickPromoteEligibilityTweetFields": False,
                                        "withVoice": False, "withV2Timeline": True}, separators=(",", ":"))
                    feats = json.dumps({
                        "rpc_timeline_view_enabled": True, "responsive_web_graphql_timeline_navigation_enabled": True,
                        "articles_preview_enabled": True, "longform_notetweets_consumption_enabled": True,
                        "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
                        "view_counts_everywhere_api_enabled": True,
                        "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
                    }, separators=(",", ":"))
                url = ("https://x.com/i/api/graphql/%s/%s?variables=%s&features=%s"
                       % (qid, qname, urllib.parse.quote(vars_), urllib.parse.quote(feats)))
                st, raw, dt, err, _ = req(url, {
                    "Authorization": "Bearer " + BEARER,
                    "x-guest-token": guest,
                    "Accept": "application/json",
                    "Referer": "https://x.com/",
                    "x-twitter-active-user": "yes",
                    "x-twitter-client-language": "en",
                })
                body = dec(raw).decode("utf-8", "ignore")
                ok = st == 200 and '"data"' in body
                print("[%-4s] %-18s %-24s %3s %8dB %5.1fs %s" % (
                    "OK" if ok else "HTTP", qname, qid, st, len(raw), dt,
                    "" if ok else re.sub(r"\s+", " ", body)[:110]))
                if ok:
                    print("       >>> 成功！前 300 字: " + re.sub(r"\s+", " ", body)[:300])
                    break
                time.sleep(0.8)
    else:
        print("       没拿到 guest_token，这条路暂时走不通")

    # ---------- C ----------
    sec("C. jina 抓热门 vs 冷门账号（判断是否只是缓存运气）")
    for h in ("elonmusk", "zachxbt", "lookonchain", "DeItaone", "thankUcrypto"):
        st, raw, dt, err, _ = req("https://r.jina.ai/https://x.com/" + h)
        body = dec(raw).decode("utf-8", "ignore")
        print("  %-14s %3s %7dB %5.1fs  %s" % (h, st, len(raw), dt,
                                               re.sub(r"\s+", " ", body)[:110]))
        time.sleep(0.8)

    # ---------- D ----------
    sec("D. 抢发的免费替代：Google News 最近 1 小时")
    for q in ("when:1h site:bloomberg.com", "when:1h site:reuters.com", "when:1h bitcoin OR crypto"):
        url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q)
               + "&hl=en-US&gl=US&ceid=US:en")
        st, raw, dt, err, _ = req(url)
        body = dec(raw).decode("utf-8", "ignore")
        items = len(re.findall(r"<item>", body))
        print("  %-32s %3s %7dB 条数=%d" % (q, st, len(raw), items))
        for t in re.findall(r"<title>(.*?)</title>", body)[1:3]:
            print("       > " + re.sub(r"<[^>]+>", "", t)[:90])
        time.sleep(1)

    print("\n体检 4 结束")


if __name__ == "__main__":
    main()

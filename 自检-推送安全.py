#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""推送出站安检自检：钓鱼链接 / 伪造推送 / 校验暗号。

零网络调用，全部用 mock 拦截 HTTP，可离线跑。
"""
import sys, os, json, io, contextlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import radar_core as R

OK = 0
FAIL = 0


def ck(cond, msg):
    global OK, FAIL
    if cond:
        OK += 1
        print("  [OK] " + msg)
    else:
        FAIL += 1
        print("  [!!] " + msg)


print("=== 1. 链接白名单 ===")
ck(R.safe_push_url("https://x.com/thankUcrypto/status/123") is not None,
   "x.com 原推链接放行")
ck(R.safe_push_url("https://twitter.com/user/status/1") is not None,
   "twitter.com 放行")
ck(R.safe_push_url("https://www.sec.gov/news/press") is not None,
   "白名单新闻源放行")
ck(R.safe_push_url("https://x.com.evil.com/status/1") is None,
   "x.com.evil.com 伪造域名拦截（关键）")
ck(R.safe_push_url("http://x.com/status/1") is None,
   "http 明文链接拦截")
ck(R.safe_push_url("https://evil.com/claim") is None,
   "陌生域名拦截")
ck(R.safe_push_url("javascript:alert(1)") is None,
   "javascript 协议拦截")
ck(R.safe_push_url("") is None and R.safe_push_url(None) is None,
   "空链接安全返回")

print("=== 2. 正文链接清洗 ===")
t = R.sanitize_push_body("看这里 https://sec.gov/a 和 https://evil.com/钓鱼")
ck("https://sec.gov/a" in t, "正文里白名单链接保留")
ck("evil.com" not in t and "已拦截" in t, "正文里钓鱼链接被拦并留痕")
t2 = R.sanitize_push_body("https://x.com.evil.com/x")
ck("x.com.evil.com" not in t2, "正文里伪造域名被拦")
ck(R.sanitize_push_body(None) == "", "空正文安全返回")

print("=== 3. 发推送走安检 + 暗号 ===")
sent = []


class FakeResp:
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return b'{"code":200,"message":"success"}'


def fake_open(req, timeout=None):
    sent.append(json.loads(req.data.decode("utf-8")))
    return FakeResp()


class FakeOpener:
    def open(self, req, timeout=None):
        return fake_open(req, timeout)


_real_urllib = R.urllib.request.build_opener
R.urllib.request.build_opener = lambda *a, **k: FakeOpener()

cfg = {"bark_key": "TESTKEY123456", "bark_sig": "盾-7K3M"}
ok, why = R.bark_push(cfg, "🦅 熬鹰资本 · 新推", "正文 https://evil.com/fake",
                      "timeSensitive", "bell", "熬鹰资本",
                      "https://evil.com/fake")
ck(ok, "推送发送成功（mock）")
p = sent[-1]
ck("evil.com" not in p["body"], "正文钓鱼链接被拦")
ck("🛡 校验码：盾-7K3M" in p["body"], "正文末尾带校验暗号")
ck("url" not in p, "跳转链接非白名单 → 不带 url")

ok, _ = R.bark_push(cfg, "真推送", "https://x.com/a/status/1",
                    "active", "bell", "消息雷达", "https://x.com/a/status/1")
p = sent[-1]
ck(p.get("url") == "https://x.com/a/status/1", "合法跳转链接保留")
ck("https://x.com/a/status/1" in p["body"], "合法正文链接保留")

# 没配暗号时向后兼容
cfg2 = {"bark_key": "TESTKEY123456"}
R.bark_push(cfg2, "无暗号推送", "内容")
ck("校验码" not in sent[-1]["body"], "未配暗号时不附加（兼容旧配置）")

print("=== 4. 所有推送调用点都过 bark_push ===")
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "gh_radar.py"), encoding="utf-8").read()
ck(src.count("bark_push(") >= 7, "gh_radar.py 所有推送都走 bark_push（%d 处）"
   % src.count("bark_push("))
yml = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        ".github/workflows/radar.yml"), encoding="utf-8").read()
ck("BARK_SIG" in yml, "workflow 传了 BARK_SIG")
ck("radar_core as R" in yml, "断链告警也走 radar_core 安检")

R.urllib.request.build_opener = _real_urllib

print("\n结果：%d/%d 全绿" % (OK, OK + FAIL))
sys.exit(1 if FAIL else 0)

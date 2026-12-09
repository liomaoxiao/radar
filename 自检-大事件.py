# -*- coding: utf-8 -*-
"""
自检：大事件分级与传导（IMPACT_RULES / impact_of / 地板分 / 推送文案）

背景（这条自检要守住的东西）：
  上一版的设计是「地震、空难、大选一律不推」，这是错的。
  2020/3 熔断、2022/2 俄乌开战、2023/3 硅谷银行、2024/8/5 日元套息崩盘，
  起因全都不在币圈内部。把题材砍掉 = 把最大的风险源砍掉。

  正确规则：按「能不能传导到可交易标的」分级，不按题材过滤。
    - 全球级：无视门槛直接推
    - 行业级：抬到刚过线
    - 传导不到任何资产的社会新闻：照样不推

跑法：python 自检-大事件.py
返回码 0 = 全绿
"""
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, ".")
import radar_core as R
import gh_radar as G

OK = FAIL = 0
BAD = []


def ck(name, cond, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  ✓ %s" % name)
    else:
        FAIL += 1
        BAD.append(name + ("  " + str(extra) if extra else ""))
        print("  ✗ %s  %s" % (name, extra))


def sec(t):
    print("\n" + t)


# ============================================================
sec("一、impact_of：该认的必须认出来")
# ============================================================
MUST = [
    # (文本, 期望级别 0/1)
    # --- 他直接举例的：一把手出事 ---
    ("Nvidia CEO Jensen Huang resigns abruptly", 1),
    ("英伟达 CEO 黄仁勋宣布辞职", 1),
    ("Tesla CEO Elon Musk steps down", 1),
    ("OpenAI CEO Sam Altman arrested, board in crisis", 1),
    ("Binance CEO charged in new indictment", 1),
    ("某公司董事长被带走调查", 1),
    ("台积电总裁去世", 1),
    # --- 地震 / 海啸 ---
    ("Magnitude 7.4 earthquake strikes off Japan coast, tsunami warning issued", 1),
    ("Strong earthquake hits Taiwan, chip plants halt production", 1),
    ("四川发生 6.8 级地震，死亡人数升至 300，救援仍在继续", 1),
    # --- 空难 ---
    ("Boeing 737 crashes in Indonesia, dozens killed", 1),
    ("客机坠毁，机上 132 人全部遇难", 1),
    # --- 产能事故 ---
    ("Explosion at Texas refinery halts production", 1),
    ("三星晶圆厂发生火灾，产线停摆", 1),
    # --- 大选 ---
    ("Trump wins US presidential election, markets rally", 0),
    ("Midterm election results: Senate flips", 0),
    ("大选结果落定，执政党获胜", 0),
    # --- 战争 / 政权 ---
    ("Russia declares war on NATO", 0),
    ("Israel launches airstrike on Iran nuclear site", 0),
    ("Military coup underway in West African nation", 0),
    ("该国总统遇刺身亡", 0),
    # --- 系统性金融 ---
    ("Credit Suisse bank run accelerates, systemic risk grows", 0),
    ("Argentina sovereign default confirmed", 0),
    ("A regional bank collapses, regulators seize it", 0),
    # --- 核 / 疫情 ---
    ("Nuclear leak reported at power plant", 0),
    # 公共卫生只给行业级：2022 猴痘、2024  mpox 这类「全球卫生紧急事件」市场几乎没反应，
    # 给全球级会变成狼来了。真要 2020 那种级别，会同时命中「挤兑/系统性」那一档。
    ("WHO declares global health emergency over new outbreak", 1),
]
for t, want in MUST:
    sev, assets, note = R.impact_of(t)
    ck("识别[%s] %s" % ("全球" if want == 0 else "行业", t[:44]),
       sev == want, "得到 %s" % sev)
    ck("带影响面 %s" % t[:30], bool(assets) and bool(note), "assets=%r" % assets)

# ============================================================
sec("二、impact_of：不该认的一条都不能认（不能刷屏）")
# ============================================================
MUST_NOT = [
    # 高频小事件
    "Magnitude 4.2 earthquake recorded near Osaka",
    "Minor 3.1 quake felt in California, no damage",
    # 误伤：财经里的 crash 不是空难
    "Stock market crash wipes $2 trillion",
    "Bitcoin price crash liquidates $1.2B in longs",
    "Crashes to new low after earnings miss",
    # 纯社会新闻，传导不到任何资产
    "Kim Kardashian files for divorce",
    "Godzilla x Kong breaks box office record",
    "Local man wins lottery jackpot",
    "Argentina wins World Cup final in penalty shootout",
    # 原有关键词体系里的新闻，不能被误判成大事件
    "SEC approves spot Bitcoin ETF",
    "Bitcoin whale moves 10,000 BTC to exchange",
    "Ethereum hard fork upgrade goes live",
    "Fed cuts rates by 25 basis points",
    "Binance resumes withdrawals after maintenance",
]
for t in MUST_NOT:
    sev, assets, note = R.impact_of(t)
    ck("不误判 %s" % t[:46], sev is None, "却判成 %s / %s" % (sev, assets))

# ============================================================
sec("三、闸门：地震/空难必须有「够格」的证据")
# ============================================================
ck("小震被闸门挡住", R.impact_of("Magnitude 4.2 earthquake near Osaka")[0] is None)
ck("大震放行", R.impact_of("Magnitude 6.8 earthquake hits Turkey")[0] == 1)
ck("强震(无震级)放行", R.impact_of("Strong earthquake hits Taiwan")[0] == 1)
ck("空难放行", R.impact_of("Airliner crashes near Jakarta")[0] == 1)
ck("股市崩盘不当空难", R.impact_of("Market crash deepens")[0] is None)

# ============================================================
sec("四、端到端：build_events 的地板分与字段")
# ============================================================


def mk_fetched(rows):
    """rows: [(src_id, title)] → build_events 要的 fetched 结构"""
    idx = {s["id"]: s for s in R.SOURCES}
    out = {}
    now = datetime.now(timezone.utc)
    for sid, title in rows:
        s = idx[sid]
        out.setdefault(sid, {"ok": True, "src": s, "items": []})
        out[sid]["items"].append({
            "title": title, "link": "https://example.com/x",
            "pub": now, "summary": "",
        })
    return out


cases = [
    # 一个币圈关键词都没有，纯 CEO 出事 —— 之前必漏，现在必须进来
    ("gn_biz", "Nvidia CEO Jensen Huang resigns abruptly",
     "行业级", "该公司股价"),
    # 纯地震
    ("gn_world", "Magnitude 7.4 earthquake strikes off Japan coast",
     "行业级", "保险"),
    # 纯战争
    ("gn_world", "Russia declares war on NATO",
     "全球级", "黄金"),
    # 纯空难
    ("bbc", "Boeing 737 crashes in Indonesia, dozens killed",
     "行业级", "波音"),
]
for sid, title, want_lv, want_kw in cases:
    evs = G.build_events(mk_fetched([(sid, title)]), seen=set())
    ev = evs[0] if evs else None
    ck("端到端识别 %s" % title[:40], ev is not None)
    if not ev:
        continue
    ck("  级别=%s" % want_lv,
       (ev["sev"] == 0) if want_lv == "全球级" else (ev["sev"] == 1),
       "得到 sev=%s" % ev["sev"])
    ck("  影响面含「%s」" % want_kw, want_kw in (ev["assets"] or ""), ev["assets"])
    floor = G.CFG["push_impact_global"] if ev["sev"] == 0 else G.CFG["push_impact_sector"]
    ck("  分数=%.1f ≥ 地板 %s" % (ev["score"], floor), ev["score"] >= floor)
    ck("  过推送线 %s" % G.CFG["push_min_score"],
       ev["score"] >= G.CFG["push_min_score"])

# ============================================================
sec("五、端到端：不该推的仍然不推")
# ============================================================
QUIET = [
    ("gn_world", "Magnitude 4.2 earthquake recorded near Osaka"),
    ("gn_world", "Kim Kardashian files for divorce"),
    ("gn_biz", "Local bakery wins best croissant award"),
    ("gn_world", "Argentina wins World Cup final in shootout"),
]
for sid, title in QUIET:
    evs = G.build_events(mk_fetched([(sid, title)]), seen=set())
    ev = evs[0] if evs else None
    score = ev["score"] if ev else 0
    ck("安静 %s" % title[:42],
       ev is None or (ev["sev"] is None and score < G.CFG["push_min_score"]),
       "score=%s sev=%s" % (score, ev["sev"] if ev else None))

# ============================================================
sec("六、推送文案必须带「影响谁」")
# ============================================================
sent = []


class _Cap:
    def __init__(self):
        self.calls = []


def fake_push(cfg, title, body, level="active", sound="bell", group="", url=None):
    sent.append({"title": title, "body": body, "level": level, "sound": sound})
    return True, "ok"


real_push = R.bark_push
R.bark_push = fake_push
try:
    st = {"news_seen": [], "baseline": True}
    fetched = mk_fetched([
        ("gn_world", "Russia declares war on NATO"),
        ("gn_biz", "Nvidia CEO Jensen Huang resigns abruptly"),
    ])
    real_fetch = G.fetch_sources
    G.fetch_sources = lambda: fetched
    try:
        G.news_round(st)
    finally:
        G.fetch_sources = real_fetch
finally:
    R.bark_push = real_push

ck("推出来 2 条", len(sent) == 2, "实际 %d" % len(sent))
if sent:
    g = [s for s in sent if "全球级" in s["title"]]
    s1 = [s for s in sent if "行业级" in s["title"]]
    ck("全球级标题带标识", len(g) == 1)
    ck("全球级用 critical+alarm", bool(g) and g[0]["level"] == "critical"
       and g[0]["sound"] == "alarm")
    ck("行业级标题带标识", len(s1) == 1)
    ck("行业级用 timeSensitive", bool(s1) and s1[0]["level"] == "timeSensitive")
    ck("正文含 🎯 影响：", all("🎯 影响：" in s["body"] for s in sent))
    ck("正文含传导说明", all(len(s["body"]) > 60 for s in sent))
    print("\n  ---- 实际推送样例 ----")
    for s in sent:
        print("  【%s】" % s["title"])
        for ln in s["body"].split("\n"):
            print("    " + ln)
        print()

# ============================================================
sec("七、原有体系没被破坏")
# ============================================================
ck("源数量 13", len(R.SOURCES) == 13, len(R.SOURCES))
ck("新增 4 个世界源", all(x in [s["id"] for s in R.SOURCES]
                       for x in ("gn_world", "gn_biz", "gn_tech", "bbc")))
# 关键词表只做了加法（新增 IMPACT_RULES），原有条目一条都不能少。
# 用关键条目回查而不是数字比对 —— 以后加词不会误报失败。
_orig_cats = {c for _, _, _, c in R.KEYWORDS}
for need in ("量子威胁", "黑客攻击", "监管执法", "ETF 审批", "紧缩", "宽松",
             "关税", "地缘冲突", "机构暴雷", "暂停服务", "下架"):
    ck("关键词仍在：%s" % need, need in _orig_cats)
ck("最终分公式未动", R.final_score(10, 60, 1) == 80.0, R.final_score(10, 60, 1))
a = R.analyze("Spot Bitcoin ETF approved by SEC, markets rally")
ck("原分析器正常", a["score_raw"] > 0, a["score_raw"])
ck("紧急标记未被污染", a["urgent"] is False, a["urgent"])

print("\n" + "=" * 60)
print("通过 %d / %d" % (OK, OK + FAIL))
if BAD:
    print("\n失败项：")
    for b in BAD:
        print("  - " + b)
print("=" * 60)
sys.exit(0 if FAIL == 0 else 1)

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kol.py · 大V 推特监控
=====================
为什么单独做这个：新闻 RSS 永远慢一步。真正先动的是「人的嘴」——
  · 项目方自己发「注意风险」  → 顶部信号（RAVE 2026-04-18 就是原型）
  · ZachXBT 点名某个项目       → 直接砸盘
  · CZ / 何一 说一句话         → BNB 和整个市场跟着动
  · ETF 分析师改口            → 资金流预期先变

技术路线（不依赖官方 API，零费用）：
  GET https://x.com/{handle}  → HTML 里带 RSC 流式 payload
  → 解两层编码 → TimelineTweet 结构 → 正文/时间/互动数
  注意：这是非官方通道，X 改版就会失效。失效时本模块明确报错，不假装在跑。

打分设计（这里踩过坑，记下来）：
  账号底分必须「低」，内容信号必须「高」。
  第一版把 S 级底分设成 60，结果 CZ 发一个「👇」就 62 分天天报警。
  现在的分工：
      账号底分 11~31  —— 只代表「这人说话值不值得看一眼」
      内容信号 0~52   —— 真正决定推不推
      扩散加成 0~14   —— 已经传开了，说明市场在反应
      硬事件地板 62   —— 下架/停止提现/脱锚/被黑点名，不看账号大小
      项目方自曝风险 68 —— RAVE 模式，独立硬地板 + 闹钟穿透静音
"""

import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request

# ============================================================
# 一、账号名单
# ============================================================
# tier: S 一发声就有反应 / A 常引爆 / B 补充
# role: 决定「同一句话」怎么加权
#   project  项目方官方 —— 自己喊风险 = 顶部信号，最重的负面
#   onchain  链上侦探/数据 —— 点名 = 举证，砸盘最直接
#   exec     交易所高管 —— 影响平台币与全市场情绪
#   official 交易所/机构官方号
#   analyst  分析师 —— 影响预期不是价格
#   macro    宏观/情绪
#   media    媒体快讯
KOLS = [
    # ---------- S 级：点名即崩 ----------
    {"h": "zachxbt", "name": "ZachXBT", "tier": "S", "role": "onchain",
     "note": "链上侦探。他点名谁，谁就砸 —— 币圈最强的单点利空"},
    {"h": "lookonchain", "name": "Lookonchain", "tier": "S", "role": "onchain",
     "note": "链上数据。巨鲸转交易所、聪明钱异动第一手"},
    {"h": "EmberCN", "name": "余烬", "tier": "S", "role": "onchain",
     "note": "中文链上追踪，巨鲸/项目方钱包动向极快"},
    {"h": "cz_binance", "name": "CZ", "tier": "S", "role": "exec",
     "note": "币安创始人。一句话能带 BNB 和整个市场"},

    # ---------- A 级：常引爆 ----------
    {"h": "binance", "name": "币安官方", "tier": "A", "role": "official",
     "note": "上币/下币/合约/风控公告的第一落点"},
    {"h": "heyibinance", "name": "何一", "tier": "A", "role": "exec",
     "note": "币安联创，中文圈喊话影响力大"},
    {"h": "_RichardTeng", "name": "Richard Teng", "tier": "A", "role": "exec",
     "note": "币安 CEO，监管/合规口径"},
    {"h": "justinsuntron", "name": "孙宇晨", "tier": "A", "role": "project",
     "note": "TRX 生态实际控制人，喊单与砸盘都很猛"},
    {"h": "WuBlockchain", "name": "吴说区块链", "tier": "A", "role": "media",
     "note": "中文快讯，比英文媒体早，常拿一手"},
    {"h": "cobie", "name": "Cobie", "tier": "A", "role": "analyst",
     "note": "英文圈意见领袖，嘲讽即定调"},
    {"h": "AndrewRKang", "name": "Andrew Kang", "tier": "A", "role": "analyst",
     "note": "Mechanism Capital，公开做空/做多带动跟风盘"},
    {"h": "GCRClassic", "name": "GCR", "tier": "A", "role": "analyst",
     "note": "传奇交易员，一发言全网解读"},
    {"h": "balchunas", "name": "Eric Balchunas", "tier": "A", "role": "analyst",
     "note": "彭博 ETF 分析师，ETF 审批预期风向标"},
    {"h": "JSeyff", "name": "James Seyffart", "tier": "A", "role": "analyst",
     "note": "彭博 ETF 分析师，同上"},

    # ---------- B 级：补充 ----------
    {"h": "VitalikButerin", "name": "Vitalik", "tier": "B", "role": "project",
     "note": "以太坊创始人，技术路线/抛售传闻都影响 ETH"},
    {"h": "saylor", "name": "Michael Saylor", "tier": "B", "role": "exec",
     "note": "Strategy 主席，比特币叙事主要推动者"},
    {"h": "whale_alert", "name": "Whale Alert", "tier": "B", "role": "onchain",
     "note": "巨鲸转账机器人，噪声多但异动时有用"},
    {"h": "BitcoinMagazine", "name": "Bitcoin Magazine", "tier": "B", "role": "media",
     "note": "比特币生态媒体"},
]

# 账号底分：只代表「这人说话值不值得看一眼」，不足以单独触发推送
TIER_BASE = {"S": 26, "A": 18, "B": 11}

# role 修正：同一条内容，谁说的分量不同
ROLE_ADJ = {
    "project": 5,    # 项目方自己开口，信息量最大
    "onchain": 5,    # 链上举证，最难反驳
    "exec": 3,
    "official": 3,
    "analyst": 0,
    "macro": 0,
    "media": -3,     # 媒体是转述，不是原创判断
}

# ============================================================
# 二、内容信号
# ============================================================
# (正则, 加权, 方向, 归类)
# 方向：-1 利空 / +1 利好 / 0 中性但提高紧急度
SIGNALS = [
    # ---------- 直接崩盘类（最重）----------
    (r"\b(hack(ed|ing)?|exploit(ed)?|breach(ed)?|compromis(ed|e))\b", 22, -1, "被攻击"),
    (r"\b(drained|stolen|rug(pull|ged)?|exit scam|insolvent|bankrupt)\b", 22, -1, "资金损失"),
    (r"被黑|被盗|跑路|归零|卷款|暴雷", 22, -1, "被黑跑路"),
    (r"\b(halt(ed|ing)?|suspend(ed|ing)?|freeze|frozen|paused)\b.{0,30}"
     r"\b(withdraw|deposit|trading|redemption)", 22, -1, "停止提现"),
    (r"暂停(提现|充值|交易)|无法提现|冻结(资产|账户)", 22, -1, "停止提现"),
    (r"\b(depeg|de-peg|bank ?run)\b|脱锚|挤兑", 22, -1, "脱锚挤兑"),

    # ---------- 举证 / 操纵 ----------
    (r"\b(manipulat|wash trad|pump and dump|insider|front-?run)\w*", 18, -1, "操纵市场"),
    (r"操纵|老鼠仓|内幕|对倒|拉高出货", 18, -1, "操纵市场"),
    (r"\b(control(s|led)?|own(s|ed)?|held by|hold(s)?)\b.{0,30}\b\d{1,3}(\.\d+)?\s?%", 18, -1, "控盘比例"),
    # 中文：控制着 X 90% 以上 / 掌握 95% / 占比 92%
    (r"(控制|掌握|持有|占据|占比|集中).{0,20}\d{1,3}(\.\d+)?\s*%", 18, -1, "控盘比例"),
    (r"控盘|持仓集中|单一实体|内部人士|insider control", 18, -1, "控盘比例"),

    # ---------- 官方风险提示（项目方说 = 顶部）----------
    (r"\b(risk|warning|caution|careful|be aware|volatil)\w*", 8, -1, "风险提示"),
    (r"注意风险|谨慎|风险加剧|波动加剧|小心", 8, -1, "风险提示"),

    # ---------- 监管 / 执法 ----------
    (r"\b(SEC|DOJ|CFTC|FBI|OFAC|Treasury|indict(ed|ment)?|"
     r"charged?|arrest(ed)?|lawsuit|subpoena|seized?)\b", 15, -1, "监管执法"),
    (r"起诉|被捕|查封|立案|制裁|执法", 15, -1, "监管执法"),
    (r"\b(delist(ed|ing)?|下架)\b", 20, -1, "下架"),
    (r"\b(list(ed|ing)?|上线|上架)\b.{0,20}\b(perpetual|futures|spot|合约)\b", 12, +1, "上币"),
    (r"\b(ETF)\b.{0,40}\b(approv|reject|delay|deny|filing)\w*", 14, 0, "ETF 进展"),
    (r"\b(ban(ned|ning)?|prohibit(ed)?)\b|禁令|禁止", 16, -1, "禁令"),

    # ---------- 供给变化 ----------
    (r"\b(unlock(ed|ing)?|vesting|cliff)\b|解锁|归属", 12, -1, "代币解锁"),
    (r"\b(mint(ed|ing)?|增发|印钞)\b", 8, 0, "增发"),
    (r"\b(burn(ed|ing)?|销毁)\b", 8, +1, "销毁"),

    # ---------- 巨鲸动作 ----------
    (r"\b(whale|moved?|transfer(red)?|deposit(ed)?)\b.{0,40}"
     r"\b(exchange|binance|okx|coinbase|bybit)\b", 10, -1, "巨鲸转入交易所"),
    (r"巨鲸|大户.{0,10}(转入|转出|抛售|加仓)", 10, -1, "巨鲸动作"),
    (r"\b(accumulat|bought|purchas)\w*", 7, +1, "买入"),
    (r"\b(sold|selling|dump(ed|ing)?)\b|抛售|清仓", 11, -1, "卖出"),

    # ---------- 宏观 ----------
    (r"\b(rate (hike|cut)|hawkish|dovish|recession)\b|加息|降息|衰退", 13, 0, "宏观"),
    (r"\b(quantum|post-quantum)\b|量子", 13, -1, "量子威胁"),
]

# 方向反转：同一句里的否定/澄清，把方向掰回来
REVERSALS = [
    (r"\b(no|not|isn't|wasn't|without)\b.{0,25}"
     r"\b(immediate|imminent|credible|evidence of|sign of)\b", +10, "无即时威胁"),
    (r"\b(false|fake|fabricat|misleading|inaccurate)\b|假的|不实|造谣", +10, "辟谣"),
    (r"\b(safe|secure|fine|unaffected|no impact)\b|安全|未受影响", +8, "安全表态"),
    (r"\b(pleased|glad|happy|proud|good news|helped|assist)\b", +9, "正面语气"),
    (r"\b(buy|long|bullish|accumulate)\b.{0,20}\b(dip|now)\b", -6, "抄底喊单"),
    # 量子「防御成功」不是威胁 —— 不加这条，CZ 转发「量子安全交易成功」会被判成利空
    (r"quantum[- ]?(proof|safe|resistant|secure)|post-quantum|"
     r"抗量子|后量子.{0,15}(安全|成功|完成|实现|落地)", +26, "量子防御进展"),
]

# 「硬事件」：不管谁说的、账号多大，都要推
HARD_EVENTS = {"停止提现", "脱锚挤兑", "下架", "被黑跑路", "资金损失", "控盘比例"}
HARD_FLOOR = 62
# 项目方自己发风险提示 —— RAVE 模式，独立硬地板
PROJECT_RISK_FLOOR = 68

# ============================================================
# 三、币种识别
# ============================================================
CASHTAG_RE = re.compile(r"\$([A-Za-z][A-Za-z0-9]{1,9})\b")
BARE_TICKER_RE = re.compile(r"(?<![A-Za-z0-9$])([A-Z]{2,6})(?![A-Za-z0-9])")

# 只认「真实存在的币」，否则 "BREAKING"、"THREAD" 全被当 ticker
TOP_COINS = set("""
BTC ETH SOL BNB XRP ADA DOGE TRX AVAX LINK DOT MATIC POL TON SHIB LTC BCH
UNI ATOM XLM ETC FIL APT ARB OP SUI SEI TIA INJ NEAR ICP HBAR VET ALGO
AAVE MKR SNX CRV COMP LDO RPL ENS GRT SAND MANA AXS GALA IMX FLOW THETA
FTM RNDR RENDER FET AGIX OCEAN TAO WLD JUP PYTH JTO STRK BLUR DYDX GMX
PEPE WIF BONK FLOKI SHIB MEME ORDI SATS RATS 1000SATS
USDT USDC BUSD DAI TUSD FDUSD USDE PYUSD RLUSD
WBTC WETH STETH RETH CBETH
HYPE ENA ONDO EIGEN ZK ZRO LINEA SCROLL BLAST MANTLE
XMR ZEC DASH EOS NEO IOTA QNT KAS RUNE FTM
CAKE BAKE SUSHI YFI BAL 1INCH
LUNA LUNC USTC FTT
GALA APENFT
""".split())

# 稳定币单独标一下：提到稳定币增发/脱锚意义不同
STABLES = {"USDT", "USDC", "BUSD", "DAI", "TUSD", "FDUSD", "USDE", "PYUSD", "RLUSD"}


# 英文常用大写词：不是币，别当 ticker（白名单之外的兜底过滤）
NOT_TICKER = set("""
THE AND FOR YOU ARE NOT BUT ALL CAN HAS WAS ITS OWN OUT NEW NOW GET GOT
SEE USE WAY DAY TOO SAY WHY HOW WHO WHAT WHEN WHERE THIS THAT WITH FROM
HAVE BEEN WILL WOULD COULD SHOULD ABOUT AFTER BEFORE BEING THERE THEIR
THESE THOSE THEN THAN INTO OVER JUST ONLY ALSO MORE MOST SOME SUCH VERY
WELL BACK EVEN STILL MUCH MANY NEED WANT MAKE MADE TAKE TAKEN GIVE GIVEN
BREAKING UPDATE THREAD READ MORE HERE SOON NEXT LAST FIRST TODAY WEEK
CEO CTO CFO COO IPO ETF NFT DEX CEX API USD FIAT TVL MCAP FDV APR APY
SEC DOJ CFTC FBI NSA USA UK EU AM PM UTC GMT EST PST
LOL OMG WTF IMO IMHO TBH DYOR NFA FUD ATH ATL
HACKED STOLEN FROZEN PAUSED DELIST DELISTED
HUGE MASSIVE BIG GOOD BAD REAL FAKE TRUE FALSE FULL FREE HIGH LOW
PLEASE THANKS SORRY HELLO YES NOBODY NOTHING EVERYTHING SOMEONE
BEFORE DURING WHILE SINCE UNTIL AGAIN ALWAYS NEVER OFTEN SOMETIMES
NYU MIT IBM NASA CIA FBI FED G7 G20 GOOGLE APPLE AMAZON META TESLA
NVIDIA OPENAI ANTHROPIC HARVARD YALE STANFORD OXFORD CAMBRIDGE
GDP CPI PPI PCE KYC AML DEFI DAO NFT DEX CEX L2 L1
""".split())


def cashtags(text):
    """
    提取正文里被点名的币种。
    白名单里的（BTC/ETH/...）权重满分；白名单外的全大写 3-6 字母也给认，
    但只算半分 —— 因为 RAVE、BOME 这类小币永远列不全，不能因为不在名单里就漏掉。
    """
    strong, weak = set(), set()
    for m in CASHTAG_RE.finditer(text or ""):
        w = m.group(1).upper()
        if len(w) < 2:
            continue
        (strong if w in TOP_COINS else weak).add(w)
    for m in BARE_TICKER_RE.finditer(text or ""):
        w = m.group(1).upper()
        if w in TOP_COINS:
            strong.add(w)
        elif (3 <= len(w) <= 6 and w not in NOT_TICKER
              and not w.endswith("S")):
            # 全大写、不在英文黑名单、不是复数形式
            weak.add(w)
    weak -= strong
    return sorted(strong), sorted(weak)


# ============================================================
# 四、抓取
# ============================================================
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

_DEC = json.JSONDecoder()
_OPENER = None
_PROXY_DESC = "直连"


def set_proxy(proxy_url):
    """由主程序注入代理设置（None/空 = 直连）"""
    global _OPENER, _PROXY_DESC
    if proxy_url:
        _OPENER = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
        _PROXY_DESC = proxy_url
    else:
        _OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        _PROXY_DESC = "直连"


def proxy_desc():
    return _PROXY_DESC


def _get_opener():
    global _OPENER
    if _OPENER is None:
        _OPENER = urllib.request.build_opener()
    return _OPENER


class FetchError(Exception):
    pass


def fetch_profile_html(handle, timeout=25, retries=2):
    """抓 x.com 用户主页 HTML。失败抛 FetchError，不静默返回空。"""
    url = "https://x.com/" + handle
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
                "Cache-Control": "no-cache",
            })
            with _get_opener().open(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            last = "HTTP %s" % e.code
            if e.code in (401, 403, 404):
                break
        except Exception as e:
            last = str(e)[:80]
        if i < retries:
            time.sleep(1.5 + random.random())
    raise FetchError(last or "unknown")


def _decode_rsc_strings(html):
    """从 RSC payload 里把所有 `value:"..."` 解出来（数据被双层编码过）"""
    out = []
    for m in re.finditer(r'value:"', html):
        try:
            s, _ = _DEC.raw_decode(html[m.end() - 1:])
        except Exception:
            continue
        if "TimelineTweet" in s or "user_result_by_screen_name" in s:
            out.append(s)
    out.sort(key=len, reverse=True)
    return out


def parse_tweets(html):
    """从主页 HTML 里解出推文列表（按时间倒序）"""
    blobs = _decode_rsc_strings(html)
    if not blobs:
        return []

    raw = []
    for b in blobs:
        try:
            d = json.loads(b)
        except Exception:
            continue

        found = []

        def walk(o):
            if isinstance(o, dict):
                if o.get("__typename") == "Tweet" and ("details" in o or "legacy" in o):
                    found.append(o)
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(d)
        if found:
            raw = found
            break

    posts, seen = [], set()
    for t in raw:
        tid = t.get("rest_id")
        if not tid or tid in seen:
            continue
        seen.add(tid)
        det = t.get("details") or {}
        cnt = t.get("counts") or {}
        lg = t.get("legacy") or {}
        u = ((t.get("core") or {}).get("user_results") or {}).get("result") or {}

        text = det.get("full_text") or lg.get("full_text") or ""
        ts = int(det.get("created_at_ms") or 0)
        if not ts:
            ca = lg.get("created_at") or ""
            try:
                from email.utils import parsedate_to_datetime
                ts = int(parsedate_to_datetime(ca).timestamp() * 1000)
            except Exception:
                ts = 0

        posts.append({
            "id": tid,
            "text": text,
            "ts": ts,
            "likes": int(cnt.get("favorite_count") or lg.get("favorite_count") or 0),
            "rts": int(cnt.get("retweet_count") or lg.get("retweet_count") or 0),
            "replies": int(cnt.get("reply_count") or lg.get("reply_count") or 0),
            "quotes": int(cnt.get("quote_count") or lg.get("quote_count") or 0),
            "author": (u.get("core") or {}).get("screen_name") or "",
            "author_name": (u.get("core") or {}).get("name") or "",
            "followers": int((u.get("relationship_counts") or {}).get("followers") or 0),
            "is_reply": bool(lg.get("in_reply_to_status_id_str")),
            "is_rt": bool(lg.get("retweeted_status_result")),
        })

    posts.sort(key=lambda x: x["ts"], reverse=True)
    return posts


# ============================================================
# 五、打分
# ============================================================
def analyze_post(text, kol, likes=0, is_rt=False, is_reply=False, age_sec=None):
    """
    返回 dict：score / dir / dir_class / hits / coins / reasons / hard

    分数构成（上限 100）：
      账号底分 11~31  +  内容信号 0~52  +  点名币种 0~8  +  扩散 0~14
    地板：
      硬事件（下架/停提/脱锚/被黑/控盘）  → 至少 62
      项目方自己发风险提示（RAVE 模式）  → 至少 68，且用闹钟声
    """
    text = text or ""
    tier = kol.get("tier", "B")
    role = kol.get("role", "media")

    base = TIER_BASE.get(tier, 11) + ROLE_ADJ.get(role, 0)

    hits, sig_sum, dirs = [], 0, 0
    for pat, w, d, cat in SIGNALS:
        if re.search(pat, text, re.I):
            hits.append({"cat": cat, "w": w, "dir": d})
            sig_sum += w
            dirs += d * w

    cats = set(h["cat"] for h in hits)
    reasons = []

    # ---- 项目方自己喊风险：顶部信号，单独放大 ----
    project_risk = (role == "project" and "风险提示" in cats)
    if project_risk:
        sig_sum += 16
        reasons.append("项目方自己发风险提示（顶部信号）")

    # ---- 控盘比例：ZachXBT 那种举证，最难反驳 ----
    if "控盘比例" in cats:
        sig_sum += 10
        reasons.append("点名控盘比例")

    sig_sum = min(sig_sum, 52)

    # ---- 点名币种 ----
    strong, weak = cashtags(text)
    coins = strong + weak
    coin_bonus = min(len(strong) * 4 + len(weak) * 2, 8)
    if coins:
        reasons.append("点名 " + "/".join(coins[:4]))

    # ---- 扩散加成（只算 2 小时内的新推，老推点赞是历史积累）----
    spread = 0
    if age_sec is None or age_sec <= 7200:
        if likes >= 5000:
            spread = 14
        elif likes >= 1000:
            spread = 9
        elif likes >= 300:
            spread = 5
    if spread:
        reasons.append("已扩散 %s 赞" % fmt_num(likes))

    score = base + sig_sum + coin_bonus + spread

    # ---- 方向反转 / 辟谣 ----
    for pat, adj, note in REVERSALS:
        if re.search(pat, text, re.I):
            dirs += adj
            reasons.append(note)

    # ---- 地板 ----
    hard = bool(cats & HARD_EVENTS)
    # 「操纵市场」单独看：必须同时点名了具体币，否则只是泛泛讨论
    if "操纵市场" in cats and coins:
        hard = True
    if hard:
        score = max(score, HARD_FLOOR)
        reasons.append("硬事件")
    if project_risk:
        score = max(score, PROJECT_RISK_FLOOR)

    # ---- 打折 ----
    if is_rt:
        score *= 0.65
        reasons.append("转推")
    if is_reply:
        score *= 0.78
        reasons.append("回复")

    score = max(0.0, min(100.0, score))

    # ---- 方向 ----
    if abs(dirs) < 10:
        dlabel, dclass = "中性", "neutral"
    elif dirs < 0:
        dlabel, dclass = "偏空", "bear"
    else:
        dlabel, dclass = "偏多", "bull"

    return {
        "score": round(score, 1),
        "dir": dlabel,
        "dir_class": dclass,
        "dir_raw": dirs,
        "hits": hits,
        "coins": coins,
        "reasons": reasons,
        "hard": hard,
        "project_risk": project_risk,
    }


def fmt_num(n):
    n = int(n or 0)
    if n >= 10000:
        return "%.1f万" % (n / 10000.0)
    if n >= 1000:
        return "%.1fk" % (n / 1000.0)
    return str(n)


def push_plan(score, project_risk=False, min_score=60):
    """决定推送等级。返回 (要不要推, level, sound)"""
    if project_risk:
        return True, "critical", "alarm"
    if score >= 74:
        return True, "critical", "alarm"
    if score >= min_score:
        return True, "timeSensitive", "bell"
    return False, "active", "bell"


def tweet_url(handle, tid):
    return "https://x.com/%s/status/%s" % (handle, tid)


def clean_text(t, limit=220):
    t = re.sub(r"https?://t\.co/\S+", "", t or "")
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        t = t[:limit] + "…"
    return t


def kol_by_handle(h):
    for k in KOLS:
        if k["h"].lower() == (h or "").lower():
            return k
    return None


if __name__ == "__main__":
    # 命令行自测：KOL_PROXY=http://127.0.0.1:7897 python kol.py zachxbt
    handles = sys.argv[1:] or ["zachxbt"]
    set_proxy(os.environ.get("KOL_PROXY") or None)
    for h in handles:
        k = kol_by_handle(h) or {"h": h, "name": h, "tier": "B", "role": "media"}
        try:
            html = fetch_profile_html(h)
            posts = parse_tweets(html)
            print("== %s  %dB  %d 条" % (h, len(html), len(posts)))
            for p in posts[:5]:
                age = time.time() - p["ts"] / 1000.0 if p["ts"] else None
                a = analyze_post(p["text"], k, p["likes"], p["is_rt"],
                                 p["is_reply"], age)
                mark = "推" if push_plan(a["score"], a["project_risk"])[0] else "  "
                print("  %s %5.1f %-4s | %s" % (
                    mark, a["score"], a["dir"],
                    clean_text(p["text"], 62)))
                if a["reasons"]:
                    print("        └ " + " · ".join(a["reasons"]))
        except Exception as e:
            print("== %s  FAIL: %s" % (h, e))
        time.sleep(1.5)

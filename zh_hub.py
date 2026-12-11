# -*- coding: utf-8 -*-
"""
中文侧：金十快讯 + 中英对照翻译 + 「中文圈跟没跟进」的窗口度量

三件事，其实是一个理由。

你在中文圈，手里却有一条英文秒级通道（DeItaone / FirstSquawk / Tree News）。
你能赚的信息差不是「比高盛快」（比不过，他们有专线），
而是「比中文社群快」—— 快 10 分钟，就是你唯一的立足点。

问题是：快多少？凭感觉是不行的。
所以每一条英文快讯推给你的时候，都跟着一个数：

    🇨🇳 中文圈还没动 · 窗口 +6 分钟      ← 还有没人看到，值得动手
    🇨🇳 金十 4 分钟前已有 · 窗口关闭     ← 人人都知道了，别接最后一棒

这个数不预测行情。它只回答一件事：**现在还有没有人不知道。**

金十为什么当这把尺子：
  它是中文财经快讯里最快的一档（实测新快讯 1 分钟内就上页）。
  「中文圈已经知道了」的下限就是它 —— 金十都没写的，中文社群八成也没看到。
  所以它既是我们的中文快讯源，也是测量窗口的标尺。

翻译为什么用 Google 那个免费的 gtx 端点：
  GitHub 的机器在美国，直连 translate.googleapis.com 是通的，不要 key、不要额度。
  翻不出来就只给英文 —— 翻译是为了好读，绝不能因为它挂掉就不推消息。
"""

import json
import re
import time
import urllib.parse
import urllib.request

import radar_core as R

# ============================================================
# 一、金十快讯
# ============================================================
# 这是金十网页版自己在用的接口（网页 F12 就能看到），
# 公开、免 key、返回结构化 JSON，比解析 HTML 稳得多。
#
# 两个坑，都踩过：
# ① 它解析到的是阿里云国内节点 —— 必须**直连**，走代理反而连不上（返回 000）
# ② max_time 里带空格，不 URL 编码会直接抛「control characters」
JIN10_API = "https://flash-api.jin10.com/get_flash_list"
JIN10_HDRS = {
    "x-app-id": "bVBF4FyRTn5NJF5n",
    "x-version": "1.0.0",
    "Referer": "https://www.jin10.com/",
    "Origin": "https://www.jin10.com",
    "Accept": "*/*",
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
}


def _jin10_page(max_time="", timeout=15):
    url = "%s?max_time=%s&channel=-8200&vip=1" % (
        JIN10_API, urllib.parse.quote(max_time or ""))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers=JIN10_HDRS)
    with opener.open(req, timeout=timeout) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            import gzip
            import io as _io
            raw = gzip.GzipFile(fileobj=_io.BytesIO(raw)).read()
        d = json.loads(raw.decode("utf-8", "ignore"))
    if isinstance(d, dict) and d.get("status") not in (200, "200", None):
        raise RuntimeError("金十返回 status=%s" % d.get("status"))
    return (d.get("data") if isinstance(d, dict) else d) or []


def jin10_posts(pages=3, timeout=15):
    """抓金十快讯，默认 3 页（约 1 小时、60 条上下）。

    返回 [{id, ts, text, important}]，按时间**从新到旧**。
    抓失败抛异常，由调用方决定是跳过还是降级 —— 不能让一条附属通道
    把整轮雷达拖死。
    """
    out, seen, mt = [], set(), ""
    for i in range(max(1, pages)):
        try:
            page = _jin10_page(mt, timeout=timeout)
        except Exception:
            if out:
                break                      # 后面几页挂了，前面拿到的还能用
            raise
        if not page:
            break
        for x in page:
            iid = str(x.get("id") or "")
            if not iid or iid in seen:
                continue
            seen.add(iid)
            data = x.get("data") or {}
            txt = (data.get("content") or data.get("title") or "").strip()
            if not txt:
                continue
            ts = 0
            try:
                ts = int(time.mktime(time.strptime(x.get("time", "")[:19],
                                                   "%Y-%m-%d %H:%M:%S")))
            except Exception:
                ts = 0
            out.append({"id": iid, "ts": ts, "text": txt,
                        "important": int(x.get("important") or 0)})
        mt = page[-1].get("time") or ""
        if not mt:
            break
        time.sleep(0.4)                    # 同一台机器连打会被限速
    out.sort(key=lambda x: x["ts"], reverse=True)
    return out


_J10_CACHE = {"at": 0.0, "items": [], "err": ""}


def jin10_cached(max_age=300, pages=3):
    """单轮内共用一次的抓取结果。

    一轮里有两处要用金十：金十自己那一环，和抢发通道算窗口。
    每处都抓一次就是 6 个请求、多花 4 秒，没必要 —— 同一轮里那份数据
    本来就是同一份。GitHub Actions 每轮是新进程，缓存天然跟着轮次走。
    抓失败返回空列表，绝不抛异常：金十是附属通道，挂了不能拖死整轮。
    """
    now = time.time()
    if now - _J10_CACHE["at"] < max_age:
        return _J10_CACHE["items"]
    try:
        items = jin10_posts(pages=pages)
        _J10_CACHE.update(at=now, items=items, err="")
    except Exception as e:
        _J10_CACHE.update(at=now, items=[], err="%s: %s" % (type(e).__name__,
                                                            str(e)[:70]))
    return _J10_CACHE["items"]


def jin10_error():
    return _J10_CACHE.get("err") or ""


# ============================================================
# 二、中英锚点：拿来判断「金十有没有写同一件事」
# ============================================================
# 金十写中文，快讯是英文，直接字符串比对是不可能的。
# 办法是把英文里的实体先映射成中文词，再去中文里找。
#
# 权重分两档：
#   3 = 强锚点（公司、币种、国家、人物）—— 一条快讯里出现就已经很特指
#   1 = 弱锚点（美联储、关税、破产这种）—— 金十天天都在提，单独出现不算数
# 判定要 score >= 3，等于「至少一个强锚点」，或「三个弱锚点同时撞上」。
# 权重三档，是为了让「撞词」和「真的同一件事」分开：
#   3 = 强锚点：具体公司、币种、国家、人物。单独出现就已经很特指
#   2 = 中锚点：政策与事件类（美联储、加息、关税、破产）。金十天天在提，
#       需要跟别的东西一起撞上才算数
# 判定要 score >= 5，等价于：
#   「一个强锚 + 一个数字/中锚」（英伟达 + 9%）✓
#   「三个中锚」（美联储 + 加息 + 25bp）✓
#   而「只提到英伟达」这种 ✗ —— 实测过：甲骨文的财报稿里也写「英伟达股价…」，
#   单靠一个公司名会把两条不相干的新闻判成同一件。
ENTITY_ZH = [
    (r"bitcoin|\bbtc\b", 3, ["比特币", "BTC"]),
    (r"ethereum|\beth\b", 3, ["以太坊", "ETH"]),
    (r"solana|\bsol\b", 3, ["索拉纳", "SOL"]),
    (r"ripple|\bxrp\b", 3, ["瑞波", "XRP"]),
    (r"dogecoin|\bdoge\b", 3, ["狗狗币", "DOGE"]),
    (r"nvidia|jensen huang", 3, ["英伟达", "黄仁勋", "NVIDIA"]),
    (r"tesla", 3, ["特斯拉"]),
    (r"elon musk|\bmusk\b", 3, ["马斯克"]),
    (r"apple", 3, ["苹果公司", "苹果"]),
    (r"microsoft", 3, ["微软"]),
    (r"amazon", 3, ["亚马逊"]),
    (r"google|alphabet", 3, ["谷歌", "Alphabet"]),
    (r"\bmeta\b|facebook|zuckerberg", 3, ["Meta", "Facebook", "扎克伯格"]),
    (r"openai|sam altman", 3, ["OpenAI", "奥特曼"]),
    (r"trump", 3, ["特朗普", "川普"]),
    (r"powell", 3, ["鲍威尔"]),
    (r"warsh", 3, ["沃什"]),
    (r"binance|\bcz\b", 3, ["币安", "赵长鹏"]),
    (r"coinbase", 3, ["Coinbase"]),
    (r"microstrategy|strategy inc|saylor", 3, ["微策略", "MicroStrategy"]),
    (r"blackrock", 3, ["贝莱德"]),
    (r"boeing", 3, ["波音"]),
    (r"tether|\busdt\b", 3, ["泰达", "USDT"]),
    (r"russia|putin", 3, ["俄罗斯", "普京"]),
    (r"ukraine", 3, ["乌克兰"]),
    (r"israel|gaza|hamas", 3, ["以色列", "加沙", "哈马斯"]),
    (r"iran", 3, ["伊朗"]),
    (r"taiwan", 3, ["台湾", "台海"]),
    (r"zelensky", 3, ["泽连斯基"]),
    (r"oracle", 3, ["甲骨文"]),
    (r"broadcom", 3, ["博通"]),
    (r"tsmc|taiwan semiconductor", 3, ["台积电"]),
    (r"\bamd\b", 3, ["AMD"]),
    (r"intel", 3, ["英特尔"]),
    (r"qualcomm", 3, ["高通"]),
    (r"samsung", 3, ["三星"]),
    (r"netflix", 3, ["奈飞"]),
    (r"japan|boj\b", 2, ["日本央行", "日本"]),
    (r"opec", 2, ["OPEC", "欧佩克"]),
    (r"gold", 2, ["黄金"]),
    (r"crude|\boil\b", 2, ["原油", "石油"]),
    (r"\bfed\b|fomc|federal reserve", 2, ["美联储", "联储"]),
    (r"rate (cut|hike)|interest rate", 2, ["加息", "降息", "利率"]),
    (r"\bcpi\b|inflation", 2, ["CPI", "通胀", "物价"]),
    (r"nonfarm|payroll|jobs report", 2, ["非农", "就业"]),
    (r"\bgdp\b", 2, ["GDP"]),
    (r"tariff", 2, ["关税"]),
    (r"sanction|\bofac\b", 2, ["制裁"]),
    (r"bankrupt|insolven", 2, ["破产", "清算"]),
    (r"hack|exploit|drained", 2, ["黑客", "被盗", "攻击"]),
    (r"resign|step down|stepping down", 2, ["辞职", "卸任"]),
    (r"\bceo\b", 2, ["CEO", "首席执行官"]),
    (r"halts? (trading|withdrawals)", 2, ["暂停", "停止"]),
    (r"de-?peg", 2, ["脱锚", "锚定"]),
    (r"etf", 2, ["ETF"]),
]
ENTITY_ZH_RE = [(re.compile(p, re.I), w, kws) for p, w, kws in ENTITY_ZH]

# 数字锚只取「有区分度」的那种：百分比、基点、四位以上的金额。
# 单个 "9" 满地都是，拿它当锚等于没锚。
#
# 关键：**比较的是数值，不是字符串**。
# 英文写 "25 basis points"、中文写 "25个基点"，字面完全不同但说的是一个数；
# 早期直接比字符串，导致「美联储加息 25 个基点」这种最该命中的反而漏了。
# 所以两边都只抽数字本身，单位只用来判断「这个数值不值得当锚」。
_RE_NUM_UNIT = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:%|percent|bp\b|basis points?|个?\s*(?:基点|百分点))",
    re.I)
_RE_NUM_BIG = re.compile(r"\d{3,}")


def _numset(t):
    """抽出「可当锚」的数字值。年份（1900~2099）不算 —— 每条新闻都有年份。"""
    s = set()
    for m in _RE_NUM_UNIT.finditer(t or ""):
        s.add(m.group(1))
    for m in _RE_NUM_BIG.finditer(t or ""):
        v = m.group(0)
        if not (len(v) == 4 and 1900 <= int(v) <= 2099):
            s.add(v)
    return s


# 政策类词：这些词本身就是「同一件事」的强信号 ——
# 「Fed raises rates by 25bp」和「美联储加息25个基点」，
# 只要数字对上就该算命中，不需要再凑两个实体。
MACRO_KWS = {"美联储", "联储", "加息", "降息", "利率", "CPI", "通胀", "物价",
             "非农", "就业", "GDP", "关税", "制裁", "利率决议", "基点"}

# 事件类型词：光撞公司名不够，还得是**同一类事**。
# 反例（真实想过的）："Tesla recalls 10000 cars" 和 "特斯拉上海工厂扩产"，
# 公司一样、事件不同，硬判成同一件就是在骗自己。
EVENT_ZH = [
    (r"earning|revenue|profit|quarter|guidance|results",
     ["财报", "业绩", "营收", "利润", "指引"]),
    (r"resign|step down|stepping down|ousted|fired|quit",
     ["辞职", "卸任", "解雇", "罢免"]),
    (r"acqui|merger|takeover|buyout|stake|purchas",
     ["收购", "并购", "合并", "入股", "买入"]),
    (r"recall", ["召回"]),
    (r"layoff|job cuts|cut jobs|slashes jobs", ["裁员"]),
    (r"lawsuit|sue[sd]?|indict|charged|probe|investigat",
     ["诉讼", "起诉", "指控", "调查"]),
    (r"hack|exploit|breach|drained", ["黑客", "被盗", "攻击", "漏洞"]),
    (r"raise[sd]? rate|rate hike|rate cut|cut[sd]? rate",
     ["加息", "降息", "利率"]),
    (r"halt|suspend|freeze", ["暂停", "停止", "冻结"]),
    (r"bankrupt|insolven|default", ["破产", "违约", "清算"]),
    (r"approv|reject|denied", ["批准", "通过", "否决", "拒绝"]),
    (r"delay|postpone", ["推迟", "延期"]),
]
EVENT_ZH_RE = [(re.compile(p, re.I), kws) for p, kws in EVENT_ZH]


def _event_ok(en_text, zt):
    """英文和中文说的是不是同一类事（财报归财报、召回归召回）。"""
    for pat, kws in EVENT_ZH_RE:
        if pat.search(en_text or "") and any(k in zt for k in kws):
            return True
    return False


def zh_anchors(en_text):
    """英文快讯 → 应该去中文里找哪些词。返回 [(中文词, 权重)]。"""
    out = []
    for pat, w, kws in ENTITY_ZH_RE:
        if pat.search(en_text):
            out.extend((k, w) for k in kws)
    return out


def _match_ok(en_text, zt):
    """这条中文，能不能算「同一件事」？

    踩过三个坑，都写在这儿，免得以后又绕回去：

    ① **按别名累加是错的**。「英伟达」和「黄仁勋」是同一条正则的两个别名，
       相加得 6 分，于是一条讲甲骨文财报的稿子（正文只是提了句「英伟达股价…」）
       被判定成「英伟达 CEO 辞职」的跟进。→ 按**实体**计分，一条正则算一次。

    ② **按中文条目里的实体数量判定也是错的**。金十的长稿信息密度太高
       （一条 CNBC 调查稿能同时出现沃什、美联储、利率、CEO），
       无论英文写什么它都能撞上。→ 只看**交集**：英文提到的实体，中文出现了几个。

    ③ **比数字比的是字符串**。"25 basis points" ≠ "25个基点"，
       最该命中的政策类反而全网漏掉。→ 两边都归一化成数值再比。

    四条判定路径，任一条成立就算同一件事：
      · 交集实体 ≥2 且 有数字锚                          （英伟达 + 9%）
      · 有强实体（公司/币/国家/人物）且（交集≥2 或 有数字锚）
      · 政策词 + 数字锚                                  （美联储 + 25 基点）
      · 强实体出现在中文**开头 36 字**里，且事件类型一致
        （甲骨文财报预告 ↔ 【甲骨文财报前夕…】；而「特斯拉召回」↔「特斯拉扩产」不算）
    返回 (是否命中, 分数)。
    """
    n_hit = n_strong = n_macro = 0
    head = zt[:36]
    head_hit = False
    ev_ok = _event_ok(en_text, zt)
    for pat, w, kws in ENTITY_ZH_RE:
        if not pat.search(en_text or ""):
            continue
        got = [k for k in kws if k in zt]
        if not got:
            continue
        n_hit += 1
        if w >= 3:
            n_strong += 1
            if ev_ok and any(k in head for k in kws):
                head_hit = True
        if any(k in MACRO_KWS for k in got):
            n_macro += 1
    nums = _numset(en_text)
    n_num = len(nums & _numset(zt)) if nums else 0
    ok = ((n_hit >= 2 and n_num >= 1)
          or (n_strong >= 1 and (n_hit >= 2 or n_num >= 1))
          or (n_macro >= 1 and n_num >= 1)
          or head_hit)
    return ok, n_hit * 2 + n_strong + 2 * n_num + (2 if head_hit else 0)


def window_of(en_text, en_ts, zh_items, span_min=90):
    """英文这条，中文圈跟进了没有？跟进得晚多少分钟？

    返回 dict：{hit, lag, score, preview}
      hit=True  → 金十已有同一件事，lag 是「中文比英文晚几分钟」（负数=中文更早）
      hit=False → 金十没写，中文社群大概率也没看到，窗口还开着

    en_ts 允许毫秒或秒；缺了就当「现在」——
    闸门绝不能在「没时间戳」时放开，否则 90 分钟的窗口形同虚设。
    """
    en_sec = float(en_ts or 0)
    if en_sec > 1e11:                      # 毫秒 → 秒
        en_sec /= 1000.0
    if not en_sec:
        en_sec = time.time()
    best = None
    for it in zh_items or []:
        zt = it.get("text") or ""
        if not zt:
            continue
        # 时间先卡住：隔了三小时的两条新闻，命中同样的词也不是同一件事
        if it.get("ts") and abs(it["ts"] - en_sec) > span_min * 60:
            continue
        ok, score = _match_ok(en_text, zt)
        if not ok:
            continue
        lag = (it["ts"] - en_sec) / 60.0 if it.get("ts") else 0.0
        if best is None or score > best["score"] or (
                score == best["score"] and abs(lag) < abs(best["lag"])):
            best = {"hit": True, "lag": lag, "score": score,
                    "preview": zt[:60]}
    if best:
        return best
    return {"hit": False, "lag": 0.0, "score": 0, "preview": ""}


def window_tag(en_text, en_ts, zh_items, now=None):
    """把 window_of 的结果翻成一行给人看的话。"""
    now = now or time.time()
    en_sec = float(en_ts or 0)
    if en_sec > 1e11:
        en_sec /= 1000.0
    if not en_sec:
        en_sec = now
    w = window_of(en_text, en_ts, zh_items)
    age_min = int(max(0, (now - en_sec) / 60))
    if w["hit"]:
        lag = int(round(w["lag"]))
        if lag > 1:
            return "🇨🇳 金十 %d 分钟前已有 · 窗口关了" % lag, w
        if lag < -1:
            return "🇨🇳 金十比英文早 %d 分钟（这条不占优势）" % abs(lag), w
        return "🇨🇳 金十同步跟上了 · 窗口关了", w
    return "🇨🇳 中文圈还没动 · 窗口 +%d 分钟" % age_min, w


# ============================================================
# 三、英文 → 中文
# ============================================================
# 用 Google 那个 gtx 端点：不用 key、不用额度、翻得快。
# 它不是「官方 API」，随时可能变，所以：翻不出来就返回空字符串，
# 调用方只给英文，绝不因为翻译失败就不推 —— 消息比译文重要一万倍。
_TR_EP = "https://translate.googleapis.com/translate_a/single"
_RE_CJK = re.compile(r"[\u4e00-\u9fff]")
# 熔断：一轮里连续挂几次就别再试了。
# 云端要是哪天把 translate 端点封了，每条约 2.5 秒的重试会把整轮拖慢十几秒，
# 而「翻译」是锦上添花，不配拖累「推送」。
_TR_FAIL = [0]
_TR_FAIL_MAX = 2


def _cn_ratio(t):
    t = re.sub(r"\s", "", t or "")
    if not t:
        return 0.0
    return len(_RE_CJK.findall(t)) / float(len(t))


def _tr_get(url, cfg, timeout):
    opener = R.build_opener(cfg) if cfg else urllib.request.build_opener()
    req = urllib.request.Request(url, headers={
        "User-Agent": JIN10_HDRS["User-Agent"], "Accept": "*/*"})
    with opener.open(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def en2zh(text, cfg=None, timeout=6):
    """英文 → 简体中文。失败返回 ""（调用方只给英文就好）。

    已经是中文的、或纯符号的，直接返回空，别浪费一次请求。
    """
    txt = (text or "").strip()
    if len(txt) < 4:
        return ""
    if _cn_ratio(txt) > 0.25:
        return ""                          # 本来就是中文（部分快讯是双语）
    if _TR_FAIL[0] >= _TR_FAIL_MAX:
        return ""                          # 本轮已熔断
    # gtx 走 GET，URL 有长度上限。截到 1200 字符 —— 快讯没有比这更长的，
    # 真有更长的（长推文），后半段也比整条丢了好。
    if len(txt) > 1200:
        txt = txt[:1200].rstrip() + "…"
    url = "%s?client=gtx&sl=en&tl=zh-CN&dt=t&q=%s" % (
        _TR_EP, urllib.parse.quote(txt))
    # 只试一次，不重试。
    # 实测：直连不通的时候 urllib 是「挂着等超时」（不是立刻拒绝），
    # 一次 12 秒超时 + 重试 = 25 秒 —— 三条消息就能把一轮拖过一分钟。
    # 宁可少一条译文，也不能让推送等在那儿。
    try:
        d = json.loads(_tr_get(url, cfg, timeout))
        seg = d[0] or []
        zh = "".join(s[0] for s in seg if s and s[0]).strip()
        if zh and _cn_ratio(zh) > 0.15:
            _TR_FAIL[0] = 0
            return zh
    except Exception:
        pass
    _TR_FAIL[0] += 1
    return ""


# ============================================================
# 四、金十快讯推送筛选
# ============================================================
# 金十自己标 important=1 的，实测大半是国内期货盯盘（沪银、PX），
# 跟美股 / 加密没关系。所以不能只信那个标，得按「能不能传导到资产」筛。
# 只认「官方公布 / 决议落地」这类，不认「某人认为应该加息」这种评论。
#
# 这条线卡得比别人紧，是因为金十量太大：实测 52 分钟 57 条，
# 光「美联储」这个词就出现七八次。如果按「有标的词就推」，
# 手机一天要响几十次，等于没做筛选。
# 而「某人说应该加息」这种，本来就是噪音 —— 价格里早含着了。
J10_MARKET = re.compile(
    r"(CPI|PCE|非农|失业率|GDP|PMI|零售销售).{0,20}"
    r"(公布|录得|同比|环比|预期|高于|低于|前值)|"
    r"(公布|录得).{0,12}(CPI|PCE|非农|失业率)|"
    r"(美联储|FOMC).{0,14}(宣布|维持|上调|下调|决议)|"
    r"利率决议|点阵图|"
    r"(加息|降息|降准)\s*\d+(\.\d+)?\s*(个)?(基点|bp|%)|"
    r"(宣布|决定)\s*(加息|降息)|"
    r"维持利率不变|"
    r"(财报|业绩).{0,16}(超预期|不及预期|上调|下调|指引)|"
    r"(关税|制裁|出口管制).{0,16}(生效|落地|宣布|加征|实施)",
    re.I)
# 广告 / 推广 / 国内期货盯盘 —— 金十里混着不少这类，推过来纯属噪音。
# 判的是**原始文本**：尖括号本身就是富文本残留的痕迹（实拍抓到过
# "<font class=important>"），清洗后就看不见了，所以这条不能用清洗后的文本判。
J10_NOISE = re.compile(
    r">>>|直播间|开播|扫码|下载|注册|点击|《|》|<font|"
    r"【期货热点追踪】|【订单流异动监测】|盯盘神器|"
    r"沪[金银铜铝锌镍]|螺纹|铁矿石|焦煤|甲醇|PTA|PVC|纯碱|玻璃主力|"
    r"免责声明|风险提示|仅供参考")

J10_MAX_PUSH = 2
J10_MAX_AGE = 40 * 60        # 超过 40 分钟的快讯，推过来已经没意义
J10_BODY_MAX = 240           # 手机通知栏装不下金十的长稿，截断保前面的信息

_RE_TAG = re.compile(r"<[^>]+>")


def j10_clean(text):
    """去掉富文本残留。金十有的稿子里夹着 <b>、<font class=...>。"""
    t = _RE_TAG.sub("", text or "")
    t = (t.replace("&nbsp;", " ").replace("&amp;", "&")
          .replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">"))
    return re.sub(r"[ \t]+", " ", t).strip()


# 币圈黑天鹅：radar_core 的中文规则表里没有这一类（它管的是政变、核事故、CEO 辞职），
# 而「某交易所被黑 6200 万美元」对你是最直接的 —— 所以单独补一条。
J10_CRYPTO_BAD = re.compile(
    r"黑客|被盗|私钥|盗币|被攻击|漏洞被利用|挤兑|脱锚|"
    r"暂停(提现|充提|交易|赎回)|停止(提现|充提)|"
    r"暴雷|跑路|资不抵债|挤提", re.I)
J10_CRYPTO_CTX = re.compile(
    r"加密|比特币|以太坊|稳定币|币安|Coinbase|USDT|USDC|交易所|钱包|链上|DeFi|"
    r"\bBTC\b|\bETH\b", re.I)


def j10_worth(text):
    """金十这条值不值得推给你。返回 (要不要, 级别, 理由, 标的, 传导)。

    三条路，缺一不可：
      ① 黑天鹅（复用 radar_core 的中文 IMPACT_RULES）—— 政变、核事故、破产、CEO 出事
      ② 币圈黑天鹅（J10_CRYPTO_BAD）—— 交易所被黑、暂停提现、稳定币脱锚
      ③ 财经日程类（J10_MARKET）—— 数据公布、决议落地、财报爆雷
    其余一律不推。金十的价值是「中文侧最快的那个源」，
    不是「把中文新闻全搬一遍」。
    """
    t = (text or "").strip()
    raw = t
    t = j10_clean(t)
    if len(t) < 12:
        return False, None, "太短", "", ""
    if "http" in t.lower():
        return False, None, "带链接", "", ""
    if J10_NOISE.search(raw):
        return False, None, "广告/期货盯盘", "", ""
    if J10_NOISE.search(t[:80]):
        return False, None, "广告/期货盯盘", "", ""
    sev, assets, note = R.impact_of(t)
    if sev is not None:
        return (True, "critical" if sev == 0 else "timeSensitive",
                "大事件", assets, note)
    if J10_CRYPTO_BAD.search(t) and J10_CRYPTO_CTX.search(t):
        return (True, "critical", "币圈黑天鹅",
                "BTC · 平台币 · 该交易所相关",
                "平台出事第一反应是挤兑提现：先看是单家还是全行业，再看会不会传染到稳定币")
    if J10_MARKET.search(t):
        return True, "timeSensitive", "日程/数据", "", ""
    return False, None, "不够格", "", ""

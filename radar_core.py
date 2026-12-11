#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
消息雷达 · News Radar
=====================
多源权威消息聚合 + 交叉验证 + 多空倾向打分 + Bark 手机推送

设计原则：
  1. 只抓「一手」和「主流」源，不抓自媒体 —— 源的可信度是硬门槛
  2. 一条消息被几个独立源报道，就是它的可信度 —— 这是核心算法
  3. 打分过程完全透明，界面上能点开看「为什么是红色」
  4. 不替你决定多空，只把「谁在说什么、几家在说、说的是什么方向」摆给你

零依赖：只用 Python 标准库。
"""

import os, sys, json, time, re, hashlib, sqlite3, threading, socket, random
import urllib.request, urllib.error, urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
DB_PATH = os.path.join(APP_DIR, "radar.db")
PORT = int(os.environ.get("RADAR_PORT", "8899"))
BJT = timezone(timedelta(hours=8))

# 大V 推特监控模块（同目录 kol.py）。抓不到也不影响主程序跑。
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)
try:
    import kol as KOL
except Exception as _e:
    KOL = None
    print("[warn] kol.py 未加载：%s" % _e)

# 交易所公告 + 链上硬指标（同目录 exchange.py）。这一层是事件驱动里最快的一层：
# 上币/下架/脱锚，30 秒内价格就动，不需要等新闻验证。
try:
    import exchange as EXCH
except Exception as _e:
    EXCH = None
    print("[warn] exchange.py 未加载：%s" % _e)

# ============================================================
# 一、源清单
# ============================================================
# weight: 源权威度 1-10。官方一手 10，交易所 9，主流财经 8，加密媒体 5-7
# 这是「单条消息」的基础分，也是交叉验证的权重
SOURCES = [
    {
        "id": "fed", "name": "美联储", "weight": 10, "lang": "en", "kind": "rss",
        "url": "https://www.federalreserve.gov/feeds/press_all.xml",
        "desc": "货币政策与银行监管的原始出处，加息降息第一落点",
    },
    {
        "id": "fed_mon", "name": "美联储·货币政策", "weight": 10, "lang": "en", "kind": "rss",
        "url": "https://www.federalreserve.gov/feeds/press_monetary.xml",
        "desc": "只含货币政策类，噪声更少",
    },
    {
        "id": "sec", "name": "美国 SEC", "weight": 10, "lang": "en", "kind": "rss",
        "url": "https://www.sec.gov/news/pressreleases.rss",
        "desc": "起诉、ETF 审批、执法行动的第一手",
    },
    {
        "id": "cisa", "name": "CISA 网络安全局", "weight": 10, "lang": "en", "kind": "rss",
        "url": "https://www.cisa.gov/cybersecurity-advisories/all.xml",
        "desc": "国家级安全通告，量子/漏洞/攻击预警源头",
    },
    {
        "id": "theblock", "name": "The Block", "weight": 7, "lang": "en", "kind": "rss",
        "url": "https://www.theblock.co/rss.xml",
        "desc": "机构向，常拿独家，转载 Reuters 消息",
    },
    {
        "id": "cointelegraph", "name": "Cointelegraph", "weight": 6, "lang": "en", "kind": "rss",
        "url": "https://cointelegraph.com/rss",
        "desc": "速度快，覆盖广，单条需交叉验证",
    },
    {
        "id": "decrypt", "name": "Decrypt", "weight": 6, "lang": "en", "kind": "rss",
        "url": "https://decrypt.co/feed",
        "desc": "独立编辑，偏解读",
    },
    {
        "id": "wsj", "name": "WSJ 市场", "weight": 8, "lang": "en", "kind": "rss",
        "url": "https://feeds.a.dj.com/rss/RSSMarketsMain.xml",
        "desc": "主流财经，宏观消息权重高",
    },
    # ---------- 世界级事件源（补上「币圈外的大事件」这条腿）----------
    # 为什么用聚合而不是原文：
    #   Reuters / AP 的官方 RSS 早就关了，拿不到；Google News 的 topic 频道
    #   等于把几千家媒体按版块聚好了，标题里带「 - 来源名」，来源可辨认。
    # 权重给 6：聚合源的权威度取决于原始媒体，单条不足以独立过线，
    #   但配合 IMPACT_RULES 的大事件地板分就能推出来。
    {
        "id": "gn_world", "name": "Google News·世界", "weight": 6, "lang": "en", "kind": "rss",
        "url": "https://news.google.com/rss/headlines/section/topic/WORLD?hl=en-US&gl=US&ceid=US:en",
        "desc": "全球头条。战争、政变、大选、灾害的第一落点",
    },
    {
        "id": "gn_biz", "name": "Google News·商业", "weight": 6, "lang": "en", "kind": "rss",
        "url": "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en",
        "desc": "公司一把手变动、暴雷、巨头动作，多从这条先出来",
    },
    {
        "id": "gn_tech", "name": "Google News·科技", "weight": 6, "lang": "en", "kind": "rss",
        "url": "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en",
        "desc": "英伟达/OpenAI/台积电这条链，常常比财经版早几小时",
    },
    {
        "id": "bbc", "name": "BBC 国际", "weight": 7, "lang": "en", "kind": "rss",
        "url": "https://feeds.bbci.co.uk/news/world/rss.xml",
        "desc": "原文权威，国际政治/灾害口径稳，适合给聚合源做交叉验证",
    },
    {
        "id": "odaily", "name": "Odaily 星球日报", "weight": 6, "lang": "zh", "kind": "rss",
        "url": "https://rss.odaily.news/rss/newsflash",
        "desc": "中文快讯，延迟低，适合快速感知",
    },
]

# ============================================================
# 二、关键词表
# ============================================================
# 每条 = (正则, 权重, 方向, 归类)
# 方向: -1 利空 / +1 利好 / 0 中性但重要（提高紧急度）
KEYWORDS = [
    # ---------- 安全 / 密码学（这轮崩盘的元凶）----------
    (r"quantum|post-quantum|quantum-safe|quantum-resistant|后量子|量子|抗量子", 22, -1, "量子威胁"),
    (r"cryptograph(y|ic)|密码学|椭圆曲线|elliptic curve", 24, -1, "密码学安全"),
    (r"(weak|weakness|broken|flaw|no longer (trust|secure|safe))"
     r".{0,40}(cryptograph|encrypt|密码)|"
     r"(cryptograph|encrypt|密码).{0,40}(weak|weakness|broken|flaw|no longer)", 16, -1, "密码体系失效"),
    (r"破解|break(ing)? (the )?encryption|decrypt", 16, -1, "密码被破"),
    (r"\bNSA\b|national security agency|国家安全局", 18, 0, "官方安全"),
    (r"hack(ed|ing)?|exploit(ed)?|breach(ed)?|compromis", 20, -1, "黑客攻击"),
    (r"stolen|drained|被盗|盗取|窃取|损失约?\d", 18, -1, "资产被盗"),
    (r"private key|私钥|key leak|密钥泄露", 16, -1, "私钥安全"),
    (r"vulnerab|漏洞|zero-day|0day", 12, -1, "漏洞"),
    (r"backdoor|后门", 14, -1, "后门"),
    # 老币异动：这是判断「到底是被破解还是巨鲸出货」的关键证据，必须抓到
    (r"dormant|inactive address|sleeping|沉寂|沉睡|老币|"
     r"earliest (bitcoin|mined)|早期挖出|首次(移动|转移)|"
     r"(mined|挖出).{0,20}(mov|转移|移动)", 20, 0, "老币异动"),

    # ---------- 监管 ----------
    (r"\bSEC\b.{0,40}(charg|sue|lawsuit|enforcement|penalt)|起诉|执法", 16, -1, "监管执法"),
    (r"\bETF\b.{0,30}(approv|reject|delay|deny)|批准.{0,10}ETF|ETF.{0,10}(通过|否决|推迟)", 20, 0, "ETF 审批"),
    (r"\bban(ned|ning)?\b|禁令|禁止交易|全面禁止", 16, -1, "监管禁令"),
    (r"CFTC|Treasury|OFAC|财政部|制裁|sanction", 12, -1, "监管动作"),
    (r"legali[sz]|合法化|合规框架|regulatory clarity|监管明确", 14, +1, "监管明朗"),

    # ---------- 宏观 ----------
    (r"rate (hike|increase)|加息|hawkish|鹰派", 20, -1, "紧缩"),
    (r"rate (cut|reduction)|降息|dovish|鸽派", 20, +1, "宽松"),
    (r"\bCPI\b|inflation|通胀|PCE", 14, 0, "通胀数据"),
    (r"nonfarm|payroll|非农|失业率|unemployment", 12, 0, "就业数据"),
    (r"recession|衰退|stagflation|滞胀", 14, -1, "衰退风险"),
    (r"FOMC|联邦公开市场|interest rate decision|利率决议", 16, 0, "议息"),

    # ---------- 流动性 / 央行（对币价的影响比单个数据更持久）----------
    (r"dot plot|点阵图", 16, 0, "点阵图"),
    (r"\bPowell\b|鲍威尔", 14, 0, "鲍威尔讲话"),
    (r"balance sheet|缩表|quantitative tightening|\bQT\b", 16, -1, "缩表"),
    (r"quantitative easing|\bQE\b|扩表|停止缩表|end.{0,10}(QT|tightening)", 16, +1, "放水"),
    (r"liquidity|流动性|reverse repo|逆回购|\bTGA\b", 10, 0, "流动性"),
    (r"treasury yield|美债收益率|bond yield|10-year yield", 12, 0, "美债收益率"),
    (r"dollar index|\bDXY\b|美元指数|dollar strength|美元走强", 10, -1, "美元走强"),
    # 日元套息是全球风险资产的隐藏杀手：2024/8/5 那场崩盘就是它
    (r"\bBOJ\b|bank of japan|日本央行|日元|yen carry|carry trade|套息交易", 18, -1, "日元套息"),
    (r"FedWatch|rate (probability|odds)|降息概率|加息概率|市场定价", 10, 0, "利率预期"),
    (r"emergency (rate )?(cut|hike)|紧急降息|紧急加息|inter-meeting", 24, 0, "紧急动作"),

    # ---------- 地缘 / 财政风险 ----------
    (r"tariff|关税|trade war|贸易战", 14, -1, "关税"),
    (r"shutdown|政府停摆|debt ceiling|债务上限|default on debt", 14, -1, "财政风险"),
    (r"\bwar\b|geopolitical|conflict escalat|中东|俄乌|地缘政治", 12, -1, "地缘冲突"),

    # ---------- 加密特有（这些是币圈自己盯的）----------
    (r"token unlock|vesting|解锁|释放.{0,10}代币", 14, -1, "代币解锁"),
    (r"(mint|issu|增发|supply expand).{0,30}(USDT|USDC|stablecoin)|"
     r"(USDT|USDC|stablecoin).{0,30}(mint|issu|增发|supply expand)", 12, +1, "稳定币增发"),
    (r"exchange (reserve|balance)|交易所储备|交易所余额|交易所流入", 10, 0, "交易所储备"),
    (r"whale|巨鲸|大户.{0,12}(转入|转出|卖出|买入)", 10, 0, "巨鲸动向"),
    (r"halving|减半", 12, +1, "减半周期"),
    (r"\bADP\b|private payroll|小非农", 10, 0, "ADP就业"),
    (r"earnings|财报|guidance|业绩指引", 6, 0, "财报"),
    (r"miner|矿工|hashrate|算力|挖矿难度", 8, 0, "矿工动态"),
    (r"airdrop|空投|token launch|发币", 6, 0, "空投发币"),

    # ---------- 资金流 ----------
    (r"outflow|净流出|流出|redemption|赎回", 14, -1, "资金流出"),
    (r"inflow|净流入|流入|net buying", 14, +1, "资金流入"),
    (r"liquidat|爆仓|强平|清算", 16, -1, "清算"),
    (r"bankrupt|insolven|破产|资不抵债|挤兑", 22, -1, "机构暴雷"),
    (r"halt|suspend(ed)? (withdraw|trading)|暂停提现|暂停交易", 18, -1, "暂停服务"),

    # ---------- 机构行为 ----------
    (r"(purchase|bought|buy|acquire|增持|买入|囤).{0,25}(bitcoin|btc|比特币)", 12, +1, "机构买入"),
    (r"(sell|sold|dump|抛售|减持).{0,25}(bitcoin|btc|比特币)", 12, -1, "机构卖出"),
    (r"treasury|储备|strategic reserve|战略储备", 12, +1, "储备买入"),

    # ---------- 技术与生态 ----------
    (r"upgrade|hard fork|硬分叉|升级|mainnet", 6, +1, "技术升级"),
    (r"partner(ship)?|合作|集成|integrat", 5, +1, "生态合作"),
    (r"delist|下架|退市", 14, -1, "下架"),
    (r"listing|上线|上币", 10, +1, "上线"),
]

# 方向修正规则：在基础关键词打分之后应用，修正「流入/流出」这类容易反着的词
# (正则, 方向修正, 说明)
DIR_OVERRIDE = [
    # 停止/暂停缩表是强利好，但文本里同时有「balance sheet」会命中缩表的负分，
    # 必须显式拉回来，否则「Fed pauses QT」会被算成中性
    (r"(pause|halt|end|stop|停止|暂停).{0,24}"
     r"(balance sheet|runoff|缩表|QT)|停止缩表|暂停缩表", +26, "停止缩表（强利好）"),
    (r"(转入|流入|充值|deposit).{0,16}(交易所|exchange)", -20, "转入交易所（通常准备卖）"),
    (r"(转出|流出|提现|withdraw).{0,16}(交易所|exchange)", +14, "转出交易所（通常转去囤）"),
    (r"沉睡|dormant|长期未动|inactive address", 0, "老币异动（方向看后续动作）"),
    (r"(no immediate|not immediate|no evidence|remains secure|not at risk).{0,40}"
     r"(threat|risk|break)|不构成.{0,8}(即时|现实).{0,8}威胁|仍然安全", +26, "官方/机构否认威胁"),
]

# 高紧急度触发词：命中即升级推送等级（不管分数）
URGENT_PAT = re.compile(
    r"quantum|hack(ed|ing)?|exploit|breach|stolen|drained|bankrupt|insolven|"
    r"halt|suspend|ban(ned|ning)?|liquidat|爆仓|被盗|破产|暂停提现|禁令",
    re.I,
)

# ============================================================
# 二·五、大事件分级与传导
# ============================================================
# 为什么要有这一节（这是上一版的设计错误，已纠正）：
#   「地震、空难、大选一律不推」是错的 —— 它们恰恰是最能砸盘的那一类。
#   2020/3 熔断、2022/2 俄乌开战、2023/3 硅谷银行、2024/8/5 日元套息崩盘，
#   起因全都不在币圈内部。把题材砍掉，等于把最大的风险源砍掉。
#
#   正确规则不是「按题材过滤」，而是「按能不能传导到可交易标的分级」：
#     严重度 0 = 全球级 —— 无视分数门槛，直接 critical 推送（带闹钟，穿透静音）
#     严重度 1 = 行业级 —— 命中即抬到推送线以上，并附「影响谁」
#     都不命中  = 走原来的关键词打分，一个字节都不改
#   所以「某明星离婚」「某地 4.2 级地震」照样不推 —— 不是因为它是社会新闻，
#   而是因为它落不到任何能交易的资产上。
#
# 每条 = (正则, 严重度, 影响标的, 传导说明, 附加闸门)
# 附加闸门用于高频事件（地震/空难）二次校验，None 表示不校验。
IMPACT_RULES = [
    # ---------------- 严重度 0：全球级 ----------------
    (r"\bdeclar\w*\s+war\b|开战|宣战|全面战争|invasion of|入侵|"
     r"military strike|airstrike|空袭|导弹袭击|"
     r"nuclear (strike|attack|warhead)",
     0, "BTC · 黄金 · 原油 · 军工股",
     "战争升级：风险资产先被抛，黄金/原油/军工先涨；再往后看制裁与能源断供会不会跟上",
     None),

    (r"nuclear (leak|meltdown|accident|disaster)|核泄漏|核电站事故|"
     r"反应堆.{0,8}(爆炸|熔毁)|dirty bomb|脏弹",
     0, "全球风险资产 · BTC · 黄金",
     "核事故：先杀风险偏好，避险资金进黄金；对 BTC 历史上多是短空长多",
     None),

    (r"(president|prime minister|chancellor)\b.{0,30}"
     r"(assassinat|ousted|overthrow|dead|dies|death|killed|coup)|"
     r"总统.{0,10}(遇刺|身亡|去世|被罢免|被推翻)|首相.{0,10}(遇刺|身亡|被罢免)|"
     r"\bcoup\b|政变",
     0, "该国汇率 · 大宗商品 · 全球避险",
     "政权突变：先看这个国家卖什么（油/气/矿/粮）；供应端一乱，通胀预期跟着动",
     None),

    (r"(wins?|won|victory|concedes?|declared (the )?winner).{0,30}"
     r"(election|presidency|race)|"
     r"election.{0,26}(result|outcome|winner|projected|called)|"
     r"大选.{0,14}(结果|胜出|落定|结束)|当选总统|新任总统|"
     r"(midterm|general election).{0,20}(result|outcome)",
     0, "全市场 · 美元 · 加密监管预期",
     "大选落定：政策预期重定价。三条主传导链——加密立法、关税、财政支出",
     None),

    (r"bank run|挤兑|systemic (risk|crisis)|系统性风险|"
     r"(bank|banking).{0,24}(collapse|fails?|insolven|rescue|bailout)|"
     r"银行.{0,10}(倒闭|破产|挤兑)|sovereign default|主权债务违约|"
     r"debt default|债务违约",
     0, "BTC · 黄金 · 银行股 · 美债",
     "系统性金融事件：先看流动性紧不紧，再看央行救不救。救=放水，利好硬资产；不救=连锁清算",
     None),

    # ---------------- 严重度 1：行业级 ----------------
    (r"\bCEO\b.{0,34}(resign|steps? down|stepping down|quit|arrest|detain|"
     r"indict|charge|dies?|dead|death|hospitali|missing)|"
     r"(resign|step down|quit|辞任|辞职|卸任).{0,26}\bCEO\b|"
     r"\bCEO\b.{0,18}(辞职|辞任|卸任|被查|被捕|被带走|去世|住院|失联)|"
     r"(创始人|董事长|CEO|总裁).{0,18}(辞职|辞任|卸任|被查|被捕|被带走|去世)",
     1, "该公司股价 · 供应链 · 同赛道估值",
     "一把手出事：先砸本公司（历史多在 -5% ~ -15%），再看接班人和供应链会不会跟着抖",
     None),

    (r"\bearthquake\b|地震|震级|magnitude\s*\d|海啸|tsunami",
     1, "保险 · 基建 · 当地产能",
     "地震：位置比震级更关键——日本/台湾→半导体与日元套息，德州/哈萨克→矿场算力，土耳其→全球供应链",
     "quake"),

    (r"plane crash|air crash|airliner (crash|down)|坠机|坠毁|空难|失事|"
     r"客机.{0,12}(坠|失事|起火)|"
     r"boeing.{0,30}(crash|ground|halt|defect|flaw)|"
     r"波音.{0,24}(坠|停飞|缺陷)",
     1, "波音 BA · 航空股 · 保险",
     "空难：机型归属决定砸谁——波音出事直接砸 BA 和它背后的供应链",
     "crash"),

    (r"(factory|plant|fab|refinery|mine|smelter|工厂|晶圆厂|炼油厂|矿场)"
     r".{0,26}(explosion|fire|blast|halt|shut|evacuat|爆炸|大火|火灾|爆炸|停产|停摆|停工)|"
     r"(explosion|blast|爆炸|大火|火灾).{0,26}"
     r"(factory|plant|fab|refinery|mine|工厂|晶圆厂|炼油厂|矿)",
     1, "供应链 · 对应商品价格",
     "产能事故：看它占全球供给多少。晶圆厂、炼油厂、矿场停一天，价格就有反应",
     None),

    (r"pandemic|outbreak|epidemic|疫情暴发|"
     r"病毒.{0,12}(暴发|扩散|变异)|WHO.{0,22}emergency",
     1, "医药 · 航空 · 消费",
     "公共卫生：先杀出行与消费，再抬医药。要 2020 那种级别才会波及全市场",
     None),

    (r"(accounting fraud|财务造假|做空报告|short[- ]seller report|"
     r"auditor (resigns?|quit)|审计师.{0,8}(辞职|辞任))",
     1, "该公司股价 · 同板块估值",
     "治理暴雷：先跌为敬，且很容易把整块板块的估值一起拖下来",
     None),
]

# 地震闸门：全球每天几十次小震，没规模没伤亡就不算行业级。
# 「日本近海 4.2 级地震」不推，「台湾 6.8 级地震 / 强震」推。
_QUAKE_OK = re.compile(
    r"magnitude\s*[5-9]|震级\s*[5-9]|M\s*[5-9](\.\d)?\b|"
    r"major earthquake|strong earthquake|强震|巨大地震|大地震|"
    r"海啸|tsunami|"
    r"死亡|伤亡|失联|\bde(ad|aths)\b|killed|injured|missing|rescue",
    re.I,
)
# 空难闸门：真坠机 vs 「模拟器/电影/股市崩盘」这类误伤
_CRASH_OK = re.compile(
    r"plane|aircraft|airliner|jet|flight|jetliner|坠机|坠毁|空难|客机|航班|失事|"
    r"boeing|airbus|波音|空客|crash(ed|es)? (in|into|near|on)|"
    r"killed|dead|death|遇难|死亡",
    re.I,
)
_GATES = {"quake": _QUAKE_OK, "crash": _CRASH_OK}


def impact_of(text):
    """
    判断一条消息是不是「大事件」，以及它会传导到哪些可交易标的。

    返回 (severity, assets, note)
      severity: 0 全球级 / 1 行业级 / None 不是大事件（走原打分）
    命中多条取最严重的那条；同级取命中最靠前的那条（表是按重要性排的）。
    """
    best = None
    for pat, sev, assets, note, gate in IMPACT_RULES:
        if not re.search(pat, text, re.I):
            continue
        if gate:
            g = _GATES.get(gate)
            if g is not None and not g.search(text):
                continue          # 高频事件没够格，当普通新闻处理
        if best is None or sev < best[0]:
            best = (sev, assets, note)
            if sev == 0:
                break             # 已经最严重，没必要再找
    return best if best else (None, "", "")


# 停用词（英文/中文），用于事件指纹
STOP = set("""a an the and or but of to in on for with at by from as is are was were be been
this that these those it its their his her our your my we you they he she i not no nor
says said say will would could should may might can has have had do does did new
after before over under more less than about into out up down""".split())


# ============================================================
# 三、配置
# ============================================================
DEFAULT_CONFIG = {
    "bark_key": "",
    "bark_server": "https://api.day.app",
    "interval_sec": 120,
    "proxy": "",              # 留空=自动读系统代理；"off"=直连
    "push_min_score": 55,     # 低于此分只进界面不推送
    "push_critical_score": 75,
    "push_enabled": True,
    "max_push_per_round": 3,
    "mute_until": "",
    "price_watch": True,      # 价格异动监控（秒级，跟新闻轮询独立）
    "kol_watch": True,        # 大V 推特监控
    "kol_push_min": 60,       # 大V 推文推送线（比新闻高，避免吵）
    "kol_interval_sec": 100,  # 大V 轮询间隔
    "exch_watch": True,       # 交易所公告 + 链上指标
    "exch_interval_sec": 60,  # 公告轮询间隔（这一层拼速度，60 秒）
    "exch_push_max": 3,       # 公告每轮最多推几条
    "exch_push_listing": False,  # 上币/下币类是否推送。默认关：山寨打新跟主流币没关系
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception:
            pass
    return cfg


def save_config(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


# ============================================================
# 四、网络层
# ============================================================
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def detect_system_proxy():
    """读 Windows 注册表里的系统代理（Clash 等）"""
    if os.name != "nt":
        return None
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        enable, _ = winreg.QueryValueEx(k, "ProxyEnable")
        if not enable:
            return None
        server, _ = winreg.QueryValueEx(k, "ProxyServer")
        if not server:
            return None
        if "=" in server:  # 形如 http=127.0.0.1:7897;https=...
            for part in server.split(";"):
                if part.lower().startswith("http="):
                    return "http://" + part.split("=", 1)[1]
        return "http://" + server
    except Exception:
        return None


def build_opener(cfg):
    proxy = (cfg.get("proxy") or "").strip()
    if proxy.lower() == "off":
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if not proxy:
        proxy = detect_system_proxy()
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


def fetch(url, cfg, timeout=18, retries=1, ua=None):
    """抓取，返回 bytes 或 None。
    ua 可覆盖默认浏览器 UA —— SEC EDGAR 要求客户端在 UA 里自报身份，
    用浏览器 UA 打 EDGAR 的接口容易被判成滥用。"""
    opener = build_opener(cfg)
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": ua or _UA,
                "Accept": "application/rss+xml, application/atom+xml, "
                          "application/xml, text/xml, */*",
                "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
            })
            with opener.open(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            last = e
            if i < retries:
                time.sleep(1.2)
    return None


# ============================================================
# 五、解析层
# ============================================================
def strip_tags(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = (s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
          .replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ")
          .replace("&apos;", "'"))
    return re.sub(r"\s+", " ", s).strip()


def parse_date(raw):
    if not raw:
        return None
    raw = strip_tags(raw)
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(raw[:19] if "%z" not in fmt else raw, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            continue
    return None


def parse_rss(data, src):
    """通用 RSS 2.0 / Atom 解析"""
    items = []
    if not data:
        return items
    try:
        # 去掉非法控制字符，否则 ElementTree 会炸
        text = data.decode("utf-8", errors="ignore")
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
        root = ET.fromstring(text)
    except Exception:
        # 兜底：正则粗暴提取
        try:
            txt = data.decode("utf-8", errors="ignore")
        except Exception:
            return items
        for m in re.finditer(r"<item>(.*?)</item>", txt, re.S):
            block = m.group(1)
            t = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", block, re.S)
            l = re.search(r"<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>", block, re.S)
            d = re.search(r"<pubDate>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</pubDate>", block, re.S)
            if t:
                items.append({
                    "title": strip_tags(t.group(1)),
                    "link": strip_tags(l.group(1)) if l else "",
                    "pub": parse_date(d.group(1)) if d else None,
                    "summary": "",
                })
        return items[:40]

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    nodes = root.findall(".//item")
    if not nodes:
        nodes = root.findall(".//atom:entry", ns)

    for it in nodes[:40]:
        def g(tag):
            e = it.find(tag)
            if e is None:
                e = it.find("atom:" + tag, ns)
            return e

        te = g("title")
        title = strip_tags(te.text or "") if te is not None else ""
        if not title:
            continue
        le = g("link")
        link = ""
        if le is not None:
            link = le.text or le.get("href") or ""
        de = g("pubDate")
        if de is None:
            de = g("published")
        if de is None:
            de = g("updated")
        pub = parse_date(de.text) if de is not None and de.text else None
        se = g("description")
        if se is None:
            se = g("summary")
        summary = strip_tags(se.text or "")[:400] if se is not None else ""

        items.append({"title": title, "link": strip_tags(link),
                      "pub": pub, "summary": summary})
    return items


# ============================================================
# 六、打分与方向
# ============================================================
def analyze(text):
    """
    返回 dict:
      score_raw  关键词原始分（上限 60）
      dir_raw    方向分（正=偏多，负=偏空）
      hits       命中的关键词列表 [(词, 权重, 方向, 归类)]
      urgent     是否命中高紧急度
      overrides  方向修正说明
    注意：只用标题打分。摘要里常混着导航和相关推荐，会把分数带偏。
    """
    hits, score, dirs, urgent = [], 0, 0, False
    for pat, w, d, cat in KEYWORDS:
        if re.search(pat, text, re.I):
            hits.append({"cat": cat, "w": w, "dir": d})
            score += w
            dirs += d * w
    if URGENT_PAT.search(text):
        urgent = True

    overrides = []
    for pat, adj, note in DIR_OVERRIDE:
        if re.search(pat, text, re.I):
            if adj:
                dirs += adj
            overrides.append({"note": note, "adj": adj})

    return {
        "score_raw": min(score, 60),
        "dir_raw": dirs,
        "hits": hits,
        "urgent": urgent,
        "overrides": overrides,
    }


def final_score(src_weight, kw_score, source_count):
    """
    总分 = 关键词 60 + 源权威 20 + 跨源确认 20
    跨源确认是核心：1 源 0 分，2 源 10 分，3 源 16 分，4+ 源 20 分
    """
    s_kw = min(kw_score, 60)
    s_src = (src_weight / 10.0) * 20
    if source_count >= 4:
        s_conf = 20
    elif source_count == 3:
        s_conf = 16
    elif source_count == 2:
        s_conf = 10
    else:
        s_conf = 0
    return round(min(100, s_kw + s_src + s_conf), 1)


def direction_label(dir_raw, source_count, score):
    """
    方向只做「倾向提示」，不做建议。
    要求：方向分足够大 + 至少 2 源，才给明确倾向，否则「需判断」。
    """
    if score < 45:
        return "低信号", "neutral"
    if source_count < 2:
        if abs(dir_raw) >= 30:
            return "单一来源·待验证", "neutral"
        return "单一来源", "neutral"
    if abs(dir_raw) < 18:
        return "多空分歧", "neutral"
    if dir_raw <= -18:
        return "偏空", "bear"
    return "偏多", "bull"


# ============================================================
# 七、事件指纹与聚类（交叉验证）
# ============================================================
TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z\-']{2,}|[\u4e00-\u9fa5]{2,}")

# 高频专有名词：出现在几乎每条新闻里，不能用来判断「是不是同一件事」
COMMON_ENT = set("""bitcoin ethereum crypto cryptocurrency blockchain market markets
price prices trading trader traders token tokens coin coins exchange exchanges
the a an this that these those new report reports news update today week
us u.s america american china chinese global world fund funds bank banks
monday tuesday wednesday thursday friday saturday sunday
january february march april may june july august september october november december
ceo inc ltd corp company companies group data year years day days time
million billion trillion percent first second third last next more most
""".split())


def entities(title):
    """提取标题里的专有名词（首字母大写的词），用来判断是否同一事件"""
    words = re.findall(r"\b[A-Z][A-Za-z0-9\-]{1,}\b", title or "")
    out = set()
    for w in words:
        lw = w.lower().strip("-")
        if len(lw) >= 2 and lw not in COMMON_ENT:
            out.add(lw)
    return out


def tokenize(title):
    toks = [t.lower() for t in TOKEN_RE.findall(title or "")]
    return set(t for t in toks if t not in STOP and len(t) > 2)


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


def fingerprint(title):
    toks = sorted(tokenize(title))
    key = "|".join(toks[:12]) if toks else (title or "")[:60]
    return hashlib.md5(key.encode("utf-8", "ignore")).hexdigest()[:16]


def cluster_items(items):
    """
    把同一事件的多源报道合并。
    核心判据：共享「罕见专有名词」的权重和。
      - 每个实体的权重 = 1 / 它在多少条新闻里出现过（越罕见越重要）
      - OpenAI 只出现在 2 条新闻里 → 权重 0.5；Binance 出现在 5 条里 → 0.2
      - 共享权重和 >= 0.75 才认为是同一件事
    辅助判据：Jaccard >= 0.45（几乎一模一样的标题）
    约束：同源的两条不同新闻不合并，除非相似度 >= 0.55。
    """
    # 先统计每个实体的文档频率
    df = {}
    for it in items:
        for e in (it.get("_ents") or set()):
            df[e] = df.get(e, 0) + 1

    clusters = []
    for it in items:
        toks = it["_toks"]
        ents = it.get("_ents") or set()
        best, best_w, best_sim = None, 0.0, 0.0
        for c in clusters:
            my_src = it.get("src_id")
            same_src = bool(my_src) and any(
                x.get("src_id") == my_src for x in c["items"])
            sim = jaccard(toks, c["_toks"])
            if same_src and sim < 0.55:
                continue
            # 只跟簇内单条比较，防止实体集合膨胀后越并越松
            shared_w = 0.0
            for x in c["items"]:
                w = sum(1.0 / max(1, df.get(e, 1))
                        for e in (ents & (x.get("_ents") or set())))
                if w > shared_w:
                    shared_w = w
            rank = shared_w * 2 + sim
            if rank > best_w * 2 + best_sim:
                best, best_w, best_sim = c, shared_w, sim
        hit = False
        if best is not None:
            if best_w >= 0.70 or best_sim >= 0.45:
                hit = True
        if hit:
            best["items"].append(it)
            best["_toks"] = best["_toks"] | toks
            best["_ents"] = best["_ents"] | ents
        else:
            clusters.append({"items": [it], "_toks": set(toks),
                             "_ents": set(ents)})
    return clusters


# ============================================================
# 八、存储
# ============================================================
def init_db():
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.execute("""CREATE TABLE IF NOT EXISTS seen (
        fp TEXT PRIMARY KEY, ts INTEGER, pushed INTEGER DEFAULT 0,
        title TEXT, score REAL, dir TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fp TEXT, ts INTEGER, title TEXT, score REAL,
        dir TEXT, srcs TEXT, nsrc INTEGER, hits TEXT, link TEXT,
        theme TEXT, dscore INTEGER, pub TEXT)""")
    # 老库升级
    cols = [r[1] for r in con.execute("PRAGMA table_info(events)").fetchall()]
    if "theme" not in cols:
        con.execute("ALTER TABLE events ADD COLUMN theme TEXT")
    if "dscore" not in cols:
        con.execute("ALTER TABLE events ADD COLUMN dscore INTEGER")
    if "pub" not in cols:
        con.execute("ALTER TABLE events ADD COLUMN pub TEXT")
    con.execute("CREATE INDEX IF NOT EXISTS i_ev_ts ON events(ts DESC)")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS u_ev_fp ON events(fp)")
    # 日历提醒记录：记住哪个事件已经推过哪一档，避免重复轰炸
    con.execute("""CREATE TABLE IF NOT EXISTS cal_reminded (
        eid TEXT, stage TEXT, at TEXT, ts INTEGER,
        PRIMARY KEY (eid, stage))""")
    # 大V 推文：见过哪些（去重）+ 抓到过什么（界面展示）
    con.execute("""CREATE TABLE IF NOT EXISTS kol_seen (
        tweet_id TEXT PRIMARY KEY, handle TEXT, ts INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS kol_posts (
        tweet_id TEXT PRIMARY KEY,
        handle TEXT, name TEXT, tier TEXT, role TEXT,
        text TEXT, url TEXT, ts INTEGER, score REAL, dir TEXT,
        likes INTEGER, rts INTEGER, followers INTEGER,
        reasons TEXT, hits TEXT, coins TEXT, seen_at INTEGER)""")
    con.execute("CREATE INDEX IF NOT EXISTS i_kol_ts ON kol_posts(ts DESC)")
    # 交易所公告：见过哪些（去重）+ 抓到过什么（界面展示）
    con.execute("""CREATE TABLE IF NOT EXISTS exch_seen (
        aid TEXT PRIMARY KEY, src TEXT, ts INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS exch_items (
        aid TEXT PRIMARY KEY, src TEXT, title TEXT, kind TEXT,
        score REAL, dir INTEGER, coins TEXT, url TEXT,
        ts INTEGER, seen_at INTEGER)""")
    con.execute("CREATE INDEX IF NOT EXISTS i_exch_ts ON exch_items(ts DESC, seen_at DESC)")
    # 稳定币/杠杆/溢价的「上一次状态」，用来做状态机：只在状态翻转时推
    con.execute("""CREATE TABLE IF NOT EXISTS exch_state (
        k TEXT PRIMARY KEY, v TEXT, at INTEGER)""")
    con.commit()
    return con


# ============================================================
# 九、推送
# ============================================================
# ============================================================
# 九·零、美股时段时钟（2026-12-06 起美股进入「23×5」）
# ------------------------------------------------------------
# 事实（查过，不是估的）：
#   2026-12-06 美东周日晚 21:00 起，Nasdaq / NYSE Arca / Cboe EDGX / MEMX /
#   24X 五家交易所启动「每周 5 天 × 每天 23 小时」，只剩美东 20:00-21:00
#   一小时休市（系统维护 + 清算）。交易周 = 美东周日 21:00 → 周五 20:00。
#   四段（美东）：夜盘 21:00-04:00 / 盘前 04:00-09:30 /
#                 常规 09:30-16:00 / 盘后 16:00-20:00
#
# 为什么推送要带这一行：
#   「美国半夜出事，美股要等十几小时才开盘」这句话现在已经不成立了 ——
#   美股不再关门。真正的不对称换了个位置：不是「开没开市」，是「这段有几个人」。
#   夜盘的参与者以做市商和算法为主，机构基本不在，买卖价差明显更宽。
#   同一颗消息在薄流动性里容易把价格砸过头，等美东白天人回来再修复 —— 窗口在这。
#   反过来也一样：夜盘里追进去，很可能追在一个没人接的价位上。
# ============================================================
def _nth_dow(year, month, weekday, n):
    """该月第 n 个某星期几，返回「日」这个整数（weekday: 0=周一 … 6=周日）。
    注意不能叫 _nth_weekday —— 下面日历那节有个同名函数返回的是 datetime，
    同名会把这里覆盖掉，报 TypeError。"""
    d = datetime(year, month, 1)
    first = 1 + (weekday - d.weekday()) % 7
    return first + 7 * (n - 1)


def _us_offset_hours(dt_utc):
    """美东相对 UTC 的偏移小时数：-4 = 夏令时(EDT)，-5 = 冬令时(EST)。
    不依赖 tzdata（Windows/精简镜像上可能没有），按美国现行规则直接算：
    DST = 3 月第二个周日 02:00 起，到 11 月第一个周日 02:00 止。"""
    y = dt_utc.year
    start = datetime(y, 3, _nth_dow(y, 3, 6, 2), 7, tzinfo=timezone.utc)   # 02:00 EST
    end = datetime(y, 11, _nth_dow(y, 11, 6, 1), 6, tzinfo=timezone.utc)   # 02:00 EDT
    return -4 if start <= dt_utc < end else -5


US_PHASES = {
    # key: (中文, 流动性)
    "night":   ("夜盘", "薄"),
    "pre":     ("盘前", "中"),
    "regular": ("常规", "厚"),
    "post":    ("盘后", "中"),
    "halt":    ("维护休市", "无"),
    "weekend": ("周末休市", "无"),
}


def _et(dt_utc):
    return dt_utc.astimezone(timezone(timedelta(hours=_us_offset_hours(dt_utc))))


def _et_naive_to_utc(naive_et, ref_utc):
    """把一个「美东墙上时间」换算成 UTC 时刻。
    跨 DST 那天直接用当前偏移会差一小时，所以按目标时刻的偏移再校正一次。"""
    off = _us_offset_hours(ref_utc)
    guess = (naive_et - timedelta(hours=off)).replace(tzinfo=timezone.utc)
    off2 = _us_offset_hours(guess)
    if off2 != off:
        guess = (naive_et - timedelta(hours=off2)).replace(tzinfo=timezone.utc)
    return guess


def us_session(now=None):
    """
    返回 dict：key/phase/liquidity/next_in(距离开盘秒)/label(可直接进推送)
    now 用 UTC aware datetime，方便测试时传固定时刻。
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    et = _et(now)
    wd, h = et.weekday(), et.hour + et.minute / 60.0

    # 周末：周五 20:00 之后 → 周日 21:00 之前，全停
    if (wd == 4 and h >= 20) or wd == 5 or (wd == 6 and h < 21):
        key = "weekend"
    elif 20 <= h < 21:
        key = "halt"
    elif h >= 21 or h < 4:
        key = "night"
    elif h < 9.5:
        key = "pre"
    elif h < 16:
        key = "regular"
    else:
        key = "post"

    # 休息中：下一次开盘是美东 21:00（夜盘起点）
    if key == "halt":
        nxt = et.replace(hour=21, minute=0, second=0, microsecond=0)
    elif key == "weekend":
        days = (6 - wd) % 7               # 到本周日；周日当天就是 0
        nxt = (et + timedelta(days=days)).replace(
            hour=21, minute=0, second=0, microsecond=0)
        if nxt <= et:                     # 已经过了周日晚 21:00
            nxt = nxt + timedelta(days=7)
    else:
        # 正在交易：告诉你「人最齐」的常规时段还有多久
        nxt = et.replace(hour=9, minute=30, second=0, microsecond=0)
        if et >= nxt or wd >= 5:
            nxt = nxt + timedelta(days=1)
            while nxt.weekday() >= 5:
                nxt = nxt + timedelta(days=1)
    secs = max(0, int((_et_naive_to_utc(nxt.replace(tzinfo=None), now) - now)
                      .total_seconds()))

    phase, liq = US_PHASES[key]
    if key == "regular":
        label = "⏱ 美股常规时段（流动性厚，人最齐）"
    elif key == "night":
        label = "⏱ 美股夜盘（流动性薄，机构基本不在）· 距常规时段 %s" % _fmt_span(secs)
    elif key == "pre":
        label = "⏱ 美股盘前（流动性中）· 距常规时段 %s" % _fmt_span(secs)
    elif key == "post":
        label = "⏱ 美股盘后（流动性中）· 距常规时段 %s" % _fmt_span(secs)
    else:
        label = "⏱ 美股%s · 距开盘 %s" % (phase, _fmt_span(secs))
    return {"key": key, "phase": phase, "liquidity": liq,
            "next_in": secs, "label": label}


def _fmt_span(secs):
    secs = int(secs)
    d, r = divmod(secs, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    if d:
        return "%dd %dh" % (d, h)
    if h:
        return "%dh%02dm" % (h, m)
    return "%dm" % m


def market_footer(now=None):
    """推送末尾那一行。没算出东西就返回空串，绝不让它把推送搞挂。"""
    try:
        return us_session(now)["label"]
    except Exception:
        return ""



# 推送出站安检（2026-12-08 加固）
# ------------------------------------------------------------
# 威胁模型说清楚：Bark 的设计是「谁拿到 key 谁就能推」，它不验证发送方身份。
# 所以两件事必须自己做：
#   1. 我们发出的链接只指向白名单域名 —— 防 RSS 源被投毒后推钓鱼链接
#   2. 每条推送带一个校验暗号 —— 你认暗号，没有或不对就是别人伪造的
# 暗号只存在 GitHub Secret 里，GitHub 的 API 读不到 Secret 明文，
# 攻击者必须拿到能改 workflow 的 PAT 才能把它套出来。所以那条 PAT 一定要删。
# ============================================================
_PUSH_HOSTS = set()
try:
    for _s in SOURCES:
        _h = urllib.parse.urlparse(_s.get("url", "")).hostname or ""
        if _h:
            h = _h.lower()
            _PUSH_HOSTS.add(h)
            # RSS 里的链接有时带 www、有时不带，两种都要认
            if h.startswith("www."):
                _PUSH_HOSTS.add(h[4:])
except Exception:
    pass
_PUSH_HOSTS.update(("x.com", "twitter.com", "mobile.x.com", "www.x.com"))

_RE_PUSH_URL = re.compile(r'https?://[^\s<>"\'（）【】]+', re.I)


def _host_allowed(host):
    h = (host or "").lower().rstrip(".")
    if not h:
        return False
    for a in _PUSH_HOSTS:
        if h == a or h.endswith("." + a):
            return True
    return False


def safe_push_url(u):
    """跳转链接只放行 https + 白名单域名，其余一律不跳。"""
    if not u:
        return None
    try:
        p = urllib.parse.urlparse(u.strip())
        if p.scheme != "https" or not _host_allowed(p.hostname):
            return None
        return u.strip()
    except Exception:
        return None


def sanitize_push_body(text):
    """正文里的链接逐个过白名单，可疑的当场拦掉并留痕。"""
    def _sub(m):
        u = m.group(0)
        try:
            p = urllib.parse.urlparse(u)
            if p.scheme == "https" and _host_allowed(p.hostname):
                return u
        except Exception:
            pass
        return "[已拦截可疑链接]"

    return _RE_PUSH_URL.sub(_sub, text or "")


def push_body(cfg, body, footer=True):
    """推文正文的最终形态：洗掉可疑链接 → 补美股时段 → 盖校验码。
    单独抽出来是为了能测 —— 校验码必须在最后一行，顺序不能乱。"""
    body = sanitize_push_body(body)
    if footer:
        ft = market_footer()
        if ft:
            body = "%s\n%s" % (body, ft)
    sig = (cfg.get("bark_sig") or "").strip()
    if sig:
        body = "%s\n\n🛡 校验码：%s" % (body, sig)
    return body


def bark_push(cfg, title, body, level="active", sound="bell", group="消息雷达",
              url=None, footer=True):
    """footer=True 时自动补一行美股时段 —— 每条消息都自带「现在这段有没有人」。
    断链告警、心跳这类运维消息传 footer=False，不掺噪音。"""
    key = (cfg.get("bark_key") or "").strip()
    if not key:
        return False, "未配置 Bark Key"
    server = (cfg.get("bark_server") or "https://api.day.app").rstrip("/")

    # 出站安检：先洗正文，再补时段，最后盖校验暗号（暗号必须留在最后一行）
    body = push_body(cfg, body, footer)
    url = safe_push_url(url)

    payload = {
        "title": title,
        "body": body,
        "group": group,
        "level": level,
        "sound": sound,
        "isArchive": 1,
    }
    if url:
        payload["url"] = url
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        "%s/%s" % (server, key), data=data,
        headers={"Content-Type": "application/json; charset=utf-8"})

    # Bark 是国内服务：走代理反而会 SSL EOF。所以先直连，失败才退回代理。
    # （这个坑踩过：代理开着的时候推送全挂，界面显示"已推送"但手机没响）
    attempts = [("直连", urllib.request.build_opener(urllib.request.ProxyHandler({}))),
                ("代理", build_opener(cfg))]
    last = ""
    for tag, op in attempts:
        try:
            with op.open(req, timeout=12) as r:
                resp = json.loads(r.read().decode("utf-8", "ignore"))
                if resp.get("code") == 200:
                    return True, tag
                return False, json.dumps(resp, ensure_ascii=False)[:200]
        except Exception as e:
            last = "%s: %s" % (tag, str(e)[:120])
    return False, last


# ============================================================
# 九点五、价格异动监控（真正的实时 —— 新闻永远慢一步，价格不会）
# ============================================================
# 逻辑：RSS 端到端 3~15 分钟，崩盘时等新闻写出来，跌幅已经走完大半。
#      价格是领先指标 —— 先砸，新闻后解释原因。所以单独开一条秒级通道。
PRICE_SYMBOLS = [("BTCUSDT", "BTC"), ("ETHUSDT", "ETH"), ("SOLUSDT", "SOL")]
PRICE_POLL = 45          # 轮询秒数

# (窗口分钟, 触发阈值%, 推送等级, 声音, 名称)
PRICE_TRIGGERS = [
    (5,  1.20, "active",        "bell",  "5 分钟急动"),
    (15, 2.50, "timeSensitive", "bell",  "15 分钟加速"),
    (60, 4.00, "critical",      "alarm", "1 小时大幅异动"),
]
# 等级高低，用于「升级才重推」
PRICE_LEVEL_RANK = {"active": 1, "timeSensitive": 2, "critical": 3}

_PRICE_LAST = {}         # symbol -> 上次推送信息
_PRICE_SNAP = {}         # symbol -> 最新快照（给界面用）
_PRICE_LOCK = threading.Lock()


def _klines(cfg, symbol, interval="1m", limit=90):
    """拉 K 线。只拉 90 根，流量极小（约 6KB）。"""
    url = ("https://api.binance.com/api/v3/klines"
           "?symbol=%s&interval=%s&limit=%d" % (symbol, interval, limit))
    raw = fetch(url, cfg, timeout=12, retries=0)
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return None


def analyze_price(kl):
    """
    从 1 分钟 K 线算窗口涨跌幅与量能。
    最后一根是未完成 K 线，其 close 就是现价。
    """
    if not kl or len(kl) < 62:
        return None
    closes = [float(k[4]) for k in kl]
    vols = [float(k[5]) for k in kl]
    px = closes[-1]
    out = {"px": px, "chg": {}, "vol_ratio": 1.0}
    for m in (5, 15, 60):
        if len(closes) > m:
            base = closes[-1 - m]
            out["chg"][m] = ((px / base - 1) * 100) if base else 0.0
    # 量能：最近 5 根完整 K 线 vs 前 55 根均量
    recent = sum(vols[-6:-1]) / 5.0 if len(vols) >= 6 else 0.0
    base_avg = sum(vols[-61:-6]) / 55.0 if len(vols) >= 61 else recent
    out["vol_ratio"] = (recent / base_avg) if base_avg > 0 else 1.0
    out["hi"] = max(float(k[2]) for k in kl[-61:])
    out["lo"] = min(float(k[3]) for k in kl[-61:])
    return out


def pick_price_hit(info, now=None):
    """
    返回最严重的一个触发（没有则 None）。
    5 分钟档要求放量 —— 否则就是插针噪音，天天响没意义。
    """
    chg = info.get("chg") or {}
    vr = info.get("vol_ratio") or 1.0
    best = None
    for m, thr, level, sound, label in PRICE_TRIGGERS:
        c = chg.get(m)
        if c is None:
            continue
        if abs(c) < thr:
            continue
        if m == 5 and vr < 1.8:
            continue          # 不放量的 5 分钟抖动，不推
        hit = {"m": m, "chg": c, "level": level, "sound": sound, "label": label}
        if best is None or PRICE_LEVEL_RANK[level] > PRICE_LEVEL_RANK[best["level"]]:
            best = hit
    return best


def _fmt_px(v):
    if v >= 1000:
        return "{:,.1f}".format(v)
    if v >= 1:
        return "{:,.2f}".format(v)
    return "{:,.4f}".format(v)


def _recent_news_hint(minutes=45):
    """价格异动时，顺手带上同期消息 —— 这是最有用的部分。"""
    try:
        evs = RADAR.recent_events(limit=12)
    except Exception:
        return ""
    cutoff = time.time() - minutes * 60
    hits = [e for e in evs if (e.get("ts") or 0) >= cutoff and e.get("score", 0) >= 45]
    if not hits:
        return ""
    hits.sort(key=lambda x: -x.get("score", 0))
    lines = []
    for e in hits[:2]:
        lines.append("· " + (e["title"] or "")[:70])
    return "\n".join(lines)


def check_prices(cfg, force_push=False):
    """
    跑一轮价格检查。返回本轮推送条数。
    force_push=True 时忽略冷却（自检/手动测试用）。
    """
    sent = 0
    for symbol, name in PRICE_SYMBOLS:
        kl = _klines(cfg, symbol)
        if not kl:
            continue
        info = analyze_price(kl)
        if not info:
            continue
        info["name"] = name
        info["ts"] = time.time()
        with _PRICE_LOCK:
            _PRICE_SNAP[name] = info

        hit = pick_price_hit(info)
        if not hit:
            continue

        # 冷却：同币同方向，3 分钟内不重复；除非等级升级
        key = (name, "up" if hit["chg"] > 0 else "down")
        prev = _PRICE_LAST.get(key)
        nowts = time.time()
        if prev and not force_push:
            if nowts - prev["ts"] < 180 and \
               PRICE_LEVEL_RANK[hit["level"]] <= PRICE_LEVEL_RANK[prev["level"]]:
                continue

        # 深夜（0-7 点）只推 critical —— 别为 1% 的抖动把人吵醒
        hour = datetime.now(BJT).hour
        if 0 <= hour < 7 and hit["level"] != "critical" and not force_push:
            continue

        chg = hit["chg"]
        arrow = "🔴" if chg < 0 else "🟢"
        word = "急跌" if chg < 0 else "急涨"
        title = "%s %s %s %.1f%%" % (arrow, name, word, abs(chg))

        parts = ["现价 " + _fmt_px(info["px"])]
        seg = []
        for m, lab in ((5, "5分钟"), (15, "15分钟"), (60, "1小时")):
            c = info["chg"].get(m)
            if c is not None:
                seg.append("%s %+.2f%%" % (lab, c))
        parts.append("　".join(seg))
        vr = info.get("vol_ratio") or 1
        if vr >= 2:
            parts.append("量能 %.1f 倍（%s）" % (vr, "放量" if chg < 0 else "放量拉升"))
        elif vr < 0.8:
            parts.append("量能 %.1f 倍（缩量，可能插针）" % vr)
        else:
            parts.append("量能 %.1f 倍（正常）" % vr)

        news = _recent_news_hint()
        if news:
            parts.append("── 同期消息 ──\n" + news)

        if chg < 0:
            parts.append("提示：急跌时别急着接，等第一根 5 分钟 K 线收完再看。"
                         "若 15 分钟内跌幅扩大到 3%，通常是强平连锁。")
        else:
            parts.append("提示：急涨警惕假突破，看能否站住 15 分钟。"
                         "空单此时最容易被扫。")

        body = "\n".join(parts)
        ok, msg = bark_push(cfg, title, body, level=hit["level"],
                            sound=hit["sound"], group="价格异动")
        if ok:
            sent += 1
            _PRICE_LAST[key] = {"ts": nowts, "level": hit["level"], "chg": chg}
            try:
                RADAR.push_log(title, body)
            except Exception:
                pass
    return sent


def price_worker():
    """独立线程：每 PRICE_POLL 秒跑一次，跟新闻轮询互不干扰。"""
    time.sleep(6)                      # 让新闻首轮先跑，别抢代理
    while True:
        try:
            if RADAR.cfg.get("push_enabled", True) and \
               RADAR.cfg.get("price_watch", True):
                check_prices(RADAR.cfg)
            else:
                # 关闭推送也要更新界面快照
                for symbol, name in PRICE_SYMBOLS:
                    kl = _klines(RADAR.cfg, symbol)
                    info = analyze_price(kl) if kl else None
                    if info:
                        info["name"] = name
                        info["ts"] = time.time()
                        with _PRICE_LOCK:
                            _PRICE_SNAP[name] = info
        except Exception as e:
            RADAR.state["last_error"] = "price: " + str(e)[:160]
        time.sleep(PRICE_POLL)


def kol_worker():
    """
    独立线程：大V 推特轮询。
    跟新闻/价格线程分开 —— X 抓取偶尔要 20 秒，塞进主轮会把新闻拖慢。
    """
    time.sleep(12)                     # 让新闻和价格先起
    first = True
    while True:
        try:
            if RADAR.cfg.get("kol_watch", True):
                RADAR.kol_round(first=first)
        except Exception as e:
            RADAR.state["kol_error"] = str(e)[:160]
        # 必须放在 try 外面：哪怕这一轮炸了，也不能让 first 永远是 True
        # （否则基线永远建不完，永远不推送 —— 这个坑踩过）
        first = False
        try:
            iv = int(RADAR.cfg.get("kol_interval_sec", 100))
        except Exception:
            iv = 100
        time.sleep(max(60, iv))


def exch_worker():
    """
    独立线程：交易所公告轮询。

    间隔 60 秒 —— 公告是最需要「快」的一层，上币消息出来 30 秒内币价就动了。
    但也不能太快：这几个接口会限流，连续打会返回空。
    """
    time.sleep(6)                      # 让新闻先起，错开代理压力
    while True:
        try:
            if RADAR.cfg.get("exch_watch", True):
                RADAR.exch_round()
        except Exception as e:
            RADAR.state["exch_error"] = str(e)[:160]
        try:
            iv = int(RADAR.cfg.get("exch_interval_sec", 60))
        except Exception:
            iv = 60
        time.sleep(max(45, iv))


# ============================================================
# 十、事件日历
# ============================================================
# 两条腿：
#   1. calendar.json —— 手工维护的精确日期（议息、CPI、非农、大交割）
#   2. auto_events() —— 周期性规则自动生成（每周五期权交割、每周四初请、
#      每月非农、每月期权月度交割），日历文件过期也不会哑
CAL_PATH = os.path.join(APP_DIR, "calendar.json")

# 类型 → 图标与默认影响度
CAL_KINDS = {
    "议息": "🏛", "通胀": "📈", "就业": "👷", "期权": "⏳",
    "ETF": "💰", "解锁": "🔓", "央行": "🌏", "数据": "📊",
    "政策": "📜", "其他": "•",
}

# 三档提醒：距离事件多久推，推什么话
CAL_STAGES = [
    (15 * 60, "15m", "15 分钟后", "critical", "alarm"),
    (2 * 3600, "2h", "2 小时内", "timeSensitive", "bell"),
    (24 * 3600, "24h", "今天", "active", "bell"),
]


def load_calendar():
    """读手工日历。文件坏了不崩，只是这条腿瘸了。"""
    try:
        with open(CAL_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        evs = d.get("events", [])
    except Exception:
        return []
    out = []
    for e in evs:
        try:
            at = datetime.strptime(e["at"], "%Y-%m-%dT%H:%M").replace(tzinfo=BJT)
        except Exception:
            continue
        out.append({
            "id": e.get("id") or hashlib.md5(
                (e.get("title", "") + e["at"]).encode()).hexdigest()[:10],
            "at": at,
            "title": e.get("title", ""),
            "kind": e.get("kind", "其他"),
            "impact": int(e.get("impact", 1)),
            "note": e.get("note", ""),
            "coins": e.get("coins", "全市场"),
            "auto": False,
        })
    return out


def _last_friday(year, month):
    """某月最后一个周五 —— 季度大交割日"""
    d = datetime(year, month, 28, tzinfo=BJT)
    d += timedelta(days=4)
    d = d.replace(day=1) - timedelta(days=1)
    while d.weekday() != 4:
        d -= timedelta(days=1)
    return d


def _nth_weekday(year, month, weekday, n):
    """某月第 n 个某星期几。weekday: 0=周一 4=周五"""
    d = datetime(year, month, 1, tzinfo=BJT)
    add = (weekday - d.weekday()) % 7
    d += timedelta(days=add + 7 * (n - 1))
    return d


# 美国联邦固定假日（月, 日）。这些日子不会发布就业/通胀数据，
# 撞上就顺延到下一个工作日 —— 否则会报出「元旦发非农」这种错。
US_FIXED_HOLIDAYS = {
    (1, 1),    # 元旦
    (6, 19),   # 六月节
    (7, 4),    # 独立日
    (11, 11),  # 退伍军人节
    (12, 25),  # 圣诞
}


def _first_friday_skip_holiday(year, month):
    """当月第一个周五；如果撞上固定假日，顺延一周（非农就是这么处理的）"""
    d = _nth_weekday(year, month, 4, 1)
    for _ in range(3):
        if (d.month, d.day) not in US_FIXED_HOLIDAYS:
            return d
        d += timedelta(days=7)
    return d


def auto_events(days=30):
    """
    周期性事件自动生成。这些日期是规则确定的，不用手工维护。
    注意：全部按北京时间算。
    """
    now = datetime.now(BJT)
    out = []
    seen_ids = set()

    def add(eid, at, title, kind, impact, note, coins="全市场"):
        if eid in seen_ids:
            return
        seen_ids.add(eid)
        out.append({"id": eid, "at": at, "title": title, "kind": kind,
                    "impact": impact, "note": note, "coins": coins,
                    "auto": True})

    for i in range(days):
        d = now + timedelta(days=i)
        base = d.replace(hour=0, minute=0, second=0, microsecond=0)

        # ---- 每周五 16:00 Deribit 期权交割 ----
        if d.weekday() == 4:
            at = base.replace(hour=16)
            lf = _last_friday(d.year, d.month)
            if lf.date() == d.date():
                quarter = d.month in (3, 6, 9, 12)
                if quarter:
                    add("opt-q-%s" % d.strftime("%Y%m%d"), at,
                        "季度期权大交割（%s）" % d.strftime("%m/%d"),
                        "期权", 3,
                        "每季度最大一次交割，盘口会明显变薄，交割前后容易插针。"
                        "手工日历里有具体持仓量时以那个为准。", "BTC / ETH")
                else:
                    add("opt-m-%s" % d.strftime("%Y%m%d"), at,
                        "期权月度交割（%s）" % d.strftime("%m/%d"),
                        "期权", 2,
                        "每月最后一个周五的月度交割，持仓量大于普通周度。", "BTC / ETH")
            else:
                add("opt-w-%s" % d.strftime("%Y%m%d"), at,
                    "期权周度交割（%s）" % d.strftime("%m/%d"),
                    "期权", 1,
                    "每周五 16:00 交割，规模小，通常只影响当天的短线波动。", "BTC / ETH")

        # ---- 每周四 21:30 初请失业金 ----
        if d.weekday() == 3:
            add("jobless-%s" % d.strftime("%Y%m%d"), base.replace(hour=21, minute=30),
                "美国初请失业金人数", "就业", 1,
                "每周固定数据。连续几周抬升才说明就业在恶化，单周不用看。")

        # ---- 每月非农（第一个周五；撞假日顺延，元旦不会发非农）----
        if d.weekday() == 4:
            nfp_day = _first_friday_skip_holiday(d.year, d.month)
            if nfp_day.date() == d.date():
                add("nfp-%s" % d.strftime("%Y%m"), base.replace(hour=21, minute=30),
                    "美国非农就业报告 + 失业率", "就业", 3,
                    "每月最重要的就业数据。就业强 → 加息预期升温 → 短期利空；"
                    "就业崩 → 衰退交易，先跌后涨。看的是「预期差」不是绝对值。")

    return out


def calendar_events(days=14):
    """合并手工日历 + 自动生成，只留未来的，按时间排序"""
    now = datetime.now(BJT)
    horizon = now + timedelta(days=days)
    evs = load_calendar() + auto_events(days=days)
    # 去重：同一天同一类型同一时刻，手工的优先
    out, seen = [], set()
    for e in sorted(evs, key=lambda x: (x["at"], -x["impact"])):
        key = (e["at"].strftime("%Y%m%d%H%M"), e["kind"])
        if key in seen:
            continue
        seen.add(key)
        if now - timedelta(minutes=30) <= e["at"] <= horizon:
            out.append(e)
    return out


# ============================================================
# 十一、主循环
# ============================================================
class Radar:
    def __init__(self):
        self.cfg = load_config()
        self.db = init_db()
        self.lock = threading.Lock()
        self.state = {
            "running": False,
            "last_round": None,
            "last_error": "",
            "rounds": 0,
            "pushed": 0,
            "baseline_done": False,
            "sources": {},
            "proxy": "",
        }
        self.events_cache = []
        try:
            n = self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            if n > 0:
                self.state["baseline_done"] = True
        except Exception:
            pass
        # 大V 基线：重启时库里已有推文，就不该再「建基线」，否则重启后永远不推
        try:
            n = self.db.execute("SELECT COUNT(*) FROM kol_posts").fetchone()[0]
            if n > 0:
                self.state["kol_baseline_done"] = True
        except Exception:
            pass

    # ---------- 抓取 ----------
    def fetch_all(self):
        results = {}
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = {ex.submit(fetch, s["url"], self.cfg): s for s in SOURCES}
            for f in as_completed(futs):
                s = futs[f]
                try:
                    data = f.result()
                except Exception:
                    data = None
                ok = bool(data)
                items = parse_rss(data, s) if ok else []
                results[s["id"]] = {"src": s, "ok": ok, "items": items,
                                    "n": len(items)}
        return results

    # ---------- 日历提醒 ----------
    def check_calendar(self):
        """
        事件前 T-24h / T-2h / T-15m 三档提醒。
        规则：
          · 找到第一个「时间上匹配」的档位，推过就整条跳过 —— 不降级重复推
          · 1 星事件（美股开盘、初请、周度交割）只在 15 分钟档推，否则天天响
          · 深夜（0–7 点）1 星事件不推
          · 3 星用 critical + 闹钟声，穿透手机静音
        """
        now = datetime.now(BJT)
        evs = calendar_events(days=7)
        # 同一时刻撞车（比如 CPI 和初请都在 21:30），只提醒影响最大的那条
        best = {}
        for e in evs:
            k = e["at"].strftime("%Y%m%d%H%M")
            if k not in best or e["impact"] > best[k]["impact"]:
                best[k] = e
        evs = list(best.values())
        done = set(x[0] for x in self.db.execute(
            "SELECT eid||'|'||stage FROM cal_reminded").fetchall())
        pushed = 0

        for e in evs:
            dt = (e["at"] - now).total_seconds()
            if dt < 0 or dt > 24 * 3600:
                continue

            stage = None
            for secs, sid, label, level, sound in CAL_STAGES:
                if dt <= secs:
                    if (e["id"] + "|" + sid) in done:
                        break          # 这档推过了，不再往宽的方向补推
                    stage = (sid, label, level, sound)
                    break
            if not stage:
                continue

            sid, label, level, sound = stage

            # 低影响事件降噪
            if e["impact"] <= 1:
                if sid != "15m":
                    continue
                if 0 <= e["at"].hour < 7:
                    continue

            icon = CAL_KINDS.get(e["kind"], "•")
            stars = "★" * e["impact"] + "☆" * (3 - e["impact"])
            # 「今天/明天」要按自然日判断，不能只看 24 小时 —— 20 小时后可能已经跨天
            if sid == "24h":
                label = "今天" if e["at"].date() == now.date() else "明天"
            head = "%s %s %s · %s" % (icon, label, e["at"].strftime("%H:%M"),
                                      e["title"][:26])
            body = "%s  %s\n%s\n%s" % (
                stars, e["title"],
                ("涉及：" + e["coins"]) if e["coins"] else "",
                (e["note"][:150] if e["note"] else ""))
            body += "\n\n操作提示：公布前 30 分钟流动性最差，别在数据出来的瞬间开仓；等第一根 5 分钟 K 线走完再判断方向。"

            # 只有 3 星才用闹钟声穿透静音；1-2 星用普通提示，别把人吵醒
            if e["impact"] >= 3:
                level, sound = "critical", "alarm"
            elif e["impact"] == 2:
                level, sound = "timeSensitive", "bell"
            else:
                level, sound = "active", "bell"

            ok, _ = bark_push(self.cfg, head, body, level, sound,
                              "事件日历", None)
            if ok:
                try:
                    self.db.execute(
                        "INSERT OR REPLACE INTO cal_reminded(eid,stage,at,ts) "
                        "VALUES(?,?,?,?)",
                        (e["id"], sid, e["at"].strftime("%Y-%m-%d %H:%M"),
                         int(time.time())))
                except Exception:
                    pass
                pushed += 1
                time.sleep(0.3)

        if pushed:
            self.db.commit()
            with self.lock:
                self.state["pushed"] += pushed
        return pushed

    # ---------- 一轮 ----------
    def run_round(self, first=False):
        t0 = time.time()
        # 日历提醒先跑：它不依赖网络，抓新闻失败也得能提醒
        if self.cfg.get("push_enabled", True):
            try:
                self.check_calendar()
            except Exception as ex:
                self.state["last_error"] = "日历提醒异常：%s" % ex

        fetched = self.fetch_all()

        src_stat = {}
        all_items = []
        for sid, r in fetched.items():
            src_stat[sid] = {"name": r["src"]["name"], "ok": r["ok"],
                             "n": r["n"], "weight": r["src"]["weight"]}
            for it in r["items"]:
                title = it["title"]
                if not title or len(title) < 8:
                    continue
                it["src"] = r["src"]["name"]
                it["src_id"] = sid
                it["src_weight"] = r["src"]["weight"]
                it["_toks"] = tokenize(title)
                it["_ents"] = entities(title)
                it["_fp"] = fingerprint(title)
                # 只保留 36 小时内的，避免第一次跑进来一堆旧闻
                if it["pub"]:
                    age = (datetime.now(timezone.utc) - it["pub"]).total_seconds()
                    if age > 36 * 3600:
                        continue
                all_items.append(it)

        clusters = cluster_items(all_items)

        # 已见过的跳过
        cur = self.db.cursor()
        seen = set(x[0] for x in cur.execute("SELECT fp FROM seen").fetchall())

        new_events = []
        for c in clusters:
            its = c["items"]
            # 取最高权重源的标题作为代表
            its.sort(key=lambda x: -x["src_weight"])
            lead = its[0]
            fp = lead["_fp"]
            if fp in seen:
                continue

            srcs = []
            for x in its:
                if x["src"] not in srcs:
                    srcs.append(x["src"])
            nsrc = len(srcs)

            # 分数用代表标题（最高权重源）算，避免多标题拼接导致关键词污染
            # 但「方向修正」要在所有源的标题上都查一遍 —— 因为反转信号
            # （比如「不构成即时威胁」）经常只出现在其中一家的标题里
            a = analyze(lead["title"])
            for x in its[1:]:
                extra = analyze(x["title"])
                if extra["overrides"]:
                    for ov in extra["overrides"]:
                        if ov["adj"]:
                            a["dir_raw"] += ov["adj"]
                        a["overrides"].append(ov)
            score = final_score(max(x["src_weight"] for x in its),
                                a["score_raw"], nsrc)
            dlabel, dclass = direction_label(a["dir_raw"], nsrc, score)

            # 主题 = 权重最高的命中类目，用于「现在市场在炒什么」的聚合
            theme = ""
            if a["hits"]:
                top = sorted(a["hits"], key=lambda h: -h["w"])[0]
                theme = top["cat"]

            ev = {
                "fp": fp,
                "ts": int(time.time()),
                "pub": (lead["pub"].astimezone(BJT).strftime("%m-%d %H:%M")
                        if lead["pub"] else ""),
                "title": lead["title"],
                "score": score,
                "dir": dlabel,
                "dir_class": dclass,
                "srcs": srcs,
                "nsrc": nsrc,
                "hits": a["hits"],
                "theme": theme,
                "dscore": a["dir_raw"],
                "link": lead["link"],
                "urgent": a["urgent"],
                "titles": [{"src": x["src"], "title": x["title"], "link": x["link"]}
                           for x in its[:6]],
            }
            new_events.append(ev)

        new_events.sort(key=lambda x: (-x["score"], -x["nsrc"]))

        # ---------- 第一次运行：只建基线，不推送 ----------
        if first or not self.state["baseline_done"]:
            for ev in new_events:
                self._store(cur, ev)
            self.db.commit()
            self.state["baseline_done"] = True
            self.state["last_round"] = time.time()
            self.state["rounds"] += 1
            self.state["sources"] = src_stat
            self.state["proxy"] = self._proxy_desc()
            return

        # ---------- 推送 ----------
        to_push = []
        for ev in new_events:
            self._store(cur, ev)
            if not self.cfg.get("push_enabled", True):
                continue
            min_s = self.cfg.get("push_min_score", 55)
            # 官方源 + 高紧急词，放宽门槛
            relaxed = (ev["urgent"] and ev["nsrc"] >= 2)
            if ev["score"] >= min_s or relaxed:
                to_push.append(ev)

        # 每轮限流，避免轰炸
        cap = int(self.cfg.get("max_push_per_round", 3))
        to_push = to_push[:cap]

        pushed_ok = 0
        for ev in to_push:
            crit = self.cfg.get("push_critical_score", 75)
            if ev["score"] >= crit or (ev["urgent"] and ev["nsrc"] >= 2):
                level, sound = "critical", "alarm"
                head = "🔴 高置信"
            elif ev["score"] >= self.cfg.get("push_min_score", 55):
                level, sound = "timeSensitive", "bell"
                head = "🟠 值得看"
            else:
                level, sound = "active", "bell"
                head = "⚪ 新消息"

            body = "%s · %s\n%s\n来源 %d 家：%s" % (
                ev["dir"], ev["pub"] or "刚刚", ev["title"], ev["nsrc"],
                "、".join(ev["srcs"]))
            if ev["hits"]:
                body += "\n命中：" + "、".join(
                    sorted(set(h["cat"] for h in ev["hits"]))[:4])

            ok, _ = bark_push(self.cfg, "%s · %s分" % (head, ev["score"]),
                              body, level, sound, "消息雷达", ev["link"])
            if ok:
                cur.execute("UPDATE seen SET pushed=1 WHERE fp=?", (ev["fp"],))
                pushed_ok += 1
                time.sleep(0.4)

        self.db.commit()
        with self.lock:
            self.state["last_round"] = time.time()
            self.state["rounds"] += 1
            self.state["pushed"] += pushed_ok
            self.state["sources"] = src_stat
            self.state["proxy"] = self._proxy_desc()
            self.state["last_error"] = "" if any(
                v["ok"] for v in src_stat.values()) else "所有源都抓取失败，检查网络/代理"

    def _store(self, cur, ev):
        cur.execute("INSERT OR IGNORE INTO seen(fp,ts,pushed,title,score,dir) "
                    "VALUES(?,?,0,?,?,?)",
                    (ev["fp"], ev["ts"], ev["title"], ev["score"], ev["dir"]))
        cur.execute("INSERT OR IGNORE INTO events(fp,ts,title,score,dir,srcs,nsrc,hits,"
                    "link,theme,dscore,pub) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (ev["fp"], ev["ts"], ev["title"], ev["score"], ev["dir"],
                     ",".join(ev["srcs"]), ev["nsrc"],
                     json.dumps(ev["hits"], ensure_ascii=False), ev["link"],
                     ev.get("theme", ""), ev.get("dscore", 0),
                     ev.get("pub", "")))

    def themes(self, hours=24):
        """主题热度：现在市场在炒什么，这个主题偏空还是偏多"""
        since = int(time.time()) - hours * 3600
        rows = self.db.execute(
            # 主题口径与单条不同：单条要 2 源才敢标方向，主题看整体消息面强度
            "SELECT theme, COUNT(*), "
            "SUM(CASE WHEN dscore<=-18 THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN dscore>=18 THEN 1 ELSE 0 END), "
            "MAX(score), AVG(dscore) "
            "FROM events WHERE ts>=? AND theme!='' GROUP BY theme "
            "ORDER BY COUNT(*) DESC LIMIT 8", (since,)).fetchall()
        out = []
        for r in rows:
            n = r[1] or 1
            out.append({
                "theme": r[0], "n": r[1],
                "bear": r[2] or 0, "bull": r[3] or 0,
                "max_score": round(r[4] or 0, 1),
                "avg_dir": round(r[5] or 0, 1),
                "bear_pct": round((r[2] or 0) * 100.0 / n),
            })
        return out

    def push_log(self, title, body=""):
        """记录最近推送（内存环形，仅给界面展示）"""
        try:
            hist = self.state.setdefault("push_history", [])
            hist.insert(0, {"t": time.strftime("%m-%d %H:%M"), "title": title})
            del hist[30:]
        except Exception:
            pass

    def _proxy_desc(self):
        p = (self.cfg.get("proxy") or "").strip()
        if p.lower() == "off":
            return "直连"
        if p:
            return p
        d = detect_system_proxy()
        return ("系统代理 " + d) if d else "直连（未检测到系统代理）"

    # ---------- 大V 推特 ----------
    def _kol_proxy(self):
        p = (self.cfg.get("proxy") or "").strip()
        if p.lower() == "off":
            return None
        return p or detect_system_proxy()

    def _kol_rotate(self, n=3):
        """
        账号多，不能每轮全抓 —— 慢，而且容易被 X 限。
        S 级每轮都抓（他们一发声就要立刻知道）；
        A/B 级轮转，每轮补 n 个。18 个账号约 6 轮扫完一遍。
        """
        if not KOL:
            return []
        hot = [k for k in KOL.KOLS if k["tier"] == "S"]
        rest = [k for k in KOL.KOLS if k["tier"] != "S"]
        if not rest:
            return hot
        idx = int(self.state.get("kol_idx", 0)) % len(rest)
        picked = rest[idx:idx + n]
        if len(picked) < n:
            picked += rest[:(n - len(picked))]
        self.state["kol_idx"] = (idx + n) % len(rest)
        return hot + picked

    def kol_round(self, first=False):
        """
        抓一轮大V推文。
        第一次（库里没有 kol_posts）只建基线不推送 —— 否则开机就炸一脸旧推。
        """
        if not KOL:
            return
        KOL.set_proxy(self._kol_proxy())

        # 基线只看「库里有没有历史」+ 内存标志，不看这是第几次调用。
        # 之前用 first 参数判断，导致每次重启都被当成首次、永远不推送。
        baseline = not self.state.get("kol_baseline_done", False)
        if baseline:
            try:
                if self.db.execute(
                        "SELECT COUNT(*) FROM kol_posts").fetchone()[0] > 0:
                    baseline = False
                    self.state["kol_baseline_done"] = True
            except Exception:
                pass

        # 上一轮抓失败的先补抓（代理抖动很常见，等到轮转一圈要 10 分钟）
        retry_h = set(self.state.get("kol_retry") or [])
        rotated = self._kol_rotate(3)
        seen_h = set(k["h"] for k in rotated)
        targets = [k for k in (KOL.KOLS if KOL else [])
                   if k["h"] in retry_h and k["h"] not in seen_h] + rotated
        now = time.time()
        fresh, fails = [], {}
        ok_n = 0

        for k in targets:
            try:
                html = KOL.fetch_profile_html(k["h"])
                posts = KOL.parse_tweets(html)
            except Exception as e:
                fails[k["h"]] = str(e)[:70]
                continue
            if not posts:
                fails[k["h"]] = "解析不到推文（X 可能改版）"
                continue
            ok_n += 1

            for p in posts:
                tid = p["id"]
                try:
                    if self.db.execute(
                            "SELECT 1 FROM kol_seen WHERE tweet_id=?",
                            (tid,)).fetchone():
                        continue
                except Exception:
                    pass

                age = (now - p["ts"] / 1000.0) if p["ts"] else 999999
                a = KOL.analyze_post(p["text"], k, p["likes"], p["is_rt"],
                                     p["is_reply"], age)
                url = KOL.tweet_url(k["h"], tid)
                self.db.execute(
                    "INSERT OR IGNORE INTO kol_seen(tweet_id,handle,ts) "
                    "VALUES(?,?,?)", (tid, k["h"], int(now)))
                self.db.execute(
                    "INSERT OR IGNORE INTO kol_posts(tweet_id,handle,name,tier,role,"
                    "text,url,ts,score,dir,likes,rts,followers,reasons,hits,coins,"
                    "seen_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tid, k["h"], k["name"], k["tier"], k["role"],
                     KOL.clean_text(p["text"], 600), url, p["ts"], a["score"],
                     a["dir"], p["likes"], p["rts"], p["followers"],
                     json.dumps(a["reasons"], ensure_ascii=False),
                     json.dumps(a["hits"], ensure_ascii=False),
                     ",".join(a["coins"]), int(now)))

                # 只推 6 小时内、分数够的（老推是新发现的历史，不该响）
                if baseline or not self.cfg.get("push_enabled", True):
                    continue
                if age > 6 * 3600:
                    continue
                want, level, sound = KOL.push_plan(
                    a["score"], a["project_risk"],
                    int(self.cfg.get("kol_push_min", 60)))
                if not want:
                    continue
                fresh.append({"k": k, "p": p, "a": a, "url": url,
                              "level": level, "sound": sound})
            time.sleep(0.8 + random.random() * 0.8)

        self.db.commit()

        # 这轮只要成功抓到过，基线就算建完了 —— 下一轮起就是正常推送模式
        if ok_n:
            self.state["kol_baseline_done"] = True
        # 抓失败的下一轮优先重试，别等到轮转一圈（可能要 10 分钟）
        self.state["kol_retry"] = [h for h in fails.keys()][:5]

        # ---- 推送（每轮最多 2 条，同账号 10 分钟冷却）----
        pushed = 0
        cap = int(self.cfg.get("kol_push_max", 2))
        lastp = self.state.setdefault("kol_last_push", {})
        for it in sorted(fresh, key=lambda x: -x["a"]["score"]):
            if pushed >= cap:
                break
            h = it["k"]["h"]
            if now - lastp.get(h, 0) < 600:
                continue
            a, p, k = it["a"], it["p"], it["k"]
            head = "🐦 %s · %s分 %s" % (k["name"], int(a["score"]), a["dir"])
            body = KOL.clean_text(p["text"], 200)
            if a["coins"]:
                body = "点名 " + "/".join(a["coins"][:4]) + "\n" + body
            if a["reasons"]:
                body += "\n\n理由：" + " · ".join(a["reasons"][:3])
            body += "\n\n（%s · %s）" % (k["tier"] + "级", k["note"][:24])
            ok, _ = bark_push(self.cfg, head, body, it["level"], it["sound"],
                              "大V动态", it["url"])
            if ok:
                pushed += 1
                lastp[h] = now
                time.sleep(0.4)

        with self.lock:
            self.state["kol_ok"] = ok_n
            self.state["kol_fail"] = fails
            self.state["kol_last"] = now
            self.state["kol_pushed"] = self.state.get("kol_pushed", 0) + pushed
            self.state["kol_baseline"] = baseline

    # ========================================================
    # 交易所公告 + 链上硬指标
    # ========================================================
    def _exch_flip(self, key, lvl, prev, now):
        """状态机：只在状态翻转（或首次触发）时返回 True，避免每轮重复轰炸。"""
        old = prev.get(key)
        try:
            self.db.execute(
                "INSERT OR REPLACE INTO exch_state(k,v,at) VALUES(?,?,?)",
                (key, lvl, now))
        except Exception:
            pass
        return lvl != "0" and lvl != old

    def exch_round(self):
        """
        抓一轮交易所公告 + 稳定币/杠杆/溢价。

        为什么单独一轮：这一层拼的是「快」。上币公告出来 30 秒内币价就动，
        塞进新闻轮（2 分钟 + 聚类）会白白慢一分钟。
        """
        if not EXCH:
            return
        EXCH.set_proxy(self._kol_proxy())
        now = int(time.time())

        baseline = not self.state.get("exch_baseline_done", False)
        if baseline:
            try:
                if self.db.execute(
                        "SELECT COUNT(*) FROM exch_items").fetchone()[0] > 0:
                    baseline = False
                    self.state["exch_baseline_done"] = True
            except Exception:
                pass

        # 资金费率每 8 小时才变一次，而且币安 fapi 查太勤会直接拒绝，
        # 所以单独降到 5 分钟一次。公告和稳定币仍然每轮都查。
        lev_due = (now - int(self.state.get("exch_lev_at") or 0)) >= 300
        r = EXCH.collect(with_leverage=lev_due)
        errs = r.get("errors") or {}
        if lev_due and r.get("levs"):
            self.state["exch_lev_at"] = now

        # ---------- 1. 公告 ----------
        fresh = []
        for a in r.get("announce") or []:
            aid = a["id"]
            try:
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO exch_seen(aid,src,ts) VALUES(?,?,?)",
                    (aid, a["src"], now))
                if cur.rowcount <= 0:
                    continue                      # 见过，跳过
            except Exception:
                continue
            try:
                self.db.execute(
                    "INSERT OR IGNORE INTO exch_items"
                    "(aid,src,title,kind,score,dir,coins,url,ts,seen_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (aid, a["src"], a["title"], a["kind"], a["score"], a["dir"],
                     ",".join(a["coins"]), a.get("url") or "",
                     a.get("ts") or now, now))
            except Exception:
                pass
            if not baseline:
                fresh.append(a)
        self.db.commit()

        # ---------- 2. 稳定币 / 杠杆 / 溢价（状态机） ----------
        try:
            prev = dict(self.db.execute("SELECT k,v FROM exch_state").fetchall())
        except Exception:
            prev = {}
        extra = []

        for s in r.get("stables") or []:
            dev = abs(s["dev_bp"])
            lvl = "3" if dev >= 100 else ("2" if dev >= 50 else ("1" if dev >= 20 else "0"))
            if self._exch_flip("stable:" + s["name"], lvl, prev, now) and not baseline:
                sc = 92 if lvl == "3" else (74 if lvl == "2" else 56)
                extra.append({
                    "title": "⚠️ %s %s %.2f%%" % (
                        s["name"], "脱锚" if s["dev_bp"] < 0 else "溢价",
                        s["dev_bp"] / 100),
                    "body": "%s 现价 %.5f（偏离锚定 %+.2f%%）\n\n"
                            "稳定币脱锚是全市场流动性事件，比任何新闻都快。"
                            % (s["name"], s["price"], s["dev_bp"] / 100),
                    "score": sc, "dir": -1, "kind": "脱锚",
                    "level": "critical" if sc >= 70 else "timeSensitive",
                    "sound": "alarm" if sc >= 70 else "bell"})

        for l in r.get("levs") or []:
            f = l["funding"]
            lvl = "neg" if f <= -0.0005 else ("pos" if f >= 0.0008 else "0")
            if self._exch_flip("fund:" + l["name"], lvl, prev, now) and not baseline:
                if lvl == "neg":
                    extra.append({
                        "title": "📉 %s 资金费率 %.3f%%（空头拥挤）" % (l["name"], f * 100),
                        "body": "%s 资金费率转负且极端。\n\n"
                                "反向信号：空头过度拥挤，空头回补往往是反弹燃料。"
                                % l["name"],
                        "score": 64, "dir": 1, "kind": "杠杆",
                        "level": "timeSensitive", "sound": "bell"})
                elif lvl == "pos":
                    extra.append({
                        "title": "📈 %s 资金费率 %.3f%%（多头拥挤）" % (l["name"], f * 100),
                        "body": "%s 资金费率转正且极端。\n\n"
                                "反向信号：多头过度拥挤，追多风险高。" % l["name"],
                        "score": 64, "dir": -1, "kind": "杠杆",
                        "level": "timeSensitive", "sound": "bell"})

        pm = r.get("prem")
        if pm:
            bp = pm["premium_bp"]
            lvl = "hi" if bp >= 15 else ("lo" if bp <= -15 else "0")
            if self._exch_flip("prem:BTC", lvl, prev, now) and not baseline:
                extra.append({
                    "title": "🇺🇸 Coinbase %s %+.1fbp" % (
                        "溢价" if bp > 0 else "折价", bp),
                    "body": "Coinbase %.2f / Binance %.2f，溢价 %+.1fbp。\n\n"
                            "Coinbase 是美国机构主通道，溢价为正说明美国在抢货，"
                            "为负说明在出货。这个指标比 ETF 流量快一天。"
                            % (pm["coinbase"], pm["binance"], bp),
                    "score": 62, "dir": 1 if bp > 0 else -1, "kind": "机构",
                    "level": "timeSensitive", "sound": "bell"})
        self.db.commit()

        if r.get("announce"):
            self.state["exch_baseline_done"] = True

        # ---------- 3. 推送（每轮最多 3 条，按分数） ----------
        pushed = 0
        cap = int(self.cfg.get("exch_push_max", 3))
        cands = []
        # 上币/下币这类默认不推（法师原话：跟主流币没关系，没什么用）。
        # 但下面这几个不是「上下币」，是真正会让仓位出事的，不管开关都推：
        MUST_PUSH = ("暂停服务", "强制减仓", "脱锚")
        push_listing = bool(self.cfg.get("exch_push_listing", False))
        for a in fresh:
            want, level, sound = EXCH.push_plan(a["score"], a["kind"])
            if not want:
                continue
            if not push_listing and a["kind"] not in MUST_PUSH:
                continue
            cands.append({
                    "title": "%s %s%s" % (
                        "🔴" if a["score"] >= 70 else "📢",
                        ("【%s】" % a["kind"]) if a["kind"] not in ("其他",) else "",
                        a["title"][:60]),
                    "body": a["title"] + "\n\n来源：%s%s" % (
                        a["src"],
                        ("\n点名：" + "/".join(a["coins"])) if a["coins"] else ""),
                    "score": a["score"], "level": level, "sound": sound,
                    "kind": a["kind"], "dir": a["dir"]})
        cands += extra

        for c in sorted(cands, key=lambda x: -x["score"]):
            if pushed >= cap:
                break
            ok, _ = bark_push(self.cfg, c["title"], c["body"],
                              c["level"], c["sound"], "交易所公告")
            if ok:
                pushed += 1
                time.sleep(0.4)

        with self.lock:
            self.state["exch_errors"] = errs
            self.state["exch_last"] = now
            self.state["exch_pushed"] = self.state.get("exch_pushed", 0) + pushed
            self.state["exch_baseline"] = baseline
            self.state["exch_stables"] = r.get("stables") or []
            # 杠杆 5 分钟才查一次，中间几轮沿用上一份，不要清空
            self.state["exch_levs"] = r.get("levs") or self.state.get("exch_levs") or []
            self.state["exch_prem"] = r.get("prem") or self.state.get("exch_prem")

    def recent_exch(self, limit=40):
        # 按「分数优先、再按时间」排。不能只按时间：
        # Binance 公告没有时间戳（ts=0），只能用 seen_at 顶，会永远排最前，
        # 把 78 分的上币公告挤下去。
        rows = self.db.execute(
            "SELECT aid,src,title,kind,score,dir,coins,url,ts,seen_at "
            "FROM exch_items ORDER BY score DESC, "
            "COALESCE(NULLIF(ts,0), seen_at) DESC LIMIT ?", (limit,)).fetchall()
        return [{"aid": r[0], "src": r[1], "title": r[2], "kind": r[3],
                 "score": r[4], "dir": r[5],
                 "coins": [c for c in (r[6] or "").split(",") if c],
                 "url": r[7], "ts": r[8], "seen_at": r[9]} for r in rows]

    def recent_kol(self, limit=40):
        rows = self.db.execute(
            "SELECT tweet_id,handle,name,tier,role,text,url,ts,score,dir,"
            "likes,rts,followers,reasons,coins FROM kol_posts "
            "ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            try:
                reasons = json.loads(r[13] or "[]")
            except Exception:
                reasons = []
            out.append({
                "id": r[0], "handle": r[1], "name": r[2], "tier": r[3],
                "role": r[4], "text": r[5], "url": r[6], "ts": r[7],
                "time": datetime.fromtimestamp(r[7] / 1000.0, BJT).strftime("%m-%d %H:%M")
                        if r[7] else "",
                "score": r[8], "dir": r[9], "likes": r[10], "rts": r[11],
                "followers": r[12], "reasons": reasons,
                "coins": [c for c in (r[14] or "").split(",") if c],
            })
        return out

    # ---------- 查询 ----------
    def recent_events(self, limit=80, only_high=False, only_bear=False):
        cur = self.db.cursor()
        q = ("SELECT fp,ts,title,score,dir,srcs,nsrc,hits,link,theme,dscore,pub "
             "FROM events")
        cond, args = [], []
        if only_high:
            cond.append("score >= 65")
        if only_bear:
            cond.append("dscore <= -18")
        if cond:
            q += " WHERE " + " AND ".join(cond)
        q += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        rows = cur.execute(q, args).fetchall()
        out = []
        for r in rows:
            out.append({
                "fp": r[0], "ts": r[1],
                "time": datetime.fromtimestamp(r[1], BJT).strftime("%m-%d %H:%M"),
                "title": r[2], "score": r[3], "dir": r[4],
                "srcs": r[5].split(",") if r[5] else [],
                "nsrc": r[6],
                "hits": json.loads(r[7]) if r[7] else [],
                "link": r[8],
                "theme": r[9] or "",
                "dscore": r[10] or 0,
                "pub": r[11] or "",
            })
        return out


RADAR = Radar()


# ============================================================
# 十一、Web 界面
# ============================================================
PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>消息雷达</title>
<style>
:root{--bg:#0f1115;--card:#171a21;--line:#262b36;--ink:#e8ebf0;--ink2:#9aa4b2;
--ink3:#68717f;--red:#e5484d;--green:#30a46c;--amber:#f5a524;--blue:#4a90d9;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,
"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;font-size:14px;line-height:1.6}
.wrap{max-width:1080px;margin:0 auto;padding:20px 16px 60px}
header{display:flex;align-items:center;gap:12px;margin-bottom:16px;flex-wrap:wrap}
h1{font-size:19px;margin:0;letter-spacing:-.3px}
.dot{width:8px;height:8px;border-radius:50%;background:var(--green);
box-shadow:0 0 8px var(--green);display:inline-block}
.dot.off{background:var(--red);box-shadow:0 0 8px var(--red)}
.meta{font-size:12px;color:var(--ink3);margin-left:auto}
.stat{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:16px}
.s{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.s .k{font-size:11px;color:var(--ink3)}
.s .v{font-size:17px;font-weight:600;margin-top:2px}
.toolbar{display:flex;gap:8px;margin-bottom:14px;flex-wrap:wrap}
button{background:var(--card);border:1px solid var(--line);color:var(--ink2);
padding:6px 13px;border-radius:7px;cursor:pointer;font-size:12.5px;font-family:inherit}
button:hover{border-color:#3a4150;color:var(--ink)}
button.on{background:#22303f;border-color:var(--blue);color:#8ec5ff}
.ev{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:12px 14px;margin-bottom:9px;border-left:3px solid var(--line)}
.ev.high{border-left-color:var(--red)}
.ev.mid{border-left-color:var(--amber)}
.ev .top{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap;margin-bottom:5px}
.score{font-weight:700;font-size:13px;font-variant-numeric:tabular-nums}
.t{font-size:14.5px;font-weight:600;line-height:1.45;flex:1;min-width:240px}
.t a{color:inherit;text-decoration:none}
.t a:hover{text-decoration:underline}
.row2{display:flex;gap:8px;flex-wrap:wrap;align-items:center;font-size:11.5px;color:var(--ink3)}
.tag{padding:1px 7px;border-radius:20px;background:#20242d;color:var(--ink2);font-size:11px}
.tag.bear{background:#14301f;color:#5fd39a}
.tag.bull{background:#3a1d20;color:#ff8b8f}
.tag.neutral{background:#2a2b20;color:#d8c37a}
.srcs{margin-top:7px;font-size:11.5px;color:var(--ink3)}
.srcs b{color:var(--ink2);font-weight:600}
.hits{margin-top:6px;display:flex;gap:5px;flex-wrap:wrap}
.hit{font-size:10.5px;padding:1px 6px;border-radius:4px;background:#1e2430;color:#8fa4c0}
details summary{cursor:pointer;font-size:11.5px;color:var(--ink3);margin-top:7px;outline:none}
details .inner{margin-top:6px;padding-left:10px;border-left:2px solid var(--line);font-size:12px;color:var(--ink2)}
details .inner div{margin-bottom:4px}
footer{margin-top:26px;font-size:11.5px;color:var(--ink3);text-align:center}
.set{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px;margin-bottom:16px;display:none}
.set.show{display:block}
.set label{display:block;font-size:12px;color:var(--ink3);margin:9px 0 4px}
.set input{width:100%;background:#0d1015;border:1px solid var(--line);color:var(--ink);
padding:7px 10px;border-radius:6px;font-size:13px;font-family:inherit}
.set select{width:100%;background:#0d1015;border:1px solid var(--line);color:var(--ink);
padding:7px 10px;border-radius:6px;font-size:13px;font-family:inherit}
.set .g2{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.empty{text-align:center;color:var(--ink3);padding:40px 0;font-size:13px}
.th{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-bottom:16px}
.th h3{font-size:12px;margin:0 0 10px;color:var(--ink3);font-weight:500;letter-spacing:.03em}
.throw{display:flex;align-items:center;gap:9px;margin-bottom:7px;font-size:12.5px}
.thname{width:92px;flex:0 0 92px;color:var(--ink2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.thwrap{flex:1;min-width:0;display:flex;align-items:center}
.thbar{height:7px;border-radius:4px;overflow:hidden;display:flex;background:#20242d}
.thbar i{display:block;height:100%;flex:0 0 auto}
.thnum{width:104px;flex:0 0 104px;text-align:right;color:var(--ink3);font-size:11.5px;font-variant-numeric:tabular-nums}
.thverdict{font-size:11px;color:var(--ink3);margin-top:9px;padding-top:9px;border-top:1px solid var(--line);line-height:1.6}
/* 实时行情条 */
.px{display:flex;gap:10px;margin:14px 0 4px;flex-wrap:wrap}
.pxc{flex:1;min-width:150px;background:var(--card);border:1px solid var(--line);border-radius:9px;padding:10px 12px;position:relative;overflow:hidden}
.pxc .n{font-size:11px;color:var(--ink3);letter-spacing:.5px}
.pxc .p{font-size:19px;font-weight:650;font-variant-numeric:tabular-nums;margin-top:2px;letter-spacing:-.3px}
.pxc .s{font-size:11px;color:var(--ink3);margin-top:4px;font-variant-numeric:tabular-nums;display:flex;gap:8px;flex-wrap:wrap}
.pxc .s i{font-style:normal}
.pxc .vr{position:absolute;right:10px;top:10px;font-size:10px;padding:1px 5px;border-radius:4px;background:#20242d;color:var(--ink3)}
.pxc .vr.hot{background:#3a2418;color:#ffb066}
.pxc.flash{animation:pf .9s ease-out}
@keyframes pf{0%{background:#2a1f22}100%{background:var(--card)}}
.pxbar{font-size:11px;color:var(--ink3);margin:0 0 12px 2px}
/* 涨红跌绿（中国习惯）*/
.pxc .p.up,.pxc .s i.up{color:var(--red)}
.pxc .p.down,.pxc .s i.down{color:var(--green)}
.pxc .p.flat,.pxc .s i.flat{color:var(--ink2)}
/* ---- 事件日历 ---- */
.cal{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-bottom:16px}
.cal h3{font-size:12px;margin:0 0 4px;color:var(--ink3);font-weight:500;letter-spacing:.03em}
.cal .sub{font-size:11px;color:var(--ink3);margin-bottom:10px;line-height:1.5}
.cal .sub b{color:var(--ink2);font-weight:500}
.cev{display:grid;grid-template-columns:52px 1fr auto;gap:0 11px;padding:8px 0;
border-top:1px solid rgba(38,43,54,.7);align-items:start}
.cev:first-of-type{border-top:none}
.cev.today{background:linear-gradient(90deg,rgba(229,72,77,.07),transparent 62%);
margin:0 -14px;padding:8px 14px}
.cev .d{text-align:center;font-variant-numeric:tabular-nums;line-height:1.15}
.cev .d .dd{font-size:12.5px;color:var(--ink2);font-weight:600}
.cev .d .wd{font-size:10.5px;color:#79828f;margin-top:2px}
.cev.today .d .dd{color:var(--red)}
.cev .b{min-width:0}
.cev .b .t{font-size:13px;color:var(--ink);line-height:1.45}
.cev .b .t .tm{color:var(--ink3);font-size:11.5px;margin-right:5px;font-variant-numeric:tabular-nums}
.cev .b .n{font-size:11px;color:#7d8695;line-height:1.58;margin-top:3px}
.cev .r{text-align:right;white-space:nowrap;padding-left:6px}
.cev .r .st{font-size:10px;letter-spacing:1px}
.cev .r .rl{font-size:10.5px;color:var(--ink3);margin-top:3px;font-variant-numeric:tabular-nums}
.cev.i3 .r .st{color:var(--red)}
.cev.i2 .r .st{color:var(--amber)}
.cev.i1 .r .st{color:#6f7889}
.cev.past{opacity:.4}
.cal .more{font-size:11px;color:var(--ink3);text-align:center;padding-top:9px;margin-top:2px;
border-top:1px solid var(--line);cursor:pointer}
.cal .more:hover{color:var(--ink2)}
.exstrip{display:flex;flex-wrap:wrap;gap:6px;padding:2px 0 10px}
.exchip{font-size:11.5px;color:var(--ink3);background:#12161d;border:1px solid var(--line);
border-radius:5px;padding:4px 8px;white-space:nowrap}
.exchip b{color:var(--ink2);font-weight:600;margin-right:3px}
.exchip i{font-style:normal}
/* ---- 大V 动态 ---- */
.kol{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-bottom:16px}
.kolhead{display:flex;align-items:baseline;gap:8px;margin-bottom:2px}
.kolhead .t{font-size:12px;color:var(--ink3);font-weight:500;letter-spacing:.03em}
.kolhead .st{font-size:10.5px;color:var(--ink3);margin-left:auto}
.kol .sub{font-size:11px;color:#6f7889;margin-bottom:9px;line-height:1.5}
.kp{display:grid;grid-template-columns:96px 1fr;gap:0 11px;padding:8px 0;
border-top:1px solid rgba(38,43,54,.7)}
.kp:first-of-type{border-top:none}
.kp.hi{background:linear-gradient(90deg,rgba(229,72,77,.08),transparent 62%);
margin:0 -14px;padding:8px 14px}
.kp .who{min-width:0}
.kp .who .n{font-size:12px;font-weight:600;color:var(--ink);white-space:nowrap;
overflow:hidden;text-overflow:ellipsis}
.kp .who .m{font-size:10px;color:var(--ink3);margin-top:2px;font-variant-numeric:tabular-nums}
.kp .b{min-width:0}
.kp .b .hd{display:flex;align-items:baseline;gap:7px;flex-wrap:wrap}
.kp .b .sc{font-weight:700;font-size:12px;font-variant-numeric:tabular-nums}
.kp .b .x{font-size:12.5px;line-height:1.52;color:var(--ink2);margin-top:3px;
display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.kp .b .x a{color:inherit;text-decoration:none}
.kp .b .x a:hover{text-decoration:underline;color:var(--ink)}
.kp .b .r{font-size:10.5px;color:#7d8695;margin-top:4px;line-height:1.5}
.kp .b .r b{color:#9aa4b2;font-weight:500}
.kol .empty2{font-size:11.5px;color:var(--ink3);padding:10px 0;line-height:1.6}
.kol .warn{font-size:11px;color:#d8a45a;padding:7px 0;line-height:1.6}
</style></head><body><div class="wrap">

<header>
  <span class="dot" id="dot"></span>
  <h1>消息雷达</h1>
  <span class="meta" id="meta">加载中…</span>
</header>

<div class="px" id="px"><div class="pxc"><div class="n">行情加载中…</div></div></div>
<div class="pxbar" id="pxbar"></div>

<div class="stat">
  <div class="s"><div class="k">抓取轮次</div><div class="v" id="s-round">-</div></div>
  <div class="s"><div class="k">已推送</div><div class="v" id="s-push">-</div></div>
  <div class="s"><div class="k">本轮消息</div><div class="v" id="s-new">-</div></div>
  <div class="s"><div class="k">网络</div><div class="v" id="s-net" style="font-size:12px">-</div></div>
</div>

<div id="cal"></div>

<div id="themes"></div>

<div id="exch"></div>
<div id="kol"></div>

<div class="toolbar">
  <button id="f-all" class="on" onclick="setF('all')">全部</button>
  <button id="f-high" onclick="setF('high')">只看高置信 ≥65</button>
  <button id="f-bear" onclick="setF('bear')">只看偏空</button>
  <button onclick="toggleSet()" style="margin-left:auto">⚙ 设置</button>
</div>

<div class="set" id="set">
  <div class="g2">
    <div><label>Bark Key（手机推送）</label><input id="c-bark" placeholder="从 Bark App 里复制"></div>
    <div><label>刷新间隔（秒）</label><input id="c-int" type="number" min="60" step="30"></div>
  </div>
  <div class="g2">
    <div><label>推送最低分（低于此分只进界面）</label><input id="c-min" type="number" min="0" max="100"></div>
    <div><label>红色警报分数线</label><input id="c-crit" type="number" min="0" max="100"></div>
  </div>
  <label>代理（留空=自动读系统代理；off=直连）</label><input id="c-proxy" placeholder="http://127.0.0.1:7897">
  <div class="g2">
    <div><label>大V 推特监控</label>
      <select id="c-kol"><option value="1">开（推荐）</option><option value="0">关</option></select></div>
    <div><label>大V 推送线（分，低于只进界面）</label>
      <input id="c-kolmin" type="number" min="0" max="100"></div>
  </div>
  <div class="g2">
    <div><label>交易所公告监控（上币/下架/脱锚）</label>
      <select id="c-exch"><option value="1">开（推荐）</option><option value="0">关</option></select></div>
    <div><label>公告轮询间隔（秒，最快 45）</label>
      <input id="c-exchint" type="number" min="45" max="600"></div>
  </div>
  <div class="g2">
    <div><label>上币/下币要不要推手机</label>
      <select id="c-exchlist"><option value="0">不推（推荐，只进界面）</option>
      <option value="1">推</option></select></div>
    <div><label>（脱锚、暂停提现始终会推，不受此项影响）</label></div>
  </div>
  <div style="margin-top:12px;display:flex;gap:8px;flex-wrap:wrap">
    <button onclick="saveSet()">保存</button>
    <button onclick="testPush()">测试·新闻推送</button>
    <button onclick="testKol()">测试·大V推送</button>
    <button onclick="runNow()">立刻抓一轮</button>
  </div>
</div>

<div id="list"><div class="empty">正在建立基线，稍等 10 秒…</div></div>
<footer>多源交叉验证 · 分数 = 关键词 60 + 源权威 20 + 跨源确认 20<br>
只在本机运行，不经过任何云服务 · <b style="color:var(--ink2)">关掉这个程序（或关机）推送就停</b><br>
倾向只是关键词倾向，不是投资建议</footer>
</div>

<script>
let F='all';
function setF(f){F=f;['all','high','bear'].forEach(x=>{
  document.getElementById('f-'+x).className = (x===f?'on':'');});load();}
function toggleSet(){document.getElementById('set').classList.toggle('show');fillSet();}
async function fillSet(){
  const r=await fetch('/api/config');const c=await r.json();
  document.getElementById('c-bark').value=c.bark_key||'';
  document.getElementById('c-int').value=c.interval_sec||120;
  document.getElementById('c-min').value=c.push_min_score||55;
  document.getElementById('c-crit').value=c.push_critical_score||75;
  document.getElementById('c-proxy').value=c.proxy||'';
  document.getElementById('c-kol').value=(c.kol_watch===false)?'0':'1';
  document.getElementById('c-kolmin').value=c.kol_push_min||60;
  document.getElementById('c-exch').value=(c.exch_watch===false)?'0':'1';
  document.getElementById('c-exchint').value=c.exch_interval_sec||60;
  document.getElementById('c-exchlist').value=c.exch_push_listing?'1':'0';
}
async function saveSet(){
  const b={bark_key:document.getElementById('c-bark').value.trim(),
    interval_sec:+document.getElementById('c-int').value,
    push_min_score:+document.getElementById('c-min').value,
    push_critical_score:+document.getElementById('c-crit').value,
    proxy:document.getElementById('c-proxy').value.trim(),
    kol_watch:document.getElementById('c-kol').value==='1',
    kol_push_min:+document.getElementById('c-kolmin').value,
    exch_watch:document.getElementById('c-exch').value==='1',
    exch_interval_sec:+document.getElementById('c-exchint').value,
    exch_push_listing:document.getElementById('c-exchlist').value==='1'};
  const r=await fetch('/api/config',{method:'POST',body:JSON.stringify(b)});
  const j=await r.json();alert(j.ok?'已保存':'保存失败：'+j.error);
}
async function testPush(){
  const r=await fetch('/api/test_push',{method:'POST'});
  const j=await r.json();alert(j.ok?'已发送，看手机':'失败：'+j.error);
}
async function testKol(){
  const r=await fetch('/api/test_kol',{method:'POST'});
  const j=await r.json();alert(j.ok?'已发送（这条会用闹钟声，模拟大V砸盘）':'失败：'+j.error);
}
async function runNow(){await fetch('/api/run',{method:'POST'});alert('已触发，10 秒后刷新');}

function esc(s){return (s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}

// ---------- 实时行情条（涨红跌绿，中国习惯）----------
let _pxPrev={};
function fmtPx(v){
  if(v>=1000) return v.toLocaleString('en-US',{minimumFractionDigits:1,maximumFractionDigits:1});
  if(v>=1)    return v.toFixed(2);
  return v.toFixed(4);
}
function cls(c){return c>0?'up':(c<0?'down':'flat');}
function renderPx(d){
  const box=document.getElementById('px');
  if(!d||!d.price||!Object.keys(d.price).length){
    box.innerHTML='<div class="pxc"><div class="n">行情未就绪（等首轮抓取）</div></div>';
    return;
  }
  const order=['BTC','ETH','SOL'];
  const keys=order.filter(k=>d.price[k]).concat(Object.keys(d.price).filter(k=>!order.includes(k)));
  box.innerHTML=keys.map(k=>{
    const v=d.price[k];
    const c5=(v.chg&&v.chg['5']!=null)?v.chg['5']:null;
    const c15=(v.chg&&v.chg['15']!=null)?v.chg['15']:null;
    const c60=(v.chg&&v.chg['60']!=null)?v.chg['60']:null;
    const vr=v.vol_ratio||1;
    const hot=vr>=2;
    const seg=[];
    if(c5!=null)  seg.push('<i class="'+cls(c5)+'">5m '+c5.toFixed(2)+'%</i>');
    if(c15!=null) seg.push('<i class="'+cls(c15)+'">15m '+c15.toFixed(2)+'%</i>');
    if(c60!=null) seg.push('<i class="'+cls(c60)+'">1h '+c60.toFixed(2)+'%</i>');
    return '<div class="pxc'+(hot?' flash':'')+'">'
      +'<div class="n">'+esc(k)+'</div>'
      +'<div class="p '+cls(c60)+'">'+fmtPx(v.px)+'</div>'
      +'<div class="s">'+seg.join('')+'</div>'
      +'<div class="vr'+(hot?' hot':'')+'">量 '+vr.toFixed(1)+'x</div>'
      +'</div>';
  }).join('');
  const w=d.watch!==false;
  document.getElementById('pxbar').textContent=
    '价格监控'+(w?'已开':'已关')+' · 每 '+(d.poll||45)+' 秒刷新 · 新闻每 2 分钟 · '
    +'急跌 5m≥1.2%(需放量) / 15m≥2.5% / 1h≥4% 自动推手机';
}
async function loadPx(){
  try{
    const r=await fetch('/api/price'); const d=await r.json();
    renderPx(d);
  }catch(e){}
}

let CAL=[], CAL_ALL=false;
function renderCal(evs){
  CAL=evs||[];
  const box=document.getElementById('cal');
  if(!CAL.length){box.innerHTML='';return;}
  const show = CAL_ALL ? CAL : CAL.slice(0,7);
  const rows=show.map(e=>{
    const stars='★'.repeat(e.impact)+'☆'.repeat(3-e.impact);
    return `<div class="cev i${e.impact}${e.today?' today':''}${e.secs<0?' past':''}">
      <div class="d"><div class="dd">${esc(e.date)}</div><div class="wd">${esc(e.weekday)}</div></div>
      <div class="b">
        <div class="t"><span class="tm">${esc(e.time)}</span>${e.icon} ${esc(e.title)}</div>
        ${e.note?`<div class="n">${esc(e.note)}</div>`:''}
      </div>
      <div class="r"><div class="st">${stars}</div><div class="rl">${esc(e.rel)}</div></div>
    </div>`;
  }).join('');
  const next3=CAL.find(e=>e.impact>=3 && e.secs>=0);
  let sub='绿=偏空 红=偏多；这里的事件<b>不受消息面影响，到点就来</b>。';
  if(next3) sub=`下一个重磅：<b>${esc(next3.date)} ${esc(next3.time)} ${esc(next3.title)}</b>（${esc(next3.rel)}）`;
  const more = CAL.length>7
    ? `<div class="more" onclick="CAL_ALL=!CAL_ALL;renderCal(CAL)">${CAL_ALL?'收起':'展开全部 '+CAL.length+' 条'}</div>`
    : '';
  box.innerHTML=`<div class="cal"><h3>未来 3 周关键事件（北京时间）</h3>
    <div class="sub">${sub}</div>${rows}${more}</div>`;
}

function renderThemes(ths){
  const box=document.getElementById('themes');
  if(!ths||!ths.length){box.innerHTML='';return;}
  const max=Math.max(...ths.map(t=>t.n));
  let rows=ths.map(t=>{
    const w=Math.max(8,Math.round(t.n/max*100));
    const bearW=t.n?Math.round(t.bear/t.n*100):0;
    const bullW=t.n?Math.round(t.bull/t.n*100):0;
    const neuW=Math.max(0,100-bearW-bullW);
    return `<div class="throw">
      <span class="thname" title="${esc(t.theme)}">${esc(t.theme)}</span>
      <span class="thwrap"><span class="thbar" style="width:${w}%">
        <i style="width:${bearW}%;background:var(--green)"></i>
        <i style="width:${neuW}%;background:#3a4150"></i>
        <i style="width:${bullW}%;background:var(--red)"></i>
      </span></span>
      <span class="thnum">${t.n}条 · 空${t.bear}/多${t.bull}</span>
    </div>`;
  }).join('');
  const top=ths[0];
  let verdict='';
  if(top){
    const p=top.bear_pct;
    if(p>=60) verdict=`当前主导叙事是「${top.theme}」，${p}% 的消息偏空 —— 这是压力来源。`;
    else if(p<=35) verdict=`「${top.theme}」${top.n} 条里只有 ${p}% 偏空，多数在缓和/反驳 —— 这个叙事在退烧。`;
    else verdict=`「${top.theme}」多空混杂（空 ${p}% / 多 ${100-p}%），说明分歧大，方向未定。`;
  }
  box.innerHTML=`<div class="th"><h3>近 24 小时主题热度（绿=偏空 红=偏多）</h3>${rows}
    <div class="thverdict">${esc(verdict)}</div></div>`;
}

async function load(){
  const [r,rc]=await Promise.all([
    fetch('/api/events?f='+F),
    fetch('/api/calendar?d=21').catch(()=>({json:()=>({events:[]})}))
  ]);
  const j=await r.json();
  try{ const c=await rc.json(); renderCal(c.events||[]); }catch(e){}
  document.getElementById('s-round').textContent=j.state.rounds;
  document.getElementById('s-push').textContent=j.state.pushed;
  document.getElementById('s-new').textContent=j.events.length;
  document.getElementById('s-net').textContent=j.state.proxy||'-';
  renderThemes(j.themes);
  const alive=j.state.running && (!j.state.last_round || (Date.now()/1000-j.state.last_round)<300);
  document.getElementById('dot').className='dot'+(alive?'':' off');
  const srcs=Object.values(j.state.sources||{});
  const okn=srcs.filter(x=>x.ok).length;
  const srcTxt = srcs.length ? ('  ·  源 '+okn+'/'+srcs.length+(okn<srcs.length?' ⚠':'') ) : '';
  document.getElementById('meta').textContent = (j.state.last_round
    ? ('上次抓取 '+new Date(j.state.last_round*1000).toLocaleTimeString('zh-CN')) : '等待首轮') + srcTxt;
  loadPx();
  const L=document.getElementById('list');
  if(!j.events.length){L.innerHTML='<div class="empty">暂无消息</div>';return;}
  L.innerHTML=j.events.map(e=>{
    const cls=e.score>=75?'high':(e.score>=55?'mid':'');
    const dc=e.dir==='偏空'?'bear':(e.dir==='偏多'?'bull':'neutral');
    const hits=(e.hits||[]).slice(0,5).map(h=>`<span class="hit">${esc(h.cat)}</span>`).join('');
    const titles=(e.titles||[]).map(t=>`<div>· <b>${esc(t.src)}</b>：${esc(t.title)}</div>`).join('');
    return `<div class="ev ${cls}">
      <div class="top">
        <span class="score" style="color:${e.score>=75?'var(--red)':(e.score>=55?'var(--amber)':'var(--ink3)')}">${e.score}</span>
        <span class="t"><a href="${esc(e.link)}" target="_blank">${esc(e.title)}</a></span>
        <span class="tag ${dc}">${esc(e.dir)}</span>
      </div>
      <div class="row2">
        <span>${e.pub ? '发布 '+e.pub : '抓取 '+e.time}</span>
        <span>·</span>
        <span><b style="color:var(--ink2)">${e.nsrc}</b> 家来源验证</span>
        ${e.theme ? '<span>·</span><span>'+esc(e.theme)+'</span>' : ''}
      </div>
      <div class="hits">${hits}</div>
      <div class="srcs"><b>来源：</b>${e.srcs.join('、')}</div>
      ${titles?`<details><summary>看各家怎么报的</summary><div class="inner">${titles}</div></details>`:''}
    </div>`;
  }).join('');
}
// ---------- 大V 动态 ----------
async function loadKol(){
  try{
    const r=await fetch('/api/kol');const d=await r.json();renderKol(d);
  }catch(e){
    document.getElementById('kol').innerHTML=
      '<div class="kolhead"><span class="t">🐦 大V 动态</span></div>'
      +'<div class="empty2">连不上后台，检查程序是否还在跑</div>';
  }
}
async function loadExch(){
  try{
    const r=await fetch('/api/exchange');const d=await r.json();renderExch(d);
  }catch(e){
    document.getElementById('exch').innerHTML=
      '<div class="kolhead"><span class="t">📢 交易所公告</span></div>'
      +'<div class="empty2">连不上后台，检查程序是否还在跑</div>';
  }
}
function renderExch(d){
  const box=document.getElementById('exch');
  const st=d.state||{},items=d.items||[];
  const errs=st.errors||{},ne=Object.keys(errs).length;
  const head='<div class="kolhead"><span class="t">📢 交易所公告</span><span class="st">'
    +(st.watch?'监控中':'已关闭')+' · '+items.length+' 条'
    +(st.pushed?(' · 已推 '+st.pushed+' 条'):'')
    +(ne?(' · <span style="color:#d8a45a">'+ne+' 个源失败</span>'):'')
    +'</span></div>';
  const sub='<div class="sub">这一层<b style="color:var(--ink2)">不需要验证</b>——公告本身就是一手事实。'
    +'<b style="color:var(--ink2)">上币</b>和<b style="color:var(--ink2)">下架</b>出来 30 秒内价格就动，'
    +'所以单独一轮抓，比新闻快一步。股票代币类只记录、不推送。</div>';

  let strip='';
  const stables=d.stables||[],levs=d.levs||[];
  if(stables.length||levs.length||d.prem){
    strip='<div class="exstrip">';
    stables.forEach(s=>{
      const dev=Math.abs(s.dev_bp);
      const col=dev>=50?'var(--red)':(dev>=20?'#d8a45a':'var(--ink3)');
      strip+='<span class="exchip"><b>'+esc(s.name)+'</b>'+s.price.toFixed(4)
        +' <i style="color:'+col+'">'+(s.dev_bp>0?'+':'')+s.dev_bp+'bp</i></span>';
    });
    levs.forEach(l=>{
      const ext=(l.funding<=-0.0005||l.funding>=0.0008);
      strip+='<span class="exchip"><b>'+esc(l.name)+'</b>费率 '
        +'<i style="color:'+(ext?'#d8a45a':'var(--ink3)')+'">'
        +(l.funding*100).toFixed(3)+'%</i></span>';
    });
    if(d.prem){
      const bp=d.prem.premium_bp;
      strip+='<span class="exchip"><b>Coinbase</b>溢价 '
        +'<i style="color:'+(Math.abs(bp)>=15?'#d8a45a':'var(--ink3)')+'">'
        +(bp>0?'+':'')+bp+'bp</i></span>';
    }
    strip+='</div>';
  }

  if(st.baseline){
    return box.innerHTML=head+sub
      +'<div class="empty2">正在建立基线（首轮只记录、不推送）… 约 1 分钟后出结果</div>';
  }
  if(!items.length){
    return box.innerHTML=head+sub
      +'<div class="empty2">还没抓到公告。检查代理是否正常。</div>';
  }
  // 股票代币最多留 2 条：2026 年 OKX/币安的新上币公告被这类产品占了大半，
  // 不过滤会把真正重要的加密币上币挤下去。
  const pick=[],stockCap=2;
  let stockN=0;
  items.forEach(a=>{
    if(pick.length>=10) return;
    if(a.score<20) return;              // 0 分的是没归类的杂项，不占位置
    if(a.kind==='股票代币'){
      if(stockN>=stockCap) return;
      stockN++;
    }
    pick.push(a);
  });
  const list=pick.map(a=>{
    const hi=a.score>=70,mid=a.score>=54;
    const sc=hi?'var(--red)':(mid?'#d8a45a':'#5d6675');
    const cls=a.dir<0?'bear':(a.dir>0?'bull':'neutral');
    const coins=(a.coins&&a.coins.length)
      ?'<span class="tag">'+esc(a.coins.slice(0,3).join(' '))+'</span>':'';
    return '<div class="kp'+(hi?' hi':'')+'">'
      +'<div class="who"><div class="n">'+esc(a.src)+'</div>'
      +'<div class="m">'+esc(a.kind)+'</div></div>'
      +'<div class="b"><div class="hd">'
      +'<span class="sc" style="color:'+sc+'">'+a.score+'</span>'
      +'<span class="tag '+cls+'">'+esc(a.kind)+'</span>'+coins
      +'</div><div class="x">'+esc(a.title)+'</div></div></div>';
  }).join('');
  box.innerHTML=head+sub+strip+list;
}

function renderKol(d){
  const box=document.getElementById('kol');
  const st=d.state||{},acc=d.accounts||[];
  const all=(d.posts||[]);
  // 高分优先；不够 5 条就补最近的低分（免得界面空着，也让人看到大V在聊什么）
  let posts=all.filter(p=>p.score>=38);
  if(posts.length<5){
    posts=posts.concat(all.filter(p=>p.score<38).slice(0,5-posts.length));
  }
  const fails=st.fail||{},nf=Object.keys(fails).length;

  const head='<div class="kolhead"><span class="t">🐦 大V 动态</span><span class="st">'
    +(st.watch?'监控中':'已关闭')+' · '+acc.length+' 个账号'
    +(st.pushed?(' · 已推 '+st.pushed+' 条'):'')
    +(nf?(' · <span style="color:#d8a45a">'+nf+' 个抓取失败</span>'):'')
    +'</span></div>';

  const sub='<div class="sub">只盯「一发声就会动价格」的账号。'
    +'<b style="color:var(--ink2)">项目方自己喊风险</b> 和 <b style="color:var(--ink2)">'
    +'链上侦探点名控盘</b> 这两类直接推手机（闹钟声）；普通观点只留在这里，不吵你。</div>';

  if(!acc.length){
    return box.innerHTML=head+'<div class="warn">大V 模块没加载成功（kol.py 缺失或被占用）</div>';
  }
  if(st.baseline){
    return box.innerHTML=head+sub
      +'<div class="empty2">正在建立基线（首轮只记录、不推送）… 大约 1 分钟后出结果</div>';
  }
  if(!posts.length){
    return box.innerHTML=head+sub
      +'<div class="empty2">最近没有够格的推文。低分的也会存库，只是不占这块位置。</div>';
  }

  box.innerHTML=head+sub+posts.slice(0,8).map(p=>{
    const hi=p.score>=60, mid=p.score>=38;
    const sc=hi?'var(--red)':(mid?'var(--ink2)':'#5d6675');
    const cls=p.dir==='偏空'?'bear':(p.dir==='偏多'?'bull':'neutral');
    const coins=(p.coins&&p.coins.length)
      ?'<span class="tag">'+p.coins.slice(0,3).join(' ')+'</span>':'';
    const why=(p.reasons&&p.reasons.length)
      ?'<div class="r"><b>为什么算信号：</b>'+esc(p.reasons.join(' · '))+'</div>':'';
    return '<div class="kp'+(hi?' hi':'')+'">'
      +'<div class="who"><div class="n">'+esc(p.name)+'</div>'
      +'<div class="m">'+esc(p.tier)+'级 · '+esc(p.time)+'</div></div>'
      +'<div class="b"><div class="hd">'
      +'<span class="sc" style="color:'+sc+'">'+p.score+'</span>'
      +'<span class="tag '+cls+'">'+esc(p.dir)+'</span>'+coins
      +'</div>'
      +'<div class="x"><a href="'+esc(p.url)+'" target="_blank" rel="noreferrer">'
      +esc(p.text)+'</a></div>'+why+'</div></div>';
  }).join('');
}

load();loadKol();loadExch();
setInterval(load,15000);
setInterval(loadKol,30000);
setInterval(loadExch,30000);
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = urllib.parse.urlparse(self.path)
        if p.path in ("/", "/index.html"):
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if p.path == "/api/events":
            q = urllib.parse.parse_qs(p.query)
            f = (q.get("f", ["all"])[0])
            evs = RADAR.recent_events(limit=80,
                                      only_high=(f == "high"),
                                      only_bear=(f == "bear"))
            return self._send(200, json.dumps(
                {"state": RADAR.state, "events": evs,
                 "themes": RADAR.themes()}, ensure_ascii=False))
        if p.path == "/api/price":
            with _PRICE_LOCK:
                snap = dict(_PRICE_SNAP)
            return self._send(200, json.dumps(
                {"price": snap, "poll": PRICE_POLL,
                 "watch": bool(RADAR.cfg.get("price_watch", True))},
                ensure_ascii=False))

        if p.path == "/api/calendar":
            q = urllib.parse.parse_qs(p.query)
            days = int(q.get("d", ["21"])[0])
            now = datetime.now(BJT)
            out = []
            for e in calendar_events(days=days):
                secs = (e["at"] - now).total_seconds()
                # 按自然日算，不用秒数截断 —— 66 小时后说「2 天后」是错的
                dd = (e["at"].date() - now.date()).days
                if secs < 0:
                    rel = "已过"
                elif secs < 3600:
                    rel = "%d 分钟后" % max(1, int(secs // 60))
                elif dd == 0:
                    rel = "今天"
                elif dd == 1:
                    rel = "明天"
                elif dd == 2:
                    rel = "后天"
                else:
                    rel = "%d 天后" % dd
                out.append({
                    "id": e["id"],
                    "date": e["at"].strftime("%m/%d"),
                    "time": e["at"].strftime("%H:%M"),
                    "weekday": "周" + "一二三四五六日"[e["at"].weekday()],
                    "title": e["title"],
                    "kind": e["kind"],
                    "icon": CAL_KINDS.get(e["kind"], "•"),
                    "impact": e["impact"],
                    "note": e["note"],
                    "coins": e["coins"],
                    "rel": rel,
                    "secs": int(secs),
                    "today": e["at"].date() == now.date(),
                    "auto": e["auto"],
                })
            return self._send(200, json.dumps({"events": out}, ensure_ascii=False))

        if p.path == "/api/config":
            c = dict(RADAR.cfg)
            c["bark_key"] = c.get("bark_key", "")
            return self._send(200, json.dumps(c, ensure_ascii=False))

        if p.path == "/api/exchange":
            q = urllib.parse.parse_qs(p.query)
            lim = int(q.get("n", ["40"])[0])
            return self._send(200, json.dumps({
                "items": RADAR.recent_exch(limit=lim),
                "stables": RADAR.state.get("exch_stables") or [],
                "levs": RADAR.state.get("exch_levs") or [],
                "prem": RADAR.state.get("exch_prem"),
                "state": {
                    "errors": RADAR.state.get("exch_errors") or {},
                    "last": RADAR.state.get("exch_last", 0),
                    "pushed": RADAR.state.get("exch_pushed", 0),
                    "baseline": RADAR.state.get("exch_baseline", True),
                    "watch": bool(RADAR.cfg.get("exch_watch", True)),
                },
            }, ensure_ascii=False))

        if p.path == "/api/kol":
            q = urllib.parse.parse_qs(p.query)
            lim = int(q.get("n", ["40"])[0])
            return self._send(200, json.dumps({
                "posts": RADAR.recent_kol(limit=lim),
                "accounts": [{"h": k["h"], "name": k["name"], "tier": k["tier"],
                              "role": k["role"], "note": k["note"]}
                             for k in (KOL.KOLS if KOL else [])],
                "state": {
                    "ok": RADAR.state.get("kol_ok", 0),
                    "fail": RADAR.state.get("kol_fail", {}),
                    "last": RADAR.state.get("kol_last", 0),
                    "pushed": RADAR.state.get("kol_pushed", 0),
                    "baseline": RADAR.state.get("kol_baseline", True),
                    "proxy": KOL.proxy_desc() if KOL else "",
                    "watch": bool(RADAR.cfg.get("kol_watch", True)),
                    "total": len(KOL.KOLS) if KOL else 0,
                },
            }, ensure_ascii=False))
        return self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        p = urllib.parse.urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}

        if p.path == "/api/config":
            try:
                for k in ("bark_key", "interval_sec", "push_min_score",
                          "push_critical_score", "proxy", "push_enabled",
                          "kol_watch", "kol_push_min", "kol_interval_sec",
                          "exch_watch", "exch_interval_sec", "exch_push_max",
                          "exch_push_listing"):
                    if k in body:
                        RADAR.cfg[k] = body[k]
                save_config(RADAR.cfg)
                return self._send(200, json.dumps({"ok": True}))
            except Exception as e:
                return self._send(200, json.dumps({"ok": False, "error": str(e)}))

        if p.path == "/api/test_push":
            ok, msg = bark_push(RADAR.cfg,
                                "🔔 消息雷达 · 测试",
                                "如果你看到这条，推送通了。\n正式消息会带分数、方向、几家来源验证。",
                                "timeSensitive", "bell", "消息雷达")
            return self._send(200, json.dumps({"ok": ok, "error": "" if ok else msg}))

        if p.path == "/api/test_kol":
            # 用 RAVE 那个真实案例的格式发一条，让他看看大V推送长什么样
            ok, msg = bark_push(
                RADAR.cfg,
                "🐦 ZachXBT · 90分 偏空",
                "点名 RAVE\n95.3% is controlled by the RAVE team (one entity, "
                "all linked onchain)\n\n理由：点名控盘比例 · 已扩散 300 赞 · 硬事件\n\n"
                "（S级 · 链上侦探。他点名谁，谁就砸）",
                "critical", "alarm", "大V动态",
                "https://x.com/zachxbt")
            return self._send(200, json.dumps({"ok": ok, "error": "" if ok else msg}))

        if p.path == "/api/run":
            threading.Thread(target=RADAR.run_round, daemon=True).start()
            return self._send(200, json.dumps({"ok": True}))

        return self._send(404, json.dumps({"error": "not found"}))


def scheduler():
    RADAR.state["running"] = True
    first = True
    while True:
        try:
            RADAR.run_round(first=first)
            first = False
        except Exception as e:
            RADAR.state["last_error"] = str(e)[:200]
        try:
            iv = int(RADAR.cfg.get("interval_sec", 120))
        except Exception:
            iv = 120
        time.sleep(max(45, iv))


def main():
    print("=" * 58)
    print("  消息雷达 · News Radar")
    print("=" * 58)
    print("  界面: http://127.0.0.1:%d" % PORT)
    print("  源数: %d 个（官方 4 / 主流财经 2 / 加密媒体 3）" % len(SOURCES))
    print("  代理: %s" % RADAR._proxy_desc())
    print("-" * 58)

    t = threading.Thread(target=scheduler, daemon=True)
    t.start()

    tp = threading.Thread(target=price_worker, daemon=True)
    tp.start()

    tk = threading.Thread(target=kol_worker, daemon=True)
    tk.start()

    te = threading.Thread(target=exch_worker, daemon=True)
    te.start()

    # 自动开浏览器（设 RADAR_NO_BROWSER=1 可关掉，测试时用）
    if not os.environ.get("RADAR_NO_BROWSER"):
        def _open():
            try:
                import webbrowser
                webbrowser.open("http://127.0.0.1:%d" % PORT)
            except Exception:
                pass
        threading.Timer(2.5, _open).start()

    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()

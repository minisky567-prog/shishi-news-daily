#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
石狮市委办综合科· 每日新闻速览 —— 自动更新脚本
仅抓取四个指定来源：新华网 / 东南网福建频道 / 东南网泉州频道 / 闽南网石狮频道
核心：按"重要性 + 石狮相关性"评分精选，剔除社会琐事与文娱体育，只留对写材料有用的。
用法: python3.11 /workspace/news_workbench/update.py
输出: /workspace/shishi-news-workbench.html
"""
import requests, re, html, os, sys, json
from datetime import datetime, timedelta
from bs4 import BeautifulSoup
import urllib3
urllib3.disable_warnings()

# 繁简转换（新闻稿件偶有繁体字混入，统一转为简体，政务文本规范所需）
try:
    from opencc import OpenCC
    _T2S = OpenCC("t2s").convert
except Exception:
    _T2S = lambda s: s  # 库不可用时降级为原样，不影响主流程

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(BASE, "shishi-news-workbench.html")
SITE_DIR = os.path.join(BASE, "news_site")          # 固定分享链接指向的发布目录
SITE_INDEX = os.path.join(SITE_DIR, "index.html")  # 发布入口，随每次更新同步
CACHE = os.path.join(BASE, "news_workbench", "last_data.json")
ARCHIVE = os.path.join(BASE, "news_workbench", "archive.json")  # 历史档案（按日期索引）
CONFIG_PATH = os.path.join(BASE, "news_workbench", "config.json")  # 唯一真相源
CFG = json.load(open(CONFIG_PATH, encoding="utf-8"))  # 标题/链接/时间等一律从此处读，禁止硬编码
TITLE = CFG["title"]
# 时效窗口：从config读取，默认1天=数据日期当天+前一天（源站日期只到"日"，24小时以此近似）
RECENT_DAYS = int(CFG.get("limits", {}).get("recent_days", 1))
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}

# ===== 政策锚点库（石狮市第九次党代会报告 / “十五五”规划 / 政府工作报告）=====
# 选稿加分与研判落点的依据；由 refresh_policy.py 定期抓取原文刷新哈希与热词，紧跟最新提法。
POLICY_PATH = os.path.join(BASE, "news_workbench", "policy_anchors.json")
def _load_policy():
    try:
        return json.load(open(POLICY_PATH, encoding="utf-8"))
    except Exception:
        return {}
POLICY = _load_policy()
ANCHOR_TERMS, HOT_TERMS = [], []
for _a in POLICY.get("anchors", []):
    for _k in _a.get("keywords", []):
        if len(_k) >= 2 and _k not in ANCHOR_TERMS:
            ANCHOR_TERMS.append(_k)
for _w in POLICY.get("hotwords", []):
    if len(_w) >= 2 and _w not in HOT_TERMS:
        HOT_TERMS.append(_w)
for _w in POLICY.get("emerging_terms", []):
    if len(_w) >= 3 and _w not in HOT_TERMS:
        HOT_TERMS.append(_w)


# ===== 时间真相源（双锚点，2026-12-20 根治自锁）=====
# 病根复盘：曾把"抓到的数据日期"当唯一锚点，同时用它做徽标和时效过滤窗口右边界。
# 于是清晨/周末源站无当日稿 → 数据日期停在昨日 → 过滤窗口锁死昨日 → 页面"看起来没更新"。
# 更糟：闸门只查结构不查时效，停更也能 gate=passed，形成"技术性成功、用户却没更新"。
# 根治：拆成两个概念——
#   数据日(data_date)=真实抓到的最新新闻日期 → 仅用于徽标"数据截至"，保持诚实；
#   运行日(run_date)=任务可信运行日(GitHub Actions 注入 NEWS_RUN_DATE,UTC+8) → 时效过滤窗口右边界。
#   窗口右边界取 max(数据日, 运行日)，保证任何时点源站一旦发当日稿都能被纳入，杜绝自锁。
def get_run_date():
    """可信运行日：优先 GitHub Actions 注入的 NEWS_RUN_DATE，本地兜底 datetime.now()。"""
    v = (os.environ.get("NEWS_RUN_DATE") or "").strip()
    if v:
        try:
            return datetime.strptime(v, "%Y-%m-%d")
        except ValueError:
            pass
    return datetime.now()

def resolve_context(data=None):
    """返回 (data_date, src)：抓到的真实新闻日期，用于徽标/归档，绝不冒充运行日。"""
    da = CFG.get("date_anchor", {})
    manual = (da.get("manual") or "").strip()
    if manual:
        try:
            return datetime.strptime(manual, "%Y-%m-%d"), "config.manual"
        except ValueError:
            pass
    pool = data if data is not None else _load_cache()
    dates = []
    for sec, items in (pool or {}).items():
        for it in items:
            d = it.get("date", "")
            m = re.match(r"(\d{1,2})-(\d{1,2})", d)
            if m:
                dates.append((int(m.group(1)), int(m.group(2))))
    run_date = get_run_date()
    if dates:
        mo, dy = max(dates)
        year = run_date.year
        cand = datetime(year, mo, dy)
        # 跨年修正：数据日期不应晚于运行日太多；若晚>31天视为去年12月
        if cand > run_date + timedelta(days=31):
            cand = cand.replace(year=year - 1)
        return cand, "news_data"
    return run_date, "run_date"

def filter_anchor(data=None):
    """时效过滤窗口右边界 = max(数据日, 运行日)。根治锚点自锁，保证当日稿一旦发布即被纳入。"""
    data_date, _ = resolve_context(data)
    run_date = get_run_date()
    return max(data_date, run_date.replace(hour=0, minute=0, second=0, microsecond=0))

def _load_cache():
    try:
        return json.load(open(CACHE, encoding="utf-8"))
    except Exception:
        return {}

def freshness_days(anchor, data):
    """数据新鲜度：锚点与系统时钟相差天数（>0 表示数据滞后于运行时钟）。"""
    return max(0, (datetime.now().date() - anchor.date()).days)

SOURCES = {
    "national":  {"name": "全国要闻", "icon": "国", "desc": "中央决策 · 重大部署 · 高层动向", "cls": "s1",
                  "home": "http://www.news.cn/", "pattern": r"news\.cn/.*/20\d{6}/.*/c\.html", "src": "新华网",
                  "limit": CFG["limits"]["national"], "min_score": CFG["limits"]["min_score"]["national"], "pool": 30},
    "fujian":    {"name": "福建省要闻", "icon": "闽", "desc": "省级部署 · 经济民生 · 政策动向", "cls": "s2",
                  "home": "http://fjnews.fjsen.com/", "pattern": r"fjnews\.fjsen\.com/20\d{2}-\d{2}/\d{2}/content_\d+\.htm", "src": "东南网福建频道",
                  "extra": ["http://fjnews.fjsen.com/node_148119.htm"], "limit": CFG["limits"]["fujian"], "min_score": CFG["limits"]["min_score"]["fujian"], "pool": 40},
    "quanzhou":  {"name": "泉州市要闻", "icon": "泉", "desc": "市级部署 · 产业外贸 · 文旅经济", "cls": "s3",
                  "home": "http://qz.fjsen.com/", "pattern": r"qz\.fjsen\.com/20\d{2}-\d{2}/\d{2}/content_\d+\.htm", "src": "东南网泉州频道",
                  "extra": ["http://qz.fjsen.com/node_124439.htm"], "limit": CFG["limits"]["quanzhou"], "min_score": CFG["limits"]["min_score"]["quanzhou"], "pool": 40},
    "shishi":    {"name": "石狮市要闻", "icon": "狮", "desc": "本地工作动态 · 书记活动 · 重点项目", "cls": "s4",
                  "home": "http://www.mnw.cn/shishi/", "pattern": r"mnw\.cn/shishi/news/\d+\.html", "src": "闽南网石狮频道",
                  "extra_pattern": r"ssrb\.chinashishi\.net/html/20\d{2}-\d{2}/\d{2}/content_\d+_\d+\.htm",
                  "extra_src": "石狮日报数字报", "local_only": True,
                  "limit": CFG["limits"]["shishi"], "min_score": CFG["limits"]["min_score"]["shishi"], "pool": 50},
}

# 石狮日报数字报入口（按日期生成，自动探测最近出报日；周日通常不出报）
def epaper_urls(days=4, anchor=None):
    urls = []
    base = anchor or filter_anchor()
    for i in range(days):
        d = base - timedelta(days=i)
        ds = d.strftime("%Y-%m-%d")
        urls.append(f"https://ssrb.chinashishi.net/html/{ds[:7]}/{ds[8:]}/index_{ds}.htm")
    return urls

# 从数字报正文页提取完整标题（主题+副题合并，列表页常只显示副题）
def epaper_full_title(url):
    try:
        s = BeautifulSoup(fetch(url), "html.parser")
        # 数字报正文标题：font02=主题、font01=副题，或第一个含标题的 td
        font02 = s.select_one("td.font02")
        font01 = s.select_one("td.font01")
        parts = []
        if font02:
            parts.append(clean(font02.get_text(" ", strip=True)))
        if font01:
            parts.append(clean(font01.get_text(" ", strip=True)))
        if parts:
            full = " ".join(p for p in parts if p)
            return full[:70]
        return ""
    except Exception:
        return ""

# 石狮本地元素（数字报要闻版头条常是全国时事，须过滤掉，只留本地新闻）
SS_LOCAL = ["石狮", "市委", "市政府", "市政协", "市人大", "林清伏", "鹏山", "锦尚", "湖滨", "凤里",
            "灵秀", "宝盖", "蚶江", "祥芝", "永宁", "纺织", "鞋服", "服装", "侨", "海丝", "渔业", "狮城", "闽狮"]

# ===== 评分词库 =====
# 党政主要领导（命中即"必报"，最高优先级）
LEADER_NAMES = {
    "national": ["习近平", "李强", "赵乐际", "王沪宁", "蔡奇", "丁薛祥", "李希"],
    "fujian":   ["赵龙", "郭宁宁", "省委书记", "省长", "代省长"],
    "quanzhou": ["陈力达", "侯为东", "市委书记", "市长", "代市长"],
    "shishi":   ["林清伏", "市委书记"],
}
# 务虚/软文关键词（命中即大幅降权，避免"太虚"）
VAGUE = ["综述", "侧记", "专访", "沙龙", "文艺沙龙", "宣讲", "时评", "评论员",
         "何以", "探访", "走近", "小经济", "大民生", "札记", "速写", "剪影",
         "故事", "寻访", "看见", "对话", "讲述", "掠影", "走笔", "侧影",
         "文明办", "党校", "进修班", "见实效", "展演", "主题会被", "文体", "足球赛",
         "研讨会", "研讨班", "讲堂", "沙龙活动", "入围复评", "作品征集", "创意设计项目"]

# 重要政策部署（用户点名想看：意见、升级行动、印发等实质性部署）
POLICY_DEPLOY = ["意见", "印发", "升级行动", "专项行动", "行动方案", "实施方案", "工作方案",
                 "中办", "国办", "国资委", "决定", "条例", "细则", "若干措施", "政策举措",
                 "十五五", "十四五", "规划》", "专项规划", "指导意见"]
# 重要经济数据/运行（用户点名想看：数字人民币8700亿、进出口破万亿等）
ECON_DATA = ["亿元", "万亿", "进出口", "交易额", "交易金额", "同比增长", "增加值",
             "数字人民币", "税收收入", "财政收入", "经济运行", "经济数据", "GDP", "增速"]
# 领导活动的"外围解读稿"（非活动本身），占用领导名额但价值低，需降权
LEADER_VIGNETTE = ["第一观察", "作出科学指引", "推介会", "复信", "传递", "读懂中国", "重要启示",
                   "的故事", "纪事", "瞭望", "特写", "侧记", "综述", "注释", "再访",
                   "指明方向", "重要讲话为", "指引方向", "拜访有关", "贺信", "致以", "文章指出",
                   "强调指出", "精神引起", "反响", "引发热烈", "学习感悟"]
# 泉州领导主体新闻关键词（这类才是"必报"的实新闻）
QZ_LEADER_TOPIC = ["市领导调研", "市委常委会", "市政府党组", "市委书记", "市长",
                   "代市长", "重点产业链", "经济运行", "市政府召开", "市委召开"]

# 权威性/重要性（命中即加分，越高越重要）
IMPORTANCE = {
    "习近平":14, "李强":12, "中央":9, "国务院":9, "中办":9, "国办":9, "政治局":10,
    "全会":9, "党代会":9, "常委会":7, "省委":7, "市委":7, "书记":6, "省长":6, "市长":6,
    "赵龙":6, "郭宁宁":6, "林清伏":8, "印发":7, "意见":7, "部署":6, "规划":6,
    "会议":3, "会见":4, "调研":5, "考察":5, "召开":2, "强调":4, "指出":3, "批复":6, "获批":6,
    "政策":4, "文件":4, "精神":4, "学习":3,
}
# 与石狮发展的关联度（石狮：纺织鞋服、外贸跨境、侨台海丝、海洋渔业、文旅、青年人才、项目）
RELEVANCE = {
    "纺织":9, "鞋服":9, "服装":8, "外贸":8, "跨境":8, "进出口":7, "开放":5, "招商":6,
    "产业园":5, "物流":5, "电商":5, "民营":5, "企业":3, "制造":4, "人工智能":7, "数字":4,
    "新质生产力":7, "科技":5, "创新":4, "人才":5, "青年":5, "侨":5, "台":4, "海丝":5,
    "文旅":4, "非遗":4, "海洋":5, "渔业":5, "港口":5, "城市更新":5, "民生":4, "教育":4,
    "就业":4, "安全生产":5, "乡村振兴":5, "项目":4, "投资":4, "营商环境":6, "石狮":7,
    "经济":4, "产业":4, "质量":3, "发展":2, "改革":3,
}
# 硬性排除：社会琐事、文娱体育、天气生活、无关个案
EXCLUDE = [
    "微视频", "创意视频", "动漫", "演员", "歌手", "明星", "综艺", "演唱会", "探班", "剧透",
    "图集", "视频丨", "球赛", "足球", "篮球", "球迷", "赛事", "运动员", "时装", "走秀",
    "寻亲", "相亲", "征婚", "彩票", "女子", "男子", "市民反映", "网友", "被骗", "诈骗",
    "抓获", "刑拘", "一审", "判刑", "失联", "坠楼", "溺亡", "跳河", "车祸", "追尾",
    "天气", "气温", "降雨", "冷空气", "养生", "保健", "菜谱", "穿搭",
    "双随机", "一公开", "编办", "业委会", "停车场收费", "公交线路", "便民公告栏", "路面隐患",
    "瞭望", "纪事", "莫忽视", "observe", "评论", "时评", "漫评", "微评",
]
# 泉州板块：其他县区的琐碎动态（非产业/开放主题）降权
QZ_COUNTY = ["晋江", "南安", "安溪", "惠安", "永春", "德化", "泉港", "洛江", "鲤城", "丰泽"]

def score_title(title, section):
    s = 0
    # 党政主要领导新闻：必报，极高优先级（不受门槛限制）
    leader_hit = any(k in title for k in LEADER_NAMES.get(section, []))
    if leader_hit:
        # 外围解读/评论稿不算"领导活动本身"，大幅降权让其出局，把名额让给真实活动与重要部署
        s -= 560 if any(k in title for k in LEADER_VIGNETTE) else 0
        s += 500
    # 权威性、关联度加分
    for w, v in IMPORTANCE.items():
        if w in title:
            s += v
    for w, v in RELEVANCE.items():
        if w in title:
            s += v
    # 政策锚点命中加分：选稿紧跟党代会、十五五规划、政府工作报告的最新提法与热词
    for w in ANCHOR_TERMS:
        if w in title:
            s += 7
    for w in HOT_TERMS:
        if w in title:
            s += 3
    # 重要政策部署：实质性文件/行动，高分（与领导、会议同列必报梯队）
    if any(k in title for k in POLICY_DEPLOY):
        s += 180
    # 重要经济数据/运行：带量级的数据新闻，高分
    if any(k in title for k in ECON_DATA):
        s += 150
    # 硬性排除
    for w in EXCLUDE:
        if w in title:
            s -= 40
    # 外省人事任免/外省地市动态：与石狮无关，全国板块一律降权
    if section == "national":
        other_prov = [p for p in ["湖南","湖北","河南","河北","山东","山西","陕西","四川","贵州","云南","浙江","江苏","安徽","江西","广东","广西","海南","辽宁","吉林","黑龙江","甘肃","青海","宁夏","新疆","西藏","内蒙古","北京","上海","天津","重庆"] if p in title]
        if other_prov and not any(k in title for k in ["习近平","李强","国务院","中办","国办"]):
            s -= 60
    # 务虚软文降权（领导新闻豁免）
    if not leader_hit and any(k in title for k in VAGUE):
        s -= 50
    # 活动/仪式/培训班类动态降权：让位于部署类、数据类、政策类硬新闻
    if is_activity(title) and not leader_hit and not any(k in title for k in POLICY_DEPLOY):
        s -= 25
    if section == "fujian":
        # 省委省政府及省级机关学习贯彻党代会精神等实质会议：优先
        if any(k in title for k in ["省委", "省政府", "省纪委", "省人大常委会", "省政协", "全会", "第一次全体会议"]):
            s += 120
    if section == "quanzhou":
        # 泉州党政领导主体的实质会议/调研：必报级
        if any(k in title for k in QZ_LEADER_TOPIC):
            s += 300
        # 其他县区动态一律排除：它们不是石狮要闻，除非明确是跨县区且直接关系石狮的市级部署
        for w in QZ_COUNTY:
            if w in title and not any(k in title for k in ["市委书记", "市长", "全市", "市委常委会", "市政府党组"]):
                s -= 200
        if not leader_hit and any(k in title for k in ["庭院", "助残", "甘薯", "良种", "街巷即舞台", "转角遇好戏", "紫菜", "绣娘", "萌娃"]):
            s -= 45
    if section == "shishi":
        s += 4
        for w in ["寻亲", "寻根", "寻访", "好人", "暖心", "救助", "走失"]:
            if w in title:
                s -= 15
        # 名单公示、师生赛事、学生活动等素材价值偏低，降权让位给工作部署类
        for w in ["委员名单", "代表名单", "名单公示", "名单公布", "上榜", "师生", "职业技能大赛",
                 "获奖", "佳绩", "获评", "文明号", "荣誉称号", "家乡产业认知", "研学", "暖新礼包",
                 "趣味运动", "入围复评", "作品征集", "创意设计项目", "签约", "批复"]:
            if w in title:
                s -= 40
        # 书记活动、工作部署、产业人才等是写材料高频素材，额外加分
        for w in ["林清伏", "工作部署", "部署会", "返乡入乡", "产才对接", "改造", "改扩建",
                 "家长会", "青年"]:
            if w in title:
                s += 10
        # 高规格会议与市级核心战略：专题议政性协商会、时尚之都等是头版头条级素材
        for w in ["议政性协商", "专题协商", "市委市政协", "市委、市政协", "时尚之都", "时尚产业链"]:
            if w in title:
                s += 60
    return s

# ===== 材料可用分析引擎：先判主题，再出文案（2026-12-21 根治主题串味）=====
# 病根复盘（以"石狮'十五五'生态蓝图出炉"被配"以有效投资赋能双向开放新高地"为例）：
#   ① 旧逻辑把"标题+摘要"混成一句话做"任意关键词首命中"——摘要里出现"重大工程"，
#      就命中"项目/建设/工程"规则，输出外贸投资话术，与生态主题毫无关系；
#   ② 标题与摘要等权，长摘要里一个 incidental 词就能掀翻标题真正的主题；
#   ③ 根本没有"生态环保"这个主题，导致要么错配、要么落兜底。
# 根治思路：把"分类"与"文案"解耦——
#   先用「标题优先（×3）+ 强特征词优先 + 摘要命中封顶」给每个主题打分，取最高分主题；
#   再输出该主题专属三要素。文案与主题强绑定，从结构上杜绝跨主题串味。
# 结构：(主题ID, 强特征词, 弱特征词, 上级稿三要素[研判/对石狮/材料可用], 石狮稿三要素[看点/可用素材/引用提示])
# 列表顺序即优先级：越具体的主题越靠前，泛化主题(policy_doc/economy_data)靠后，防止抢占。
TOPICS = [
    # 2026-12-22 新增：防灾减灾/抢险救灾。病根——"政治局常委会研究部署甘肃会宁抗震救灾"
    # 因标题含"习近平/中央政治局"被 top_leader 以高分吞掉，套出"开放时尚共富"口号。
    # 救灾是具体议题，必须优先于"谁主持"这一主体信息，故单列并进入议题优先层。
    ("emergency",
     ["抗震救灾", "救灾", "地震", "抢险", "救援", "抗洪", "防汛救灾", "地质灾害", "山洪",
      "泥石流", "山火", "森林火灾", "灾后重建", "转移安置", "受灾群众", "应急响应", "余震", "堰塞湖"],
     ["防灾", "减灾", "灾害", "防汛", "应急", "台风", "险情"],
     ("党中央专题研究部署抢险救灾，体现“人民至上、生命至上”，释放全力搜救、妥善安置群众、防范次生灾害的明确信号。",
      "石狮要举一反三：排查老旧房屋、学校医院等人员密集场所抗震设防与消防隐患；健全预警发布、应急演练、物资储备和值班值守；临海还要统筹防汛防台、海上救援与渔船避险。",
      "可用“人民至上、生命至上”“时时放心不下”“一方有难、八方支援”等表述；灾情伤亡与救援进展以权威发布为准，不引用未经核实的信息。"),
     ("防灾减灾与应急处置类动态。",
      "对照排查本地隐患点位，完善应急预案与演练，衔接“两中心一平台”和安全生产“白名单”机制。",
      "引用灾情、救援数据须核准权威口径；可用“早预警早劝阻早处置”等机制表述。")),
    # 港澳述职等涉港澳议题：同样不能套用本地产业口号，表述须严格规范
    ("hk_macao",
     ["李家超", "岑浩辉", "述职报告", "香港特别行政区", "澳门特别行政区", "一国两制", "爱国者治港", "爱国者治澳", "港澳"],
     ["香港", "澳门", "述职"],
     ("中央听取港澳特别行政区行政长官述职，体现中央全面管治权，是“一国两制”方针行稳致远的制度化安排。",
      "石狮旅港旅澳乡亲众多，要用好乡情纽带深化港澳联络联谊，推动港澳乡亲参与家乡经贸合作与青年交流。",
      "涉港澳表述须用“一国两制”“爱国者治港”“爱国者治澳”等规范提法，领导人讲话须逐字核准。"),
     ("涉港澳工作类动态。",
      "依托港澳乡亲资源，做实联络联谊与经贸、青年交流。",
      "涉港澳表述须使用规范提法，事实与称谓核准原文。")),
    ("top_leader",
     ["习近平", "李强", "总书记", "中央政治局", "中办", "国办", "国务院", "中央经济工作会议", "中央全会", "中央农村工作会议"],
     ["党中央", "中央", "部委"],
     ("党中央、国务院最高层级会议或重要活动，是第一时间学习领会、对标对表的根本遵循。",
      "石狮要对照本条部署的具体领域，梳理本地任务清单，明确责任单位与时间节点，逐项闭环落实，不搞泛泛表态。",
      "讲话开篇、材料导语可直接引用最新原表述；务必核准原文用词与发布时间，不转述、不改写。"),
     ("上级最新部署与领导活动动态。",
      "对照本条部署的具体领域，结合石狮实际形成任务清单、闭环抓好落实。",
      "引用原表述须逐字核准，标明出处与日期。")),
    ("party_spirit",
     ["党代会", "全会", "学习贯彻", "理论学习中心组", "主题教育", "宣讲", "二十届五中全会", "省第十二次党代会"],
     ["精神", "理论学习"],
     ("涉及全会和党代会精神学习贯彻，是当前各类材料贯穿始终的主线。",
      "石狮要把学习贯彻与市第九次党代会“贸工联动、数实融合”“五个新高地”部署结合，推动进机关、进企业、进园区、进基层。",
      "可作材料主线与政治站位段；用“深学争优、敢为争先、实干争效”“一张蓝图绘到底，一锤接着一锤敲”等表述承接。"),
     ("政治建设与学习贯彻的主线动态。",
      "紧扣“贸工联动、数实融合”路径与“五个新高地”目标，把学习成果转化为攻坚实效。",
      "“深学争优、敢为争先、实干争效”“一张蓝图绘到底”等本地化表述可直接引用。")),
    ("intl_security",
     ["外交部发言人", "国防部", "防卫费", "军费", "军演", "北约", "制裁", "关税", "出口管制", "反倾销",
      "贸易摩擦", "地缘", "周边安全", "台海局势", "南海", "钓鱼岛", "俄乌", "中东局势", "涉台", "涉港"],
     ["外交", "安全形势", "国际形势"],
     ("国际局势与周边安全环境出现新变化，需关注对外贸、航运、产业链的传导影响。",
      "石狮外贸依存度高、涉海产业和侨台联系紧密，要跟踪外部环境变化对出口、航运、跨境贸易的影响，提前做好风险预案。",
      "可用于形势研判、风险提示段落；引用外方表态须核准原文、主体与发布时间。"),
     ("国际时政与安全形势类动态。",
      "结合石狮外贸、海运、侨台实际研判影响，做好风险提示。",
      "引用外方表态须核准原文与时间，不作延伸推测。")),
    ("ecology",
     ["生态蓝图", "生态环境保护", "生态文明", "美丽石狮", "美丽中国", "绿水青山", "碳达峰", "碳中和",
      "污染防治", "生态修复", "绿色发展", "环保", "降碳减污扩绿"],
     ["生态", "绿色", "低碳", "环境"],
     ("生态文明建设与绿色发展类部署，是“宜居宜业新高地”的底线要求。",
      "石狮要深入打好蓝天、碧水、净土保卫战，落实“三线一单”管控，守护“最美海岸线”和蓝绿交织的生态本底。",
      "可用“绿水青山就是金山银山”“美丽石狮”“人与自然和谐共生”等表述，引用规划指标须核对原文。"),
     ("生态环境保护规划与绿色发展类动态。",
      "对接“美丽石狮”和“宜居宜业新高地”建设，统筹生态保护修复与绿色转型，压实“党政同责、一岗双责”。",
      "“绿水青山就是金山银山”“三线一单”“最美海岸线”“一县一溪一特色”等表述可直接引用；目标与重大工程须核准原文口径。")),
    # 2026-12-22 新增：外事会见与对外交往。原先把"会见/代表团"塞在 trade_open，导致
    # "会见外交部长"被写成"稳外贸、拓市场"；把礼节性外事与经贸开放分开，避免过度解读。
    ("diplomacy",
     ["外交部长", "外长", "大使", "总领事", "领事", "国事访问", "正式访问", "友好城市", "友城",
      "使馆", "领事馆", "外事", "外宾", "国际组织", "联合国", "上合组织", "东盟", "金砖", "APEC"],
     ["会见", "代表团", "访问", "会谈", "国际合作"],
     ("地方外事与对外交往类活动，服务国家总体外交大局，也为地方开放合作搭建渠道。",
      "石狮可借外事交往渠道推介城市形象与产业优势，衔接侨务资源和友城渠道，为经贸、文旅长期合作铺路；礼节性会见本身不宜过度解读。",
      "可用于外事接待、对外开放类材料背景；引用外方身份、会见层级与访问成果须核准原文。"),
     ("对外交往与外事活动类动态。",
      "结合石狮侨乡优势做好对外联络与交流合作，服务全市对外开放。",
      "引用外方身份、访问成果须核准原文，不作延伸推测。")),
    ("trade_open",
     ["外贸", "跨境", "进出口", "出海", "双向开放", "高水平开放", "对外开放", "扩大开放", "稳外贸",
      "投洽", "国际市场", "内外贸一体化"],
     ["外资", "外经", "开放型经济", "代表团", "国际合作"],
     ("释放扩大高水平开放、稳外贸稳外资的明确信号。",
      "石狮要围绕“双向开放新高地”，用好市场采购贸易、跨境电商综试区、石湖港等平台，推动内外贸一体化、侨商建仓拓市场。",
      "开放类材料可用“双向开放新高地”“市场采购+保税+港口”“内外贸一体化”“稳外贸、拓市场”等表述，附进出口数据更实。"),
     ("对外开放与经贸交往类动态。",
      "服务“双向开放新高地”建设，用好跨境电商综试区、石湖港和侨商网络，稳住鞋服出口基本盘。",
      "“双向开放新高地”“丝路海运”“侨商建仓”“内外贸一体化”等表述可引用；涉及国别、数据须核准原文。")),
    ("fashion_industry",
     ["时尚之都", "时尚产业", "纺织", "鞋服", "服装", "产业链", "产业集群", "产业转型", "议政性协商", "专题协商"],
     ["时尚", "产业"],
     ("指向纺织鞋服产业链升级与“时尚之都”建设，是石狮“贸工联动、数实融合”的核心议题。",
      "石狮要围绕泉州“时尚之都”核心区和全球男装供应链中心，推动纺织鞋服向高端化、智能化、绿色化升级。",
      "产业类材料可用“世界级印染产业集群”“全球男装供应链中心”“延链补链强链”“海丝航标·时尚之都”等表述。"),
     ("时尚产业与纺织鞋服发展类动态。",
      "对接“数字智造新高地”，围绕世界级印染产业集群、全球男装供应链中心做强“石狮优选”。",
      "“世界级印染产业集群”“全球男装供应链中心”“时尚之都核心区”等定位可直接引用。")),
    ("tech_industry",
     ["新质生产力", "人工智能", "创新联合体", "机器人", "数字化", "制造业", "科技创新", "技改", "数智赋能", "专精特新"],
     ["创新", "科技", "智能"],
     ("指向科技创新与产业创新深度融合，是“数字智造新高地”建设的核心动力。",
      "石狮要深化“人工智能+”和“智改数转”，壮大光电信息、新材料等新兴产业，培育更多专精特新“小巨人”。",
      "产业、科技类材料可用“数字智造新高地”“人工智能+”“智改数转”“专精特新”等表述，配企业技改案例。"),
     ("科技创新与产业数智化类动态。",
      "对接“数字智造新高地”，服务科技型中小企业培育和“人工智能+”场景落地。",
      "“数字智造新高地”“智改数转”“专精特新”等表述可引用，技术数据须核准原文。")),
    ("education",
     ["教育", "学校", "学位", "教师", "育人", "高校", "职教", "产教融合", "高等教育", "立德树人"],
     ["办学", "学生", "学院"],
     ("涉及教育强市与优质教育供给，是民生与人才的基础性议题。",
      "石狮要深化“名优校+”教育共同体建设，推进产教融合，让每个孩子都能上好学。",
      "教育类材料可用“名优校+”“教育共同体”“产教融合”等表述，引用学位、教师数据须核准原文。"),
     ("教育科技人才类动态。",
      "对接“名优校+”教育共同体和产教融合，服务本地产业用工与技术人才需求。",
      "“名优校+”“教育共同体”“技能人才支撑高质量发展”等表述可引用。")),
    ("youth_talent",
     ["青年", "人才", "返乡", "入乡", "大学生", "就业创业", "青年发展型城市", "青年友好型城市", "团干部", "产才"],
     ["创业", "用工", "招工"],
     ("指向青年发展与人才集聚，是城市活力与后劲的关键。",
      "石狮要坚持“来了就是石狮人”，推进青年发展型城市和青年返乡入乡，做实引才留才、产才对接。",
      "人才、青年工作类材料可用“青年发展型城市”“来了就是石狮人”“人才成就石狮，石狮成就人才”等表述。"),
     ("青年人才与就业服务类动态。",
      "服务“青年发展型城市”和“来了就是石狮人”引才留才体系，做实产才对接。",
      "“青年发展型城市”“来了就是石狮人”“城乡要素双向流动”等表述可引用。")),
    ("culture_tourism",
     ["文旅", "非遗", "世遗", "景区", "旅游", "簪花", "蟳埔", "海丝", "侨乡文化", "泉州文旅"],
     ["文化", "古城", "遗产"],
     ("文旅与非遗持续升温，是提升城市辨识度的软实力抓手。",
      "石狮要围绕“滨海休闲新高地”，做优“海丝航标·时尚之都”文旅IP和“宋元海丝宴”“追光音旅”等品牌。",
      "文旅、城市宣传类材料可用“滨海休闲新高地”“海丝航标·时尚之都”“以文塑旅、以旅彰文”等表述。"),
     ("文化建设与城市记忆类动态。",
      "对接“滨海休闲新高地”，挖掘海丝、侨乡、闽南文化资源，做活“宋元海丝宴”“追光音旅”等文旅IP。",
      "“海丝航标·时尚之都”“十里黄金海岸”“以文塑旅、以旅彰文”等表述可直接引用。")),
    ("livelihood",
     ["养老金", "医保", "社保", "民生", "补贴", "低保", "公共服务", "卫生健康", "医疗服务", "医共体", "公共卫生", "疾病预防"],
     ["惠民", "群众", "医院", "健康"],
     ("涉及群众切身利益，是“全域共富新高地”建设的直接体现。",
      "石狮要聚焦“一老一小”和就业增收，用好长者食堂、狮城零工市场、家门口就业服务站等载体，让发展成果可感可及。",
      "民生类材料可用“全域共富新高地”“民生无小事”“可感可及”等表述，配惠民实事数据。"),
     ("民生保障与公共服务类动态。",
      "对接“全域共富新高地”，抓好“一老一小”、就业服务、医疗教育资源扩容下沉。",
      "“全域共富”“长者食堂”“家门口就业服务站”“可感可及”等表述可引用，惠民数据须核准。")),
    ("safety",
     ["安全生产", "隐患排查", "渔船", "防汛", "台风", "应急", "依港管船", "海上安全", "消防安全"],
     ["安全", "海洋", "执法", "监管", "隐患"],
     ("涉及安全底线与突发事件，是必须守住守牢的刚性要求。",
      "石狮要聚焦渔业船舶、工贸企业、消防、道路交通等重点领域，用好“两中心一平台”和安全生产“白名单”机制，提升本质安全水平。",
      "安全类材料可用“人民至上、生命至上”“两中心一平台”“早预警早劝阻早处置”等表述。"),
     ("安全生产与海洋管理类动态。",
      "落实“两中心一平台”、安全生产“白名单”和渔业船舶风险防控机制，做到隐患早发现、早处置。",
      "“两中心一平台”“隐患早发现、早处置”“安全能力大提升”等表述可提炼为制度性经验。")),
    ("democracy",
     ["人代会", "人民代表大会", "人大常委会", "政协", "政协委员", "政协党组", "全过程人民民主", "协商民主", "议政性协商", "专题协商", "代表建议", "提案办理"],
     ["协商", "代表", "委员", "监督"],
     ("人大政协及其党组织会议，是发展全过程人民民主、凝聚共识的重要场合。",
      "石狮要发挥人大政协职能作用，围绕市委中心工作开展协商议政、民主监督，把会议部署转化为具体任务清单。",
      "可用“全过程人民民主”“协商议政”“凝聚共识”“提案办理”“代表建议”等表述；引用会议名称、日期须核准原文。"),
     ("人大政协会议与协商议政类动态。",
      "围绕市委中心工作开展协商议政、民主监督，推动意见建议办理闭环。",
      "“全过程人民民主”“协商议政”“凝聚共识”等表述可引用，会议名称与日期须核准。")),
    ("governance",
     ["法治", "司法", "法院", "检察院", "依法行政", "平安建设", "基层治理", "信访", "矛盾纠纷", "枫桥经验", "普法"],
     ["会议", "治理", "部署", "执法"],
     ("涉及民主法治与基层治理，是推进治理体系和治理能力现代化的重要动态。",
      "石狮要坚持和发展新时代“枫桥经验”，发挥“两中心一平台”作用，推进信访工作法治化与基层治理现代化。",
      "民主法治类材料可用“全过程人民民主”“新时代‘枫桥经验’石狮样板”“信访工作法治化”等表述。"),
     ("人大政协、法治司法与基层治理类动态。",
      "对接新时代“枫桥经验”石狮样板和信访工作法治化，推动司法服务嵌入产业链与基层治理。",
      "“全过程人民民主”“新时代‘枫桥经验’石狮样板”“两中心一平台”等表述可引用，案例须核准原文。")),
    ("overseas",
     ["侨务", "侨亲", "乡亲", "台港澳", "港澳台", "对台", "侨资", "海外侨胞", "商会", "异地商会", "宗祠", "联谊", "华侨"],
     ["侨", "台胞", "乡情"],
     ("涉及侨台资源与乡情纽带，是石狮招商引资、对外联络的独特优势。",
      "石狮有七十多万海外侨胞和港澳台同胞，要用好“以侨搭桥”“侨商建仓”机制，做实“侨资侨智侨力”文章。",
      "侨务、招商类材料可用“以侨搭桥”“侨商建仓”“侨资侨智侨力”“狮商”等表述，配侨资项目案例。"),
     ("侨台乡情与商会联络类动态。",
      "用好七十多万海外侨胞和港澳台同胞资源，深化“以侨搭桥”“侨商建仓”，凝聚“狮商”力量。",
      "“以侨搭桥”“侨资侨智侨力”“狮商”“侨史馆、侨批馆”等表述可引用。")),
    ("project_invest",
     ["重大项目", "重点项目", "项目投资", "招商引资", "签约落地", "开工建设", "建成投产", "产业园", "工业园区", "增资扩产"],
     ["项目", "投资", "开工", "竣工", "工程"],
     ("重点项目投资与招商动态，是稳增长、增后劲的直接支撑。",
      "石狮要深化“5510”项目攻坚和“城市机会清单”改革，推进“零地招商”“链式招商”，以高质量项目支撑高质量发展。",
      "项目类材料可用“5510项目攻坚”“城市机会清单”“项目巩固年”“零地招商、链式招商”等表述，务必核准投资额与进度。"),
     ("项目建设与产业发展类动态。",
      "对接“5510”项目攻坚和“城市机会清单”改革，用好“零地招商”“链式招商”，加快项目落地投产。",
      "重点项目投资额、建设进度、“5510”项目攻坚等数据可增强材料说服力，须核准原文。")),
    ("urban_build",
     ["城市更新", "老旧小区", "人行步道", "市政", "亲水平台", "城市体检", "韧性城市", "智慧城市", "城建", "改造提升"],
     ["道路", "步道", "公园", "城市"],
     ("城市功能品质提升类动态，关系群众获得感与城市形象。",
      "石狮要高质量推进城市更新，统筹老旧小区改造与精细化管理，用“绣花功夫”提升城市能级品质。",
      "城市建设类材料可用“宜居宜业新高地”“城市更新”“绣花功夫”“可感可及”等表述。"),
     ("城市更新与市政配套类动态。",
      "对接“宜居宜业新高地”，推进城市更新、老旧小区改造和城市精细化管理。",
      "“城市更新”“绣花功夫”“盘活利用低效用地”等表述可引用，进度数据须核准。")),
    ("rural_revital",
     ["乡村振兴", "乡村全面振兴", "和美乡村", "耕地保护", "粮食安全", "高标准农田", "农村改革", "村集体经济", "三农", "农村工作会议"],
     ["乡村", "农业", "农民", "农田"],
     ("涉及乡村振兴与城乡融合，是“全域共富新高地”的重要基础。",
      "石狮要学习运用“千万工程”经验，深化“百万村财”攻坚和“消薄培强”行动，塑造“一村一景、一村一韵”。",
      "乡村振兴材料可用“千万工程”“百万村财”“消薄培强”“一村一景、一村一韵”等表述。"),
     ("乡村振兴与农业农村类动态。",
      "对接“全域共富新高地”，深化“百万村财”“消薄培强”，推进和美乡村建设。",
      "“千万工程”“百万村财”“消薄培强”“一村一景、一村一韵”等表述可引用。")),
    ("sports",
     ["马拉松", "体育", "赛事", "运动会", "大满贯", "全民健身"],
     ["比赛", "夺冠"],
     ("文体赛事类动态，可作城市活力与“滨海休闲新高地”的佐证。",
      "石狮可依托半程马拉松、滨海骑行等赛事做实“赛事经济”，提升城市知名度，但素材分量有限，宜作辅助例证。",
      "城市宣传类材料可用“赛事经济”“以赛促旅、以赛兴城”等轻量表述，不宜作为主线。"),
     ("文体赛事与全民健身类动态。",
      "可作城市活力、“滨海休闲新高地”的辅助佐证，素材价值一般。",
      "引用赛事成效须核准层级与名次，避免夸大。")),
    ("economy_data",
     ["GDP", "经济运行", "统计数据", "经济增速", "税收", "金融", "数字人民币", "经济指数", "分析报告", "上调预期", "经济工作", "经济形势"],
     ["经济", "数据", "指数", "报告", "增长"],
     ("权威经济数据或运行报告，是研判形势、对标先进的重要参照。",
      "石狮可对照“地区生产总值突破1400亿元”“全国百强县市第15位”的坐标，找差距、定目标、谋项目。",
      "经济形势类材料可作数据参照；引用须核实原文口径、统计区间与同比基期，避免错用。"),
     ("经济运行与数据分析类动态。",
      "对照“地区生产总值突破1400亿元”等坐标研判形势、印证成效。",
      "引用数据须核准口径与统计区间，避免错用。")),
    ("policy_doc",
     ["意见", "实施方案", "行动方案", "若干措施", "指导意见", "升级行动", "专项行动", "工作方案", "规划纲要", "政策文件"],
     ["办法", "通知", "条例", "规划"],
     ("上级专项政策文件，导向明确、任务具体，属可预期、可跟进的部署类信号。",
      "石狮要逐条比对文件要求与纺织鞋服、海洋经济、外贸、民生实际，找准承接点和可争取的政策红利。",
      "可作政策依据引用文件全称与核心提法；落实段用“对标对表、细化举措、清单推进、闭环见效”等规范表述。"),
     ("政策规划与实施方案类动态。",
      "对标文件要求，结合“五个新高地”找准石狮承接点与政策红利。",
      "引用文件全称与核心提法须准确，落实表述可用“清单推进、闭环见效”。")),
]

# 主体/场合类主题：只说明"谁在讲、什么场合"，不说明"什么事"；仅在没有具体议题命中时兜底
SUBJECT_TOPICS = {"top_leader", "party_spirit"}
# 不宜抢占"领导活动"的弱势议题（赛事等素材价值有限，不能因"运动会"三字把领导人稿判成体育稿）
LOW_PRIORITY_ISSUES = {"sports"}

DEFAULT_IMPACT = (
    "常规信息动态，暂未见直接政策信号或部署要求。",
    "可结合石狮实际研判是否具有参考价值，不宜过度解读。",
    "可作材料背景；引用前请核准原文表述与发布日期。",
)
DEFAULT_MAT = (
    "一般性动态，暂未见直接政策信号，可作素材储备。",
    "可结合中心工作择优取用，重点关注其中可借鉴的做法与数据。",
    "引用具体表述与数据前请核对原文，确保口径准确。",
)

# 活动类判定与轻量文案：避免把“校园活动/培训班”写成“当前重要政治任务”等过重表述
ACTIVITY_MARKERS = ["举行", "举办", "开班", "培训班", "座谈会", "论坛", "仪式", "活动", "演练",
                    "大赛", "比赛", "集训", "启动仪式", "揭牌", "授牌", "走访", "慰问", "研学"]
def is_activity(title):
    return any(k in (title or "") for k in ACTIVITY_MARKERS)

ACTIVITY_LIGHT = {
    "party_spirit": (
        ("属学习贯彻与主题教育类活动动态，重在氛围营造与做法交流。",
         "可关注活动中的鲜活做法与青年反响，为石狮深化学习教育提供借鉴。",
         "可作学习贯彻类材料的活动案例；引用活动名称、时间、参加范围须核准原文。"),
        ("学习贯彻与主题教育活动动态。",
         "可提炼活动组织方式与参与反响，作氛围营造类素材。",
         "引用活动名称、时间须核准原文。")),
    "education": (
        ("高校思政与教育教学类活动动态。",
         "可作校地共建、产教融合与青年人才共育的参考，关注毕业生留石就业创业举措。",
         "教育、青年工作类材料可作案例引用，须核准活动名称与时间。"),
        ("教育教学与校园活动类动态。",
         "可作校地合作、产教融合、青年人才工作的活动案例。",
         "引用活动名称与时间须核准原文。")),
    "youth_talent": (
        ("青年人才与就业服务类活动动态。",
         "可关注青年返乡入乡、产才对接的具体做法，服务“青年发展型城市”建设。",
         "青年工作材料可作活动案例，引用数据须核准原文。"),
        ("青年人才与就业活动动态。",
         "可作“青年发展型城市”建设的活动案例，关注具体做法与成效。",
         "引用活动名称与数据须核准原文。")),
    "culture_tourism": (
        ("文旅体活动动态，可作城市人气与文旅品牌佐证。",
         "可关注“海丝航标·时尚之都”文旅IP的活动运营经验。",
         "宣传类材料可作活动案例，引用须核准时间与规模。"),
        ("文旅与城市宣传活动动态。",
         "可作“滨海休闲新高地”建设的活动案例，关注运营做法。",
         "引用活动名称、时间与规模须核准原文。")),
}

def _topic_score(topic, title, summary):
    """主题打分：标题命中权重×3，强特征词优先，摘要命中封顶，杜绝长摘要 incidental 词翻盘标题。"""
    strong, weak = topic[1], topic[2]
    ti, su = title or "", summary or ""
    title_hit = sum(1 for k in strong if k in ti) * 12 + sum(1 for k in weak if k in ti) * 4
    sum_hit = min(sum(1 for k in strong if k in su) * 4, 8) + min(sum(1 for k in weak if k in su), 3)
    return title_hit * 3 + sum_hit

def classify_topic(title, summary):
    """返回得分最高的主题元组；无可靠命中返回 None（落兜底文案，避免瞎配）。
    2026-12-22 根治"救灾稿配开放口号"：主题分两层——
      · 议题层（事情是什么）：救灾、生态、外贸、教育……只要标题命中其强特征词即优先；
      · 场合/主体层（谁在讲、什么会）：top_leader、party_spirit，仅在没有具体议题命中时兜底。
    病根："政治局常委会研究部署甘肃会宁抗震救灾"因含"习近平/中央政治局"被 top_leader 以高分吞掉，
    套出与救灾毫无关系的"开放时尚共富"口号。主体信息不能覆盖议题信息。"""
    ti = title or ""
    issue = []
    for t in TOPICS:
        if t[0] in SUBJECT_TOPICS or t[0] in LOW_PRIORITY_ISSUES:
            continue
        strong_hits = sum(1 for k in t[1] if k in ti)
        if strong_hits:
            issue.append((strong_hits, _topic_score(t, title, summary), t))
    if issue:
        issue.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return issue[0][2]
    best, best_sc = None, 4  # 至少要有 1 个强特征词命中摘要，或 1 个弱词命中标题
    for t in TOPICS:
        sc = _topic_score(t, title, summary)
        if sc > best_sc:
            best, best_sc = t, sc
    return best


# 常见乱码特征：替换符、mojibake 典型串、连续问号替换
_MOJIBAKE = re.compile(r"(\ufffd|锟斤拷|锘|ï¿½|Â[^\u4e00-\u9fa5]|\?\?\?\?)")
# 电头前缀：如"东南网12月2日讯（福建日报记者 刘必然）"、"新华社北京12月2日电（记者戴小河）"
_LEAD_PREFIX = re.compile(
    r"^(?:新华网|东南网|闽南网|泉州网|福建日报|新华社)[^\s]{0,12}?电[讯]?"
    r"（[^）]{0,40}?）\s*"
)
_LEAD_PREFIX2 = re.compile(r"^(?:[一-龥]{2,8})(?:网|社)?[^\s]{0,10}?[电讯]\s*")

def _looks_garbled(s):
    """判断字符串是否疑似乱码：含替换符/mojibake，或中文占比异常偏低"""
    if not s:
        return False
    if _MOJIBAKE.search(s):
        return True
    # 正常中文新闻正文：中文字符通常占相当比例；若几乎无中文却很长，多半编码错
    if len(s) > 60:
        cn = len(re.findall(r"[\u4e00-\u9fa5]", s))
        if cn < len(s) * 0.08:
            return True
    return False

def clean(t):
    """文本规范化：去实体→繁转简→删异常空格→统一引号→去不可见字符"""
    t = html.unescape(t or "")
    t = _T2S(t)  # 繁体统一为简体
    t = t.replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ")  # 零宽/BOM/不换行空格
    t = t.replace("\ufffd", "")  # 去除解码失败替换符
    t = re.sub(r"\s+", " ", t).strip()
    # 中文之间的单个异常空格（如"石狮市 委书记""1至10月 石狮市 经济"）→ 合并
    # 仅当空格两侧均为中文字符时消除，保留英文/数字周围空格
    t = re.sub(r"(?<=[\u4e00-\u9fa5]) +(?=[\u4e00-\u9fa5])", "", t)
    return t

def clean_summary(t):
    """摘要清洗：去电头、记者署名、乱码残留"""
    t = html.unescape(t or "")
    t = _T2S(t)
    t = t.replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ").replace("\ufffd", "")
    t = re.sub(r"\s+", " ", t).strip()
    # 去电头：来源+日期+（记者署名），必须在压缩中文空格前处理
    t = _LEAD_PREFIX.sub("", t)
    t = _LEAD_PREFIX2.sub("", t)
    t = re.sub(r"（[^）]{0,6}?(记者|通讯员)[^）]{0,10}?）", "", t)  # 任意位置的（XX记者XX）
    t = re.sub(r"^\s*[（(]?记者[)）]?[：:\s]*", "", t)
    # 中文之间的异常空格合并（保留英文/数字/标点周围空格）
    t = re.sub(r"(?<=[\u4e00-\u9fa5]) +(?=[\u4e00-\u9fa5])", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t

def wx_url(url):
    """微信内置浏览器会拦截 http 链接，统一转为 https 以便点击打开"""
    if url.startswith("http://"):
        return "https://" + url[len("http://"):]
    return url

def fetch(url, _retry=2):
    """健壮抓取+解码：网络波动自动重试（指数退避），HTTP头/meta 声明优先，乱码自动改编码重试。
    _retry：剩余重试次数；单次超时12秒，避免海外抓取国内站卡死。"""
    r = None
    for attempt in range(_retry + 1):
        try:
            r = requests.get(url, headers=H, timeout=12, verify=False)
            r.raise_for_status()
            break
        except requests.exceptions.HTTPError as e:
            # 4xx（尤其404：数字报某期不存在）是确定性结果，重试无意义且拖垮整板块——直接放弃
            if e.response is not None and 400 <= e.response.status_code < 500:
                raise
            if attempt >= _retry:
                raise
            import time as _t
            _t.sleep(1.5 * (attempt + 1))
        except Exception as e:
            if attempt >= _retry:
                raise
            import time as _t
            _t.sleep(1.5 * (attempt + 1))  # 1.5s、3s 退避（仅网络波动/5xx）
    raw = r.content
    # 1) 收集候选编码：HTTP 头 charset → meta charset → apparent_encoding → 常用兜底
    cands = []
    ct = r.headers.get("Content-Type", "")
    m = re.search(r"charset\s*=\s*[\"']?([\w-]+)", ct, re.I)
    if m:
        cands.append(m.group(1))
    head = raw[:3000]
    m = re.search(rb"(?:charset|encoding)\s*=\s*[\"']?([\w-]+)", head, re.I)
    if m:
        try:
            cands.append(m.group(1).decode("ascii"))
        except Exception:
            pass
    try:
        if r.apparent_encoding:
            cands.append(r.apparent_encoding)
    except Exception:
        pass
    cands += ["utf-8", "gb18030"]
    seen, uniq = set(), []
    for c in cands:
        c = (c or "").lower().strip()
        if c in ("utf8",):
            c = "utf-8"
        if c and c not in seen:
            seen.add(c)
            uniq.append(c)
    best = ""
    for enc in uniq:
        try:
            text = raw.decode(enc, errors="replace")
        except (LookupError, Exception):
            continue
        if not _looks_garbled(text):
            best = text
            break
        # 乱码但可能是正确声明的编码被误判，先记下，继续尝试
        if not best:
            best = text
    return best or raw.decode("utf-8", errors="replace")

def extract_date(s):
    m = re.search(r"(20\d{2})[-/]?(\d{2})[-/]?(\d{2})", s)
    if m:
        return f"{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return "近期"

def is_recent(date_str, days=3, anchor=None):
    if date_str == "近期":
        return True
    try:
        mo, d = map(int, date_str.split("-"))
        today = anchor or filter_anchor()
        dt = datetime(today.year, mo, d)
        if dt > today + timedelta(days=1):
            dt = dt.replace(year=today.year - 1)
        return (today - dt).days <= days
    except Exception:
        return True

def collect(section, cfg):
    """抓取→评分→精选，返回精简后的新闻列表"""
    from urllib.parse import urljoin
    anchor = filter_anchor()  # ★根治自锁：过滤窗口取 max(数据日,运行日)，当日稿一旦发布即被纳入
    pat = re.compile(cfg["pattern"])
    epat = re.compile(cfg["extra_pattern"]) if cfg.get("extra_pattern") else None
    cand, seen, titles, norm_titles = [], set(), set(), set()
    # 合并首页、扩展列表页；石狮板块追加石狮日报数字报最近几期
    pages = [(cfg["home"], cfg["src"], pat)]
    for u in cfg.get("extra", []):
        pages.append((u, cfg["src"], pat))
    if section == "shishi":
        for u in epaper_urls(anchor=anchor):
            pages.append((u, cfg["extra_src"], epat))
    all_a = []
    for pg, src, pattern in pages:
        try:
            pg_soup = BeautifulSoup(fetch(pg), "html.parser")
            for a in pg_soup.find_all("a", href=True):
                all_a.append((a, src, pattern, pg))
        except Exception:
            pass
    for a, src, pattern, pg in all_a:
        title = clean(a.get_text(" ", strip=True))
        href = a["href"]
        if href.startswith("//"):
            href = "http:" + href
        elif not href.startswith("http"):
            href = urljoin(pg, href)
        if len(title) < 9 or not pattern.search(href) or href in seen or title in titles:
            continue
        # 数字报列表页标题常只有副标题（如"拓展时尚产业链条 打造时尚之都核心区"），
        # 需从正文页补全完整标题（含"市委市政协...协商会召开""林清伏"等主题），再判断本地性与评分
        if src == cfg.get("extra_src"):
            full_title = epaper_full_title(href)
            if full_title and len(full_title) > len(title) and len(full_title) < 60:
                title = full_title
        # 数字报要闻版头条常是全国/国际时事，只保留含石狮本地元素的报道
        if cfg.get("local_only") and not any(k in title for k in SS_LOCAL):
            continue
        # 跨期重复：去标点后比对；标题互为前缀（同新闻长短两版）也视为重复
        norm = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", title)
        if any(norm == n or (len(norm) >= 12 and len(n) >= 12 and (norm.startswith(n) or n.startswith(norm))) for n in norm_titles):
            continue
        # 同主题不同表述的重复（如数字报原文与闽南网转载）：主题词+独特数据同时出现才判重
        dup_topic = False
        for key in ["战略性新兴产业", "鹏山工贸学校改扩建", "润心同育家"]:
            if key in title:
                if any(key in prev for prev in titles):
                    dup_topic = True
                    break
        if dup_topic:
            continue
        seen.add(href)
        titles.add(title)
        norm_titles.add(norm)
        date = extract_date(href) or extract_date(str(a.parent))
        score = score_title(title, section)
        # 石狮日报数字报为本地党报、素材价值高，适度加分让其与闽南网新闻同台竞争
        if src == cfg.get("extra_src"):
            score += 12
        # 时效：一律24小时窗口（数据日期当天+前一天），从config.recent_days读取；旧闻一律剔除
        days = RECENT_DAYS
        if not is_recent(date, days, anchor=anchor):
            continue
        par = a.find_parent(["li", "div", "p"])
        ctx = clean(par.get_text(" ", strip=True)) if par else ""
        ctx = ctx.replace(title, "", 1).strip()
        ctx = re.sub(r"^\d{2}-\d{2}", "", ctx).strip()
        ctx = re.sub(r"^[\s|·:：\-—]+", "", ctx)[:200]
        cand.append({"title": title, "url": href, "date": date, "summary": "", "cand": ctx, "score": score, "src": src})
    # 按评分排序，取门槛以上的前 pool 条做摘要
    cand.sort(key=lambda x: x["score"], reverse=True)
    picked = [it for it in cand if it["score"] >= cfg["min_score"]][:cfg["pool"]]
    # 抓正文首段做摘要（并发）
    if picked:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        def get_sum(it):
            try:
                s = BeautifulSoup(fetch(it["url"]), "html.parser")
                # 从正文补全被列表页截断的标题
                og = s.find("meta", property="og:title")
                h1 = s.find("h1")
                full_title = clean(og.get("content", "")) if og else (clean(h1.get_text(" ", strip=True)) if h1 else "")
                if full_title and it["title"][:8] in full_title and len(full_title) > len(it["title"]):
                    if len(full_title) < 60:
                        it["title"] = full_title
                for x in s(["script", "style", "nav", "footer"]):
                    x.decompose()
                full = s.get_text(" ", strip=True)
                dm = re.search(r"20\d{2}[-年/](\d{1,2})[-月/](\d{1,2})", full[:1500])
                if not dm:
                    dm = re.search(r"(?:闽南网|泉州网|东南网)\s*(\d{1,2})月(\d{1,2})日", full)
                if dm and it["date"] == "近期":
                    it["date"] = f"{int(dm.group(1)):02d}-{int(dm.group(2)):02d}"
                for p in s.find_all("p"):
                    tx = clean_summary(p.get_text(" ", strip=True))
                    if 40 <= len(tx) <= 500 and tx != it["title"]:
                        return it, tx[:180]
                return it, ""
            except Exception:
                return it, ""
        with ThreadPoolExecutor(max_workers=10) as ex:
            futs = [ex.submit(get_sum, it) for it in picked]
            for f in as_completed(futs):
                it, sm = f.result()
                it["summary"] = sm or (it["cand"] if len(it["cand"]) >= 30 else it["title"])
                # 标题从正文补全后可能暴露"瞭望/纪事"等低质特征，按最终标题重评分
                it["score"] = score_title(it["title"], section)
        # 复核1：按最终标题重算分数后重新过门槛（剔除补全后暴露的务虚/排除稿）
        picked = [it for it in picked if it["score"] >= cfg["min_score"]]
        # 复核2：正文日期复核时效：统一24小时窗口，剔除实际已过期的新闻（防闽南网URL无日期导致旧闻混入）
        picked = [it for it in picked if is_recent(it["date"], RECENT_DAYS, anchor=anchor)]
    # 排序：分数优先（领导、重要部署、经济数据同属高优先级），同分再按日期新到旧
    picked.sort(key=lambda x: (x["score"], x["date"] != "近期", x["date"]), reverse=True)
    # 领导新闻配额：全国/省/市每板块最多2条，避免领导人活动占满、挤掉重要部署与经济数据
    lead_names = LEADER_NAMES.get(section, [])
    lead_cap = 2 if section in ("national", "fujian", "quanzhou") else cfg["limit"]
    result, lead_cnt = [], 0
    for it in picked:
        if any(k in it["title"] for k in lead_names):
            if lead_cnt >= lead_cap:
                continue
            lead_cnt += 1
        result.append(it)
        if len(result) >= cfg["limit"]:
            break
    for it in result:
        it.pop("cand", None)
        it.pop("score", None)
    return result

def match_rule(title, rules=None):
    """兼容旧调用：按新引擎返回主题的三元组（上级稿口径）。"""
    t = classify_topic(title, "")
    return t[3] if t else DEFAULT_IMPACT

def classify_note(title, summary, section):
    """返回 (盒标签, [(小标题, 正文)×3], 主题ID)。
    主题ID 写入 data-topic 供审核/回归测试追溯——每条文案必须与其主题一致。"""
    key = section != "shishi"
    topic = classify_topic(title, summary)
    tid = topic[0] if topic else "general"
    if tid in ACTIVITY_LIGHT and is_activity(title):
        parts = ACTIVITY_LIGHT[tid][0 if key else 1]
    else:
        parts = (topic[3] if key else topic[4]) if topic else (DEFAULT_IMPACT if key else DEFAULT_MAT)
    labels = ("研判", "对石狮", "材料可用") if key else ("看点", "可用素材", "引用提示")
    return ("对石狮的意义" if key else "材料可用点"), list(zip(labels, parts)), tid

def analyze_impact(title, summary, section):
    """兼容旧调用：返回 (标签, [(小标题, 正文), ...])。"""
    label, rows, _tid = classify_note(title, summary, section)
    return label, rows

def is_key_item(title, summary, section):
    """重点关注判定：只给硬新闻；活动类与文体赛事降为“动态参考”。"""
    if section == "shishi":
        return False
    topic = classify_topic(title, summary)
    tid = topic[0] if topic else "general"
    return tid not in ("sports", "general") and not (
        is_activity(title) and tid not in ("safety", "project_invest"))

def build_card(idx, it, section):
    key = section != "shishi"
    is_key = is_key_item(it["title"], it.get("summary", ""), section)
    if key:
        tag = '<span class="key-tag">★ 重点关注</span>' if is_key else '<span class="mat-tag">动态参考</span>'
    else:
        tag = '<span class="mat-tag">材料可用点</span>'
    box_cls = "impact" if key else "impact material"
    box_label, rows, topic_id = classify_note(it["title"], it.get("summary", ""), section)
    rows_html = "".join(
        f'<div class="impact-row"><span class="irk">{lab}</span><span class="irv">{txt}</span></div>'
        for lab, txt in rows
    )
    import html as _html
    copy_parts = [it['title']]
    if it.get('summary'):
        copy_parts.append(it['summary'])
    copy_parts.append("【" + box_label + "】")
    for lab, txt in rows:
        copy_parts.append(f"{lab}：{txt}")
    copy_parts.append(f"原文：{wx_url(it['url'])}")
    copy_txt = _html.escape("\n".join(copy_parts), quote=True)
    card_cls = "card is-key" if is_key else "card"
    return f'''    <div class="{card_cls}">
      <div class="card-index">{idx:02d}</div>
      <div class="card-body">
        <div class="title-row">
          <a class="card-title" href="{wx_url(it['url'])}" target="_blank" rel="noopener">{it['title']}</a>
          {tag}
        </div>
        <p class="card-summary">{it['summary']}</p>
        <div class="card-meta"><span class="src">{it.get('src', SOURCES[section]['src'])}</span><span class="dot">·</span><span>{it['date']}</span></div>
        <div class="{box_cls}" data-topic="{topic_id}"><span class="lb">{box_label}</span>{rows_html}</div>
        <div class="card-actions"><button class="copy-btn" data-copy="{copy_txt}" title="复制标题+摘要+研判+原文链接，便于写材料引用">⧉ 复制要点</button></div>
      </div>
    </div>'''

def render(data, archive, failed_secs=None, stale_days=0, run_date=None, run_time=None):
    # 徽标日期=数据真实日期（诚实）；运行日/运行时刻=任务可信时刻，二者明确分开
    now = resolve_context(data)[0]          # 数据日，仅用于"数据截至"徽标
    run_date = run_date or get_run_date()   # 运行日，用于健康状态条
    run_time = run_time or datetime.now().strftime("%Y-%m-%d %H:%M")
    generated = datetime.now()
    # ★更新状态胶囊（融入页头，替代原先悬浮在顶部的横条）：明确展示更新时刻/数据日期/滞后，
    #   让用户一眼分辨"系统正常但源站当日稿未发" 与 "系统真的停更"。
    stale = int(stale_days or 0)
    if stale == 0:
        hs_cls, hs_dot, hs_status = "ok", "✓", "当日数据已更新"
    elif stale == 1:
        hs_cls, hs_dot, hs_status = "warn", "!", "数据截至前一日"
    else:
        hs_cls, hs_dot, hs_status = "alert", "!!", f"数据滞后 {stale} 天"
    health_html = (
        f'<div class="hero-status {hs_cls}" id="healthBar">'
        f'<span class="hs-dot">{hs_dot}</span>'
        f'<span class="hs-status">{hs_status}</span>'
        f'<span class="hs-sep"></span>'
        f'<span class="hs-item">本次更新 <b>{run_time}</b>（北京时间）</span>'
        f'</div>'
    )
    # 稳定性提示条：源站失败 时显式告知；滞后≥2天由健康条承担提示，不再重复
    warn_html = ""
    warnings = []
    if failed_secs:
        warnings.append("本次抓取部分板块未成功（" + "、".join(failed_secs) + "），以下内容可能沿用上次缓存，请核对原文日期。")
    if warnings:
        warn_items = "".join(f"<div>{w}</div>" for w in warnings)
        warn_html = f'<div class="sys-warn"><span class="sw-ico">!</span><div>{warn_items}</div></div>'
    wk = ["星期一","星期二","星期三","星期四","星期五","星期六","星期日"][now.weekday()]
    total = sum(len(v) for v in data.values())
    epaper_cnt = sum(1 for it in data.get("shishi", []) if it.get("src") == "石狮日报数字报")
    css = open(os.path.join(BASE, "news_workbench", "style.css"), encoding="utf-8").read()
    # 今日要闻速览：每个板块取首条（已按重要性排序），生成焦点卡片
    focus_items = []
    for sec, cfg in SOURCES.items():
        if data.get(sec):
            it = data[sec][0]
            _, frows = analyze_impact(it["title"], it.get("summary", ""), sec)
            one_liner = frows[0][1] if frows else ""
            focus_items.append(
                f'''<a class="tf-item {cfg['cls']}" href="{wx_url(it['url'])}" target="_blank" rel="noopener">
          <span class="tf-badge">{cfg['icon']}</span>
          <span class="tf-txt"><span>{it['title']}</span><span class="tf-reason">{one_liner}</span><span class="tf-meta">{cfg['name']} · {it['date']}</span></span>
        </a>'''
            )
    focus_html = "\n".join(focus_items)
    sections = []
    for sec, cfg in SOURCES.items():
        cards = "\n\n".join(build_card(i + 1, it, sec) for i, it in enumerate(data[sec]))
        if len(data[sec]) < 3:
            cards += f'\n  <div class="scarcity-note">本层级当日符合\"重要且与石狮相关\"标准的报道较少，宁缺毋滥，未收录一般性动态。可稍后查看更新或翻阅历史月历。</div>'
        sections.append(f'''<section class="section {cfg['cls']}" id="{sec}">
  <div class="sec-head">
    <div class="sec-icon">{cfg['icon']}</div>
    <div class="sec-title">{cfg['name']}</div>
    <div class="sec-desc">{cfg['desc']}</div>
    <div class="sec-count">{len(data[sec])} 条</div>
  </div>
  <div class="list">
{cards}
  </div>
</section>''')
    # 档案统计与JS数据（按日期索引，含板块名）
    archive_days = len(archive)
    archive_total = sum(sum(len(v) for v in d.values()) for d in archive.values())
    # 注入前端的档案副本：链接统一转 https（微信可打开），磁盘存档保持原样
    archive_fe = {d: {sec: [dict(it, url=wx_url(it["url"])) for it in items] for sec, items in secs.items()} for d, secs in archive.items()}
    archive_js = json.dumps(archive_fe, ensure_ascii=False)
    sec_names = json.dumps({k: {"name": v["name"], "icon": v["icon"], "cls": v["cls"]} for k, v in SOURCES.items()}, ensure_ascii=False)
    return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="theme-color" content="#7a1512">
<meta name="description" content="石狮市委办综合科每日新闻速览：全国、福建、泉州、石狮四级要闻一屏掌握，供文稿起草参考。">
<title>{TITLE}</title>
<style>
{css}
</style>
</head>
<body>

<a class="skip-link" href="#main">跳转到主要内容</a>
<div class="progress-bar" id="progressBar"></div>

{warn_html}

<header class="hero">
  <div class="hero-inner">
    <div class="hero-top">
      <div class="emblem">★</div>
      <div>
        <h1>{TITLE}</h1>
        <div class="sub">{CFG['subtitle']}</div>
      </div>
      <div class="badge-day" id="todayBadge">数据截至 {now.year}年{now.month}月{now.day}日　{wk}</div>
    </div>
{health_html}
    <div class="hero-stats">
      <div class="stat"><b>{total}</b><span>条精选要闻</span></div>
      <div class="stat"><b>{total}</b><span>条附解读备注</span></div>
      <div class="stat"><b>{epaper_cnt}</b><span>条石狮日报数字报</span></div>
      <div class="stat"><b>{archive_days}</b><span>天历史存档</span></div>
    </div>
    <div class="hero-note"><b>精选说明：</b>聚焦重大部署与石狮关切，剔除无关资讯；带 <b>★</b> 的条目附研判，点击标题直达原文。</div>
  </div>
</header>

<!-- ============ 今日要闻速览 ============ -->
<div class="today-focus">
  <div class="today-box">
    <div class="today-hd"><span class="flash"></span>今日要闻速览<span class="tip">各层级头条 · 点击直达原文</span></div>
    <div class="today-grid">
{focus_html}
    </div>
  </div>
</div>

<nav class="toolbar">
  <div class="toolbar-inner">
    <div class="jump">
      <a href="#national" class="j1">① 全国</a>
      <a href="#fujian" class="j2">② 福建省</a>
      <a href="#quanzhou" class="j3">③ 泉州市</a>
      <a href="#shishi" class="j4">④ 石狮市</a>
      <a href="#history" class="j5">⑤ 历史月历</a>
    </div>
    <div class="tool-right">
      <div class="search">
        <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4-4"/></svg>
        <input id="searchInput" type="text" placeholder="输入关键词筛选…" aria-label="按关键词筛选新闻">
      </div>
      <label class="toggle"><input type="checkbox" id="keyToggle">只看重点</label>
      <button class="btn-brief" id="copyBrief" aria-label="复制今日简报文本" title="一键生成今日简报文本（含各板块标题与研判），可直接粘贴到材料">⧉ 复制今日简报</button>
      <button class="btn-print" onclick="window.print()" aria-label="打印本页">打印</button>
      <span class="counter" id="counter">显示 {total} / {total} 条</span>
    </div>
  </div>
</nav>

<main id="main">
{chr(10).join(sections)}

<!-- ============ 历史月历 ============ -->
<section class="section s5" id="history">
  <div class="sec-head">
    <div class="sec-icon">史</div>
    <div class="sec-title">历史新闻月历</div>
    <div class="sec-desc">每日存档回看 · 关键词跨天检索</div>
    <div class="sec-count">已存 {archive_days} 天 / {archive_total} 条</div>
  </div>
  <div class="hist-wrap">
    <div class="hist-toolbar">
      <div class="hist-nav">
        <button class="hist-btn" id="prevMonth">‹ 上月</button>
        <span class="hist-month" id="curMonth">—</span>
        <button class="hist-btn" id="nextMonth">下月 ›</button>
      </div>
      <div class="hist-search">
        <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4-4"/></svg>
        <input id="histInput" type="text" placeholder="跨天检索标题/摘要，如：跨境电商、常委会…" aria-label="跨天检索历史新闻">
      </div>
    </div>
    <div class="cal-grid" id="calGrid"></div>
    <div class="hist-legend"><span class="lg-dot"></span>有新闻存档的日期（数字为当日条数），点击回看当日全部新闻</div>
    <div class="hist-result" id="histResult"></div>
  </div>
</section>

<div class="empty" id="empty">没有符合条件的新闻，请调整筛选条件。</div>
</main>

<footer>
  <div class="fline">
    <b>数据来源：</b>{CFG['source_note']}<br>
    <b>数据日期：</b>{now.strftime('%Y-%m-%d')}（以报道实际发布日为准，非运行日）　｜　<b>本次更新：</b>{run_time}（北京时间，自动运行）　｜　<b>刷新安排：</b>{CFG['schedule']['footer_text']}　｜　<b>使用提示：</b>点击标题直达原文核对；解读与材料可用点仅供起草参考，引用前请核实原文表述。<br>
    <b>研判依据：</b>石狮市第九次党代会报告、《石狮市“十五五”规划纲要》、市政府工作报告（政策热词每日自动刷新，可溯源原文）。<br>
    <b>操作：</b>顶部按层级跳转、关键词筛选、勾选"只看重点"快速抓要点；点击板块标题可折叠，卡片悬停可复制标题摘要，右上角"打印"可导出纸质版。
  </div>
</footer>

<div class="float-tools">
  <button class="float-btn" id="expandAll" aria-label="展开或收起全部摘要" title="展开/收起全部摘要"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h10"/></svg></button>
  <button class="float-btn" id="toTop" aria-label="回到顶部" title="回到顶部"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5M5 12l7-7 7 7"/></svg></button>
</div>
<div class="toast" id="toast" role="status" aria-live="polite">已复制到剪贴板</div>

<script>
(function(){{
  // 注意：徽标"数据截至"由服务端数据锚点渲染，前端不得用浏览器时钟覆盖（时钟不可信）
  var input=document.getElementById('searchInput'), toggle=document.getElementById('keyToggle');
  var counter=document.getElementById('counter'), cards=[].slice.call(document.querySelectorAll('.card')), total=cards.length;
  function clearHl(){{
    var marks=[].slice.call(document.querySelectorAll('mark.hl'));
    marks.forEach(function(m){{ m.replaceWith(document.createTextNode(m.textContent)); }});
    document.querySelectorAll('.card-title').forEach(function(a){{ a.normalize(); }});
  }}
  function highlight(q){{
    if(!q)return;
    cards.forEach(function(c){{
      if(c.style.display==='none')return;
      var a=c.querySelector('.card-title'); if(!a)return;
      walkText(a,q);
    }});
  }}
  function walkText(node,q){{
    var walker=document.createTreeWalker(node,NodeFilter.SHOW_TEXT,null,false), nodes=[], n;
    while(n=walker.nextNode())nodes.push(n);
    nodes.forEach(function(tn){{
      var idx=tn.nodeValue.toLowerCase().indexOf(q); if(idx<0)return;
      var frag=document.createDocumentFragment(), pos=0, v=tn.nodeValue, lv=v.toLowerCase();
      while((idx=lv.indexOf(q,pos))>=0){{
        frag.appendChild(document.createTextNode(v.slice(pos,idx)));
        var mk=document.createElement('mark'); mk.className='hl'; mk.textContent=v.slice(idx,idx+q.length);
        frag.appendChild(mk); pos=idx+q.length;
      }}
      frag.appendChild(document.createTextNode(v.slice(pos)));
      tn.parentNode.replaceChild(frag,tn);
    }});
  }}
  function apply(){{
    clearHl();
    var q=input.value.trim().toLowerCase(), only=toggle.checked, shown=0;
    cards.forEach(function(c){{
      var ok=(!q||c.textContent.toLowerCase().indexOf(q)>=0)&&(!only||c.classList.contains('is-key'));
      c.style.display=ok?'':'none'; if(ok)shown++;
    }});
    counter.textContent='显示 '+shown+' / '+total+' 条';
    document.getElementById('empty').style.display=shown?'none':'block';
    highlight(q);
  }}
  input.addEventListener('input',apply); toggle.addEventListener('change',apply);
  document.querySelectorAll('.jump a').forEach(function(a){{
    a.addEventListener('click',function(e){{ e.preventDefault(); var t=document.querySelector(a.getAttribute('href')); if(t){{ t.classList.remove('collapsed'); t.scrollIntoView({{behavior:'smooth',block:'start'}}); }} }});
  }});

  // ===== 阅读进度条 =====
  var pbar=document.getElementById('progressBar');
  function updProgress(){{
    var h=document.documentElement.scrollHeight-window.innerHeight;
    pbar.style.width=(h>0?(window.scrollY/h*100):0)+'%';
  }}
  window.addEventListener('scroll',updProgress,{{passive:true}}); updProgress();

  // ===== 提示气泡 =====
  var toast=document.getElementById('toast'), toastTimer;
  function showToast(msg){{
    toast.textContent=msg; toast.classList.add('show');
    clearTimeout(toastTimer); toastTimer=setTimeout(function(){{toast.classList.remove('show')}},1800);
  }}

  // ===== 一键复制（标题+摘要+原文）=====
  function copyText(txt){{
    if(navigator.clipboard && navigator.clipboard.writeText){{
      return navigator.clipboard.writeText(txt);
    }}
    return new Promise(function(res,rej){{
      var ta=document.createElement('textarea'); ta.value=txt; ta.style.position='fixed'; ta.style.opacity='0';
      document.body.appendChild(ta); ta.select();
      try{{ document.execCommand('copy'); res(); }}catch(e){{ rej(e); }}
      document.body.removeChild(ta);
    }});
  }}
  document.addEventListener('click',function(e){{
    var b=e.target.closest?e.target.closest('.copy-btn'):null;
    if(!b)return;
    e.preventDefault(); e.stopPropagation();
    copyText(b.getAttribute('data-copy')||'').then(function(){{
      var old=b.textContent; b.textContent='✓ 已复制'; b.classList.add('done');
      showToast('已复制标题、摘要、研判和原文链接');
      setTimeout(function(){{ b.textContent=old; b.classList.remove('done'); }},1800);
    }});
  }});

  // ===== 一键复制今日简报（按板块汇总标题+研判，可直接粘贴到材料）=====
  var briefBtn=document.getElementById('copyBrief');
  if(briefBtn) briefBtn.addEventListener('click',function(){{
    var lines=[];
    var badge=document.getElementById('todayBadge');
    lines.push('石狮市委办综合科·每日新闻速览');
    lines.push(badge?badge.textContent.trim():'');
    lines.push('————————————————');
    document.querySelectorAll('main .section').forEach(function(sec){{
      if(sec.id==='history')return;
      var ht=sec.querySelector('.sec-title'); if(!ht)return;
      lines.push('【'+ht.textContent.trim()+'】');
      sec.querySelectorAll('.card').forEach(function(c){{
        var t=c.querySelector('.card-title'); if(!t)return;
        lines.push('· '+t.textContent.trim());
        c.querySelectorAll('.impact-row').forEach(function(r){{
          var k=r.querySelector('.irk'), v=r.querySelector('.irv');
          if(k&&v) lines.push('   '+k.textContent.trim()+'：'+v.textContent.trim());
        }});
      }});
      lines.push('');
    }});
    copyText(lines.join('\\n')).then(function(){{
      var old=briefBtn.textContent; briefBtn.textContent='✓ 已复制简报'; briefBtn.classList.add('done');
      showToast('今日简报已复制，可直接粘贴到材料');
      setTimeout(function(){{ briefBtn.textContent=old; briefBtn.classList.remove('done'); }},2000);
    }});
  }});

  // ===== 板块折叠 =====
  document.querySelectorAll('.section .sec-head').forEach(function(h){{
    h.addEventListener('click',function(e){{
      if(e.target.closest('a,button'))return;
      h.parentElement.classList.toggle('collapsed');
    }});
  }});

  // ===== 悬浮工具 =====
  var expandAll=document.getElementById('expandAll');
  expandAll.addEventListener('click',function(){{
    var secs=[].slice.call(document.querySelectorAll('.section'));
    var anyExpanded=secs.some(function(s){{return !s.classList.contains('collapsed')}});
    secs.forEach(function(s){{ s.classList.toggle('collapsed', anyExpanded); }});
    showToast(anyExpanded?'已收起全部板块':'已展开全部板块');
  }});
  document.getElementById('toTop').addEventListener('click',function(){{
    window.scrollTo({{top:0,behavior:'smooth'}});
  }});

  // ===== 历史月历 =====
  var ARCHIVE = {archive_js};
  var SECN = {sec_names};
  var calY, calM;
  var grid=document.getElementById('calGrid'), mlabel=document.getElementById('curMonth');
  var result=document.getElementById('histResult'), hinput=document.getElementById('histInput');

  function esc(s){{ return String(s).replace(/[&<>"]/g,function(c){{return {{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c];}}); }}
  function dayCount(ds){{
    var d=ARCHIVE[ds]; if(!d) return 0; var n=0;
    for(var k in d) n+=d[k].length; return n;
  }}
  function pad(n){{ return n<10?'0'+n:''+n; }}
  function renderCal(){{
    mlabel.textContent=calY+'年 '+(calM+1)+'月';
    grid.innerHTML='';
    ['一','二','三','四','五','六','日'].forEach(function(w){{
      var h=document.createElement('div'); h.className='cal-wd'; h.textContent=w; grid.appendChild(h);
    }});
    var first=new Date(calY,calM,1).getDay(); first=(first+6)%7; // 周一为一周起点
    var days=new Date(calY,calM+1,0).getDate();
    for(var i=0;i<first;i++){{ var e=document.createElement('div'); e.className='cal-cell empty'; grid.appendChild(e); }}
    for(var d=1;d<=days;d++){{
      var ds=calY+'-'+pad(calM+1)+'-'+pad(d), n=dayCount(ds);
      var c=document.createElement('div');
      c.className='cal-cell'+(n?' has-data':'')+(ds===new Date().toISOString().slice(0,10)?' today':'');
      c.innerHTML='<span class="cal-num">'+d+'</span>'+(n?'<span class="cal-cnt">'+n+'</span>':'');
      if(n) c.onclick=(function(x){{ return function(){{ showDay(x); }}; }})(ds);
      grid.appendChild(c);
    }}
  }}
  function cardHtml(it, sec, ds){{
    var sm=SECN[sec]||{{}};
    return '<div class="hist-card '+ (sm.cls||'') +'"><div class="hc-meta"><span class="hc-badge">'+esc(sm.icon||'')+' '+esc(sm.name||sec)+'</span><span class="hc-date">'+ds+'</span></div>'
      +'<a class="hc-title" href="'+esc(it.url)+'" target="_blank" rel="noopener">'+esc(it.title)+'</a>'
      +'<p class="hc-sum">'+esc(it.summary||'')+'</p></div>';
  }}
  function showDay(ds){{
    var d=ARCHIVE[ds]; if(!d) return;
    var html='<div class="hr-head">'+ds+' 新闻回看（共 '+dayCount(ds)+' 条）</div>';
    for(var k in SOURCES_ORDER){{
      var sec=SOURCES_ORDER[k];
      if(d[sec]&&d[sec].length){{
        d[sec].forEach(function(it){{ html+=cardHtml(it,sec,ds); }});
      }}
    }}
    result.innerHTML=html;
    result.scrollIntoView({{behavior:'smooth',block:'nearest'}});
  }}
  var SOURCES_ORDER=['national','fujian','quanzhou','shishi'];
  function doSearch(){{
    var q=hinput.value.trim().toLowerCase(); result.innerHTML='';
    if(!q){{ result.innerHTML='<div class="hr-tip">输入关键词可跨天检索全部历史新闻；点击上方日期可回看当天全部。</div>'; return; }}
    var hits=[];
    for(var ds in ARCHIVE){{
      for(var k in SOURCES_ORDER){{
        var sec=SOURCES_ORDER[k];
        (ARCHIVE[ds][sec]||[]).forEach(function(it){{
          if((it.title+' '+(it.summary||'')).toLowerCase().indexOf(q)>=0) hits.push({{ds:ds,sec:sec,it:it}});
        }});
      }}
    }}
    hits.sort(function(a,b){{ return a.ds<b.ds?1:-1; }});
    var html='<div class="hr-head">检索「'+esc(q)+'」：命中 '+hits.length+' 条</div>';
    if(!hits.length) html+='<div class="hr-tip">未找到匹配新闻，换个关键词试试。</div>';
    hits.slice(0,80).forEach(function(h){{ html+=cardHtml(h.it,h.sec,h.ds); }});
    if(hits.length>80) html+='<div class="hr-tip">仅显示最近 80 条，请细化关键词。</div>';
    result.innerHTML=html;
  }}

  // 初始化：定位到最新存档月份
  var dates=Object.keys(ARCHIVE).sort();
  if(dates.length){{ var p=dates[dates.length-1].split('-'); calY=parseInt(p[0]); calM=parseInt(p[1])-1; }}
  else {{ var t=new Date(); calY=t.getFullYear(); calM=t.getMonth(); }}
  renderCal(); doSearch();
  document.getElementById('prevMonth').onclick=function(){{ calM--; if(calM<0){{calM=11;calY--;}} renderCal(); }};
  document.getElementById('nextMonth').onclick=function(){{ calM++; if(calM>11){{calM=0;calY++;}} renderCal(); }};
  hinput.addEventListener('input',doSearch);

  // 微信内置浏览器兼容：拦截新闻外链，改为当前窗口打开（_blank 在微信里常被拦截无反应）
  var isWechat = /MicroMessenger/i.test(navigator.userAgent);
  if(isWechat){{
    document.addEventListener('click',function(e){{
      var a = e.target.closest ? e.target.closest('a.card-title, a.hc-title') : null;
      if(a && a.href && /^https?:/.test(a.href)){{
        e.preventDefault();
        window.location.href = a.href;
      }}
    }}, true);
  }}
}})();
</script>
</body>
</html>
'''

def merge_data(existing, fresh):
    """增量合并：以当天已有档案为基础，只追加不重复的新新闻（按URL+标题双重去重）"""
    merged = {}
    for sec in SOURCES:
        old = existing.get(sec, [])
        new = fresh.get(sec, [])
        seen_urls = {it["url"] for it in old}
        seen_titles = {it["title"] for it in old}
        combined = list(old)
        added = 0
        for it in new:
            if it["url"] in seen_urls or it["title"] in seen_titles:
                continue
            combined.append(it)
            seen_urls.add(it["url"])
            seen_titles.add(it["title"])
            added += 1
        # 新到旧排序，每板块上限12条防止无限膨胀
        combined.sort(key=lambda x: (x["date"] != "近期", x["date"]), reverse=True)
        merged[sec] = combined[:12]
        print(f"  {SOURCES[sec]['name']}: 原有 {len(old)} + 新增 {added} = {len(merged[sec])} 条", flush=True)
    return merged

def main(mode="full"):
    print(f"开始更新新闻工作台（{'全量覆盖' if mode=='full' else '增量叠加'}模式）...", flush=True)
    data = {}
    failed_secs = []  # 本次抓取失败的板块，用于页面透明提示（防止旧闻冒充新数据）
    for sec, cfg in SOURCES.items():
        try:
            items = collect(sec, cfg)
            data[sec] = items
            print(f"  {cfg['name']}: {len(items)} 条精选", flush=True)
        except Exception as e:
            print(f"  ⚠ {cfg['name']} 抓取失败: {e}，将沿用缓存", flush=True)
            failed_secs.append(cfg["name"])
            data[sec] = []
    cached_count = 0
    if os.path.exists(CACHE):
        try:
            old = json.load(open(CACHE, encoding="utf-8"))
            for sec in SOURCES:
                if not data[sec]:
                    data[sec] = old.get(sec, [])
                    if data[sec]:
                        cached_count += 1
                        # 抓取为0、沿用缓存的板块也纳入提示（云端海外网络访问国内站常整板块超时）
                        label = SOURCES[sec]["name"]
                        if label not in failed_secs:
                            failed_secs.append(label)
        except Exception:
            pass
    if failed_secs:
        print(f"  ⚠ {len(failed_secs)} 个板块抓取失败/沿用缓存" + (f"（{cached_count} 个已用缓存兜底）" if cached_count else "") + "，将在页面标注", flush=True)
    if sum(len(v) for v in data.values()) == 0:
        print("错误：所有来源均无数据，保留原页面。", file=sys.stderr)
        sys.exit(1)
    json.dump(data, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    # ★ 双锚点：数据日(徽标/归档,诚实) 与 运行日(时效基准,可信) 分离
    anchor, anchor_src = resolve_context(data)          # 数据日：真实抓到的最新新闻日期
    run_date = get_run_date()                           # 运行日：GitHub Actions 注入(UTC+8) 或本地兜底
    run_time = (os.environ.get("NEWS_RUN_TIME") or "").strip() or datetime.now().strftime("%Y-%m-%d %H:%M")
    date_str = anchor.strftime("%Y-%m-%d")
    run_str = run_date.strftime("%Y-%m-%d")
    da = CFG.setdefault("date_anchor", {})
    da["last_data_date"] = date_str
    json.dump(CFG, open(CONFIG_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    # 滞后天数 = 运行日 - 数据日（数据日不应晚于运行日；负数按0处理）
    fresh = max(0, (run_date.date() - anchor.date()).days)
    print(f"  数据日期: {date_str}（来源 {anchor_src}）｜运行日: {run_str}｜滞后 {fresh} 天", flush=True)
    if fresh > da.get("freshness_max_days", 5):
        print(f"  ⚠ 数据已滞后 {fresh} 天，超过阈值 {da.get('freshness_max_days',5)}，请核查抓取源或锁定 config.date_anchor.manual", file=sys.stderr, flush=True)
    # 写入历史档案（按数据日期索引，非系统时钟）
    today = date_str
    archive = {}
    if os.path.exists(ARCHIVE):
        try:
            archive = json.load(open(ARCHIVE, encoding="utf-8"))
        except Exception:
            archive = {}
    if today in archive and (mode == "merge" or fresh >= 1):
        # 增量模式：叠加当天新稿；全量模式但数据日滞后(清晨没抓到当日稿，用的是昨日缓存)：
        # 与已有档案合并保留，避免清晨低质抓取覆盖掉昨天白天已积累的当日稿（2026-12-21 根治）
        data = merge_data(archive[today], data)
    archive[today] = data  # 全量覆盖 / 增量合并后的当天完整数据
    json.dump(archive, open(ARCHIVE, "w", encoding="utf-8"), ensure_ascii=False)
    html = render(data, archive, failed_secs=failed_secs, stale_days=fresh,
                  run_date=run_date, run_time=run_time)
    # ★ 发布闸门：先写临时文件并强制自检，通过后才覆盖正式发布入口，杜绝坏页面上线
    tmp_page = os.path.join(BASE, "news_workbench", ".index.candidate.html")
    open(tmp_page, "w", encoding="utf-8").write(html)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from validate import check as gate_check
    gate_errs = gate_check(tmp_page)
    if gate_errs:
        print("发布闸门未通过，本次不更新线上页面：", file=sys.stderr, flush=True)
        for e in gate_errs:
            print("  ✗ " + e, file=sys.stderr, flush=True)
        open(tmp_page + ".errlog", "w", encoding="utf-8").write("\n".join(gate_errs))
        sys.exit(2)
    open(OUT, "w", encoding="utf-8").write(html)
    os.makedirs(SITE_DIR, exist_ok=True)
    open(SITE_INDEX, "w", encoding="utf-8").write(html)
    # ★ 发布取证：exit 0 ≠ 真正上线。写状态文件 + 读回三方 md5 比对，供 drift 对账。
    import hashlib
    state = {
        "published_at": run_time + ":00" if len(run_time) == 16 else datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "data_date": date_str,
        "run_date": run_str,
        "run_time": run_time,
        "anchor_src": anchor_src,
        "mode": mode,
        "freshness_days": fresh,
        "counts": {sec: len(v) for sec, v in data.items()},
        "total": sum(len(v) for v in data.values()),
        "archive_days": len(archive),
        "md5": hashlib.md5(open(SITE_INDEX, "rb").read()).hexdigest(),
        "gate": "passed",
    }
    json.dump(state, open(os.path.join(BASE, "news_workbench", "publish_state.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    # 读回校验：确认磁盘上的三个副本内容一致（防写一半/被覆盖）
    copies = [html, open(OUT, encoding="utf-8").read(), open(SITE_INDEX, encoding="utf-8").read()]
    if len(set(copies)) != 1:
        print("⚠ 发布读回校验失败：三处副本内容不一致", file=sys.stderr, flush=True)
        sys.exit(3)
    print(f"完成：{OUT}（数据日期 {date_str}，{state['total']} 条精选，历史共 {len(archive)} 天，闸门通过，读回一致）", flush=True)

if __name__ == "__main__":
    import sys
    mode = "merge" if "--merge" in sys.argv else "full"
    main(mode)

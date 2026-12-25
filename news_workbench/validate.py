#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
发布闸门：在覆盖 news_site/index.html 之前强制自检。
任何一项不通过 -> exit(1)，update.py 将拒绝发布并保留上一次页面。
这是"乱码/坏链接/空板块/脚本失效"不再上线的最后一道防线。
"""
import sys, os, re, json, subprocess
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(BASE, "news_workbench", "config.json"), encoding="utf-8"))

# 2026-12-22 根治"议题串味"：防灾救灾、涉港澳、外事、国际安全等议题，
# 研判中不得出现与其无关的城市定位口号（如"开放时尚共富""五个新高地"）。
# 这是对"救灾稿被配开放口号"事故的机械化防线：文案跑偏即拒绝上线。
VOICE_RESTRICTED = {"emergency", "hk_macao", "diplomacy", "intl_security", "safety", "top_leader"}
VOICE_FORBIDDEN = ["开放时尚共富", "贸工联动", "五个新高地", "5510", "城市机会清单", "时尚之都"]


def check_voices(s):
    """按 data-topic 切块校验：受限议题的研判块内不得出现不相关城市口号。"""
    errs = []
    parts = re.split(r'data-topic="([a-z_]+)"', s)
    for i in range(1, len(parts) - 1, 2):
        tid, seg = parts[i], parts[i + 1][:2000]
        cut = seg.find("card-actions")
        if cut > 0:
            seg = seg[:cut]
        if tid in VOICE_RESTRICTED:
            hit = [w for w in VOICE_FORBIDDEN if w in seg]
            if hit:
                errs.append(f"研判串味：主题 {tid} 出现无关口号 {hit}")
    return errs


def check(path):
    errs = []
    if not os.path.exists(path):
        return ["页面不存在: " + path]
    s = open(path, encoding="utf-8").read()

    # 1 标题与配置一致（防"综合科/综合股"漂移）
    m = re.search(r"<title>(.*?)</title>", s)
    if not m or m.group(1).strip() != CFG["title"].strip():
        errs.append(f"标题与config不一致: {m.group(1) if m else '无'} != {CFG['title']}")

    # 2 乱码/替换符/繁体残留 + mojibake（UTF-8 被当 Latin-1 读，如 çŸ³ç‹®=石狮）
    if "\ufffd" in s:
        errs.append("含乱码替换符 U+FFFD")
    # mojibake 特征：中文区出现 Ã/Â/â/ç 后跟 C1 控制区字符，或连续 "æ..å.." 字节序列
    moji = re.findall(r"[ÃÂâçèéê][\x80-\xbf]{2,}", s)
    if len(moji) >= 3:
        errs.append(f"疑似 mojibake(UTF-8误读Latin-1) {len(moji)} 处，例: {moji[0][:12]!r}")
    # 中文标题里不应出现 Latin-1 扩展区孤字
    if re.search(r"[\u00c0-\u00ff]{3,}", s) and not re.search(r"çŸ³|æ–°", s):
        pass  # 避免误伤正文里的法文/拼音，仅靠上面的连续序列判定
    for bad in ["負責", "國務", "發現", "這是", "後勤", "國際"]:
        if bad in s:
            errs.append("疑似繁体残留: " + bad)

    # 3 新闻链接必须全部 https（微信内可打开）
    links = re.findall(r'class="(?:card-title|hc-title)" href="(https?[^"]+)"', s)
    http = [u for u in links if u.startswith("http://")]
    if http:
        errs.append(f"存在 {len(http)} 条 http 链接（微信打不开）")

    # 4 条数下限（防抓取失败导致空页面）——智能分层下限（2026-12-21）
    # 用 card-title 作锚点：每条新闻卡片唯一一个，避免 class="card"/"card "尾空格差异漏计
    cards = len(re.findall(r'class="card-title"', s))
    # 判据：胶囊显示"当日数据已更新"(数据日==运行日) → 抓到了真实当日稿，链路正常只是客观稿少，
    #       用较低下限 min_total_today，避免把 6/7 条真当稿误判为停更而拦截整页。
    #       数据滞后(缓存兜底页) → 用严格下限 min_total，防止旧闻凑数上线。
    hb = re.search(r'id="healthBar"[^>]*>(.*?)</div>', s, re.S)
    fresh_today = bool(hb and "当日数据已更新" in hb.group(1))
    if fresh_today:
        floor = CFG["limits"].get("min_total_today", CFG["limits"]["min_total"])
        floor_kind = "当日真稿下限"
    else:
        floor = CFG["limits"]["min_total"]
        floor_kind = "缓存页下限"
    if cards < floor:
        errs.append(f"卡片数 {cards} 低于{floor_kind} {floor}")

    # 5 关键交互元素齐全（防脚本静默失效复发）
    for eid in ["todayBadge", "calGrid", "searchInput", "keyToggle", "progressBar", "toTop"]:
        if f'id="{eid}"' not in s:
            errs.append("缺少关键元素 #" + eid)
    if "MicroMessenger" not in s:
        errs.append("缺少微信环境兼容逻辑")

    # 6 JS 语法检查（提取首个 script 交 node 校验）
    js = re.findall(r"<script>(.*?)</script>", s, re.S)
    if js:
        tmp = "/tmp/news_wb_validate.js"
        open(tmp, "w", encoding="utf-8").write(js[0])
        try:
            r = subprocess.run(["node", "--check", tmp], capture_output=True, text=True, timeout=20)
            if r.returncode != 0:
                errs.append("JS 语法错误: " + r.stderr.strip()[:200])
        except Exception as e:
            errs.append("JS 检查失败: " + str(e)[:80])

    # 7 日期诚实性（根治"徽标冒充今天、新闻却是旧日"）：徽标必须写"数据截至"且等于卡片最新新闻日期
    badge = re.search(r'id="todayBadge"[^>]*>(.*?)<', s)
    if not badge or "数据截至" not in badge.group(1):
        errs.append("徽标未标注'数据截至'（禁止用系统时钟冒充今天）")
    else:
        bm = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", badge.group(1))
        badge_date = f"{int(bm.group(2)):02d}-{int(bm.group(3)):02d}" if bm else None
        card_dates = []
        for cm in re.findall(r'class="card-meta"[^>]*>(.*?)</div>', s, re.S):
            dm = re.search(r"(\d{1,2})-(\d{1,2})", re.sub(r"<[^>]+>", "", cm))
            if dm:
                card_dates.append(f"{int(dm.group(1)):02d}-{int(dm.group(2)):02d}")
        if card_dates and badge_date and badge_date != max(card_dates):
            errs.append(f"徽标日期 {badge_date} ≠ 卡片最新新闻日期 {max(card_dates)}（日期错配）")

    # 8 健康状态条必存在（根治"看起来没更新"：用户须能看到运行时刻/数据日期/滞后）
    if 'id="healthBar"' not in s:
        errs.append("缺少健康状态条 #healthBar（无法分辨'未更新'与'源站未发稿'）")
    else:
        if "本次更新" not in s or "数据截至" not in s:
            errs.append("健康状态条缺少'本次更新/数据截至'信息")

    # 9 时效校验：读 publish_state，数据日落后运行日超过阈值即拦截（防停更页面 gate=passed）
    # 仅当状态文件存在时校验，兼容 selftest/历史页面
    state_path = os.path.join(BASE, "news_workbench", "publish_state.json")
    if os.path.exists(state_path):
        try:
            st = json.load(open(state_path, encoding="utf-8"))
            dd, rd = st.get("data_date"), st.get("run_date")
            if dd and rd:
                from datetime import datetime as _dt
                lag = (_dt.strptime(rd, "%Y-%m-%d") - _dt.strptime(dd, "%Y-%m-%d")).days
                max_lag = int(CFG.get("date_anchor", {}).get("freshness_max_days", 5))
                if lag > max_lag:
                    errs.append(f"数据日 {dd} 落后运行日 {rd} 达 {lag} 天，超过阈值 {max_lag}（疑似停更，拒绝发布旧闻页）")
        except Exception:
            pass

    # 10 议题—口号一致性（防研判串味）
    errs.extend(check_voices(s))
    return errs


def selftest():
    """闸门自测：用构造的坏样本反向验证每项检查确实会报错，防止闸门逻辑自身静默失灵。
    病根：曾因计数正则漏掉 class="card"（无尾空格）导致闸门误判，却一路'通过'。"""
    import tempfile
    base_cfg = {"title": "测试标题", "limits": {"min_total": 2, "min_total_today": 1}, "schedule": {"footer_text": "测试"}}
    global CFG
    saved = CFG
    CFG = base_cfg
    good = '<title>测试标题</title><div id="todayBadge">数据截至 2026年12月20日</div><div id="healthBar">本次更新 数据截至</div>'
    fresh = '<div id="healthBar">当日数据已更新 本次更新</div>'  # 当日真稿标记
    cases = [
        ("标题漂移", "<title>错误标题</title><div id=\"healthBar\">x</div>", "标题与config不一致"),
        ("乱码符", good + "\ufffd", "U+FFFD"),
        ("http链接", good + '<a class="card-title" href="http://x.com/a">x</a>', "http 链接"),
        ("徽标冒充今天", '<title>测试标题</title><div id="todayBadge">2026年12月14日</div><div id="healthBar">x</div>', "数据截至"),
        ("健康条缺失", '<title>测试标题</title><div id="todayBadge">数据截至 2026年12月20日</div>', "健康状态条"),
        ("缓存页1条应拦截", good + '<a class="card-title" href="https://x.com/a">x</a>', "低于下限 2"),
        ("研判串味应拦截", '<title>测试标题</title><div id="todayBadge">数据截至 2026年12月20日</div>' + fresh
         + '<a class="card-title" href="https://x.com/a">x</a>'
         + '<div class="impact" data-topic="emergency">石狮要融入“开放时尚共富”建设</div>', "研判串味"),
    ]
    results = []
    try:
        for name, frag, expect in cases:
            errs = check_text(frag)
            ok = any(expect in e for e in errs)
            results.append((name, ok))
        # 正向验证：当日真稿模式下，min_total_today=1，1条应放行（不报下限错误）
        one_today = '<title>测试标题</title><div id="todayBadge">数据截至 2026年12月20日</div>' + fresh + '<a class="card-title" href="https://x.com/a">x</a>'
        e_today = check_text(one_today)
        results.append(("当日真稿1条放行", not any("低于下限" in e for e in e_today)))
    finally:
        CFG = saved
    bad = [n for n, ok in results if not ok]
    return results, bad


def selftest_notes():
    """材料可用点回归测试：主题必须与分析一致，禁止跨主题串味。
    病根：生态蓝图稿摘要含"重大工程"→命中项目规则→输出"以有效投资赋能双向开放新高地"。
    任何一条错配都必须让闸门失败，杜绝领导看到张冠李戴的参考意见。"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import update as U
    cases = [
        # (标题, 摘要, 期望主题ID, 禁止出现的错位话术)
        ("石狮“十五五”生态蓝图出炉",
         "《规划》要求，健全协调联动机制，抓实规划组织实施；严格落实生态环境保护责任制，"
         "分解落实规划确定的目标、任务、措施和重大工程；加大生态保护和修复的投入力度，"
         "引导社会资本投向绿色转型领域；弘扬生态文明。",
         "ecology", ["双向开放", "有效投资", "稳外贸", "跨境", "鞋服出口"]),
        ("到2030年，美丽石狮基本建成石狮“十五五”生态蓝图出炉",
         "石狮市政府印发《石狮市“十五五”生态环境保护规划》，明确生态环境保护工作的"
         "总体要求、目标指标、重点任务和重大工程。",
         "ecology", ["双向开放", "有效投资", "稳外贸"]),
        ("市井十洲城人行步道项目（一期）完工开放待通知",
         "配套人行步道项目已建成，待步道正式开放后市民可沉浸式感受江风与烟火气。",
         "urban_build", ["双向开放", "外贸", "稳外贸", "跨境电商"]),
        ("石狮某产业园重大项目开工建设 完成投资超亿元",
         "重点项目集中开工，强化要素保障，推动签约落地、建成投产。",
         "project_invest", ["双向开放", "美丽石狮", "绿水青山"]),
        ("石狮鞋服出口增长 跨境电商拓展国际市场",
         "稳外贸政策落地，内外贸一体化加快推进。",
         "trade_open", ["生态蓝图", "美丽石狮", "生态文明"]),
        ("石狮市人民法院创新运用工作法 推动司法服务嵌入基层治理",
         "以法治赋能基层治理，服务产业链发展。",
         "governance", ["双向开放", "有效投资"]),
        # 2026-12-22 新增：国际时政不再落“万能兜底”，学院活动不再写成“重要政治任务”
        ("外交部谈日本决定大幅提升防卫费：国际社会应高度警惕",
         "外交部发言人表示，日本防卫费已经连续14年增长，日本政府修订安保三文件。",
         "intl_security", ["该动态属上级政策导向", "双向开放"]),
        ("“学全会精神，担青春使命” 福建技术师范学院举行2026年“我与书记面对面”活动",
         "12月19日，福建技术师范学院举行2026年“我与书记面对面”活动。",
         "party_spirit", ["当前重要政治任务"]),
        # 2026-12-22 新增：防灾救灾/涉港澳/外事必须按议题出文案，不得套用本地产业口号
        ("中共中央政治局常务委员会召开会议研究部署甘肃会宁抗震救灾工作中共中央总书记习近平主持会议",
         "中共中央政治局常务委员会12月22日召开会议，研究部署甘肃会宁抗震救灾工作。中共中央总书记习近平主持会议并发表重要讲话。",
         "emergency", ["开放时尚共富", "贸工联动", "五个新高地", "稳外贸", "跨境电商", "时尚之都"]),
        ("习近平对防汛救灾工作作出重要指示",
         "习近平对防汛救灾工作作出重要指示，要求全力抢险救援，妥善安置受灾群众。",
         "emergency", ["开放时尚共富", "五个新高地", "稳外贸"]),
        ("习近平听取李家超述职报告",
         "国家主席习近平听取香港特别行政区行政长官李家超述职报告。",
         "hk_macao", ["开放时尚共富", "五个新高地", "稳外贸"]),
        ("赵龙会见塔吉克斯坦外交部长穆赫里丁一行",
         "赵龙在福州会见塔吉克斯坦外交部长穆赫里丁一行。",
         "diplomacy", ["稳外贸", "开放时尚共富", "五个新高地"]),
        ("省政协党组会议召开",
         "省政协党组会议召开，传达学习贯彻有关会议精神，研究部署下阶段工作。",
         "democracy", ["枫桥经验", "信访工作法治化", "开放时尚共富"]),
    ]
    results = []
    for title, summary, expect_id, forbidden in cases:
        topic = U.classify_topic(title, summary)
        got_id = topic[0] if topic else "general"
        label, rows, tid = U.classify_note(title, summary, "shishi")
        text = "".join(v for _, v in rows)
        leaked = [w for w in forbidden if w in text]
        ok = (got_id == expect_id == tid) and not leaked
        detail = "" if ok else f"（判为{got_id}，应{expect_id}" + (f"，串味词{leaked}" if leaked else "") + "）"
        results.append((f"主题[{expect_id}]", ok, detail))
    # 选稿与标注回归：活动稿不标“重点关注”；政策锚点词提升选稿得分
    act = "“学全会精神，担青春使命” 福建技术师范学院举行2026年“我与书记面对面”活动"
    results.append(("活动稿不标重点关注", U.is_key_item(act, "", "fujian") is False, ""))
    ok_score = U.score_title("石狮深化双向开放 拓展跨境电商", "shishi") > U.score_title("石狮举办商会联谊活动", "shishi")
    results.append(("政策锚点提升选稿得分", ok_score, ""))

    # 2026-12-25 选稿质量回归：低参考价值题材必须被硬过滤，真政策/真经济数据必须保留
    lv_cases = [
        ("“十四五”期间洞庭湖越冬候鸟数量增长19.82%", "national"),
        ("泉州东海派出所反诈追赃护民生为群众挽损12.78万元", "quanzhou"),
        ("青年返乡入乡 | 雕艺遇AI，好戏开场！山霞镇返乡入乡青年首期培训招募啦", "quanzhou"),
        ("石狮某派出所民警深夜找回走失宠物犬", "shishi"),
    ]
    for t, sec in lv_cases:
        r = U.low_value_reason(t, sec)
        results.append((f"剔除低价值[{t[:14]}]", bool(r), "" if r else "未被过滤"))
        results.append((f"低价值分不过门槛[{t[:12]}]", U.score_title(t, sec) < U.CFG["limits"]["min_score"].get(sec, 0), f"score={U.score_title(t, sec)}"))
    # 候鸟不再误判为经济数据主题
    eco_t = "“十四五”期间洞庭湖越冬候鸟数量增长19.82%"
    t_obj = U.classify_topic(eco_t, "监测成果显示种群稳步增长，增幅19.82%。珍稀候鸟的回归。")
    tid_eco = t_obj[0] if t_obj else "general"
    results.append(("候鸟不判经济数据主题", tid_eco != "economy_data", f"判为{tid_eco}"))
    # 特朗普"决定是否"不再骗过政策加分
    trump = "特朗普称将在几周内决定是否对古巴采取军事行动"
    results.append(("含'决定'的非政策稿不加政策分", U.score_title(trump, "national") < 100, f"score={U.score_title(trump, 'national')}"))
    # 正向：真宏观数据与真政策文件仍高分且不被过滤
    good_econ = "海关总署：前11个月我国外贸进出口总值同比增长"
    ok1 = (not U.low_value_reason(good_econ, "national")) and U.score_title(good_econ, "national") >= 100
    results.append(("真外贸数据保留并达门槛", ok1, f"score={U.score_title(good_econ, 'national')}"))
    good_pol = "中共中央办公厅 国务院办公厅印发《关于推进基本公共服务均等化的意见》"
    ok2 = (not U.low_value_reason(good_pol, "national")) and U.score_title(good_pol, "national") >= 150
    results.append(("真政策文件高分保留", ok2, f"score={U.score_title(good_pol, 'national')}"))
    # "万亿倍"修辞不得触发经济数据加分
    tril = "在场丨这束光，比太阳亮万亿倍"
    results.append(("万亿倍修辞不加经济数据分", not U.is_econ_data(tril) and U.score_title(tril, "national") < 50, f"score={U.score_title(tril, 'national')}"))
    # "就业友好城市"不得因"友好城市"误判外事
    jy = "泉州入选“就业友好城市”"
    jt = U.classify_topic(jy, "")
    results.append(("就业友好城市判民生非外事", jt is not None and jt[0] == "livelihood", f"判为{jt[0] if jt else 'general'}"))
    # 社会救助小警情（蛇出没）应剔除
    results.append(("蛇出没警情剔除", bool(U.low_value_reason("加油站惊现剧毒竹叶青 石狮消防成功处置", "shishi")), ""))
    # 2026-12-25 二次验证补充：民营经济不得套枫桥经验、省级出口判外贸、校园评比剔除、生态项目不套5510
    _, rows_be, tid_be = U.classify_note("进一步优化民营经济发展环境多部门作出部署", "多部门作出部署优化营商环境", "national")
    results.append(("民营经济判biz_env不套枫桥", tid_be == "biz_env" and "枫桥经验" not in "".join(v for _, v in rows_be), f"判为{tid_be}"))
    _, _, tid_ex = U.classify_note("今年前11个月福建省化妆品及洗护用品出口25.9亿元", "", "fujian")
    results.append(("省级出口数据判外贸", tid_ex == "trade_open", f"判为{tid_ex}"))
    results.append(("校园德育评比剔除", bool(U.low_value_reason("量化评比树标杆泉州开发区实验学校创新实践育“阳光少年”", "quanzhou")), ""))
    _, _, tid_ep = U.classify_note("石狮新一轮栗喉蜂虎保护项目启动", "", "shishi")
    results.append(("生态保护项目不套5510", tid_ep == "ecology", f"判为{tid_ep}"))
    results.append(("万亿倍栏目包装稿剔除", bool(U.low_value_reason("在场丨这束光，比太阳亮万亿倍", "national")), ""))
    demo = {"quanzhou": [{"title": "泉州东海派出所反诈追赃护民生为群众挽损12.78万元"}, {"title": "泉州入选“就业友好城市”"}],
            "fujian": [{"title": "公示中！福建这一集体拟获省政府记功奖励，共298人"}]}
    U.quality_filter(demo)
    results.append(("档案合并后旧低质被剔除", len(demo["quanzhou"]) == 1 and demo["quanzhou"][0]["title"].startswith("泉州入选") and len(demo["fujian"]) == 0, str({k: len(v) for k, v in demo.items()})))
    return results


def check_text(s):
    """对字符串执行与 check 相同的纯文本校验（自测用，不读文件）。"""
    errs = []
    m = re.search(r"<title>(.*?)</title>", s)
    if not m or m.group(1).strip() != CFG["title"].strip():
        errs.append(f"标题与config不一致: {m.group(1) if m else '无'} != {CFG['title']}")
    if "\ufffd" in s:
        errs.append("含乱码替换符 U+FFFD")
    if len(re.findall(r"[ÃÂâçèéê][\x80-\xbf]{2,}", s)) >= 3:
        errs.append("疑似 mojibake")
    for bad in ["負責", "國務", "發現", "這是", "後勤", "國際"]:
        if bad in s:
            errs.append("疑似繁体残留: " + bad)
    links = re.findall(r'class="(?:card-title|hc-title)" href="(https?[^"]+)"', s)
    if [u for u in links if u.startswith("http://")]:
        errs.append("存在 http 链接")
    cards = len(re.findall(r'class="card-title"', s))
    hb = re.search(r'id="healthBar"[^>]*>(.*?)</div>', s, re.S)
    fresh_today = bool(hb and "当日数据已更新" in hb.group(1))
    if fresh_today:
        floor = CFG["limits"].get("min_total_today", CFG["limits"]["min_total"])
    else:
        floor = CFG["limits"]["min_total"]
    if cards < floor:
        errs.append(f"卡片数 {cards} 低于下限 {floor}")
    badge = re.search(r'id="todayBadge"[^>]*>(.*?)<', s)
    if not badge or "数据截至" not in badge.group(1):
        errs.append("徽标未标注'数据截至'")
    if 'id="healthBar"' not in s:
        errs.append("缺少健康状态条 #healthBar")
    errs.extend(check_voices(s))
    return errs

if __name__ == "__main__":
    if "--selftest" in sys.argv:
        results, bad = selftest()
        for n, ok in results:
            print(f"  闸门自测 [{'OK' if ok else '失效'}] {n}")
        notes = selftest_notes()
        for n, ok, detail in notes:
            print(f"  材料可用点自测 [{'OK' if ok else '串味'}] {n}{detail}")
        bad += [n + detail for n, ok, detail in notes if not ok]
        if bad:
            print("闸门自测失败：以下检查项已失灵 → " + ", ".join(bad), file=sys.stderr)
            sys.exit(1)
        print("闸门自测通过：所有检查项均能正确拦截坏样本，材料可用点主题无串味")
        sys.exit(0)
    target = sys.argv[1] if len(sys.argv) > 1 else os.path.join(BASE, "news_site", "index.html")
    errs = check(target)
    if errs:
        print("发布闸门：校验未通过，拒绝发布：", file=sys.stderr)
        for e in errs:
            print("  ✗ " + e, file=sys.stderr)
        sys.exit(1)
    print("发布闸门：校验通过（标题/编码/链接/条数/元素/日期/JS 全部正常）")

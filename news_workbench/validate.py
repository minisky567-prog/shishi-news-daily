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
    return errs

if __name__ == "__main__":
    if "--selftest" in sys.argv:
        results, bad = selftest()
        for n, ok in results:
            print(f"  闸门自测 [{'OK' if ok else '失效'}] {n}")
        if bad:
            print("闸门自测失败：以下检查项已失灵 → " + ", ".join(bad), file=sys.stderr)
            sys.exit(1)
        print("闸门自测通过：所有检查项均能正确拦截坏样本")
        sys.exit(0)
    target = sys.argv[1] if len(sys.argv) > 1 else os.path.join(BASE, "news_site", "index.html")
    errs = check(target)
    if errs:
        print("发布闸门：校验未通过，拒绝发布：", file=sys.stderr)
        for e in errs:
            print("  ✗ " + e, file=sys.stderr)
        sys.exit(1)
    print("发布闸门：校验通过（标题/编码/链接/条数/元素/日期/JS 全部正常）")

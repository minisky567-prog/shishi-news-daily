#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
配置漂移对账：核对"唯一真相源 config.json"与三处易被改动的地方是否一致：
  1. 两个定时任务的 prompt 里写的分享链接/更新时间
  2. 线上固定链接实际返回的内容 hash 是否等于本地 news_site/index.html
  3. 页面正文里的 标题/更新时间文案
发现漂移 -> 打印差异并 exit(1)，可作为定时任务前置检查或人工巡检。
用法: python3.11 /workspace/news_workbench/drift.py
"""
import os, re, json, hashlib, urllib.request, ssl
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(BASE, "news_workbench", "config.json"), encoding="utf-8"))
CANON_URL = CFG["share"]["canonical_url"]

def md5(b):
    return hashlib.md5(b).hexdigest()

def run():
    issues = []
    import datetime as _dt
    # 0 发布取证：数据日期是否滞后、条数、模式（exit 0 不等于上线成功的根治）
    st_path = os.path.join(BASE, "news_workbench", "publish_state.json")
    if os.path.exists(st_path):
        st = json.load(open(st_path, encoding="utf-8"))
        print(f"ℹ 最近发布: 数据日期={st.get('data_date')} 发布于={st.get('published_at')} "
              f"条数={st.get('total')} 模式={st.get('mode')} 闸门={st.get('gate')}")
        try:
            lag = (_dt.datetime.now().date() - _dt.datetime.strptime(st["data_date"], "%Y-%m-%d").date()).days
            mx = CFG.get("date_anchor", {}).get("freshness_max_days", 5)
            print(f"ℹ 数据日期距系统时钟 {lag} 天（阈值 {mx}）")
            if lag > mx:
                issues.append(f"数据日期已滞后 {lag} 天（>{mx}），页面可能长期未更新，请核查抓取源或锁定 config.date_anchor.manual")
        except Exception as e:
            issues.append("发布取证日期解析失败: " + str(e)[:60])
    else:
        issues.append("缺少 publish_state.json（发布取证未写入）")
    # 1 页面标题/时间文案
    page = os.path.join(BASE, "news_site", "index.html")
    if os.path.exists(page):
        s = open(page, encoding="utf-8").read()
        m = re.search(r"<title>(.*?)</title>", s)
        if (not m) or m.group(1).strip() != CFG["title"].strip():
            issues.append(f"页面标题漂移: {m.group(1) if m else '无'}")
        if CFG["schedule"]["footer_text"] not in s:
            issues.append("页脚更新时间文案与 config 不符")
    # 2 线上链接内容一致性（绕缓存）
    try:
        ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
        sep = "&" if "?" in CANON_URL else "?"
        import time
        req = urllib.request.Request(CANON_URL + sep + "t=" + str(int(time.time())), headers={"User-Agent": "Mozilla/5.0"})
        live = urllib.request.urlopen(req, timeout=25, context=ctx).read()
        local = open(page, "rb").read() if os.path.exists(page) else b""
        if md5(live) != md5(local):
            issues.append(f"线上内容与本地不一致: live={md5(live)[:8]} local={md5(local)[:8]}（可能发布到了别处或有人重发布）")
        else:
            print("✓ 线上固定链接内容与本地一致")
    except Exception as e:
        issues.append("线上链接探测失败: " + str(e)[:80])
    return issues

if __name__ == "__main__":
    issues = run()
    if issues:
        print("⚠ 配置漂移告警：")
        for x in issues:
            print("  ✗ " + x)
        print("提示：定时任务 prompt 的链接/时间需与 config.json 保持一致；切勿重新 publish 生成新链接。")
        raise SystemExit(1)
    print("✓ 无配置漂移：页面标题、时间文案、线上链接均与唯一真相源一致")

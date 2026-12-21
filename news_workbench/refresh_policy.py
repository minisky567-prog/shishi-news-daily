#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
刷新石狮政策锚点库：抓取党代会报告 / “十五五”规划 / 政府工作报告原文，
更新哈希、热词命中频次与“新提法”候选，供 update.py 的选稿加分与研判落点使用。
设计原则：抓取失败一律保留上一次结果（不覆盖）；内容变化时提示复核 anchors 引用表述。
用法: python news_workbench/refresh_policy.py
"""
import os
import re
import sys
import json
import html
import hashlib
import collections
from datetime import datetime, timedelta, timezone

try:
    import urllib3
    urllib3.disable_warnings()
except Exception:
    pass

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(BASE, "news_workbench", "policy_anchors.json")
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}

STOP = set("""
我们 你们 他们 这个 那个 一个 没有 就是 可以 以及 进一步 同时 坚持 推动 加强 建设 发展 提升
推进 完善 实现 促进 加快 全面 持续 不断 深入 强化 优化 落实 支持 建立 健全 开展 实施 工作
进行 具有 作为 通过 按照 围绕 聚焦 着力 有效 重要 主要 相关 各类 各级 全市 今年 明年 五年
期间 以来 党的 市委 市政府 人大 政协 代表 同志 各位 现在 关于 对于 或者 如果 但是 因为
所以 已经 正在 还将 必须 需要 能够 应该 这些 那些 一些 各种 每个 不同 更加 更好 比较 十分
非常 确实 基本 总体 始终 继续 一起 共同 分别 先后 目前 下一步 重点 任务 目标 举措 水平
能力 质量 效益 规模 结构 体系 机制 平台 项目 工程 行动 计划 方案 意见 政策 文件 会议
精神 要求 部署 安排 情况 问题 作用 成果 成效 经验 做法 模式 路径 方向 基础 关键 核心
重大 突出 明显 一系列 一批 抓好 做好 确保 各位代表 同志们 石狮 石狮市 习近平 新时代 中国
福建 泉州 产业 企业 服务 创新 城市 经济 领域 中心 深化 资源 市场 社会 生态 文化 全国
加大 提升 打造 构建 培育 探索 统筹 加强 管理 以上 国家 区域 政府 积极 引导 鼓励 新型
""".split())


def fetch_text(url):
    """抓取并提取纯文本；失败返回 None。"""
    try:
        import requests
        r = requests.get(url, headers=H, timeout=25, verify=False)
        r.raise_for_status()
        raw = r.content
        ctype = (r.headers.get("Content-Type") or "").lower()
        if url.lower().endswith(".pdf") or "pdf" in ctype:
            import io
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw))
            txt = "\n".join((p.extract_text() or "") for p in reader.pages)
        else:
            enc = r.apparent_encoding or r.encoding or "utf-8"
            s = raw.decode(enc, errors="ignore")
            s = re.sub(r"<script.*?</script>", " ", s, flags=re.S | re.I)
            s = re.sub(r"<style.*?</style>", " ", s, flags=re.S | re.I)
            m = re.search(r'<div[^>]+id="js_content"[^>]*>(.*?)</div>\s*</div>', s, re.S)
            if m:
                s = m.group(1)
            s = re.sub(r"<br\s*/?>|</p>|</div>", "\n", s, flags=re.I)
            s = re.sub(r"<[^>]+>", " ", s)
            txt = html.unescape(s)
        txt = re.sub(r"[ \t\u3000]+", " ", txt)
        txt = re.sub(r"\n\s*\n+", "\n", txt).strip()
        return txt if len(txt) > 200 else None
    except Exception as e:
        print(f"  warn 抓取失败 {url[:60]}...: {type(e).__name__}", flush=True)
        return None


def token_freq(text, topn=220):
    """jieba 分词词频（不可用时返回空）。"""
    try:
        import jieba
    except Exception:
        return {}
    c = collections.Counter(
        w for w in jieba.cut(text)
        if 2 <= len(w) <= 6 and re.match(r"^[\u4e00-\u9fa5]+$", w) and w not in STOP
    )
    return dict(c.most_common(topn))


def main():
    if not os.path.exists(PATH):
        print("未找到 policy_anchors.json，跳过")
        return 0
    data = json.load(open(PATH, encoding="utf-8"))
    today = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")  # 北京时间
    changed, ok, texts = [], 0, {}
    for src in data.get("sources", []):
        url = src.get("file_url") or src.get("url")
        txt = fetch_text(url)
        if not txt:
            continue
        h = hashlib.sha1(txt.encode("utf-8")).hexdigest()[:16]
        old = src.get("sha1")
        src["sha1"], src["chars"] = h, len(txt)
        if not old or old != h:
            src["fetched_at"] = today
        ok += 1
        if old and old != h:
            changed.append(src.get("title", src.get("id")))
        texts[src["id"]] = txt
    if texts:
        merged = "\n".join(texts.values())
        # 1) 热词命中频次（紧跟权威提法热度）
        lex = list(data.get("hotwords", []))
        for a in data.get("anchors", []):
            for k in a.get("keywords", []):
                if k not in lex:
                    lex.append(k)
        freq = {w: merged.count(w) for w in lex if len(w) >= 2}
        data["hotword_freq"] = dict(sorted(freq.items(), key=lambda kv: -kv[1])[:40])
        # 2) 新提法候选：与上次词频快照对比，只保留明显上升的 3 字词
        cur = token_freq(merged)
        prev = data.get("word_freq") or {}
        if changed and prev:
            rising = []
            for w, n in cur.items():
                if len(w) < 3 or n < 8:
                    continue
                old_n = prev.get(w, 0)
                if old_n == 0 or n >= max(8, old_n * 1.6):
                    rising.append(w)
            data["emerging_terms"] = rising[:20]
        data["word_freq"] = cur
    data["last_refresh"] = today
    json.dump(data, open(PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"政策锚点刷新完成：成功 {ok}/{len(data.get('sources', []))} 个源；热词命中 {len(data.get('hotword_freq', {}))} 条", flush=True)
    if changed:
        print("  warn 以下权威文件内容有变化，请复核 anchors 引用表述：", flush=True)
        print("    - " + "；".join(changed), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

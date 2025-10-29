# -*- coding: utf-8 -*-
"""
Xiaohongshu 单一中文关键词爬虫（Playwright，含筛选+全量评论展开）
依赖:
  pip install playwright pandas
  playwright install chromium
"""

import os
import re
import csv
import time
import random
import argparse
from pathlib import Path
from typing import List, Dict, Tuple

from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout, Page, ElementHandle

# ------------------------ 基础工具 ------------------------

def human_sleep(a: float, b: float):
    time.sleep(random.uniform(a, b))

def clean_text(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r'#[^\s#]+', ' ', s)                   # 去 hashtag
    s = re.sub(r'[\U00010000-\U0010ffff]', '', s)     # 去 emoji（粗略）
    s = re.sub(r'\s+', ' ', s).strip()
    return s

def ensure_dir(p: str):
    Path(p).mkdir(parents=True, exist_ok=True)

def is_token_link(href: str) -> bool:
    return ("xsec_token=" in href) and ("/search_result/" in href)

def to_explore_url(raw_ref: str) -> str:
    m = re.search(r'/search_result/([0-9a-z\-]+)\?(.+)$', raw_ref)
    if not m:
        return ""
    nid, tail = m.group(1), m.group(2)
    return f"https://www.xiaohongshu.com/explore/{nid}?{tail}"

def new_context(pw, user_data_dir="userdata_xhs", headless=True):
    ensure_dir(user_data_dir)
    ua = random.choice([
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ])
    ctx = pw.chromium.launch_persistent_context(
        user_data_dir=user_data_dir,
        headless=headless,
        viewport={"width": 1366, "height": 900},
        locale="zh-CN",
        user_agent=ua
    )
    return ctx

# ------------------------ 搜索 & 筛选 ------------------------

def open_home(page: Page):
    page.goto("https://www.xiaohongshu.com", wait_until="domcontentloaded", timeout=60000)
    human_sleep(0.6, 1.0)

def click_search_and_query(page: Page, keyword: str):
    # 进入搜索框
    for sel in [
        'button[aria-label*="搜索"]',
        'div.header div input[placeholder*="搜索"]'
    ]:
        try:
            page.wait_for_selector(sel, timeout=5000)
            if "input[" not in sel:
                page.click(sel)
            break
        except PwTimeout:
            continue

    # 输入关键词
    input_sels = ['input[placeholder*="搜索"]', 'input[type="search"]']
    ok = False
    for ins in input_sels:
        try:
            page.wait_for_selector(ins, timeout=5000)
            page.fill(ins, keyword)
            ok = True
            break
        except PwTimeout:
            continue
    if not ok:
        page.keyboard.type(keyword, delay=random.randint(30, 80))

    human_sleep(0.2, 0.5)
    page.keyboard.press("Enter")
    human_sleep(1.0, 1.6)

def get_first_result_href(page: Page) -> str:
    a = page.query_selector('a[href*="/search_result/"]')
    return (a.get_attribute("href") if a else "") or ""

def _click_text_like(page: Page, texts: List[str]) -> bool:
    for t in texts:
        sels = [
            f'button:has-text("{t}")',
            f'[role="button"]:has-text("{t}")',
            f'text="{t}"'
        ]
        for s in sels:
            for el in page.query_selector_all(s):
                try:
                    el.click()
                    human_sleep(0.2, 0.4)
                    return True
                except:
                    continue
    return False

def _locate_filter_button(page: Page):
    # 筛选按钮本身不导航，所以它是安全的。只做 hover，不点击。
    return (
        page.query_selector('button:has-text("筛选")') or
        page.query_selector('button:has-text("已筛选")') or
        page.query_selector('[role="button"]:has-text("筛选")') or
        page.query_selector('[role="button"]:has-text("已筛选")')
    )

def _open_filter_panel_by_hover_only(page: Page) -> bool:
    """仅通过 hover 使筛选面板出现，避免任何 click 造成的失焦/刷新。"""
    btn = _locate_filter_button(page)
    if not btn:
        return False
    try:
        btn.scroll_into_view_if_needed()
    except:
        pass
    try:
        btn.hover()
        time.sleep(0.30)  # 给面板动画时间
    except:
        return False
    # 面板出现判据：出现“排序依据/发布时间/笔记类型”等块
    panel = (
        page.query_selector('div:has-text("排序依据")') or
        page.query_selector('div:has-text("发布时间")') or
        page.query_selector('div:has-text("笔记类型")')
    )
    return panel is not None

def _safe_select_option_in_panel(page: Page, label_text: str) -> bool:
    """
    在已展开的筛选面板内，尽量只点“选项按钮本身”（radio 样式的 div/button）。
    不点击面板外，不点击“收起”，避免触发 header 搜索框。
    """
    # 优先选 role=button 或 radio item
    sels = [
        f'button:has-text("{label_text}")',
        f'[role="button"]:has-text("{label_text}")',
        f'div[role="menuitemradio"]:has-text("{label_text}")',
        f'div:has-text("{label_text}")'
    ]
    for s in sels:
        els = page.query_selector_all(s)
        for el in els:
            try:
                el.scroll_into_view_if_needed()
                el.click()  # 点击选项本身
                time.sleep(0.15)
                return True
            except:
                continue
    return False

def apply_filters(page: Page, sort_key: str, date_key: str, note_type: str):
    """
    新策略：
    1) 只 hover 打开筛选面板；
    2) 点选【排序依据】= sort_key（默认为“最新”时即点“最新”）；
    3) 不再等待首条结果变化，不点击“收起”；
    4) 仅等待按钮文案变为“已筛选”，即可返回；
    5) 期间不进行任何会造成页面刷新/重新搜索的操作。
    """
    # 确保搜索结果已渲染（这一步不会跳走）
    try:
        page.wait_for_selector('a[href*="/search_result/"]', timeout=12000)
    except:
        try:
            page.mouse.wheel(0, 800)
            page.wait_for_selector('a[href*="/search_result/"]', timeout=6000)
        except:
            pass

    # 打开面板（hover-only）
    if not _open_filter_panel_by_hover_only(page):
        # 再试一次：微滚动后再 hover
        page.mouse.wheel(0, 200)
        _open_filter_panel_by_hover_only(page)

    # 选择排序依据（只点需要的项，不点其它）
    want_sort = sort_key if sort_key in ("综合", "最新", "最多点赞", "最多评论", "最多收藏") else "最新"
    _safe_select_option_in_panel(page, want_sort)

    # 如果你还想顺便点 笔记类型/发布时间，可按需解开：
    # if note_type in ("不限", "图文", "视频"): _safe_select_option_in_panel(page, note_type)
    # if date_key in ("不限", "一天内", "一周内", "半年内"): _safe_select_option_in_panel(page, date_key)

    # 只等待按钮文案变化为“已筛选”，不等待首条结果变化，避免误触发刷新
    for _ in range(30):
        btn = _locate_filter_button(page)
        if not btn:
            time.sleep(0.2)
            continue
        try:
            txt = (btn.inner_text() or "").strip()
        except:
            txt = ""
        if "已筛选" in txt:
            break
        time.sleep(0.25)

    # 不再点击空白/收起；停留当前态，直接让后续 collect_token_links 开始扫描
    # 轻微滚动触发结果区懒加载（不改变搜索词，也不导航）
    page.mouse.wheel(0, 300)
    time.sleep(0.2)

def collect_token_links(page: Page, need: int) -> List[str]:
    links, seen = [], set()
    stable = 0

    def scan_once():
        added = 0
        for a in page.query_selector_all('a[href*="/search_result/"]'):
            href = a.get_attribute("href") or ""
            if not href:
                continue
            if not is_token_link(href):
                continue
            exp = to_explore_url(href)
            if exp and exp not in seen:
                seen.add(exp); links.append(exp); added += 1
        return added

    scan_once()
    # 滚动加载更多
    while len(links) < need and stable < 6:
        page.mouse.wheel(0, random.randint(1400, 2000))
        human_sleep(0.6, 0.9)
        added = scan_once()
        stable = stable + 1 if added == 0 else 0
    return links[:need]

# ------------------------ 贴子解析 ------------------------

def wait_note_loaded(page: Page):
    for sel in ['h1', 'article', 'img']:
        try:
            page.wait_for_selector(sel, timeout=8000)
            return
        except PwTimeout:
            continue

def extract_title(page: Page) -> str:
    for sel in ['h1', 'div[class*="title"]', 'article h1']:
        el = page.query_selector(sel)
        if el:
            t = clean_text(el.inner_text())
            if t:
                return t
    return ""

def extract_plain_text(page: Page) -> str:
    parts, seen = [], set()
    for sel in ['div[class*="content"] p', 'article p', 'div[class*="desc"]', 'div.note-content p']:
        for el in page.query_selector_all(sel):
            raw = el.inner_text()
            c = clean_text(raw)
            if c and c not in seen:
                parts.append(c); seen.add(c)
        if parts: break
    return clean_text(" ".join(parts))

def extract_images(page: Page) -> List[str]:
    out = []
    for el in page.query_selector_all('img[src]'):
        u = el.get_attribute("src") or ""
        if u.startswith("http") and u not in out:
            out.append(u)
    for el in page.query_selector_all('source[srcset]'):
        ss = el.get_attribute("srcset") or ""
        if ss:
            u = ss.split()[0]
            if u.startswith("http") and u not in out:
                out.append(u)
    for el in page.query_selector_all('[data-src]'):
        u = el.get_attribute("data-src") or ""
        if u.startswith("http") and u not in out:
            out.append(u)
    return out

def extract_post_time(page: Page) -> str:
    for sel in ['div[class*="info"] span', 'span[class*="time"]', 'div[class*="time"]']:
        el = page.query_selector(sel)
        if el:
            return clean_text(el.inner_text() or "")
    return ""

# ------------------------ 评论展开与解析 ------------------------

def get_comments_container(page: Page) -> ElementHandle | None:
    cands = [
        'div.comments-container',
        'div[class*="comments-container"]',
        'div.note-comments',
        'div[class*="comment"] div[class*="list"]',
    ]
    for sel in cands:
        el = page.query_selector(sel)
        if el:
            return el
    return page.query_selector('div.note-content-right, div.interaction-container') or None

def container_scroll(container: ElementHandle, pixels=1200):
    try:
        container.hover()
    except:
        pass
    container.evaluate("(el, y) => el.scrollBy(0, y)", pixels)

def click_all_expand_buttons(container: ElementHandle) -> int:
    texts = [
        "展开", "展开全部", "展开更多", "展开更多回复", "展开更多评论",
        "展开 1 条回复", "展开 2 条回复", "展开 3 条回复",
        "Show more", "More replies", "View more replies", "More comments",
        "继续阅读"
    ]
    clicked = 0
    sels = ["button", "a[role=button]", "div[role=button]", "div", "span"]
    for t in texts:
        for tag in sels:
            for el in container.query_selector_all(f'{tag}:has-text("{t}")'):
                try:
                    el.scroll_into_view_if_needed()
                    el.click()
                    clicked += 1
                except:
                    continue
    return clicked

def expand_all_comments(page: Page, max_loops=220, patience=18):
    cont = get_comments_container(page)
    if not cont:
        for _ in range(6):
            page.mouse.wheel(0, 800)
            time.sleep(0.4)
            cont = get_comments_container(page)
            if cont: break
        if not cont:
            return

    last_count = 0
    stable = 0

    def count_items():
        return len(cont.query_selector_all(
            '[data-testid*="comment"], [class*="comment-item"], [class*="parent-comment"], [class*="reply"]'
        ))

    for _ in range(max_loops):
        # 点“展开”
        clicked = click_all_expand_buttons(cont)
        # 在容器内滚动，触发懒加载
        container_scroll(cont, 900)
        time.sleep(0.3)
        container_scroll(cont, 1200)
        time.sleep(0.4)
        # 再点一次，处理新出现的“展开更多回复”
        clicked += click_all_expand_buttons(cont)

        # 稳定性判断
        cur = count_items()
        if page.query_selector('div:has-text("THE END"), div:has-text("已显示全部"), div:has-text("没有更多")'):
            break
        if cur <= last_count and clicked == 0:
            stable += 1
        else:
            stable = 0
            last_count = max(last_count, cur)
        if stable >= patience:
            break

def extract_time_text(node: ElementHandle) -> str:
    cand = node.query_selector('div[class*="info"] span, span[class*="time"], div[class*="time"]')
    if cand:
        try:
            return clean_text(cand.inner_text() or "")
        except:
            pass
    raw = ""
    try:
        raw = node.inner_text() or ""
    except:
        return ""
    m = re.search(r'(\d+\s*(分钟前|小时前|天前)|昨天|前天|\d{1,2}月\d{1,2}日|\d{4}-\d{1,2}-\d{1,2})', raw)
    return m.group(1) if m else ""

def extract_name_and_text(node: ElementHandle) -> Tuple[str, str]:
    nick, content = "", ""
    for ns in ['a[class*="nickname"]', 'span[class*="nickname"]', 'a[title], span[title]', 'a', 'strong', 'b']:
        el = node.query_selector(ns)
        if el:
            try:
                nick = clean_text(el.inner_text())
                if nick:
                    break
            except:
                pass
    for ts in ['div[class*="content"]', 'p', 'span[class*="text"]', 'div[role="paragraph"]', 'div']:
        el = node.query_selector(ts)
        if el:
            try:
                content = clean_text(el.inner_text())
                if content:
                    break
            except:
                pass
    if nick and content and content.startswith(nick):
        content = content[len(nick):].strip()
    return nick, content

def guess_reply_to(node: ElementHandle) -> str:
    try:
        raw = (node.inner_text() or "")
    except:
        return ""
    m = re.search(r'@([^\s:：]+)', raw)
    if m: return m.group(1)
    m2 = re.search(r'回复[:：\s]?([^\s:：]+)', raw)
    return m2.group(1) if m2 else ""

def parse_comments_after_expand(page: Page) -> List[Dict]:
    out: List[Dict] = []
    cont = get_comments_container(page) or page

    parent_blocks = cont.query_selector_all('[class*="parent-comment"], [data-testid*="comment-thread"]')
    if parent_blocks:
        for blk in parent_blocks:
            parent = blk.query_selector('[data-testid*="comment"], [class*="comment-item"]') or blk
            pn, pt = extract_name_and_text(parent)
            ptime = extract_time_text(parent)
            if pn or pt:
                out.append({"kind":"comment","reply_to":"","nickname":pn,"content":pt,"time":ptime})

            for sn in blk.query_selector_all('[data-testid*="reply"], [class*="reply"], [class*="comment-item"]'):
                rn, rt = extract_name_and_text(sn)
                rtime = extract_time_text(sn)
                to = guess_reply_to(sn)
                # 跳过把父评论又扫一遍的节点
                if rn == pn and rt == pt:
                    continue
                if rn or rt:
                    out.append({"kind":"reply","reply_to":to,"nickname":rn,"content":rt,"time":rtime})
        return out

    # 平铺回退
    for it in cont.query_selector_all('[data-testid*="comment"], [class*="comment-item"], [class*="reply"]'):
        n, t = extract_name_and_text(it)
        tm = extract_time_text(it)
        k = "reply" if re.search(r'reply', (it.get_attribute("class") or ""), re.I) else "comment"
        to = guess_reply_to(it) if k == "reply" else ""
        if n or t:
            out.append({"kind":k,"reply_to":to,"nickname":n,"content":t,"time":tm})
    return out

# ------------------------ 存储 ------------------------

def _id_from_url(u: str) -> str:
    m = re.search(r'/explore/([0-9a-z\-]+)', u)
    return m.group(1) if m else ""

def save_note_csv(outdir: str, url: str, title: str, body: str, images: List[str], comments: List[Dict], post_time: str=""):
    nid = _id_from_url(url) or str(int(time.time()*1000))
    path = os.path.join(outdir, f"note_{nid}.csv")
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([url])                       # 1: 链接
        w.writerow([title])                     # 2: 标题
        w.writerow([body])                      # 3: 正文
        w.writerow(["|".join(images)])          # 4: 图片URL（|分隔）
        w.writerow([post_time])                 # 5: 贴子时间
        w.writerow(["nickname","content","kind","reply_to","time"])
        for c in comments:
            w.writerow([
                c.get("nickname",""), c.get("content",""),
                c.get("kind",""), c.get("reply_to",""), c.get("time","")
            ])
    print(f"  ↳ 已保存：{path}")

# ------------------------ 主流程 ------------------------

def _crawl_one(ctx, url: str, outdir: str):
    p = ctx.new_page()
    p.goto(url, wait_until="domcontentloaded", timeout=60000)
    human_sleep(0.8, 1.2)
    wait_note_loaded(p)

    title = extract_title(p)
    body  = extract_plain_text(p)
    imgs  = extract_images(p)
    post_time = extract_post_time(p)

    # 先把所有“展开”点完，再解析
    expand_all_comments(p, max_loops=220, patience=18)
    comments = parse_comments_after_expand(p)

    save_note_csv(outdir, url, title, body, imgs, comments, post_time=post_time)
    p.close()

def crawl_single_keyword(ctx, keyword: str, need: int, outdir: str,
                         sort_key: str, date_key: str, note_type: str):
    page = ctx.new_page()
    page.set_default_timeout(20000)

    print(f"\n=== 关键词：{keyword}  目标≥{need}（带 token） | 排序={sort_key} | 发布={date_key} | 类型={note_type} ===")
    open_home(page)
    click_search_and_query(page, keyword)

    # ✅ 只有真的修改了筛选项，才去应用筛选并等待刷新
    should_apply = (sort_key != "综合") or (date_key != "不限") or (note_type != "不限")
    if should_apply:
        apply_filters(page, sort_key=sort_key, date_key=date_key, note_type=note_type)
    else:
        # 仅关键词检索：保证首屏渲染，再去扫
        try:
            page.wait_for_selector('a[href*="/search_result/"]', timeout=6000)
        except:
            page.mouse.wheel(0, 1200)
            human_sleep(0.5, 0.8)

    links = collect_token_links(page, need)
    print(f"  收集到 {len(links)}/{need} 条有效 explore 链接")

    for i, url in enumerate(links, 1):
        print(f" [{i}/{len(links)}] 抓取 {url}")
        _crawl_one(ctx, url, outdir)

    page.close()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keyword", required=True, help="中文关键词（单个）")
    ap.add_argument("--count", type=int, default=5, help="至少抓取多少条（只计带 token 的）")
    ap.add_argument("--outdir", default="xhs_out", help="输出目录")
    ap.add_argument("--sort", default="综合", help="综合|最新|最多点赞|最多评论|最多收藏")
    ap.add_argument("--date_range", default="不限", help="不限|一天内|一周内|半年内")
    ap.add_argument("--note_type", default="不限", help="不限|图文|视频")
    ap.add_argument("--headful", action="store_true", help="带界面运行（更稳）")
    ap.add_argument("--user-data-dir", default="userdata_xhs", help="会话持久化目录")
    args = ap.parse_args()

    ensure_dir(args.outdir)

    with sync_playwright() as pw:
        ctx = new_context(pw, user_data_dir=args.user_data_dir, headless=not args.headful)
        crawl_single_keyword(
            ctx,
            keyword=args.keyword.strip(),
            need=args.count,
            outdir=args.outdir,
            sort_key=args.sort.strip(),
            date_key=args.date_range.strip(),
            note_type=args.note_type.strip()
        )
        ctx.close()

if __name__ == "__main__":
    main()

import re
import csv
import time
import argparse
from datetime import datetime
from typing import List, Tuple

from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver import ChromeOptions as Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager


GM_WEBPAGE = "https://www.google.com/maps/"
MAX_WAIT = 12
SCROLL_SLEEP = 1.2


def build_driver(headless: bool, lang: str = "en-US") -> webdriver.Chrome:
    opts = Options()
    if headless:
        opts.add_argument("--headless=new")
    else:
        opts.add_argument("--window-size=1400,900")

    opts.add_argument("--disable-notifications")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument(f"--accept-lang={lang}")
    opts.add_argument("--lang=" + lang)
    # 让页面更像真实用户
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)

    driver = webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=opts)
    driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
        "source": """
        Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
        """
    })
    driver.get(GM_WEBPAGE)
    return driver


def click_cookies(driver: webdriver.Chrome):
    # 兼容不同语言/布局的 “同意/拒绝” 按钮
    wait = WebDriverWait(driver, 5)
    selectors = [
        (By.XPATH, '//button//span[contains(text(), "Reject all")]'),
        (By.XPATH, '//button//span[contains(text(), "I agree")]'),
        (By.XPATH, '//button//span[contains(text(), "接受")]'),
        (By.XPATH, '//button//span[contains(text(), "同意")]'),
    ]
    for by, sel in selectors:
        try:
            btn = wait.until(EC.element_to_be_clickable((by, sel)))
            btn.click()
            time.sleep(0.8)
            break
        except Exception:
            continue


def open_reviews_tab(driver: webdriver.Chrome):
    """确保进入 Reviews 面板。"""
    wait = WebDriverWait(driver, MAX_WAIT)
    candidates = [
        (By.CSS_SELECTOR, 'button[jsaction*="pane.rating.moreReviews"]'),
        (By.XPATH, '//button[contains(@aria-label,"reviews") or contains(., "Review")]'),
        (By.XPATH, '//div[@role="tab" and contains(@aria-controls,"review")]'),
    ]
    for by, sel in candidates:
        try:
            el = wait.until(EC.element_to_be_clickable((by, sel)))
            el.click()
            time.sleep(1.2)
            return
        except Exception:
            continue
    # 有些店默认已在 reviews 页，无需点击


def sort_reviews(driver: webdriver.Chrome, mode: str = "newest"):
    """
    mode ∈ {"most_relevant", "newest", "highest_rating", "lowest_rating"}
    """
    label_to_index = {"most_relevant": 0, "newest": 1, "highest_rating": 2, "lowest_rating": 3}
    index = label_to_index.get(mode, 1)
    wait = WebDriverWait(driver, MAX_WAIT)
    # 打开排序菜单
    try:
        btn = wait.until(EC.element_to_be_clickable((By.XPATH, '//button[@data-value="Sort"]')))
        btn.click()
        time.sleep(0.5)
        items = driver.find_elements(By.XPATH, '//div[@role="menuitemradio"]')
        if items and 0 <= index < len(items):
            items[index].click()
            time.sleep(1.5)
    except Exception:
        # 排序失败也不致命
        pass


def get_reviews_container(driver: webdriver.Chrome):
    """返回评论滚动容器元素。"""
    wait = WebDriverWait(driver, MAX_WAIT)
    # 该选择器近几年较稳定
    return wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, 'div.m6QErb.DxyBCb.kA9KIf.dS8AEf')))


def expand_more_buttons(driver: webdriver.Chrome):
    # 展开“更多”
    buttons = driver.find_elements(
        By.CSS_SELECTOR, 'button.w8nwRe.kyuRq, button[aria-label*="more"], button[aria-label*="更多"]'
    )
    for b in buttons:
        try:
            driver.execute_script("arguments[0].click();", b)
            time.sleep(0.05)
        except Exception:
            continue


def background_image_url(style: str) -> str:
    if not style:
        return ""
    m = re.search(r'background-image:\s*url\(["\']?(.*?)["\']?\)', style)
    return m.group(1) if m else ""


def count_review_blocks(html: str) -> int:
    soup = BeautifulSoup(html, "lxml")
    # 评论块标识：div.jftiEf.fontBodyMedium 且带 data-review-id
    blocks = soup.select('div.jftiEf.fontBodyMedium[data-review-id]')
    return len(blocks)


def scroll_until_stable(driver: webdriver.Chrome, container, patience_loops: int = 8, max_loops: int = 200):
    """
    反复下拉容器，直到评论数不再增长达到 patience_loops 次，或达到 max_loops 上限。
    """
    last_count = 0
    stable_rounds = 0

    for i in range(max_loops):
        driver.execute_script('arguments[0].scrollTop = arguments[0].scrollHeight;', container)
        time.sleep(SCROLL_SLEEP)
        expand_more_buttons(driver)

        html = driver.page_source
        cur_count = count_review_blocks(html)

        if cur_count <= last_count:
            stable_rounds += 1
        else:
            stable_rounds = 0
            last_count = cur_count

        # 可视化打印
        if i % 5 == 0:
            print(f"[scroll] loops={i} reviews_seen={cur_count} stable_rounds={stable_rounds}")

        if stable_rounds >= patience_loops:
            print("[scroll] No new reviews, stop.")
            break


def parse_reviews_from_html(html: str) -> List[dict]:
    soup = BeautifulSoup(html, "lxml")
    blocks = soup.select('div.jftiEf.fontBodyMedium')
    out = []

    for div in blocks:
        # 要求是评论块
        rid = div.get("data-review-id")
        if not rid:
            continue

        # 用户名
        username = None
        u = div.select_one("a.d4r55") or div.select_one("div.d4r55 span")
        if u:
            username = u.get_text(strip=True)
        if not username:
            username = div.get("aria-label")

        # 正文（多选择器，按优先级取到即止）
        text = None
        parts = []
        for sel in ["div.MyEned span", "div.Mqg6jb span", "span.wiI7pd"]:
            for x in div.select(sel):
                t = re.sub(r"\s+", " ", x.get_text(strip=True))
                if t:
                    parts.append(t)
            if parts:
                break
        text = " ".join(parts) if parts else None

        # 评分
        rating = None
        star = div.select_one("span.kvMYJc")
        if star and star.has_attr("aria-label"):
            try:
                rating = float(star["aria-label"].split()[0])
            except Exception:
                rating = None

        # 相对日期（e.g., "a week ago"）
        relative_date = None
        rd = div.select_one("span.rsqaWe")
        if rd:
            relative_date = rd.get_text(strip=True)

        # 用户评论数（不是所有语言都能取）
        try:
            n_reviews = div.find("div", class_="RfnDt").text.split(" ")[3]
        except Exception:
            n_reviews = 0

        # 用户页链接
        try:
            btn = div.find("button", class_="WEBjve")
            user_url = btn["data-href"] if btn else None
        except Exception:
            user_url = None

        # 评论图片 URL（button.Tya61d 的背景图）
        images = []
        for b in div.select("button.Tya61d"):
            url = background_image_url(b.get("style", ""))
            if url:
                images.append(url)

        out.append(
            {
                "id_review": rid,
                "caption": text,
                "relative_date": relative_date,
                "retrieval_date": datetime.now().isoformat(timespec="seconds"),
                "rating": rating,
                "username": username,
                "n_review_user": n_reviews,
                "url_user": user_url,
                "images": "|".join(images) if images else "",
            }
        )
    return out


def write_csv(rows: List[dict], out_path: str):
    headers = [
        "id_review",
        "caption",
        "relative_date",
        "retrieval_date",
        "rating",
        "username",
        "n_review_user",
        "url_user",
        "images",
    ]
    with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=headers)
        w.writeheader()
        for r in rows:
            w.writerow(r)


def main():
    ap = argparse.ArgumentParser("Google Maps 单店评论爬虫（新版 DOM）")
    ap.add_argument("--url", required=True, help="Google Maps 店铺完整链接")
    ap.add_argument("--out", default="gm_reviews.csv", help="输出 CSV")
    ap.add_argument("--sort", default="newest", choices=["most_relevant", "newest", "highest_rating", "lowest_rating"])
    ap.add_argument("--headless", action="store_true", help="无头模式运行浏览器")
    ap.add_argument("--lang", default="en-US", help="Accept-Language")
    ap.add_argument("--max", type=int, default=0, help="最多导出 N 条（0 表示全部）")
    args = ap.parse_args()

    driver = build_driver(headless=args.headless, lang=args.lang)
    try:
        driver.get(args.url)
        click_cookies(driver)
        open_reviews_tab(driver)
        sort_reviews(driver, args.sort)

        container = get_reviews_container(driver)
        # 先滚一轮，触发初次加载
        driver.execute_script('arguments[0].scrollTop = arguments[0].scrollHeight;', container)
        time.sleep(SCROLL_SLEEP)
        expand_more_buttons(driver)

        # 持续滚动直至稳定
        scroll_until_stable(driver, container, patience_loops=8, max_loops=220)

        # 最终解析
        html = driver.page_source
        rows = parse_reviews_from_html(html)

        # 可选限量
        if args.max and args.max > 0:
            rows = rows[: args.max]

        write_csv(rows, args.out)
        print(f"✅ Done. reviews={len(rows)}  → {args.out}")

    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
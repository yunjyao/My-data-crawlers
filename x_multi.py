# x_twitterapiio_range_threads.py
# -*- coding: utf-8 -*-
import os, csv, re, time, argparse, sys
from datetime import datetime, timezone, date
from typing import List, Dict, Any, Optional, Iterable
import requests
from dotenv import load_dotenv

# ==========================
# Utils
# ==========================
def today_str() -> str:
    return date.today().strftime("%Y-%m-%d")

def to_utc_ts_day_start(d: str) -> int:
    dt = datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp())

def to_utc_ts_day_end(d: str) -> int:
    dt = datetime.strptime(d, "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
    return int(dt.timestamp())

def build_query(keywords: List[str], start: str, end: str) -> str:
    """
    twitterapi.io advanced_search 语法：
    - 关键词 OR
    - since/until 使用 _UTC 后缀
    语言我们用外层循环逐语言追加 'lang:xx'
    """
    or_part = " OR ".join([f'"{k}"' if " " in k else k for k in keywords])
    parts = [or_part] if or_part else []
    parts.append(f"since:{start}_00:00:00_UTC")
    parts.append(f"until:{end}_23:59:59_UTC")
    return " ".join(parts).strip()

def clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())

def ensure_csv(path: str) -> str:
    return path if path.lower().endswith(".csv") else path + ".csv"

def iso_or_blank(s: str) -> str:
    return s or ""

# ==========================
# OpenAI translator (optional)
# ==========================
def get_translator():
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        return None
    try:
        from openai import OpenAI
        client = OpenAI(api_key=api_key)
        model = os.getenv("MODEL", "gpt-4o-mini")
    except Exception:
        return None

    def translate_batch(texts: List[str]) -> List[str]:
        if not texts: return []
        out: List[str] = []
        for i in range(0, len(texts), 20):
            chunk = texts[i:i+20]
            prompt = (
                "Translate each line to English. Output one line per input, same order. "
                "Do not add numbering or extra text.\n\n" + "\n".join(chunk)
            )
            try:
                resp = client.chat.completions.create(
                    model=model,
                    messages=[{"role":"user","content":prompt}],
                    temperature=0.0,
                )
                lines = [l.strip() for l in resp.choices[0].message.content.splitlines() if l.strip()]
                if len(lines) != len(chunk):
                    lines = chunk
                out.extend(lines)
            except Exception:
                out.extend(chunk)
                time.sleep(0.5)
        return out
    return translate_batch

# ==========================
# twitterapi.io client
# ==========================
BASE = "https://api.twitterapi.io"
ADVANCED_SEARCH = f"{BASE}/twitter/tweet/advanced_search"     # query, queryType, cursor
GET_REPLIES     = f"{BASE}/twitter/tweet/replies"             # tweetId, sinceTime, untilTime, cursor

def api_get(url: str, params: Dict[str, Any], api_key: str) -> Dict[str, Any]:
    r = requests.get(url, headers={"X-API-Key": api_key}, params=params, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
    return r.json()

def iter_search(query: str, api_key: str, query_type: str, page_cap: int) -> Iterable[Dict[str, Any]]:
    cursor = ""
    pages = 0
    while True:
        resp = api_get(ADVANCED_SEARCH, {"query": query, "queryType": query_type, "cursor": cursor}, api_key)
        tweets = resp.get("tweets", []) or []
        for t in tweets:
            yield t
        pages += 1
        if not resp.get("has_next_page") or not resp.get("next_cursor") or pages >= page_cap:
            break
        cursor = resp.get("next_cursor")
        time.sleep(0.2)

def iter_replies(tweet_id: str, api_key: str, since_ts: int, until_ts: int, page_cap: int) -> Iterable[Dict[str, Any]]:
    cursor = ""
    pages = 0
    while True:
        resp = api_get(GET_REPLIES, {
            "tweetId": tweet_id,
            "sinceTime": since_ts,
            "untilTime": until_ts,
            "cursor": cursor
        }, api_key)
        replies = resp.get("replies", []) or []
        for r in replies:
            yield r
        pages += 1
        if not resp.get("has_next_page") or not resp.get("next_cursor") or pages >= page_cap:
            break
        cursor = resp.get("next_cursor")
        time.sleep(0.2)

# ==========================
# CSV schema（与 Reddit 相近）
# ==========================
HEADERS = [
    "platform",          # 固定 'x'
    "thread_id",         # conversationId 或主贴 id
    "post_id",           # 主贴 tweet id
    "post_title",        # X 无标题，留空
    "post_selftext",     # 主贴文本
    "post_flair",        # 留空
    "post_score",        # likeCount
    "num_comments",      # replyCount
    "created_iso",       # 主贴时间
    "permalink",         # 主贴链接
    "comment_id",        # 评论/楼中楼 id
    "comment_author",    # 评论作者 @handle
    "comment_score",     # 评论点赞
    "comment_body",      # 评论文本
    "orig_lang",         # 原语言
    "post_text_en",      # 主贴英文
    "comment_text_en"    # 评论英文
]

def write_topic(w: csv.writer, t: Dict[str, Any], text_en: str):
    w.writerow([
        "x",
        t.get("conversationId", t.get("id","")),
        t.get("id",""),
        "",
        clean(t.get("text","")),
        "",
        t.get("likeCount",0),
        t.get("replyCount",0),
        iso_or_blank(t.get("createdAt","")),
        t.get("url",""),
        "",
        "",
        "",
        "",
        t.get("lang",""),
        clean(text_en),
        ""
    ])

def write_comment(w: csv.writer, topic: Dict[str, Any], c: Dict[str, Any], c_en: str):
    author = c.get("author", {}) or {}
    handle = author.get("userName","")
    w.writerow([
        "x",
        topic.get("conversationId", topic.get("id","")),
        topic.get("id",""),
        "",
        clean(topic.get("text","")),
        "",
        topic.get("likeCount",0),
        topic.get("replyCount",0),
        iso_or_blank(topic.get("createdAt","")),
        topic.get("url",""),
        c.get("id",""),
        handle,
        c.get("likeCount",0),
        clean(c.get("text","")),
        c.get("lang",""),
        "",
        clean(c_en)
    ])

# ==========================
# Main
# ==========================
def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description="twitterapi.io 多语言关键词：时间段内抓 主题+评论+评论的评论（两级），可选翻译。")
    ap.add_argument("--keywords", required=True, help="逗号分隔关键词，如 '寿司,sushi,omakase'")
    ap.add_argument("--langs", default="zh,en,es,ko,ar", help="逗号分隔语言列表，用于分语言检索")
    ap.add_argument("--start", default="", help="YYYY-MM-DD；留空=今天")
    ap.add_argument("--end", default="", help="YYYY-MM-DD；留空=今天")
    ap.add_argument("--per-lang", type=int, default=100, help="每种语言最多主题条数（默认 100）")
    ap.add_argument("--page-cap", type=int, default=10, help="每个查询分页上限（每页约20）")
    ap.add_argument("--mode", default="Latest", choices=["Latest","Top"], help="排序")
    ap.add_argument("--replies-cap", type=int, default=10, help="每层评论分页上限")
    ap.add_argument("--translate", action="store_true", help="对主贴与评论做英文翻译")
    ap.add_argument("--out", default="x_threads.csv", help="输出CSV")
    args = ap.parse_args()

    api_key = os.getenv("X_API_KEY","").strip()
    if not api_key:
        print("❌ 请在 .env 设置 X_API_KEY"); sys.exit(1)

    start = args.start.strip() or today_str()
    end   = args.end.strip() or start
    since_ts = to_utc_ts_day_start(start)
    until_ts = to_utc_ts_day_end(end)

    kws   = [k.strip() for k in args.keywords.split(",") if k.strip()]
    langs = [l.strip() for l in args.langs.split(",") if l.strip()]
    query_base = build_query(kws, start, end)

    translator = get_translator() if args.translate else None

    out_path = ensure_csv(args.out)
    f = open(out_path, "w", encoding="utf-8-sig", newline="")
    w = csv.writer(f)
    w.writerow(HEADERS)

    print(f"[range] {start} ~ {end} | langs={langs} | per-lang≤{args.per_lang} | mode={args.mode}")

    # 逐语言控制“每语言主题上限”
    for lang in langs:
        collected = 0
        if collected >= args.per_lang:
            continue

        q = f"{query_base} lang:{lang}"
        print(f"\n[query] {q}")

        # 收集主题，直至达到本语言上限
        topics: List[Dict[str,Any]] = []
        for t in iter_search(q, api_key, args.mode, page_cap=args.page_cap):
            # 二次时间过滤（最稳妥）
            try:
                dt_iso = t.get("createdAt","")
                ok = True
                if dt_iso:
                    ts = int(datetime.fromisoformat(dt_iso.replace("Z","+00:00")).timestamp())
                    ok = (since_ts <= ts <= until_ts)
                if not ok:
                    continue
            except Exception:
                pass

            topics.append(t)
            collected += 1
            if collected >= args.per_lang:
                break

        # 批量翻译主题文本
        topic_texts = [clean(tt.get("text","")) for tt in topics]
        topic_texts_en = translator(topic_texts) if (translator and topic_texts) else [""]*len(topics)
        if not topic_texts_en or len(topic_texts_en) != len(topics):
            topic_texts_en = topic_texts  # 兜底

        # 写主题行
        for t, ten in zip(topics, topic_texts_en):
            write_topic(w, t, ten)
        f.flush()

        # 对每个主题抓评论 & 楼中楼（两级）
        for t in topics:
            # 一级评论
            for c1 in iter_replies(t.get("id",""), api_key, since_ts, until_ts, page_cap=args.replies_cap):
                c1_text = clean(c1.get("text",""))
                c1_en = translator([c1_text])[0] if (translator and c1_text) else c1_text
                write_comment(w, t, c1, c1_en)

                # 二级（对 c1 再抓）
                for c2 in iter_replies(c1.get("id",""), api_key, since_ts, until_ts, page_cap=2):
                    c2_text = clean(c2.get("text",""))
                    c2_en = translator([c2_text])[0] if (translator and c2_text) else c2_text
                    write_comment(w, t, c2, c2_en)
            f.flush()

    f.close()
    print(f"\n✅ Done. Wrote → {out_path}")

if __name__ == "__main__":
    main()
#  python x_multi.py \
#   --keywords "寿司,sushi,omakase" \
#   --langs "zh,en,es,ko,ar" \
#   --start 2025-09-01 --end 2025-09-30 \
#   --per-lang 100 \
#   --mode Top \
#   --out x_2025-09.csv
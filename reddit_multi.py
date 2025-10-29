import os, csv, time, argparse, re, sys
from datetime import datetime, timezone
from typing import List, Dict, Optional
import praw
from dotenv import load_dotenv
load_dotenv()

# ------- optional deps -------
try:
    # OpenAI SDK v1
    from openai import OpenAI
    _HAS_OPENAI = True
except Exception:
    _HAS_OPENAI = False

try:
    from langdetect import detect
    _HAS_LANGDETECT = True
except Exception:
    _HAS_LANGDETECT = False

# ---------- utils ----------
def to_ts(d: str) -> int:
    if not d: return 0
    return int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())

def to_ts_end(d: str) -> int:
    if not d: return 2**31 - 1
    return int(datetime.strptime(d, "%Y-%m-%d").replace(
        hour=23, minute=59, second=59, tzinfo=timezone.utc).timestamp())

def clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())

def detect_lang(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    if _HAS_LANGDETECT:
        try:
            return detect(text)
        except Exception:
            return ""
    # 简易兜底：拉丁/非拉丁粗判断（非常粗糙，仅防报错）
    if re.search(r"[\u4e00-\u9fff]", text): return "zh"
    if re.search(r"[\u0600-\u06FF]", text): return "ar"
    if re.search(r"[\u3130-\u318F\uAC00-\uD7AF]", text): return "ko"
    return "en"

def ensure_csv(path: str) -> str:
    return path if path.lower().endswith(".csv") else path + ".csv"

def write_headers(path: str):
    f = open(path, "w", encoding="utf-8-sig", newline="")
    w = csv.writer(f)
    w.writerow([
        "kw_variant",                # 实际检索用的关键词（含翻译变体）
        "subreddit",
        "post_id",
        "post_title_orig",
        "post_title_en",
        "post_selftext_orig",
        "post_selftext_en",
        "post_title_lang",
        "post_selftext_lang",
        "post_flair",
        "post_score",
        "num_comments",
        "created_iso",
        "permalink",
        "comment_id",
        "comment_author",
        "comment_score",
        "comment_body_orig",
        "comment_body_en",
        "comment_lang"
    ])
    return f, w

# ---------- OpenAI helpers (optional) ----------
def _get_client(model: str):
    if not _HAS_OPENAI:
        return None
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return None
    try:
        client = OpenAI()
        # 简测一下 model 名是否提供
        return client
    except Exception:
        return None

def oa_translate(client, model: str, text: str, target_lang: str = "en") -> str:
    """小文本翻译：无则回原文。"""
    text = (text or "").strip()
    if not text or client is None:
        return text
    prompt = (
        "Translate the following text into {lang}. Keep meaning, be concise. "
        "Return only the translation, no extra words.\n\n"
        "{txt}"
    ).format(lang=("English" if target_lang == "en" else target_lang), txt=text)
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role":"user","content":prompt}],
            temperature=0.2,
        )
        return resp.choices[0].message.content.strip()
    except Exception:
        return text

def oa_translate_keywords(client, model: str, kws: List[str], target_lang_codes: List[str]) -> Dict[str, List[str]]:
    """
    把每个关键词翻译成目标语种；返回 {lang:[variants...]}
    若无 OpenAI，可返回空 dict（上层会只用原关键词）
    """
    if client is None or not kws:
        return {}

    lang_map = {
        "en": "English", "zh": "Chinese", "es": "Spanish",
        "ko": "Korean",  "ar": "Arabic"
    }
    langs = [lang_map.get(l, l) for l in target_lang_codes]

    sys_prompt = (
        "You will translate restaurant-related search keywords into given languages. "
        "For each keyword, produce short natural search variants per language (1-3 items), "
        "avoid punctuation, no quotes. Return JSON with schema "
        "{\"items\": [{\"kw\":\"...\",\"translations\": {\"en\": [\"...\"], \"zh\": [\"...\"], ...}}]}"
    )
    user = f"languages={','.join(langs)}; keywords={', '.join(kws)}"

    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role":"system","content":sys_prompt},
                      {"role":"user","content":user}],
            temperature=0.2,
        )
        import json
        txt = resp.choices[0].message.content
        # 尝试提取 JSON
        m = re.search(r"\{.*\}", txt, flags=re.S)
        data = json.loads(m.group(0) if m else txt)
        # 聚合：每种语言的一组去重词
        out: Dict[str, List[str]] = {}
        for item in data.get("items", []):
            tmap = item.get("translations", {})
            for lc, arr in tmap.items():
                out.setdefault(lc, [])
                for a in arr:
                    a = a.strip()
                    if a and a not in out[lc]:
                        out[lc].append(a)
        return out
    except Exception:
        return {}

# ---------- write one submission ----------
def expand_and_write(kw_variant: str, subm, w, client, model):
    ts = int(getattr(subm, "created_utc", 0))
    created_iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    link = f"https://www.reddit.com{subm.permalink}"
    title = clean_text(getattr(subm, "title", "") or "")
    selftext = clean_text(getattr(subm, "selftext", "") or "")
    flair = clean_text(getattr(subm, "link_flair_text", "") or "")

    # 语言 & 翻译
    t_lang = detect_lang(title) if title else ""
    s_lang = detect_lang(selftext) if selftext else ""
    title_en = title if t_lang in ("", "en") else oa_translate(client, model, title, "en")
    selftext_en = selftext if s_lang in ("", "en") else oa_translate(client, model, selftext, "en")

    # 展开全部评论
    try:
        subm.comments.replace_more(limit=None)
    except Exception:
        time.sleep(0.5)
        try:
            subm.comments.replace_more(limit=None)
        except Exception:
            pass

    comments = list(subm.comments.list())
    if not comments:
        w.writerow([
            kw_variant,
            str(subm.subreddit), subm.id,
            title, title_en, selftext, selftext_en,
            t_lang, s_lang, flair,
            subm.score, subm.num_comments, created_iso, link,
            "", "", "", "", "", ""
        ])
    else:
        for c in comments:
            try:
                body = clean_text(getattr(c, "body", "") or "")
                c_lang = detect_lang(body) if body else ""
                body_en = body if (not body) or c_lang in ("","en") else oa_translate(client, model, body, "en")
                author = str(c.author) if getattr(c, "author", None) else "[deleted]"
                w.writerow([
                    kw_variant,
                    str(subm.subreddit), subm.id,
                    title, title_en, selftext, selftext_en,
                    t_lang, s_lang, flair,
                    subm.score, subm.num_comments, created_iso, link,
                    c.id, author, c.score, body, body_en, c_lang
                ])
            except Exception:
                continue

# ---------- search paths ----------
def search_then_filter(sub, kw_variant: str, after_ts: int, before_ts: int, per_kw_limit: int):
    pulled = 0
    for s in sub.search(query=kw_variant, sort="new", time_filter="all", limit=500):
        ts = int(getattr(s, "created_utc", 0))
        if ts < after_ts or ts > before_ts:
            continue
        # 关键词局部匹配：标题 or 正文（更稳）
        if kw_variant.lower() not in (s.title or "").lower() and kw_variant.lower() not in (s.selftext or "").lower():
            continue
        yield s
        pulled += 1
        if pulled >= per_kw_limit:
            break
        time.sleep(0.08)

def scan_new_as_fallback(sub, kw_variant: str, after_ts: int, before_ts: int, scan_limit: int):
    scanned=0
    for s in sub.new(limit=scan_limit):
        scanned+=1
        ts = int(getattr(s, "created_utc", 0))
        if ts < after_ts or ts > before_ts:
            continue
        if kw_variant.lower() in (s.title or "").lower() or kw_variant.lower() in (s.selftext or "").lower():
            yield s
        if scanned % 200 == 0:
            print(f"  [scan] scanned={scanned}")
        time.sleep(0.04)

# ---------- main ----------
def main():
    p = argparse.ArgumentParser()
    p.add_argument("--keywords", required=True, help="逗号分隔，如 '寿司,sushi,omakase'")
    p.add_argument("--subs", default="nyc,AskNYC", help="逗号分隔；或 'all'")
    p.add_argument("--start", default="", help="YYYY-MM-DD")
    p.add_argument("--end", default="", help="YYYY-MM-DD")
    p.add_argument("--langs", default="zh,en,es,ko,ar", help="要覆盖的目标语种（用于关键词翻译）")
    p.add_argument("--per", type=int, default=5, help="每个关键词变体最多帖子数（搜索路径）")
    p.add_argument("--scan", type=int, default=800, help="兜底扫描新帖数量")
    p.add_argument("--out", default="reddit_multilang.csv", help="输出 CSV")
    p.add_argument("--cred", default="credentials.json", help="PRAW 凭据（或用环境变量）")
    p.add_argument("--oa_model", default=os.getenv("MODEL","gpt-4o-mini"), help="OpenAI 模型名")
    args = p.parse_args()

    kws_in  = [k.strip() for k in args.keywords.split(",") if k.strip()]
    langs   = [l.strip() for l in args.langs.split(",") if l.strip()]
    out_path = ensure_csv(args.out)
    after_ts, before_ts = to_ts(args.start), to_ts_end(args.end)

    # --- PRAW credentials（请不要把 key 硬编码到脚本）---
    # 优先：环境变量；然后 credentials.json；最后报错
    cid  = os.getenv("REDDIT_CLIENT_ID")
    csec = os.getenv("REDDIT_CLIENT_SECRET")
    ua   = os.getenv("REDDIT_USER_AGENT")
    if not (cid and csec and ua) and os.path.exists(args.cred):
        import json
        with open(args.cred, "r", encoding="utf-8") as f:
            j = json.load(f)
            cid  = cid  or j.get("client_id")
            csec = csec or j.get("client_secret")
            ua   = ua   or j.get("user_agent", "keyword-crawler/1.0 by yourname")
    assert cid and csec and ua, "缺少 Reddit 凭据（环境变量或 credentials.json）"

    reddit = praw.Reddit(client_id=cid, client_secret=csec, user_agent=ua, check_for_async=False)
    subs = ["all"] if args.subs.strip().lower()=="all" else [s.strip() for s in args.subs.split(",") if s.strip()]
    sub = reddit.subreddit("+".join(subs)) if len(subs)>1 and subs != ["all"] else reddit.subreddit(subs[0])

    # --- OpenAI 客户端（可选）---
    client = _get_client(args.oa_model)

    # 1) 关键词跨语扩展
    kw_variants: List[str] = []
    # 先把用户提供的词纳入（可能已是多语）
    for k in kws_in:
        if k not in kw_variants:
            kw_variants.append(k)

    # 再用 OpenAI 生成各语种变体
    if client is not None and langs:
        print(f"[openai] translating keywords into {langs} …")
        trans_map = oa_translate_keywords(client, args.oa_model, kws_in, langs)
        for lc, arr in trans_map.items():
            for s in arr:
                if s and s not in kw_variants:
                    kw_variants.append(s)

    print(f"[kws] total variants: {len(kw_variants)} → {kw_variants[:10]}{' ...' if len(kw_variants)>10 else ''}")

    f, w = write_headers(out_path)
    total = 0

    for kwv in kw_variants:
        print(f"\n=== searching '{kwv}' in r/{sub.display_name} ===")
        found = False
        for s in search_then_filter(sub, kwv, after_ts, before_ts, args.per):
            expand_and_write(kwv, s, w, client, args.oa_model)
            total += 1
            found = True

        if not found:
            print("[fallback] search got 0 → scan new() …")
            for s in scan_new_as_fallback(sub, kwv, after_ts, before_ts, args.scan):
                expand_and_write(kwv, s, w, client, args.oa_model)
                total += 1

        f.flush()

    f.close()
    print(f"\n✅ 完成：共匹配帖子 {total} 条 → {out_path}")
    if client is None:
        print("（提示）未检测到 OPENAI_API_KEY：未做跨语关键词扩展 & 翻译。设置环境变量可开启。")
    else:
        print("（提示）已使用 OpenAI 做关键词跨语扩展与翻译。")
    
if __name__ == "__main__":
    main()
    
# python reddit_multi.py --keywords "sushi" --subs "nyc,AskNYC,FoodNYC" --start 2025-09-01 --end 2025-10-07 --per 100 --scan 1000 --out nyc_sushi.csv
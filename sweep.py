#!/usr/bin/env python3
"""taofai-sweep: watch taofai.com for new free deals.

taofai.com (AI指南站) is a hand-verified directory of free GPU / VPS / API /
eSIM offers. This script watches it the way a human would, minus the
clicking:

1. Fetch the public RSS feed (https://taofai.com/feed.xml) for the latest
   news flashes and how-to articles.
2. Fetch the resource directory (https://taofai.com/resources) for the full
   list of resources with quota and last-verified dates.
3. Diff both against a local snapshot file and print what is new, changed,
   or gone.

Standard library only: no pip install, no API key, no login. The site is
fetched with a normal browser User-Agent, read-only, at most twice per run.

Snapshot schema (snapshot.json)::

    {
      "version": 1,
      "updated_at": "2026-12-01T05:30:00+00:00",
      "site_total": 324,
      "feed": {"<key>": {"kind": "news", "title": ..., "link": ...,
                          "pub_date": ..., "summary": ...}},
      "resources": {"<slug>": {"name": ..., "category": "gpu|vps|api|esim",
                               "status": ..., "quota": ...,
                               "verified": "2026-11-21", "detail_url": ...,
                               "official_url": ...}}
    }

Classification is a keyword heuristic, not a verdict: an item is tagged
"student" when it is aimed at enrolled students, "paid" when it is a
discount / paid plan, and "free" when it carries explicit free wording.
When in doubt it lands in "unknown" and is shown, never silently dropped.
The defaults mirror a free-only workflow (skip paid and student items);
use --include-paid / --include-student to see everything.

Usage:
    python3 sweep.py [--snapshot FILE] [--report FILE]
                     [--format md|json|both] [--since YYYY-MM-DD]
                     [--category gpu|vps|api|esim]
                     [--include-paid] [--include-student] [--no-update]
"""

import argparse
import gzip
import hashlib
import html as htmlmod
import io
import json
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

SITE = "https://taofai.com"
FEED_URL = SITE + "/feed.xml"
RESOURCES_URL = SITE + "/resources"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
TIMEOUT = 30

# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

def fetch(url, retries=2):
    """GET a URL as text, with a browser UA and one retry. Raises on failure."""
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                charset = resp.headers.get_content_charset() or "utf-8"
                return raw.decode(charset, errors="replace"), resp.status
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            last_err = err
    raise RuntimeError(f"fetch failed for {url}: {last_err}")


# ---------------------------------------------------------------------------
# RSS feed: news flashes + articles
# ---------------------------------------------------------------------------

def feed_key(kind, title, pub_date, link):
    """Stable dedup key. News items all share one link, so they are keyed
    by title + date; articles have unique links."""
    if kind == "news":
        digest = hashlib.sha1(f"{title}|{pub_date}".encode("utf-8")).hexdigest()[:12]
        return f"news:{digest}"
    return f"article:{link}"


def parse_feed(xml_text):
    """Return a list of feed items, newest first as published by the feed."""
    root = ET.fromstring(xml_text)
    items = []
    for node in root.iter("item"):
        def text(tag):
            el = node.find(tag)
            return (el.text or "").strip() if el is not None else ""
        title = htmlmod.unescape(text("title"))
        link = text("link")
        pub_date = text("pubDate")
        summary = htmlmod.unescape(text("description"))
        kind = "article" if "/articles/" in link else "news"
        items.append({
            "kind": kind,
            "title": title,
            "link": link,
            "pub_date": pub_date,
            "summary": summary,
            "key": feed_key(kind, title, pub_date, link),
        })
    return items


# ---------------------------------------------------------------------------
# Resource directory: /resources (server-rendered HTML)
# ---------------------------------------------------------------------------

SECTION_RE = re.compile(
    r'<section id="cat-([a-z]+)"[^>]*>(.*?)</section>', re.S)
ARTICLE_RE = re.compile(
    r'<article id="res-([^"]+)"[^>]*>(.*?)</article>', re.S)
NAME_RE = re.compile(
    r'<a class="g-res-name-link" href="([^"]+)">([^<]+)</a>')
EN_RE = re.compile(r'<div class="en">([^<]+)</div>')
STATUS_RE = re.compile(r'<span class="st-[^"]* g-tag">([^<]+)</span>')
VERIFIED_RE = re.compile(
    r'<span class="g-rvm">.*?(20\d\d-\d\d-\d\d)</span>', re.S)
QUOTA_RE = re.compile(r'<dt>额度</dt><dd class="g-rqv">(.*?)</dd>', re.S)
DESC_RE = re.compile(r'<p class="desc">(.*?)</p>', re.S)
OFFICIAL_RE = re.compile(r'<a class="go" href="([^"]+)"')
TOTAL_RE = re.compile(r'全部（(\d+)）')

CATEGORY_LABELS = {
    "gpu": "免费 GPU",
    "vps": "免费 VPS · 云服务",
    "api": "免费 API",
    "esim": "eSIM 与境外号",
}


def _clean(text):
    text = re.sub(r"<[^>]+>", "", text or "")
    return htmlmod.unescape(re.sub(r"\s+", " ", text)).strip()


def _first(pattern, text, group=1, default=""):
    match = pattern.search(text)
    return _clean(match.group(group)) if match else default


def parse_resources(html_text):
    """Return (resources, site_total). resources is a list of dicts."""
    resources = []
    for section, body in SECTION_RE.findall(html_text):
        category = CATEGORY_LABELS.get(section, section)
        for slug, card in ARTICLE_RE.findall(body):
            name = _first(NAME_RE, card, 2)
            resources.append({
                "slug": slug,
                "name": name,
                "detail_url": SITE + _first(NAME_RE, card, 1),
                "en": _first(EN_RE, card),
                "category": category,
                # Student-only offers live inside the normal sections
                # (e.g. res-vercel-v0-students under VPS); flag them by
                # slug/name so --include-student can control them.
                "student_only": ("student" in slug or "学生" in name),
                "status": _first(STATUS_RE, card),
                "quota": _first(QUOTA_RE, card),
                "verified": _first(VERIFIED_RE, card),
                "desc": _first(DESC_RE, card),
                "official_url": _first(OFFICIAL_RE, card),
            })
    total_match = TOTAL_RE.search(html_text)
    total = int(total_match.group(1)) if total_match else None
    return resources, total


# ---------------------------------------------------------------------------
# Classification (keyword heuristic — see module docstring)
# ---------------------------------------------------------------------------

STUDENT_WORDS = ("学生", "在读硕", "在读博", "博士后", "教职", "校园", "高校",
                 "GitHub 学生包", "学生包", "学生福利", "学生优惠")
FREE_WORDS = ("免费领", "免费档", "免费试用", "免费额度", "免费送", "白给",
              "真正免费", "免绑卡", "不用绑卡", "不绑卡", "0 元", "0元",
              "新人福利", "限时免费", "免费 API", "免费 GPU", "免费 VPS",
              "免费 eSIM", "喜加一", "免费授权", "免费 1 年", "免费一年")
PAID_WORDS = ("黑五", "网一", "折扣", "立减", "优惠码", "用码", "年付", "月付",
              "首年", "首单", "续费同价", "满减", "加价", "特价", "闪购",
              "大促", "直降", "减 60%", "减 55%", "立减", "仅需", "起售")


def classify(title, summary=""):
    """Tag an item as student / free / paid / unknown."""
    text = f"{title} {summary}"
    if any(word in text for word in STUDENT_WORDS):
        return "student"
    if any(word in text for word in FREE_WORDS):
        return "free"
    if any(word in text for word in PAID_WORDS):
        return "paid"
    if re.search(r"[¥$€]\s?\d", text):
        return "paid"
    return "unknown"


# ---------------------------------------------------------------------------
# Snapshot + diff
# ---------------------------------------------------------------------------

def load_snapshot(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and data.get("version") == 1:
            data.setdefault("feed", {})
            data.setdefault("resources", {})
            return data
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return {"version": 1, "feed": {}, "resources": {}}


def save_snapshot(path, snapshot):
    snapshot["updated_at"] = datetime.now(timezone.utc).isoformat()
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(snapshot, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def diff(old, new_feed, new_resources):
    """Compare fetched data with the snapshot. Returns a report dict."""
    old_feed = old.get("feed", {})
    old_res = old.get("resources", {})

    new_feed_items = [it for it in new_feed if it["key"] not in old_feed]
    seen_slugs = set()
    new_res, changed_res = [], []
    for res in new_resources:
        seen_slugs.add(res["slug"])
        prev = old_res.get(res["slug"])
        if prev is None:
            new_res.append(res)
        else:
            changes = {field: (prev.get(field), res[field])
                       for field in ("status", "quota", "verified")
                       if prev.get(field) != res[field]}
            if changes:
                changed_res.append({"resource": res, "changes": changes})
    removed_res = [old_res[slug] for slug in old_res if slug not in seen_slugs]

    return {
        "new_feed": new_feed_items,
        "new_resources": new_res,
        "changed_resources": changed_res,
        "removed_resources": removed_res,
    }


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def _feed_line(item):
    return f"- [{item['kind']}] {item['title']} ({item['pub_date'] or '无日期'})\n  {item['link']}"


def _res_line(res):
    return (f"- {res['name']}（{res['category']} · {res['status'] or '未标注'}）\n"
            f"  额度：{res['quota'] or '未写'}；最后验证：{res['verified'] or '未写'}\n"
            f"  教程：{res['detail_url']}")


def report_markdown(report, counts, site_total):
    lines = ["# taofai 扫站报告", ""]
    if site_total:
        lines.append(f"站方口径：{site_total} 条；"
                     f"本次抓到目录卡片：{counts['resources_total']} 张")
    lines.append(f"新增快讯/文章：{counts['new_feed']} 条；"
                 f"新增资源：{counts['new_resources']} 个；"
                 f"额度或验证变化：{counts['changed_resources']} 个；"
                 f"本次未见：{counts['removed_resources']} 个")
    lines.append("")
    if report["new_feed"]:
        lines.append("## 新增快讯 / 文章")
        lines.extend(_feed_line(it) for it in report["new_feed"])
        lines.append("")
    if report["new_resources"]:
        lines.append("## 新增资源")
        lines.extend(_res_line(r) for r in report["new_resources"])
        lines.append("")
    if report["changed_resources"]:
        lines.append("## 额度 / 验证变化")
        for entry in report["changed_resources"]:
            res = entry["resource"]
            lines.append(f"- {res['name']}（{res['category']}）")
            for field, (before, after) in entry["changes"].items():
                lines.append(f"  {field}：{before or '—'} → {after or '—'}")
        lines.append("")
    if report["removed_resources"]:
        lines.append("## 本次未见（可能下架，也可能是页面结构变了）")
        lines.extend(f"- {r['name']}（{r['category']}）"
                     for r in report["removed_resources"])
        lines.append("")
    if not any((report["new_feed"], report["new_resources"],
                report["changed_resources"], report["removed_resources"])):
        lines.append("无新增、无变化。")
    return "\n".join(lines) + "\n"


def filter_feed(items, include_paid, include_student):
    """Apply the free-only defaults to feed items; return (kept, skipped)."""
    kept, skipped = [], []
    for item in items:
        tag = classify(item["title"], item["summary"])
        item["tag"] = tag
        if tag == "paid" and not include_paid:
            skipped.append(item)
        elif tag == "student" and not include_student:
            skipped.append(item)
        else:
            kept.append(item)
    return kept, skipped


def filter_resources(items, categories, include_student):
    kept = []
    for res in items:
        if categories and res["category"] not in categories:
            continue
        if res.get("student_only") and not include_student:
            continue
        kept.append(res)
    return kept


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Watch taofai.com for new free deals (RSS + directory).")
    parser.add_argument("--snapshot", default="snapshot.json",
                        help="snapshot file to diff against (default: snapshot.json)")
    parser.add_argument("--report", default=None,
                        help="also write the Markdown report to this file")
    parser.add_argument("--format", choices=["md", "json", "both"], default="md",
                        help="output format (default: md)")
    parser.add_argument("--since", default=None,
                        help="only show feed items dated on/after YYYY-MM-DD")
    parser.add_argument("--category", action="append", default=None,
                        choices=["gpu", "vps", "api", "esim"],
                        help="only watch these resource categories (repeatable)")
    parser.add_argument("--include-paid", action="store_true",
                        help="also report paid/discount items (skipped by default)")
    parser.add_argument("--include-student", action="store_true",
                        help="also report student-only items (skipped by default)")
    parser.add_argument("--no-update", action="store_true",
                        help="dry run: do not write the snapshot file")
    args = parser.parse_args(argv)

    try:
        feed_xml, _ = fetch(FEED_URL)
        feed_items = parse_feed(feed_xml)
        res_html, _ = fetch(RESOURCES_URL)
        resources, site_total = parse_resources(res_html)
    except (RuntimeError, ET.ParseError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1

    if args.since:
        try:
            since = datetime.strptime(args.since, "%Y-%m-%d").date()
        except ValueError:
            print("error: --since must be YYYY-MM-DD", file=sys.stderr)
            return 2
        feed_items = [it for it in feed_items
                      if it["pub_date"] and _parse_rfc2822_date(it["pub_date"]) >= since]

    categories = None
    if args.category:
        categories = {CATEGORY_LABELS[c] for c in args.category}
    resources = filter_resources(resources, categories, args.include_student)

    snapshot = load_snapshot(args.snapshot)
    report = diff(snapshot, feed_items, resources)
    report["new_feed"], skipped_feed = filter_feed(
        report["new_feed"], args.include_paid, args.include_student)
    counts = {
        "new_feed": len(report["new_feed"]),
        "new_resources": len(report["new_resources"]),
        "changed_resources": len(report["changed_resources"]),
        "removed_resources": len(report["removed_resources"]),
        "skipped_feed": len(skipped_feed),
        "feed_total": len(feed_items),
        "resources_total": len(resources),
    }

    if args.format in ("md", "both") and args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(report_markdown(report, counts, site_total))

    # Save the snapshot BEFORE printing: if stdout closes early (e.g. the
    # output is piped to `head`), the next run must still see this run.
    if not args.no_update:
        snapshot["feed"] = {it["key"]: {k: it[k] for k in
                                        ("kind", "title", "link", "pub_date", "summary")}
                            for it in feed_items}
        snapshot["resources"] = {r["slug"]: r for r in resources}
        snapshot["site_total"] = site_total
        save_snapshot(args.snapshot, snapshot)

    if args.format in ("md", "both"):
        print(report_markdown(report, counts, site_total), end="")
    if args.format in ("json", "both"):
        print(json.dumps({"counts": counts, **report},
                         ensure_ascii=False, indent=2))
    return 0


def _parse_rfc2822_date(text):
    """Parse an RSS pubDate (RFC 2822) to a date; unknown -> distant past."""
    from email.utils import parsedate_to_datetime
    try:
        return parsedate_to_datetime(text).date()
    except (TypeError, ValueError):
        return datetime(1970, 1, 1).date()


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Convert Google Docs tab JSON exports (from docs_read_document) into structured
WordPress blog post import JSON (data/blogs-content.json).
"""

from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

META_PREFIXES = {
    "seo title:": "seo_meta_title",
    "meta description:": "seo_meta_description",
    "url:": "source_url",
    "primary keyword:": "focus_keyword",
    "secondary keywords:": "secondary_keywords",
    "commercial keywords:": "commercial_keywords",
}

STYLE_TO_TAG = {
    "HEADING_1": "h1",
    "HEADING_2": "h2",
    "HEADING_3": "h3",
    "HEADING_4": "h4",
    "HEADING_5": "h5",
    "HEADING_6": "h6",
}


def sanitize_slug(raw: str) -> str:
    slug = raw.lower().strip().strip("/")
    slug = re.sub(r"[^a-z0-9-]+", "-", slug)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug


def parse_tab_json(tab_data: dict[str, Any], dest_base_url: str) -> dict[str, Any]:
    meta: dict[str, str] = {
        "seo_meta_title": "",
        "seo_meta_description": "",
        "source_url": "",
        "focus_keyword": "",
        "secondary_keywords": "",
        "commercial_keywords": "",
    }
    h1_title = ""
    html_parts: list[str] = []
    plain_parts: list[str] = []
    in_list = False

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            html_parts.append("</ul>")
            in_list = False

    for el in tab_data.get("elements", []):
        text = (el.get("text") or "").strip()
        if not text:
            continue

        style = (el.get("style") or "").strip()
        lower = text.lower()

        # Parse leading metadata lines before H1
        matched_meta = False
        if not h1_title:
            for prefix, key in META_PREFIXES.items():
                if lower.startswith(prefix):
                    meta[key] = text[len(prefix) :].strip()
                    matched_meta = True
                    break
        if matched_meta:
            continue

        if style == "HEADING_1" and not h1_title:
            h1_title = text
            continue

        if text.startswith("•"):
            item_text = text.lstrip("•").strip()
            if not in_list:
                html_parts.append("<ul>")
                in_list = True
            html_parts.append(f"<li>{html.escape(item_text)}</li>")
            plain_parts.append(item_text)
            continue

        close_list()
        tag = STYLE_TO_TAG.get(style, "p")
        if tag == "h1":
            tag = "h2"
        html_parts.append(f"<{tag}>{html.escape(text)}</{tag}>")
        plain_parts.append(text)

    close_list()

    src_url = meta["source_url"]
    path_slug = urlparse(src_url).path.strip("/").split("/")[-1] if src_url else sanitize_slug(h1_title)
    wp_slug = sanitize_slug(path_slug)
    dest_url = f"{dest_base_url.rstrip('/')}/{wp_slug}/"
    body_html = "\n".join(html_parts).strip()
    body_text = " ".join(plain_parts)
    word_count = len(body_text.split())

    return {
        "post_type": "post",
        "tab_title": tab_data.get("tabTitle") or tab_data.get("tab", {}).get("title", ""),
        "source_url": src_url or f"gdoc://{wp_slug}",
        "destination_uri": wp_slug,
        "destination_url": dest_url,
        "wp_slug": wp_slug,
        "page_title": h1_title or meta["seo_meta_title"],
        "h1": h1_title or meta["seo_meta_title"],
        "category_ids": [1],
        "body_html": body_html,
        "word_count": word_count,
        "seo_meta_title": meta["seo_meta_title"],
        "seo_meta_description": meta["seo_meta_description"],
        "focus_keyword": meta["focus_keyword"],
        "secondary_keywords": meta["secondary_keywords"],
        "commercial_keywords": meta["commercial_keywords"],
    }


def build_blogs_json(tab_files: list[Path], out_path: Path, dest_base_url: str) -> dict[str, Any]:
    posts = []
    for fpath in tab_files:
        data = json.loads(fpath.read_text(encoding="utf-8"))
        posts.append(parse_tab_json(data, dest_base_url))

    payload = {
        "schema_version": "1.0",
        "content_type": "post",
        "source": "Google Doc 123NpZ74o2K8H2fvT1YSR5N8aRjspegw4pI8VdVBFLuA",
        "destination_base_url": dest_base_url,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_pages": len(posts),
        "pages": posts,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return payload


if __name__ == "__main__":
    import sys

    dest = "https://greenhollyarborists.mystagingwebsite.com"
    out = Path("/agent/website-migration/data/blogs-content.json")
    files = [Path(p) for p in sys.argv[1:]]
    res = build_blogs_json(files, out, dest)
    print(f"Wrote {res['total_pages']} blog posts to {out}")
    for i, p in enumerate(res["pages"], 1):
        print(f"  [{i:2d}] slug={p['wp_slug']:58} words={p['word_count']:4d} kw={p['focus_keyword']!r}")

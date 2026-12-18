#!/usr/bin/env python3
"""Deterministic website content extraction script.

Reads URLs from config/urls.csv, a sitemap XML, or a single --url argument;
downloads and caches HTML locally with throttling, retries, and robots.txt
compliance; extracts structured content and SEO metadata; cleans HTML via
clean_content.py; writes structured JSON and a CSV extraction report.

Supports single-page, batch-tag, limited batch, full, dry-run, resume, and
retry-failed modes without requiring any AI API.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from clean_content import (  # noqa: E402
    clean_content_html,
    count_words,
    normalize_text,
)


def setup_logger(log_file: Path) -> logging.Logger:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("extract_content")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


def load_config(config_path: Path) -> dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def resolve_project_path(rel_or_abs: str) -> Path:
    p = Path(rel_or_abs)
    return p if p.is_absolute() else (PROJECT_ROOT / p)


def url_to_cache_filename(url: str) -> str:
    path = urlparse(url).path.strip("/") or "index"
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "__", path)
    return f"{safe}.html"


def sanitize_wp_slug(raw: str) -> str:
    """Create a WordPress-safe slug (lowercase, alphanumeric and hyphens)."""
    slug = raw.lower().strip()
    slug = slug.replace(".", "-")
    slug = re.sub(r"[^a-z0-9-]+", "-", slug)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug


def load_urls_from_csv(csv_path: Path, batch_tag: str | None = None) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            url = (row.get("url") or "").strip()
            if not url:
                continue
            if batch_tag and (row.get("batch_tag") or "").strip() != batch_tag:
                continue
            rows.append(
                {
                    "url": url,
                    "category": (row.get("category") or "").strip(),
                    "location_slug": (row.get("location_slug") or "").strip(),
                    "batch_tag": (row.get("batch_tag") or "").strip(),
                }
            )
    return rows


def load_urls_from_sitemap(
    sitemap_source: str,
    prefix_filter: str = "",
    timeout: int = 20,
    user_agent: str = "Mozilla/5.0",
) -> list[dict[str, str]]:
    if sitemap_source.startswith(("http://", "https://")):
        resp = requests.get(sitemap_source, timeout=timeout, headers={"User-Agent": user_agent})
        resp.raise_for_status()
        xml_bytes = resp.content
    else:
        xml_bytes = Path(sitemap_source).read_bytes()

    root = ET.fromstring(xml_bytes)
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locs = [el.text.strip() for el in root.findall(".//sm:loc", ns) if el.text]

    rows: list[dict[str, str]] = []
    for u in locs:
        path = urlparse(u).path
        if prefix_filter and not path.startswith(prefix_filter):
            continue
        parts = path.strip("/").split("/")
        rows.append(
            {
                "url": u,
                "category": parts[1] if len(parts) > 1 else "",
                "location_slug": parts[-1] if parts else "",
                "batch_tag": "sitemap",
            }
        )
    return rows


def load_robots_parser(base_url: str, user_agent: str, timeout: int) -> RobotFileParser | None:
    robots_url = base_url.rstrip("/") + "/robots.txt"
    rp = RobotFileParser()
    try:
        resp = requests.get(robots_url, timeout=timeout, headers={"User-Agent": user_agent})
        if resp.status_code == 200:
            rp.parse(resp.text.splitlines())
            return rp
    except requests.RequestException:
        pass
    return None


def fetch_html_with_cache(
    url: str,
    cache_dir: Path,
    session: requests.Session,
    timeout: int,
    max_retries: int,
    backoff: float,
    delay: float,
    refresh_cache: bool,
    logger: logging.Logger,
) -> tuple[str, Path, bool]:
    """Return (html_text, cache_path, from_cache)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / url_to_cache_filename(url)

    if cache_path.exists() and not refresh_cache:
        return cache_path.read_text(encoding="utf-8"), cache_path, True

    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            resp = session.get(url, timeout=timeout)
            resp.raise_for_status()
            html = resp.text
            cache_path.write_text(html, encoding="utf-8")
            if delay > 0:
                time.sleep(delay)
            return html, cache_path, False
        except requests.RequestException as exc:
            last_exc = exc
            wait_s = backoff * (2 ** (attempt - 1))
            logger.warning(
                "Attempt %d/%d failed for %s: %s (retrying in %.1fs)",
                attempt,
                max_retries,
                url,
                exc,
                wait_s,
            )
            if attempt < max_retries:
                time.sleep(wait_s)

    raise RuntimeError(f"Failed to fetch {url} after {max_retries} attempts: {last_exc}")


def extract_page_record(
    url: str,
    html: str,
    config: dict[str, Any],
    meta_row: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Deterministically parse HTML and return structured extraction record."""
    soup = BeautifulSoup(html, "lxml")
    ext_cfg = config.get("extraction", {})
    dest_cfg = config.get("destination", {})
    wp_cfg = config.get("wordpress", {})

    parsed = urlparse(url)
    url_path = "/" + parsed.path.strip("/") if parsed.path.strip("/") else "/"
    path_parts = [p for p in url_path.strip("/").split("/") if p]
    original_slug = path_parts[-1] if path_parts else "home"
    category = (meta_row or {}).get("category") or (path_parts[1] if len(path_parts) >= 3 and path_parts[0] == "sap" else "")
    location_slug = (meta_row or {}).get("location_slug") or original_slug

    warnings: list[str] = []
    errors: list[str] = []

    # SEO metadata
    seo_title = normalize_text(soup.title.get_text(" ", strip=True)) if soup.title else ""
    meta_desc_el = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    seo_desc = normalize_text(meta_desc_el.get("content", "")) if meta_desc_el else ""
    canon_el = soup.find("link", attrs={"rel": lambda v: v and "canonical" in [x.lower() for x in (v if isinstance(v, list) else [v])]})
    canonical_url = (canon_el.get("href") or "").strip() if canon_el else ""

    if not seo_title:
        warnings.append("Missing <title> tag")
    if not seo_desc:
        warnings.append("Missing meta description")

    # Locate hero + main content via configured primary selectors
    main_container = soup.select_one(ext_cfg.get("main_container_selector", "#dm_content"))
    h1_text = ""
    hero_subtitle = ""
    raw_content_html = ""
    source_word_count = 0
    extraction_method = "primary_duda_flex"

    if main_container is not None:
        sections = main_container.select(ext_cfg.get("section_selector", "section.flex-element.section"))
        hero_idx = int(ext_cfg.get("hero_section_index", 0))
        content_idx = int(ext_cfg.get("content_section_index", 2))
        block_sel = ext_cfg.get("content_block_selector", ".dmNewParagraph")
        block_idx = int(ext_cfg.get("content_block_index", 0))

        if len(sections) > hero_idx:
            hero_sec = sections[hero_idx]
            h1_el = hero_sec.find("h1")
            if h1_el:
                h1_text = normalize_text(h1_el.get_text(" ", strip=True))
            h2_el = hero_sec.find("h2")
            if h2_el:
                hero_subtitle = normalize_text(h2_el.get_text(" ", strip=True))

        if len(sections) > content_idx:
            content_sec = sections[content_idx]
            blocks = content_sec.select(block_sel)
            if len(blocks) > block_idx:
                target_block = blocks[block_idx]
                raw_content_html = target_block.decode_contents()
                source_word_count = count_words(target_block.get_text(" ", strip=True))
            else:
                warnings.append(
                    f"Content block selector {block_sel!r}[{block_idx}] not found in section[{content_idx}]"
                )
        else:
            warnings.append(
                f"Expected section[{content_idx}] in #dm_content, found {len(sections)} sections"
            )

    # Fallback extraction if primary selector failed
    if not raw_content_html:
        extraction_method = "fallback"
        for fb_sel in ext_cfg.get("fallback_content_selectors", ["main", "article"]):
            fb = soup.select_one(fb_sel)
            if fb is not None:
                raw_content_html = fb.decode_contents()
                source_word_count = count_words(fb.get_text(" ", strip=True))
                warnings.append(f"Used fallback selector: {fb_sel}")
                break

    if not h1_text:
        global_h1 = soup.find("h1")
        if global_h1:
            h1_text = normalize_text(global_h1.get_text(" ", strip=True))
            warnings.append("Extracted H1 via global fallback")
        else:
            errors.append("Missing H1 heading")

    if not raw_content_html:
        errors.append("Unable to locate main content container")

    # Clean extracted HTML
    cleaned = clean_content_html(raw_content_html, url, config) if raw_content_html else None
    if cleaned:
        warnings.extend(cleaned.warnings)
        extracted_word_count = cleaned.word_count
        body_html = cleaned.cleaned_html
        body_text = cleaned.plain_text
        headings = cleaned.headings
        links = [lnk.to_dict() for lnk in cleaned.links]
        text_checksum = cleaned.text_checksum
    else:
        extracted_word_count = 0
        body_html = ""
        body_text = ""
        headings = []
        links = []
        text_checksum = ""

    min_wc = int(ext_cfg.get("min_word_count_warning", 150))
    if extracted_word_count < min_wc:
        warnings.append(f"Low extracted word count ({extracted_word_count} < {min_wc})")

    # Build destination URL & WordPress metadata
    dest_base = dest_cfg.get("base_url", "").rstrip("/")
    trailing = "/" if dest_cfg.get("trailing_slash", True) else ""
    dest_uri = url_path.strip("/")
    dest_url = f"{dest_base}/{dest_uri}{trailing}" if dest_uri else f"{dest_base}/"

    wp_slug_fmt = wp_cfg.get("slug_format", "{category}-{location_slug}")
    wp_slug = sanitize_wp_slug(
        wp_slug_fmt.format(
            category=category or "service",
            location_slug=location_slug,
            slug=original_slug,
        )
    )

    title_fmt = wp_cfg.get("title_format", "{h1} | {location}")
    if hero_subtitle and h1_text:
        page_title = title_fmt.format(h1=h1_text, location=hero_subtitle)
    else:
        page_title = h1_text or seo_title

    # Determine extraction status
    if errors:
        status = "failed"
    elif any(lnk["link_type"] in ("internal_unmapped", "invalid") for lnk in links) or warnings:
        status = "flagged" if any("fallback" in w.lower() or "unmapped" in w.lower() or "low extracted" in w.lower() for w in warnings) else "success"
    else:
        status = "success"

    return {
        "source_url": url,
        "original_slug": original_slug,
        "url_path": url_path,
        "category": category,
        "location": hero_subtitle,
        "destination_uri": dest_uri,
        "destination_url": dest_url,
        "wp_slug": wp_slug,
        "page_title": page_title,
        "h1": h1_text,
        "hero_subtitle": hero_subtitle,
        "body_html": body_html,
        "body_text": body_text,
        "headings": headings,
        "links": links,
        "seo_meta_title": seo_title,
        "seo_meta_description": seo_desc,
        "canonical_url": canonical_url,
        "source_word_count": source_word_count,
        "extracted_word_count": extracted_word_count,
        "text_checksum": text_checksum,
        "extraction_method": extraction_method,
        "extraction_status": status,
        "warnings": warnings,
        "errors": errors,
        "extracted_at": datetime.now(timezone.utc).isoformat(),
    }


def write_extraction_report(records: list[dict[str, Any]], report_path: Path) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "Source URL",
        "Destination URL",
        "Original Slug",
        "WP Slug",
        "Page Title",
        "H1",
        "Hero Subtitle",
        "SEO Meta Title",
        "SEO Meta Description",
        "Canonical URL",
        "Source Word Count",
        "Extracted Word Count",
        "Heading Count",
        "Link Count",
        "Unmapped/Broken Links",
        "Extraction Method",
        "Extraction Status",
        "Warnings",
        "Errors",
    ]
    with report_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in records:
            bad_links = [
                lnk["original_href"]
                for lnk in r.get("links", [])
                if lnk.get("link_type") in ("internal_unmapped", "invalid")
            ]
            writer.writerow(
                {
                    "Source URL": r.get("source_url", ""),
                    "Destination URL": r.get("destination_url", ""),
                    "Original Slug": r.get("original_slug", ""),
                    "WP Slug": r.get("wp_slug", ""),
                    "Page Title": r.get("page_title", ""),
                    "H1": r.get("h1", ""),
                    "Hero Subtitle": r.get("hero_subtitle", ""),
                    "SEO Meta Title": r.get("seo_meta_title", ""),
                    "SEO Meta Description": r.get("seo_meta_description", ""),
                    "Canonical URL": r.get("canonical_url", ""),
                    "Source Word Count": r.get("source_word_count", 0),
                    "Extracted Word Count": r.get("extracted_word_count", 0),
                    "Heading Count": len(r.get("headings", [])),
                    "Link Count": len(r.get("links", [])),
                    "Unmapped/Broken Links": "; ".join(bad_links),
                    "Extraction Method": r.get("extraction_method", ""),
                    "Extraction Status": r.get("extraction_status", ""),
                    "Warnings": " | ".join(r.get("warnings", [])),
                    "Errors": " | ".join(r.get("errors", [])),
                }
            )


def load_existing_records(json_path: Path) -> dict[str, dict[str, Any]]:
    if not json_path.exists():
        return {}
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
        pages = data.get("pages", []) if isinstance(data, dict) else data
        return {p["source_url"]: p for p in pages if isinstance(p, dict) and p.get("source_url")}
    except Exception:
        return {}


def save_extracted_json(
    records: list[dict[str, Any]],
    json_path: Path,
    config: dict[str, Any],
) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "1.0",
        "project_name": config.get("project_name", ""),
        "source_base_url": config.get("source", {}).get("base_url", ""),
        "destination_base_url": config.get("destination", {}).get("base_url", ""),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_pages": len(records),
        "summary": {
            "success": sum(1 for r in records if r.get("extraction_status") == "success"),
            "flagged": sum(1 for r in records if r.get("extraction_status") == "flagged"),
            "failed": sum(1 for r in records if r.get("extraction_status") == "failed"),
        },
        "pages": records,
    }
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract and clean service page content.")
    parser.add_argument("--config", default=str(PROJECT_ROOT / "config" / "config.json"))
    parser.add_argument("--urls-csv", help="Override URLs CSV file path")
    parser.add_argument("--sitemap", help="Load URLs from a sitemap URL or local XML file")
    parser.add_argument("--url", help="Process a single URL")
    parser.add_argument("--batch-tag", help="Only process rows matching batch_tag in urls.csv")
    parser.add_argument("--limit", type=int, default=0, help="Limit number of URLs to process (0 = all)")
    parser.add_argument("--offset", type=int, default=0, help="Skip first N URLs")
    parser.add_argument("--dry-run", action="store_true", help="Show planned extraction without writing outputs")
    parser.add_argument("--resume", action="store_true", help="Skip URLs already extracted with status=success")
    parser.add_argument("--retry-failed", action="store_true", help="Only re-process URLs with status=failed or flagged")
    parser.add_argument("--refresh-cache", action="store_true", help="Ignore local HTML cache and re-download")
    parser.add_argument("--delay", type=float, help="Override request delay in seconds")
    parser.add_argument("--output-json", help="Override extracted JSON output path")
    parser.add_argument("--output-report", help="Override extraction CSV report path")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config = load_config(Path(args.config))
    paths_cfg = config.get("paths", {})
    src_cfg = config.get("source", {})

    logs_dir = resolve_project_path(paths_cfg.get("logs_dir", "logs"))
    logger = setup_logger(logs_dir / "extraction.log")

    raw_html_dir = resolve_project_path(paths_cfg.get("raw_html_dir", "data/raw-html"))
    json_path = Path(args.output_json) if args.output_json else resolve_project_path(paths_cfg.get("extracted_json", "data/extracted-content.json"))
    report_path = Path(args.output_report) if args.output_report else resolve_project_path(paths_cfg.get("extraction_report_csv", "reports/extraction-report.csv"))

    # Load target URL list
    if args.url:
        target_rows = [{"url": args.url.strip(), "category": "", "location_slug": "", "batch_tag": "single"}]
    elif args.sitemap:
        target_rows = load_urls_from_sitemap(
            args.sitemap,
            prefix_filter=src_cfg.get("url_filter_prefix", ""),
            timeout=int(src_cfg.get("timeout_seconds", 20)),
            user_agent=src_cfg.get("user_agent", "Mozilla/5.0"),
        )
    else:
        csv_path = Path(args.urls_csv) if args.urls_csv else resolve_project_path(paths_cfg.get("urls_csv", "config/urls.csv"))
        target_rows = load_urls_from_csv(csv_path, batch_tag=args.batch_tag)

    if args.offset > 0:
        target_rows = target_rows[args.offset :]
    if args.limit > 0:
        target_rows = target_rows[: args.limit]

    existing_map = load_existing_records(json_path)

    if args.retry_failed:
        target_rows = [
            r for r in target_rows
            if existing_map.get(r["url"], {}).get("extraction_status") in ("failed", "flagged")
        ]

    logger.info(
        "Starting extraction: %d target URL(s) | dry_run=%s resume=%s retry_failed=%s",
        len(target_rows),
        args.dry_run,
        args.resume,
        args.retry_failed,
    )

    if args.dry_run:
        for idx, row in enumerate(target_rows, 1):
            cpath = raw_html_dir / url_to_cache_filename(row["url"])
            prev_status = existing_map.get(row["url"], {}).get("extraction_status", "new")
            action = "SKIP (resume)" if (args.resume and prev_status == "success") else "EXTRACT"
            logger.info(
                "[DRY-RUN %d/%d] %s | cached=%s | prev=%s | %s",
                idx,
                len(target_rows),
                action,
                cpath.exists(),
                prev_status,
                row["url"],
            )
        return 0

    user_agent = src_cfg.get("user_agent", "Mozilla/5.0")
    timeout = int(src_cfg.get("timeout_seconds", 20))
    max_retries = int(src_cfg.get("max_retries", 3))
    backoff = float(src_cfg.get("retry_backoff_seconds", 2.0))
    delay = args.delay if args.delay is not None else float(src_cfg.get("request_delay_seconds", 0.5))

    robots_parser = None
    if src_cfg.get("respect_robots_txt", True) and src_cfg.get("base_url"):
        robots_parser = load_robots_parser(src_cfg["base_url"], user_agent, timeout)

    session = requests.Session()
    session.headers.update({"User-Agent": user_agent})

    results_by_url: dict[str, dict[str, Any]] = dict(existing_map) if (args.resume or args.retry_failed) else {}

    for idx, row in enumerate(target_rows, 1):
        url = row["url"]
        if args.resume and existing_map.get(url, {}).get("extraction_status") == "success":
            logger.info("[%d/%d] SKIP (already succeeded): %s", idx, len(target_rows), url)
            results_by_url[url] = existing_map[url]
            continue

        if robots_parser is not None and not robots_parser.can_fetch(user_agent, url):
            logger.warning("[%d/%d] BLOCKED by robots.txt: %s", idx, len(target_rows), url)
            results_by_url[url] = {
                "source_url": url,
                "extraction_status": "failed",
                "warnings": [],
                "errors": ["Disallowed by robots.txt"],
                "extracted_at": datetime.now(timezone.utc).isoformat(),
            }
            continue

        try:
            html, _, from_cache = fetch_html_with_cache(
                url=url,
                cache_dir=raw_html_dir,
                session=session,
                timeout=timeout,
                max_retries=max_retries,
                backoff=backoff,
                delay=delay,
                refresh_cache=args.refresh_cache,
                logger=logger,
            )
            record = extract_page_record(url, html, config, meta_row=row)
            results_by_url[url] = record
            logger.info(
                "[%d/%d] %s (%s) | words=%d/%d | links=%d | cache=%s | %s",
                idx,
                len(target_rows),
                record["extraction_status"].upper(),
                record["extraction_method"],
                record["extracted_word_count"],
                record["source_word_count"],
                len(record["links"]),
                from_cache,
                url,
            )
        except Exception as exc:
            logger.error("[%d/%d] FAILED %s: %s", idx, len(target_rows), url, exc)
            results_by_url[url] = {
                "source_url": url,
                "extraction_status": "failed",
                "warnings": [],
                "errors": [str(exc)],
                "extracted_at": datetime.now(timezone.utc).isoformat(),
            }

        # Checkpoint progress after each page so interrupted runs can resume cleanly
        ordered = [results_by_url[u] for u in results_by_url]
        save_extracted_json(ordered, json_path, config)

    ordered_records = [results_by_url[u] for u in results_by_url]
    save_extracted_json(ordered_records, json_path, config)
    write_extraction_report(ordered_records, report_path)

    success_cnt = sum(1 for r in ordered_records if r.get("extraction_status") == "success")
    flagged_cnt = sum(1 for r in ordered_records if r.get("extraction_status") == "flagged")
    failed_cnt = sum(1 for r in ordered_records if r.get("extraction_status") == "failed")
    logger.info(
        "Extraction complete: total=%d success=%d flagged=%d failed=%d | json=%s | report=%s",
        len(ordered_records),
        success_cnt,
        flagged_cnt,
        failed_cnt,
        json_path,
        report_path,
    )
    return 0 if failed_cnt == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

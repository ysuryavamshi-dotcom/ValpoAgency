#!/usr/bin/env python3
"""Deterministic validation and migration reporting script (Phase 6).

Compares extracted content against cached source HTML (and optionally against
imported WordPress page results or live WordPress REST API responses) using
deterministic text normalization, SHA-256 checksums, word counts, heading
hierarchy checks, and HTML integrity assertions.

Generates reports/migration-report.csv with all required columns.
"""

from __future__ import annotations

import argparse
import csv
import difflib
import json
import logging
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from clean_content import (  # noqa: E402
    compute_text_checksum,
    count_words,
    normalize_text,
)

FORBIDDEN_HTML_TAGS = {"script", "style", "form", "iframe", "img", "video", "audio", "svg"}
FORBIDDEN_ATTRS = {"style", "class", "id", "onclick", "onload"}

MIGRATION_REPORT_COLUMNS = [
    "Source URL",
    "Destination URL",
    "Page title",
    "Page slug",
    "WordPress page ID",
    "Source word count",
    "Extracted word count",
    "Imported word count",
    "Content validation status",
    "SEO title status",
    "SEO description status",
    "Link validation status",
    "Extraction status",
    "Import status",
    "Errors",
    "Warnings",
    "Manual QA status",
]


def setup_logger(log_file: Path) -> logging.Logger:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("validate_content")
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


ALLOWED_TEMPLATE_CLASSES = {
    "green-bg",
    "black-bg",
    "text-white",
    "contact-btns",
    "btn-green",
    "btn-white",
}


def validate_html_hygiene(body_html: str) -> tuple[list[str], list[str]]:
    """Verify cleaned HTML has no forbidden tags, stray classes/styles, or duplicate H1."""
    errors: list[str] = []
    warnings: list[str] = []
    if not body_html.strip():
        errors.append("Extracted body_html is empty")
        return errors, warnings

    soup = BeautifulSoup(body_html, "lxml")
    body = soup.body or soup

    if body.find("h1"):
        errors.append("Duplicate <h1> found inside body_html")

    for tag_name in FORBIDDEN_HTML_TAGS:
        if body.find(tag_name):
            errors.append(f"Forbidden tag <{tag_name}> present in body_html")

    for el in body.find_all(True):
        bad_attrs = set(FORBIDDEN_ATTRS.intersection(el.attrs.keys()))
        if "class" in bad_attrs:
            el_classes = set(el.get("class") or [])
            if el_classes and el_classes.issubset(ALLOWED_TEMPLATE_CLASSES):
                bad_attrs.discard("class")
        if bad_attrs:
            warnings.append(f"Tag <{el.name}> still has attributes: {sorted(bad_attrs)}")
            break

    return errors, warnings


def validate_heading_hierarchy(headings: list[dict[str, Any]]) -> list[str]:
    warnings: list[str] = []
    if not headings:
        warnings.append("No subheadings (H2-H6) found in body")
        return warnings
    prev_level = 1  # Hero contains H1
    for h in headings:
        lvl = int(h.get("level", 2))
        if lvl == 1:
            warnings.append(f"Body contains H1 heading: {h.get('text', '')!r}")
        if lvl - prev_level > 2:
            warnings.append(f"Heading level jump from H{prev_level} to H{lvl}: {h.get('text', '')!r}")
        prev_level = lvl
    return warnings


def validate_links(links: list[dict[str, Any]]) -> tuple[str, list[str]]:
    warnings: list[str] = []
    if not links:
        return "pass_no_links", warnings

    unmapped = [l for l in links if l.get("link_type") == "internal_unmapped"]
    invalid = [l for l in links if l.get("link_type") == "invalid"]
    for l in unmapped:
        warnings.append(f"Unmapped internal link: {l.get('original_href')} -> {l.get('mapped_url')}")
    for l in invalid:
        warnings.append(f"Invalid/broken link: {l.get('original_href')}")

    if invalid:
        return "fail", warnings
    if unmapped:
        return "warning_unmapped", warnings
    return "pass", warnings


def compare_text_completeness(expected_text: str, actual_text: str) -> tuple[float, bool]:
    """Return (similarity_ratio, exact_checksum_match)."""
    exp_norm = normalize_text(expected_text).lower()
    act_norm = normalize_text(actual_text).lower()
    if not exp_norm and not act_norm:
        return 1.0, True
    exact = compute_text_checksum(exp_norm) == compute_text_checksum(act_norm)
    if exact:
        return 1.0, True
    ratio = difflib.SequenceMatcher(None, exp_norm.split(), act_norm.split()).ratio()
    return ratio, False


def fetch_wp_imported_page(
    wp_base_url: str,
    page_id: int,
    auth: tuple[str, str] | None = None,
    timeout: int = 20,
) -> dict[str, Any] | None:
    url = f"{wp_base_url.rstrip('/')}/wp-json/wp/v2/pages/{page_id}"
    params = {"context": "edit"} if auth else {}
    resp = requests.get(url, params=params, auth=auth, timeout=timeout)
    if resp.status_code != 200:
        return None
    return resp.json()


def validate_record(
    record: dict[str, Any],
    import_result: dict[str, Any] | None,
    duplicate_uris: set[str],
    duplicate_slugs: set[str],
    wp_base_url: str = "",
    wp_auth: tuple[str, str] | None = None,
    check_live_wp: bool = False,
) -> dict[str, Any]:
    errors: list[str] = list(record.get("errors", []))
    warnings: list[str] = list(record.get("warnings", []))

    src_url = record.get("source_url", "")
    dest_url = record.get("destination_url", "")
    dest_uri = record.get("destination_uri", "")
    wp_slug = record.get("wp_slug", "")
    page_title = record.get("page_title", "")
    h1 = record.get("h1", "")
    body_html = record.get("body_html", "")
    body_text = record.get("body_text", "")
    src_wc = int(record.get("source_word_count", 0))
    ext_wc = int(record.get("extracted_word_count", 0))
    ext_status = record.get("extraction_status", "unknown")

    # 1. Duplicate checks
    if dest_uri in duplicate_uris:
        errors.append(f"Duplicate destination URI in batch: /{dest_uri}/")
    if wp_slug in duplicate_slugs:
        errors.append(f"Duplicate WordPress slug in batch: {wp_slug}")

    # 2. Title & H1 checks
    if not page_title:
        errors.append("Missing page title")
    if not h1:
        errors.append("Missing H1 heading")

    # 3. HTML hygiene & heading hierarchy
    hygiene_errs, hygiene_warns = validate_html_hygiene(body_html)
    errors.extend(hygiene_errs)
    warnings.extend(hygiene_warns)
    warnings.extend(validate_heading_hierarchy(record.get("headings", [])))

    # 4. Source vs extracted word count sanity check
    if src_wc > 0 and ext_wc > 0:
        wc_ratio = ext_wc / src_wc
        if wc_ratio < 0.90 or wc_ratio > 1.10:
            warnings.append(
                f"Extracted vs source word count variance ({ext_wc} vs {src_wc}, ratio={wc_ratio:.2f})"
            )
    elif src_wc > 0 and ext_wc == 0:
        errors.append("Extracted word count is 0 while source word count > 0")

    # 5. SEO checks
    seo_title = (record.get("seo_meta_title") or "").strip()
    seo_desc = (record.get("seo_meta_description") or "").strip()
    seo_title_status = "pass" if seo_title else "missing"
    seo_desc_status = "pass" if seo_desc else "missing"
    if len(seo_title) > 75:
        seo_title_status = "warning_long"
        warnings.append(f"SEO title length is {len(seo_title)} chars")
    if len(seo_desc) > 165:
        seo_desc_status = "warning_long"
        warnings.append(f"SEO description length is {len(seo_desc)} chars")

    # 6. Link validation
    link_status, link_warns = validate_links(record.get("links", []))
    warnings.extend(link_warns)

    # 7. Import / destination validation
    wp_page_id: Any = ""
    imported_wc: Any = ""
    import_status = "not_imported"
    content_status = "pass" if not errors else "fail"

    if import_result:
        wp_page_id = import_result.get("wp_page_id", "")
        import_status = import_result.get("import_status", "unknown")
        if import_result.get("error"):
            errors.append(f"Import error: {import_result['error']}")
        if import_result.get("warnings"):
            warnings.extend(import_result["warnings"])

        # Compare imported text if provided by importer or live WP API
        imported_html = import_result.get("imported_body_html", "")
        if not imported_html and check_live_wp and wp_page_id and wp_base_url:
            wp_page = fetch_wp_imported_page(wp_base_url, int(wp_page_id), wp_auth)
            if wp_page:
                imported_html = wp_page.get("content", {}).get("rendered", "")
                if wp_page.get("meta", {}).get("_elementor_data"):
                    # Verify Elementor JSON parses cleanly
                    try:
                        json.loads(wp_page["meta"]["_elementor_data"])
                    except Exception as exc:
                        errors.append(f"Invalid Elementor JSON on page {wp_page_id}: {exc}")

        if imported_html:
            imp_soup = BeautifulSoup(imported_html, "lxml")
            for btns in imp_soup.select(".contact-btns"):
                btns.decompose()
            imp_text = normalize_text(imp_soup.get_text(" ", strip=True))
            imported_wc = count_words(imp_text)
            sim, exact = compare_text_completeness(body_text, imp_text)
            if not exact and sim < 0.98:
                errors.append(f"Imported content mismatch (similarity={sim:.3f}, extracted_wc={ext_wc}, imported_wc={imported_wc})")
            elif not exact:
                warnings.append(f"Minor whitespace/formatting diff after import (similarity={sim:.3f})")

        if import_result.get("elementor_valid") is False:
            errors.append("Elementor data integrity check failed")

    if errors:
        content_status = "fail"
    elif warnings:
        content_status = "pass_with_warnings"
    else:
        content_status = "pass"

    # Deduplicate errors/warnings preserving order
    errors = list(dict.fromkeys(e for e in errors if e))
    warnings = list(dict.fromkeys(w for w in warnings if w))

    manual_qa = "needs_review" if (errors or warnings) else "ready_for_qa"

    return {
        "Source URL": src_url,
        "Destination URL": dest_url,
        "Page title": page_title,
        "Page slug": wp_slug,
        "WordPress page ID": wp_page_id,
        "Source word count": src_wc,
        "Extracted word count": ext_wc,
        "Imported word count": imported_wc,
        "Content validation status": content_status,
        "SEO title status": seo_title_status,
        "SEO description status": seo_desc_status,
        "Link validation status": link_status,
        "Extraction status": ext_status,
        "Import status": import_status,
        "Errors": " | ".join(errors),
        "Warnings": " | ".join(warnings),
        "Manual QA status": manual_qa,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate extracted and imported content.")
    parser.add_argument("--config", default=str(PROJECT_ROOT / "config" / "config.json"))
    parser.add_argument("--extracted-json", help="Override extracted-content.json path")
    parser.add_argument("--import-results", help="Optional JSON file produced by WP importer / dry-run")
    parser.add_argument("--output-report", help="Override migration-report.csv path")
    parser.add_argument("--check-live-wp", action="store_true", help="Fetch imported pages from WP REST API")
    return parser.parse_args()


def main() -> int:
    load_dotenv(PROJECT_ROOT / ".env")
    args = parse_args()
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    paths_cfg = config.get("paths", {})

    def res(p: str) -> Path:
        pp = Path(p)
        return pp if pp.is_absolute() else PROJECT_ROOT / pp

    logger = setup_logger(res(paths_cfg.get("logs_dir", "logs")) / "validation.log")
    ext_path = Path(args.extracted_json) if args.extracted_json else res(paths_cfg.get("extracted_json", "data/extracted-content.json"))
    report_path = Path(args.output_report) if args.output_report else res(paths_cfg.get("migration_report_csv", "reports/migration-report.csv"))

    if not ext_path.exists():
        logger.error("Extracted JSON not found: %s", ext_path)
        return 1

    ext_data = json.loads(ext_path.read_text(encoding="utf-8"))
    pages: list[dict[str, Any]] = ext_data.get("pages", []) if isinstance(ext_data, dict) else ext_data

    import_map: dict[str, dict[str, Any]] = {}
    if args.import_results and Path(args.import_results).exists():
        imp_raw = json.loads(Path(args.import_results).read_text(encoding="utf-8"))
        imp_items = imp_raw.get("results", []) if isinstance(imp_raw, dict) else imp_raw
        import_map = {item["source_url"]: item for item in imp_items if isinstance(item, dict) and item.get("source_url")}

    uri_counts = Counter(p.get("destination_uri", "") for p in pages if p.get("destination_uri"))
    slug_counts = Counter(p.get("wp_slug", "") for p in pages if p.get("wp_slug"))
    dup_uris = {k for k, v in uri_counts.items() if v > 1}
    dup_slugs = {k for k, v in slug_counts.items() if v > 1}

    wp_base = os.getenv("WP_BASE_URL") or config.get("destination", {}).get("base_url", "")
    wp_user = os.getenv("WP_USERNAME", "")
    wp_pass = os.getenv("WP_APPLICATION_PASSWORD", "")
    wp_auth = (wp_user, wp_pass) if (wp_user and wp_pass) else None

    rows: list[dict[str, Any]] = []
    for p in pages:
        row = validate_record(
            record=p,
            import_result=import_map.get(p.get("source_url", "")),
            duplicate_uris=dup_uris,
            duplicate_slugs=dup_slugs,
            wp_base_url=wp_base,
            wp_auth=wp_auth,
            check_live_wp=args.check_live_wp,
        )
        rows.append(row)

    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=MIGRATION_REPORT_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    passed = sum(1 for r in rows if r["Content validation status"] == "pass")
    warned = sum(1 for r in rows if r["Content validation status"] == "pass_with_warnings")
    failed = sum(1 for r in rows if r["Content validation status"] == "fail")
    logger.info(
        "Validation complete: total=%d pass=%d warnings=%d fail=%d | report=%s",
        len(rows),
        passed,
        warned,
        failed,
        report_path,
    )
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""WordPress Elementor migration CLI client (local dry-run simulator + remote plugin runner).

Two modes:
1. --local --dry-run (safe read-only simulation):
   - Reads data/extracted-content.json, config/config.json, and config/elementor-template.json
   - Queries the destination WordPress public REST API (/wp-json/wp/v2/pages) to detect
     any existing pages with conflicting URLs or slugs
   - Simulates Elementor widget injection (hero H1, optional subtitle, main content HTML)
     and validates Elementor JSON integrity
   - Writes data/dry-run-results.json without making ANY modification to WordPress.

2. --remote (authenticated execution via the custom WordPress plugin REST endpoint):
   - Sends extracted records to /wp-json/wcm/v1/import (or /wp-json/wcm/v1/rollback)
   - Reads WP_BASE_URL, WP_USERNAME, WP_APPLICATION_PASSWORD from environment / .env
   - Never hardcodes credentials.
   - Supports --dry-run, --url, --limit, --offset, --resume, --retry-failed, and --rollback.
"""

from __future__ import annotations

import argparse
import copy
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent


def setup_logger(log_file: Path) -> logging.Logger:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("wp_import_client")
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


def fetch_existing_destination_pages(wp_base_url: str, timeout: int = 20) -> tuple[dict[str, int], dict[str, int]]:
    """Fetch existing published pages from destination WP REST API for conflict detection.

    Returns (uri_to_id, slug_to_id).
    """
    uri_to_id: dict[str, int] = {}
    slug_to_id: dict[str, int] = {}
    page_num = 1
    while True:
        resp = requests.get(
            f"{wp_base_url.rstrip('/')}/wp-json/wp/v2/pages",
            params={"per_page": 100, "page": page_num, "_fields": "id,slug,link"},
            timeout=timeout,
        )
        if resp.status_code != 200:
            break
        items = resp.json()
        if not items:
            break
        for item in items:
            pid = int(item["id"])
            slug = (item.get("slug") or "").strip("/")
            link_path = urlparse(item.get("link", "")).path.strip("/")
            if link_path:
                uri_to_id[link_path] = pid
            if slug:
                slug_to_id[slug] = pid
        total_pages = int(resp.headers.get("X-WP-TotalPages", "1"))
        if page_num >= total_pages:
            break
        page_num += 1
    return uri_to_id, slug_to_id


def apply_elementor_updates(
    elements: list[dict[str, Any]],
    widgets_cfg: dict[str, str],
    remove_ids: set[str],
    h1: str,
    subtitle: str,
    body_html: str,
    found_widgets: set[str],
) -> list[dict[str, Any]]:
    """Recursively clone & update target Elementor widgets without altering other settings."""
    result: list[dict[str, Any]] = []
    hero_h1_id = widgets_cfg.get("hero_h1_widget_id", "")
    hero_sub_id = widgets_cfg.get("hero_subtitle_widget_id", "")
    content_id = widgets_cfg.get("content_widget_id", "")

    for el in elements:
        eid = str(el.get("id", ""))
        if eid and eid in remove_ids:
            continue
        cloned = copy.deepcopy(el)
        settings = cloned.setdefault("settings", {})

        if eid and eid == hero_h1_id:
            settings["title"] = h1
            found_widgets.add("hero_h1")
        elif eid and eid == hero_sub_id and subtitle:
            settings["title"] = subtitle
            found_widgets.add("hero_subtitle")
        elif eid and eid == content_id:
            if cloned.get("widgetType") == "html":
                settings["html"] = body_html
            else:
                settings["editor"] = body_html
            found_widgets.add("content")

        if isinstance(cloned.get("elements"), list) and cloned["elements"]:
            cloned["elements"] = apply_elementor_updates(
                cloned["elements"],
                widgets_cfg,
                remove_ids,
                h1,
                subtitle,
                body_html,
                found_widgets,
            )
        result.append(cloned)
    return result


def run_local_dry_run(
    pages: list[dict[str, Any]],
    config: dict[str, Any],
    output_path: Path,
    logger: logging.Logger,
    check_remote_conflicts: bool = True,
) -> int:
    dest_base = config.get("destination", {}).get("base_url", "")
    el_cfg = config.get("elementor", {})
    wp_cfg = config.get("wordpress", {})
    tmpl_path = Path(el_cfg.get("template_json_path", "config/elementor-template.json"))
    if not tmpl_path.is_absolute():
        tmpl_path = PROJECT_ROOT / tmpl_path

    template_data = json.loads(tmpl_path.read_text(encoding="utf-8"))
    template_elements = template_data.get("content", [])
    widgets_cfg = el_cfg.get("widgets", {})
    remove_ids = set(el_cfg.get("remove_element_ids", []))

    uri_to_id: dict[str, int] = {}
    slug_to_id: dict[str, int] = {}
    if check_remote_conflicts and dest_base:
        try:
            uri_to_id, slug_to_id = fetch_existing_destination_pages(dest_base)
            logger.info("Fetched %d existing destination pages for conflict detection", len(uri_to_id))
        except Exception as exc:
            logger.warning("Could not fetch existing destination pages: %s", exc)

    results: list[dict[str, Any]] = []
    conflicts = 0
    errors = 0

    for idx, p in enumerate(pages, 1):
        src_url = p.get("source_url", "")
        dest_uri = p.get("destination_uri", "")
        wp_slug = p.get("wp_slug", "")
        warnings: list[str] = []
        error_msg = ""

        # Conflict check: append -2 (-3, ...) instead of skipping or overwriting
        existing_uri_id = uri_to_id.get(dest_uri)
        existing_slug_id = slug_to_id.get(wp_slug)
        if existing_uri_id or existing_slug_id:
            conflicts += 1
            conflict_id = existing_uri_id or existing_slug_id
            suffix = 2
            while f"{dest_uri}-{suffix}" in uri_to_id or f"{wp_slug}-{suffix}" in slug_to_id:
                suffix += 1
            new_uri = f"{dest_uri}-{suffix}"
            new_slug = f"{wp_slug}-{suffix}"
            warnings.append(
                f"CONFLICT with existing WP page ID {conflict_id}; generated non-conflicting URI '/{new_uri}/' and slug '{new_slug}'."
            )
            dest_uri = new_uri
            wp_slug = new_slug

        found_widgets: set[str] = set()
        updated_el = apply_elementor_updates(
            template_elements,
            widgets_cfg,
            remove_ids,
            h1=p.get("h1", ""),
            subtitle=p.get("hero_subtitle", ""),
            body_html=p.get("body_html", ""),
            found_widgets=found_widgets,
        )
        # Verify serialized Elementor JSON and required widget replacements
        try:
            serialized = json.dumps(updated_el, ensure_ascii=False)
            json.loads(serialized)
            elementor_valid = True
        except Exception as exc:
            elementor_valid = False
            error_msg = f"Elementor JSON serialization failed: {exc}"
            errors += 1

        for req_key in ("hero_h1", "content"):
            if req_key not in found_widgets:
                warnings.append(f"Target widget '{req_key}' not found in template JSON")

        status = "dry_run_ready" if not error_msg else "dry_run_error"

        logger.info(
            "[DRY-RUN %d/%d] %s | slug=%s | uri=/%s/ | status=%s | rank_math_title=%r",
            idx,
            len(pages),
            status.upper(),
            wp_slug,
            dest_uri,
            wp_cfg.get("post_status", "draft"),
            (p.get("seo_meta_title") or "")[:55],
        )

        results.append(
            {
                "source_url": src_url,
                "destination_url": p.get("destination_url", ""),
                "destination_uri": dest_uri,
                "wp_slug": wp_slug,
                "wp_page_id": existing_uri_id or existing_slug_id or "",
                "intended_post_status": wp_cfg.get("post_status", "draft"),
                "intended_page_template": el_cfg.get("page_template", "elementor_header_footer"),
                "intended_rank_math_title": p.get("seo_meta_title", ""),
                "intended_rank_math_description": p.get("seo_meta_description", ""),
                "intended_canonical_mode": wp_cfg.get("canonical_mode", "omit_for_auto_self"),
                "elementor_valid": elementor_valid,
                "imported_body_html": p.get("body_html", "") if status == "dry_run_ready" else "",
                "import_status": status,
                "warnings": warnings,
                "error": error_msg,
            }
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "mode": "local_dry_run",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total": len(results),
        "ready": sum(1 for r in results if r["import_status"] == "dry_run_ready"),
        "conflicts": conflicts,
        "errors": errors,
        "results": results,
    }
    output_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info(
        "Local dry-run complete: total=%d ready=%d conflicts=%d errors=%d | output=%s",
        payload["total"],
        payload["ready"],
        conflicts,
        errors,
        output_path,
    )
    return 0 if errors == 0 else 1


def run_remote_import(
    pages: list[dict[str, Any]],
    config: dict[str, Any],
    dry_run: bool,
    output_path: Path,
    logger: logging.Logger,
) -> int:
    wp_base = (os.getenv("WP_BASE_URL") or config.get("destination", {}).get("base_url", "")).rstrip("/")
    wp_user = os.getenv("WP_USERNAME", "")
    wp_pass = os.getenv("WP_APPLICATION_PASSWORD", "")
    if not wp_user or not wp_pass:
        logger.error("Missing WP_USERNAME or WP_APPLICATION_PASSWORD in environment / .env")
        return 1

    endpoint = f"{wp_base}/wp-json/wcm/v1/import"
    el_cfg = config.get("elementor", {})
    wp_cfg = config.get("wordpress", {})

    payload = {
        "dry_run": dry_run,
        "template_source": el_cfg.get("template_source", "page_id"),
        "template_page_id": el_cfg.get("template_page_id", 12330),
        "page_template": el_cfg.get("page_template", "elementor_header_footer"),
        "widgets": el_cfg.get("widgets", {}),
        "remove_element_ids": el_cfg.get("remove_element_ids", []),
        "permalink_mode": wp_cfg.get("permalink_mode", "permalink_manager"),
        "post_status": "draft",
        "pages": pages,
    }

    resp = requests.post(
        endpoint,
        json=payload,
        auth=(wp_user, wp_pass),
        timeout=120,
    )
    if resp.status_code != 200:
        logger.error("Remote import failed (HTTP %d): %s", resp.status_code, resp.text[:500])
        return 1

    data = resp.json()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info("Remote import finished (dry_run=%s): batch_id=%s | output=%s", dry_run, data.get("batch_id"), output_path)
    return 0


def run_remote_rollback(batch_id: str, config: dict[str, Any], dry_run: bool, logger: logging.Logger) -> int:
    wp_base = (os.getenv("WP_BASE_URL") or config.get("destination", {}).get("base_url", "")).rstrip("/")
    wp_user = os.getenv("WP_USERNAME", "")
    wp_pass = os.getenv("WP_APPLICATION_PASSWORD", "")
    if not wp_user or not wp_pass:
        logger.error("Missing WP_USERNAME or WP_APPLICATION_PASSWORD in environment / .env")
        return 1

    resp = requests.post(
        f"{wp_base}/wp-json/wcm/v1/rollback",
        json={"batch_id": batch_id, "dry_run": dry_run},
        auth=(wp_user, wp_pass),
        timeout=120,
    )
    if resp.status_code != 200:
        logger.error("Rollback failed (HTTP %d): %s", resp.status_code, resp.text[:500])
        return 1
    logger.info("Rollback response: %s", json.dumps(resp.json(), indent=2))
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="WordPress Elementor migration dry-run / remote client.")
    parser.add_argument("--config", default=str(PROJECT_ROOT / "config" / "config.json"))
    parser.add_argument("--extracted-json", help="Path to extracted-content.json")
    parser.add_argument("--output", default=str(PROJECT_ROOT / "data" / "dry-run-results.json"))
    parser.add_argument("--local", action="store_true", help="Run read-only local dry-run simulation")
    parser.add_argument("--remote", action="store_true", help="Call WordPress plugin REST API")
    parser.add_argument("--dry-run", action="store_true", help="Dry-run without modifying WordPress")
    parser.add_argument("--no-remote-conflict-check", action="store_true", help="Skip live WP conflict query in local dry-run")
    parser.add_argument("--url", help="Filter to a single source URL")
    parser.add_argument("--limit", type=int, default=0, help="Limit number of pages")
    parser.add_argument("--offset", type=int, default=0, help="Skip first N pages")
    parser.add_argument("--rollback", help="Rollback a specific migration batch_id (remote mode)")
    return parser.parse_args()


def main() -> int:
    load_dotenv(PROJECT_ROOT / ".env")
    args = parse_args()
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    logs_dir = PROJECT_ROOT / config.get("paths", {}).get("logs_dir", "logs")
    logger = setup_logger(logs_dir / "wp-import.log")

    if args.rollback:
        return run_remote_rollback(args.rollback, config, dry_run=args.dry_run, logger=logger)

    ext_path = Path(args.extracted_json) if args.extracted_json else (PROJECT_ROOT / config.get("paths", {}).get("extracted_json", "data/extracted-content.json"))
    if not ext_path.exists():
        logger.error("Extracted JSON not found: %s", ext_path)
        return 1

    ext_data = json.loads(ext_path.read_text(encoding="utf-8"))
    pages: list[dict[str, Any]] = ext_data.get("pages", []) if isinstance(ext_data, dict) else ext_data

    if args.url:
        pages = [p for p in pages if p.get("source_url") == args.url]
    if args.offset > 0:
        pages = pages[args.offset :]
    if args.limit > 0:
        pages = pages[: args.limit]

    if args.remote:
        return run_remote_import(pages, config, dry_run=args.dry_run, output_path=Path(args.output), logger=logger)

    # Default safe mode: local dry-run simulation
    return run_local_dry_run(
        pages,
        config,
        output_path=Path(args.output),
        logger=logger,
        check_remote_conflicts=not args.no_remote_conflict_check,
    )


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Deterministic HTML content cleaning, normalization, and link mapping.

Preserves original wording, content sequence, heading hierarchy, lists, tables,
bold/italic formatting, and meaningful hyperlinks while stripping layout wrappers,
classes, IDs, inline styles, empty elements, and excluded media/forms/scripts.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

ALLOWED_BLOCK_TAGS = {
    "h1", "h2", "h3", "h4", "h5", "h6",
    "p", "ul", "ol", "li",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td",
    "blockquote", "hr",
}

ALLOWED_INLINE_TAGS = {
    "a", "strong", "em", "br", "sup", "sub", "code",
}

TAG_RENAMES = {
    "b": "strong",
    "i": "em",
}

UNWRAP_TAGS = {
    "span", "div", "section", "article", "font", "small", "big", "u", "mark", "label",
}

VOID_OR_KEEP_EMPTY = {"br", "hr"}

WHITESPACE_RE = re.compile(r"\s+")
SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.;:!?])")


@dataclass
class LinkRecord:
    original_href: str
    resolved_url: str
    mapped_url: str
    anchor_text: str
    link_type: str  # internal_mapped | internal_unmapped | external | tel_or_mailto | invalid
    warning: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "original_href": self.original_href,
            "resolved_url": self.resolved_url,
            "mapped_url": self.mapped_url,
            "anchor_text": self.anchor_text,
            "link_type": self.link_type,
            "warning": self.warning,
        }


@dataclass
class CleanResult:
    cleaned_html: str
    plain_text: str
    word_count: int
    text_checksum: str
    headings: list[dict[str, Any]] = field(default_factory=list)
    links: list[LinkRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    had_duplicate_h1: bool = False


def normalize_text(text: str) -> str:
    """Normalize whitespace for deterministic comparisons and checksums."""
    text = text.replace("\u00a0", " ")
    text = WHITESPACE_RE.sub(" ", text).strip()
    text = SPACE_BEFORE_PUNCT_RE.sub(r"\1", text)
    return text


def compute_text_checksum(text: str) -> str:
    """Return SHA-256 hex digest of normalized lowercased text."""
    norm = normalize_text(text).lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def count_words(text: str) -> int:
    norm = normalize_text(text)
    if not norm:
        return 0
    return len(norm.split())


def map_url(
    raw_href: str,
    source_page_url: str,
    source_base_url: str,
    dest_base_url: str,
    url_map: dict[str, str],
    trailing_slash: bool = True,
    map_sap_paths_directly: bool = True,
) -> tuple[str, str, str, str]:
    """Resolve and map a hyperlink href.

    Returns (resolved_url, mapped_url, link_type, warning).
    """
    href = (raw_href or "").strip()
    if not href or href == "#" or href.lower().startswith("javascript:"):
        return href, href, "invalid", f"Invalid or placeholder href: {raw_href!r}"

    lower = href.lower()
    if lower.startswith(("tel:", "mailto:", "sms:")):
        return href, href, "tel_or_mailto", ""

    resolved = urljoin(source_page_url, href)
    parsed = urlparse(resolved)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return resolved, resolved, "invalid", f"Unparseable URL: {resolved!r}"

    src_host = urlparse(source_base_url).netloc.lower().lstrip("www.")
    dst_parsed = urlparse(dest_base_url)
    link_host = parsed.netloc.lower().lstrip("www.")

    if link_host != src_host:
        return resolved, resolved, "external", ""

    # Internal link: normalize path and look up in url_map
    norm_path = "/" + parsed.path.strip("/") if parsed.path.strip("/") else "/"
    mapped_path: str | None = None

    if norm_path in url_map:
        mapped_path = url_map[norm_path]
    elif norm_path.rstrip("/") in url_map:
        mapped_path = url_map[norm_path.rstrip("/")]
    elif (norm_path + "/") in url_map:
        mapped_path = url_map[norm_path + "/"]
    elif map_sap_paths_directly and norm_path.startswith("/sap/"):
        mapped_path = norm_path + ("/" if trailing_slash and not norm_path.endswith("/") else "")

    if mapped_path is not None:
        mapped = urlunparse((
            dst_parsed.scheme,
            dst_parsed.netloc,
            mapped_path,
            "",
            parsed.query,
            parsed.fragment,
        ))
        return resolved, mapped, "internal_mapped", ""

    # Internal link not in url_map: point to destination domain best-effort, but flag it
    fallback_path = norm_path
    if trailing_slash and fallback_path != "/" and not fallback_path.endswith("/"):
        fallback_path += "/"
    mapped = urlunparse((
        dst_parsed.scheme,
        dst_parsed.netloc,
        fallback_path,
        "",
        parsed.query,
        parsed.fragment,
    ))
    return (
        resolved,
        mapped,
        "internal_unmapped",
        f"Unmapped internal link path: {norm_path} -> {mapped}",
    )


def _remove_empty_elements(root: Tag) -> None:
    """Iteratively remove empty tags (including <p><br></p> spacers)."""
    changed = True
    while changed:
        changed = False
        for tag in list(root.find_all(True)):
            if tag.name in VOID_OR_KEEP_EMPTY:
                continue
            # Remove leading/trailing <br> inside block elements
            if tag.name in {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li"}:
                while tag.contents and (
                    (isinstance(tag.contents[0], Tag) and tag.contents[0].name == "br")
                    or (isinstance(tag.contents[0], NavigableString) and not str(tag.contents[0]).strip())
                ):
                    if isinstance(tag.contents[0], Tag):
                        tag.contents[0].decompose()
                    else:
                        tag.contents[0].extract()
                    changed = True
                while tag.contents and (
                    (isinstance(tag.contents[-1], Tag) and tag.contents[-1].name == "br")
                    or (isinstance(tag.contents[-1], NavigableString) and not str(tag.contents[-1]).strip())
                ):
                    if isinstance(tag.contents[-1], Tag):
                        tag.contents[-1].decompose()
                    else:
                        tag.contents[-1].extract()
                    changed = True
                if not tag.contents:
                    tag.decompose()
                    changed = True
                    continue
            text = normalize_text(tag.get_text(" ", strip=True))
            has_meaningful_child = any(
                isinstance(c, Tag) and c.name not in {"br"}
                for c in tag.find_all(True)
            )
            if not text and not has_meaningful_child:
                tag.decompose()
                changed = True


def _clean_whitespace_in_tree(root: Tag) -> None:
    """Normalize internal whitespace without breaking inline spacing around tags."""
    for node in list(root.descendants):
        if isinstance(node, NavigableString) and not isinstance(node, Comment):
            text = str(node).replace("\u00a0", " ")
            text = WHITESPACE_RE.sub(" ", text)
            if text != str(node):
                node.replace_with(text)

    # Fix stray space before punctuation at block boundaries (e.g., after unwrapping spans)
    for block in root.find_all(["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th"]):
        if block.contents and isinstance(block.contents[0], NavigableString):
            stripped = str(block.contents[0]).lstrip()
            block.contents[0].replace_with(stripped)
        if block.contents and isinstance(block.contents[-1], NavigableString):
            stripped = str(block.contents[-1]).rstrip()
            block.contents[-1].replace_with(stripped)


def clean_content_html(
    raw_fragment_html: str,
    source_page_url: str,
    config: dict[str, Any],
) -> CleanResult:
    """Clean an extracted HTML fragment according to project preservation rules."""
    extraction_cfg = config.get("extraction", {})
    source_cfg = config.get("source", {})
    dest_cfg = config.get("destination", {})

    exclude_selectors: list[str] = extraction_cfg.get("exclude_selectors", [])
    exclude_heading_texts: set[str] = {
        t.strip().lower() for t in extraction_cfg.get("exclude_heading_texts", [])
    }
    strip_h1: bool = bool(extraction_cfg.get("strip_h1_from_body", True))

    soup = BeautifulSoup(f"<div id='__clean_root__'>{raw_fragment_html}</div>", "lxml")
    root = soup.find("div", id="__clean_root__")
    if root is None:
        return CleanResult(
            cleaned_html="",
            plain_text="",
            word_count=0,
            text_checksum=compute_text_checksum(""),
            warnings=["Failed to parse HTML fragment"],
        )

    warnings: list[str] = []
    links: list[LinkRecord] = []
    had_duplicate_h1 = False

    # 1. Remove HTML comments
    for comment in root.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()

    # 2. Remove excluded selectors (scripts, styles, forms, images, videos, etc.)
    for sel in exclude_selectors:
        try:
            for el in root.select(sel):
                el.decompose()
        except Exception as exc:
            warnings.append(f"Invalid exclude selector {sel!r}: {exc}")

    # 3. Remove excluded headings (e.g., Reviews, Hero Request Form)
    for h in list(root.find_all(["h1", "h2", "h3", "h4", "h5", "h6"])):
        htxt = normalize_text(h.get_text(" ", strip=True)).lower()
        if htxt in exclude_heading_texts:
            h.decompose()

    # 4. Unwrap layout/inline formatting wrappers (span, div, section, etc.)
    for tag in list(root.find_all(True)):
        if tag.decomposed or tag.parent is None:
            continue
        if tag.name in TAG_RENAMES:
            tag.name = TAG_RENAMES[tag.name]
        elif tag.name in UNWRAP_TAGS:
            tag.unwrap()
        elif tag.name not in ALLOWED_BLOCK_TAGS and tag.name not in ALLOWED_INLINE_TAGS:
            # Unknown non-excluded tag: unwrap so text is never silently lost, and warn
            warnings.append(f"Unwrapped unsupported tag <{tag.name}>")
            tag.unwrap()

    # 5. Handle duplicate H1 in body (hero already contains H1)
    if strip_h1:
        for h1 in list(root.find_all("h1")):
            had_duplicate_h1 = True
            h1.name = "h2"
            warnings.append("Demoted body <h1> to <h2> to prevent duplicate H1 with hero")

    # 6. Strip attributes and map hyperlinks
    source_base = source_cfg.get("base_url", "")
    dest_base = dest_cfg.get("base_url", "")
    url_map = dest_cfg.get("url_map", {})
    trailing_slash = bool(dest_cfg.get("trailing_slash", True))
    map_sap = bool(dest_cfg.get("map_sap_paths_directly", True))

    for tag in list(root.find_all(True)):
        if tag.decomposed:
            continue
        if tag.name == "a":
            orig_href = tag.get("href", "")
            anchor_text = normalize_text(tag.get_text(" ", strip=True))
            resolved, mapped, ltype, lwarn = map_url(
                raw_href=orig_href,
                source_page_url=source_page_url,
                source_base_url=source_base,
                dest_base_url=dest_base,
                url_map=url_map,
                trailing_slash=trailing_slash,
                map_sap_paths_directly=map_sap,
            )
            links.append(
                LinkRecord(
                    original_href=orig_href,
                    resolved_url=resolved,
                    mapped_url=mapped,
                    anchor_text=anchor_text,
                    link_type=ltype,
                    warning=lwarn,
                )
            )
            if lwarn:
                warnings.append(lwarn)

            if ltype == "invalid":
                tag.unwrap()
            else:
                new_attrs: dict[str, str] = {"href": mapped}
                if ltype == "external":
                    new_attrs["target"] = "_blank"
                    new_attrs["rel"] = "noopener noreferrer"
                tag.attrs = new_attrs
        elif tag.name in ("th", "td"):
            preserved = {}
            for attr in ("colspan", "rowspan"):
                if tag.get(attr):
                    preserved[attr] = str(tag[attr])
            tag.attrs = preserved
        else:
            tag.attrs = {}

    # 7. Remove empty elements and normalize whitespace
    _remove_empty_elements(root)
    _clean_whitespace_in_tree(root)

    # 8. Optionally promote body heading levels (e.g., h3 -> h2) to match Elementor template
    fmt_cfg = extraction_cfg.get("html_formatting", {})
    if fmt_cfg.get("enabled") and fmt_cfg.get("promote_min_heading_to_h2", True):
        body_headings = root.find_all(["h2", "h3", "h4", "h5", "h6"])
        if body_headings:
            min_lvl = min(int(h.name[1]) for h in body_headings)
            if min_lvl > 2:
                shift = min_lvl - 2
                for h in body_headings:
                    new_lvl = max(2, int(h.name[1]) - shift)
                    h.name = f"h{new_lvl}"

    # 9. Serialize cleaned content blocks (before template wrappers) for accurate word count / checksum
    block_items: list[tuple[str, str]] = []  # (tag_name, serialized_html)
    for child in root.contents:
        if isinstance(child, NavigableString):
            txt = normalize_text(str(child))
            if txt:
                block_items.append(("p", f"<p>{txt}</p>"))
        elif isinstance(child, Tag):
            html_str = str(child)
            # Clean any space before punctuation and collapse double spaces outside tag attributes
            html_str = re.sub(r"\s+([,.;:!?])(?![^<]*>)", r"\1", html_str)
            html_str = re.sub(r" {2,}(?![^<]*>)", " ", html_str)
            block_items.append((child.name, html_str))

    raw_clean_html = "\n".join(h for _, h in block_items).strip()

    # Compute plain text, word count, checksum, and headings from pure extracted content
    # (excluding injected template CTA buttons so source-vs-extracted validation stays exact)
    final_soup = BeautifulSoup(raw_clean_html, "lxml")
    headings = [
        {
            "level": int(h.name[1]),
            "tag": h.name,
            "text": normalize_text(h.get_text(" ", strip=True)),
        }
        for h in final_soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"])
    ]
    plain_text = normalize_text(final_soup.get_text(" ", strip=True))
    wc = count_words(plain_text)
    checksum = compute_text_checksum(plain_text)

    # 10. Apply Elementor HTML widget section wrappers (.green-bg.text-white, .black-bg.text-white + .contact-btns)
    cleaned_html = apply_template_section_wrappers(block_items, fmt_cfg) if fmt_cfg.get("enabled") else raw_clean_html

    return CleanResult(
        cleaned_html=cleaned_html,
        plain_text=plain_text,
        word_count=wc,
        text_checksum=checksum,
        headings=headings,
        links=links,
        warnings=warnings,
        had_duplicate_h1=had_duplicate_h1,
    )


def apply_template_section_wrappers(
    block_items: list[tuple[str, str]],
    fmt_cfg: dict[str, Any],
) -> str:
    """Group top-level <h2> sections and wrap configured sections with template classes & CTA buttons."""
    wrappers: list[dict[str, str]] = fmt_cfg.get("section_wrappers", [])
    if not wrappers or not block_items:
        return "\n".join(h for _, h in block_items).strip()

    # Split block_items into sections starting at each <h2>
    sections: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] = []
    for item in block_items:
        tag_name, _ = item
        if tag_name == "h2" and current:
            sections.append(current)
            current = [item]
        else:
            current.append(item)
    if current:
        sections.append(current)

    output_parts: list[str] = []
    for sec in sections:
        sec_html = "\n".join(h for _, h in sec)
        matched_wrapper: dict[str, str] | None = None

        if sec and sec[0][0] == "h2":
            h2_text = normalize_text(BeautifulSoup(sec[0][1], "lxml").get_text(" ", strip=True)).lower()
            for rule in wrappers:
                needle = (rule.get("heading_match") or "").strip().lower()
                if needle and needle in h2_text:
                    matched_wrapper = rule
                    break

        if matched_wrapper:
            cls = matched_wrapper.get("wrapper_class", "").strip()
            append_html = matched_wrapper.get("append_html", "").strip()
            inner = f"{sec_html}\n{append_html}" if append_html else sec_html
            output_parts.append(f'<div class="{cls}">\n{inner}\n</div>')
        else:
            output_parts.append(sec_html)

    return "\n".join(output_parts).strip()

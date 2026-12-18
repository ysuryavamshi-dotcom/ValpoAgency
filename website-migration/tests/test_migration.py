"""Unit tests for deterministic content cleaning, extraction, validation, and Elementor injection."""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from clean_content import clean_content_html, map_url, normalize_text  # noqa: E402
from extract_content import extract_page_record, sanitize_wp_slug  # noqa: E402
from validate_content import validate_html_hygiene, validate_record  # noqa: E402
from wp_import_client import apply_elementor_updates  # noqa: E402


def _base_config() -> dict:
    return json.loads((PROJECT_ROOT / "config" / "config.json").read_text(encoding="utf-8"))


def test_clean_content_preserves_semantics_and_strips_junk() -> None:
    cfg = _base_config()
    raw = """
    <div class="wrapper" style="color:red">
      <h1>Duplicate H1</h1>
      <h3 class="heading"><span style="display:initial;">Service Overview in <span class="inline-data-binding">Bowie, MD</span></span></h3>
      <p class="body" id="p1">We offer <b>safe</b> and <i>fast</i> <a href="/tree-removal" class="btn">tree removal</a>.</p>
      <p><br/></p>
      <h3></h3>
      <ul class="defaultList"><li><span>Item one</span></li><li><span>Item two</span></li></ul>
      <script>alert(1)</script>
      <form><input type="text"/></form>
      <img src="/pic.jpg" alt="pic"/>
      <p>Visit <a href="https://example.org/guide">external guide</a> or <a href="/unknown-page">mystery</a>.</p>
    </div>
    """
    res = clean_content_html(
        raw,
        "https://www.greenhollyarborists.com/sap/tree-removal/bowie-md",
        cfg,
    )
    assert res.had_duplicate_h1 is True
    assert "<h1>" not in res.cleaned_html
    assert "<h2>Duplicate H1</h2>" in res.cleaned_html
    assert "<h3>Service Overview in Bowie, MD</h3>" in res.cleaned_html
    assert "<strong>safe</strong>" in res.cleaned_html
    assert "<em>fast</em>" in res.cleaned_html
    assert 'href="https://greenhollyarborists.mystagingwebsite.com/tree-removal/"' in res.cleaned_html
    assert 'target="_blank"' in res.cleaned_html
    assert "<script" not in res.cleaned_html
    assert "<form" not in res.cleaned_html
    assert "<img" not in res.cleaned_html
    assert "class=" not in res.cleaned_html
    assert "style=" not in res.cleaned_html
    assert any(l.link_type == "internal_unmapped" for l in res.links)
    errs, warns = validate_html_hygiene(res.cleaned_html)
    assert errs == []
    assert warns == []


def test_map_url_handles_relative_mapped_and_tel() -> None:
    cfg = _base_config()
    dest = cfg["destination"]
    src_base = cfg["source"]["base_url"]
    page_url = f"{src_base}/sap/arborists/bowie-md"

    _, mapped, ltype, warn = map_url("/faqs", page_url, src_base, dest["base_url"], dest["url_map"])
    assert mapped == "https://greenhollyarborists.mystagingwebsite.com/faqs/"
    assert ltype == "internal_mapped"
    assert warn == ""

    _, mapped_tel, ltype_tel, _ = map_url("tel:(443) 294-7871", page_url, src_base, dest["base_url"], dest["url_map"])
    assert mapped_tel == "tel:(443) 294-7871"
    assert ltype_tel == "tel_or_mailto"


def test_sanitize_wp_slug_handles_dotted_locations() -> None:
    assert sanitize_wp_slug("tree-removal-cape-st.-claire-md") == "tree-removal-cape-st-claire-md"


def test_apply_elementor_updates_preserves_other_settings() -> None:
    template = json.loads((PROJECT_ROOT / "config" / "elementor-template.json").read_text(encoding="utf-8"))
    found: set[str] = set()
    updated = apply_elementor_updates(
        template["content"],
        widgets_cfg={
            "hero_h1_widget_id": "c3a2d83",
            "hero_subtitle_widget_id": "2d1b55e",
            "content_widget_id": "5a6436d",
        },
        remove_ids=set(),
        h1="Tree Pruning",
        subtitle="Bowie, MD",
        body_html="<h3>Pruning</h3><p>Exact text.</p>",
        found_widgets=found,
    )
    assert found == {"hero_h1", "hero_subtitle", "content"}
    # Original template must not be mutated
    assert template["content"][0]["elements"][0]["elements"][0]["settings"]["title"] == "{{HERO_H1}}"
    # Updated clone has new values & preserves CTA section untouched
    assert updated[0]["elements"][0]["elements"][0]["settings"]["title"] == "Tree Pruning"
    assert updated[1]["elements"][0]["elements"][0]["settings"]["html"] == "<h3>Pruning</h3><p>Exact text.</p>"
    assert updated[2]["elements"][0]["elements"][0]["settings"]["title"] == "Contact Us"


def test_extract_and_validate_record_roundtrip() -> None:
    cfg = _base_config()
    sample_html = """<!doctype html>
    <html><head>
      <title>Tree Pruning | Bowie, MD | Green Holly Arborists</title>
      <meta name="description" content="Get tree pruning from Green Holly Arborists." />
      <link rel="canonical" href="https://www.greenhollyarborists.com/sap/tree-pruning/bowie-md" />
    </head><body>
      <div id="dm_content">
        <section class="flex-element section"><div class="dmNewParagraph"><h1>Tree Pruning</h1></div><div class="dmNewParagraph"><h2>Bowie, MD</h2></div></section>
        <section class="flex-element section"><form><input/></form></section>
        <section class="flex-element section">
          <div class="dmNewParagraph">
            <h3>Professional Tree Pruning in Bowie, MD</h3>
            <p>Green Holly Arborists provides complete <a href="/general-tree-services">tree pruning</a> services for homeowners and businesses in Bowie, MD.</p>
          </div>
          <div class="dmNewParagraph"><h3>Reviews</h3></div>
        </section>
      </div>
    </body></html>
    """
    rec = extract_page_record(
        "https://www.greenhollyarborists.com/sap/tree-pruning/bowie-md",
        sample_html,
        cfg,
    )
    assert rec["h1"] == "Tree Pruning"
    assert rec["hero_subtitle"] == "Bowie, MD"
    assert "Reviews" not in rec["body_html"]
    row = validate_record(rec, None, set(), set())
    assert row["SEO title status"] == "pass"
    assert row["SEO description status"] == "pass"
    assert row["Link validation status"] == "pass"
    assert normalize_text(rec["body_text"]).startswith("Professional Tree Pruning in Bowie, MD")


def test_template_section_wrappers_green_black_and_contact_btns() -> None:
    cfg = _base_config()
    raw = """
    <h3>Emergency Storm Damage Tree Removal in Bowie, MD</h3>
    <p>Intro paragraph.</p>
    <h3>Why Choose Green Holly Arborists</h3>
    <p>Reasons to choose us.</p>
    <ul><li>Licensed arborists</li></ul>
    <h3>Contact Us</h3>
    <p>Call us today.</p>
    """
    res = clean_content_html(
        raw,
        "https://www.greenhollyarborists.com/sap/storm-damage-tree-removal/bowie-md",
        cfg,
    )
    assert "<h2>Emergency Storm Damage Tree Removal in Bowie, MD</h2>" in res.cleaned_html
    assert '<div class="green-bg text-white">\n<h2>Why Choose Green Holly Arborists</h2>' in res.cleaned_html
    assert '<div class="black-bg text-white">\n<h2>Contact Us</h2>' in res.cleaned_html
    assert '<div class="contact-btns">' in res.cleaned_html
    assert '<a class="btn-green" href="/contact/">Request a Free Estimate</a>' in res.cleaned_html
    assert '<a class="btn-white" href="/general-tree-services/">Our Services</a>' in res.cleaned_html
    errs, warns = validate_html_hygiene(res.cleaned_html)
    assert errs == []
    assert warns == []


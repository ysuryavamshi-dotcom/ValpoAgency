# Automated Website Content Migration to WordPress & Elementor

Reusable, deterministic, script-based solution for migrating service pages from a live frontend website (`https://www.greenhollyarborists.com/`) into WordPress draft pages using an existing Elementor template (`https://greenhollyarborists.mystagingwebsite.com/bowie-md/`, Page ID `12330`) and Rank Math SEO.

All extraction, HTML cleaning, link mapping, Elementor cloning, and validation run **100% deterministically without any paid AI API or browser automation**.

---

## Project Structure

```
website-migration/
├── config/
│   ├── config.json                 # Selectors, throttling, URL map, Elementor widget IDs, WP options
│   ├── urls.csv                    # All 160 /sap/ service URLs (5 tagged test_5 for Phase 7)
│   └── elementor-template.json     # Reference 3-section Elementor template JSON
├── scripts/
│   ├── extract_content.py          # HTTP fetcher + local HTML cache + parser + CSV report
│   ├── clean_content.py            # Deterministic HTML sanitizer, formatter, & internal link mapper
│   ├── validate_content.py         # Automated diff/checksum/hygiene validator & migration CSV report
│   └── wp_import_client.py         # Local dry-run simulator + authenticated WP plugin REST client
├── wordpress/
│   └── migration-importer/         # Custom WordPress plugin (Admin UI + REST API + Rollback)
│       ├── migration-importer.php
│       └── includes/
│           ├── class-wcm-elementor.php
│           ├── class-wcm-importer.php
│           ├── class-wcm-admin.php
│           └── class-wcm-rest.php
├── data/
│   ├── raw-html/                   # Local HTML cache (avoids repeated downloads)
│   ├── extracted-content.json      # Structured extracted pages JSON
│   └── dry-run-results.json        # Dry-run / import results JSON
├── reports/
│   ├── extraction-report.csv       # Extraction QA summary
│   └── migration-report.csv        # 17-column end-to-end migration & validation report
├── logs/                           # extraction.log, validation.log, wp-import.log
├── tests/
│   └── test_migration.py           # Pytest unit tests
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

---

## Installation

```bash
cd website-migration
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Run automated tests to verify the local environment:

```bash
pytest -v
```

---

## Terminal Execution Commands

### 1. Extraction (`scripts/extract_content.py`)

```bash
# Dry-run (preview planned URLs without writing outputs)
python3 scripts/extract_content.py --batch-tag test_5 --dry-run

# Phase 7: Extract the 5 representative test pages
python3 scripts/extract_content.py --batch-tag test_5

# Extract a single URL
python3 scripts/extract_content.py --url "https://www.greenhollyarborists.com/sap/tree-pruning/bowie-md"

# Extract a limited batch (e.g., 25 pages starting at offset 0)
python3 scripts/extract_content.py --limit 25 --offset 0

# Extract all 160 pages (resuming from any previously succeeded pages)
python3 scripts/extract_content.py --resume

# Retry only failed or flagged pages
python3 scripts/extract_content.py --retry-failed

# Extract directly from a live sitemap XML instead of config/urls.csv
python3 scripts/extract_content.py --sitemap "https://www.greenhollyarborists.com/sitemap.xml" --resume
```

### 2. Local Dry-Run Import Simulation (`scripts/wp_import_client.py`)

Checks live destination WordPress pages (`/wp-json/wp/v2/pages`) for URL/slug conflicts, verifies Elementor JSON widget injection, and writes `data/dry-run-results.json` **without modifying WordPress**:

```bash
python3 scripts/wp_import_client.py --local --dry-run
```

### 3. Automated Validation & Migration Report (`scripts/validate_content.py`)

```bash
# Validate extracted content + dry-run or live import results
python3 scripts/validate_content.py --import-results data/dry-run-results.json

# After live import, also verify imported pages via WordPress REST API
python3 scripts/validate_content.py --import-results data/import-results.json --check-live-wp
```

---

## WordPress Import Instructions

### Option A: WordPress Admin UI (Recommended — no SSH or WP-CLI required)

1. Zip the `wordpress/migration-importer/` folder into `migration-importer.zip`.
2. In WordPress Admin (`https://greenhollyarborists.mystagingwebsite.com/wp-admin/`), go to **Plugins → Add New → Upload Plugin**, upload `migration-importer.zip`, and click **Activate**.
3. Go to **Tools → Content Migration**.
4. Upload `data/extracted-content.json`.
5. Confirm settings:
   - **Elementor Template Page ID**: `12330` (`/bowie-md/`; read-only, never modified)
   - **Hero H1 Widget ID**: `c3a2d83`
   - **Hero Subtitle Widget ID**: `2d1b55e`
   - **Main Content Widget ID**: `5a6436d` (Elementor `html` widget; plugin automatically writes to `settings.html` for `html` widgets and `settings.editor` for `text-editor` widgets)
   - **Element IDs to Omit**: *(leave blank)*
   - **URL Path Strategy**: `Permalink Manager Custom URI` (matches the existing `/sap/...` pages on the destination site)
   - **Batch Limit**: `5` (for Phase 7 initial test)
   - **Dry-Run Mode**: Checked first!
6. Click **Run Migration Importer** in dry-run mode and review the results JSON.
7. Uncheck **Dry-Run Mode** and run again to create the 5 **draft** pages.
8. Save the output JSON to `data/import-results.json` and run `validate_content.py --import-results data/import-results.json`.
9. Open each created draft page in Elementor to verify editability and template integrity before proceeding to the remaining pages.

### Option B: Authenticated REST API via CLI (Optional)

1. Activate the `migration-importer` plugin on WordPress.
2. In WordPress Admin → **Users → Profile → Application Passwords**, create an application password.
3. Copy `.env.example` to `.env` and populate `WP_USERNAME` and `WP_APPLICATION_PASSWORD` (never commit `.env`).
4. Run remote dry-run, then remote draft import:

```bash
python3 scripts/wp_import_client.py --remote --dry-run --limit 5 --output data/remote-dry-run.json
python3 scripts/wp_import_client.py --remote --limit 5 --output data/import-results.json
```

---

## Rollback Instructions

Rollback is **strictly scoped** to pages created by a specific migration `batch_id` (verified via `_wcm_migration_batch_id` post meta). It never deletes pre-existing pages, the Elementor template, or unrelated content, and it also removes the rolled-back pages' Permalink Manager URI entries.

- **Via WordPress Admin**: Go to **Tools → Content Migration → Migration Batches & Scoped Rollback**, find the Batch ID, and click **Rollback Batch**.
- **Via CLI (REST API)**:
  ```bash
  # Dry-run rollback first
  python3 scripts/wp_import_client.py --rollback <BATCH_ID> --dry-run

  # Execute rollback
  python3 scripts/wp_import_client.py --rollback <BATCH_ID>
  ```

---

## Known Limitations & Prerequisites

- **Source URL list attachment**: The prompt noted source URLs as attached, but no file was attached in this session. All **160 `/sap/` service URLs** were automatically discovered from `https://www.greenhollyarborists.com/sitemap.xml` and saved to `config/urls.csv`. Replace `config/urls.csv` if your list differs.
- **10 pre-existing `/sap/` pages on destination**: The staging site already has 10 published `/sap/` pages (including reference page `11863`). Both the local dry-run simulator and the WordPress plugin detect these by URI and slug and **skip them automatically** without overwriting.
- **Destination WordPress admin credentials**: Not provided in this session; no modifications have been made to the destination WordPress site. Install and activate `wordpress/migration-importer/` (and optionally configure `.env`) after reviewing Phase 7 results.
- **PHP syntax check**: `php` is not installed on this local extraction VM; verify on the WordPress staging server (PHP 7.4+) upon plugin activation.
- **Single vs. multi-container Elementor layout**: Reference page `11863` manually split body copy across four separate containers. The plugin's default `remove_element_ids` consolidates the extracted HTML into widget `8239a55` while preserving the Hero, Service Area template, and Bottom CTA untouched. If you create a dedicated clean 3-section Elementor template page, simply update `template_page_id`, `widgets`, and set `remove_element_ids` to `[]` in `config/config.json`.

---

## Reusing This Solution on Future Website Migrations

1. Copy `config/config.json` and update:
   - `source.base_url`, `source.sitemap_url`, `source.url_filter_prefix`
   - `destination.base_url` and `destination.url_map`
   - `extraction.main_container_selector`, `section_selector`, `content_block_selector`, and `exclude_selectors`
   - `elementor.template_page_id` and `elementor.widgets` IDs (inspect `[data-id]` attributes on the new Elementor template)
   - `wordpress.permalink_mode` (`permalink_manager` or `hierarchical`)
2. Supply the new site's `config/urls.csv` (or run with `--sitemap <url>`).
3. Run the same 5-page test → dry-run → validate → approve → full batch workflow.

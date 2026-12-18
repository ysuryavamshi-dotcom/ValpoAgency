<?php
/**
 * WordPress Admin UI (Tools -> Content Migration) for uploading extracted JSON,
 * configuring Elementor template/widget IDs, running dry-runs or draft batches,
 * exporting validation JSON, and rolling back migration batches.
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

class WCM_Admin {

	private $last_report = null;

	public function __construct() {
		add_action( 'admin_menu', array( $this, 'register_menu' ) );
		add_action( 'admin_init', array( $this, 'handle_form_submissions' ) );
	}

	public function register_menu() {
		add_management_page(
			'Content Migration Importer',
			'Content Migration',
			'manage_options',
			'wcm-content-migration',
			array( $this, 'render_page' )
		);
	}

	public function handle_form_submissions() {
		if ( ! is_admin() || ! current_user_can( 'manage_options' ) ) {
			return;
		}

		if ( isset( $_POST['wcm_action'] ) && 'run_import' === $_POST['wcm_action'] ) {
			check_admin_referer( 'wcm_run_import_nonce' );

			if ( empty( $_FILES['wcm_json_file']['tmp_name'] ) ) {
				$this->last_report = array( 'error' => 'Please upload an extracted-content.json file.' );
				return;
			}

			$raw     = file_get_contents( $_FILES['wcm_json_file']['tmp_name'] );
			$decoded = json_decode( $raw, true );
			$pages   = isset( $decoded['pages'] ) && is_array( $decoded['pages'] ) ? $decoded['pages'] : ( is_array( $decoded ) ? $decoded : array() );

			$offset = isset( $_POST['wcm_offset'] ) ? max( 0, absint( $_POST['wcm_offset'] ) ) : 0;
			$limit  = isset( $_POST['wcm_limit'] ) ? max( 0, absint( $_POST['wcm_limit'] ) ) : 0;

			if ( $offset > 0 ) {
				$pages = array_slice( $pages, $offset );
			}
			if ( $limit > 0 ) {
				$pages = array_slice( $pages, 0, $limit );
			}

			$remove_raw = isset( $_POST['wcm_remove_ids'] ) ? sanitize_text_field( wp_unslash( $_POST['wcm_remove_ids'] ) ) : '';
			$remove_ids = array_filter( array_map( 'trim', explode( ',', $remove_raw ) ) );

			$options = array(
				'dry_run'            => ! empty( $_POST['wcm_dry_run'] ),
				'post_type'          => isset( $_POST['wcm_post_type'] ) && 'post' === $_POST['wcm_post_type'] ? 'post' : 'page',
				'category_id'        => isset( $_POST['wcm_category_id'] ) ? absint( $_POST['wcm_category_id'] ) : 1,
				'template_source'    => 'page_id',
				'template_page_id'   => isset( $_POST['wcm_template_page_id'] ) ? absint( $_POST['wcm_template_page_id'] ) : 12330,
				'permalink_mode'     => isset( $_POST['wcm_permalink_mode'] ) ? sanitize_key( wp_unslash( $_POST['wcm_permalink_mode'] ) ) : 'permalink_manager',
				'remove_element_ids' => $remove_ids,
				'widgets'            => array(
					'hero_h1_widget_id'       => isset( $_POST['wcm_hero_h1_id'] ) ? sanitize_text_field( wp_unslash( $_POST['wcm_hero_h1_id'] ) ) : 'c3a2d83',
					'hero_subtitle_widget_id' => isset( $_POST['wcm_hero_sub_id'] ) ? sanitize_text_field( wp_unslash( $_POST['wcm_hero_sub_id'] ) ) : '2d1b55e',
					'content_widget_id'       => isset( $_POST['wcm_content_id'] ) ? sanitize_text_field( wp_unslash( $_POST['wcm_content_id'] ) ) : '5a6436d',
				),
			);

			$this->last_report = WCM_Importer::run_batch( $pages, $options );
		}

		if ( isset( $_POST['wcm_action'] ) && 'bulk_replace' === $_POST['wcm_action'] ) {
			check_admin_referer( 'wcm_bulk_replace_nonce' );
			$search  = isset( $_POST['wcm_search'] ) ? wp_unslash( $_POST['wcm_search'] ) : '';
			$replace = isset( $_POST['wcm_replace'] ) ? wp_unslash( $_POST['wcm_replace'] ) : '';
			$dry_run = ! empty( $_POST['wcm_replace_dry_run'] );
			$res     = WCM_Elementor::bulk_replace_in_elementor_pages( $search, $replace, $dry_run );
			$meta    = WCM_Elementor::bulk_replace_post_meta( $search, $replace, $dry_run );
			if ( ! empty( $res['error'] ) ) {
				$this->last_report = array( 'error' => $res['error'] );
			} elseif ( ! empty( $meta['error'] ) ) {
				$this->last_report = array( 'error' => $meta['error'] );
			} else {
				$this->last_report = array(
					'bulk_replace' => $res,
					'bulk_meta'    => $meta,
				);
			}
		}

		if ( isset( $_POST['wcm_action'] ) && 'rollback_batch' === $_POST['wcm_action'] ) {
			check_admin_referer( 'wcm_rollback_nonce' );
			$batch_id = isset( $_POST['wcm_batch_id'] ) ? sanitize_text_field( wp_unslash( $_POST['wcm_batch_id'] ) ) : '';
			$result   = WCM_Importer::rollback_batch( $batch_id, false );
			if ( is_wp_error( $result ) ) {
				$this->last_report = array( 'error' => $result->get_error_message() );
			} else {
				$this->last_report = array( 'rollback' => $result );
			}
		}
	}

	public function render_page() {
		if ( ! current_user_can( 'manage_options' ) ) {
			return;
		}
		$batches = WCM_Importer::get_batches();
		?>
		<div class="wrap">
			<h1>Website Content Migration Importer (Elementor + Rank Math)</h1>
			<p>Imports extracted service page JSON into WordPress <strong>draft</strong> pages by cloning an Elementor template page without modifying the original template or overwriting existing pages.</p>

			<?php if ( is_array( $this->last_report ) ) : ?>
				<?php if ( ! empty( $this->last_report['error'] ) ) : ?>
					<div class="notice notice-error"><p><?php echo esc_html( $this->last_report['error'] ); ?></p></div>
				<?php elseif ( ! empty( $this->last_report['bulk_replace'] ) ) : ?>
					<?php
					$br = $this->last_report['bulk_replace'];
					$bm = $this->last_report['bulk_meta'];
					$mode = ! empty( $br['dry_run'] ) ? 'DRY RUN - No changes made' : 'UPDATED &amp; CACHE CLEARED';
					?>
					<div class="notice notice-success">
						<p>
							<strong>Bulk Elementor Content Replace</strong> (<?php echo $mode; ?>):
							Scanned=<?php echo (int) $br['scanned']; ?>,
							Matched=<?php echo (int) $br['matched']; ?>,
							Updated=<?php echo (int) $br['updated']; ?>.
						</p>
						<p>
							<strong>Bulk Post Meta Replace</strong> (<?php echo $mode; ?>):
							Matched rows=<?php echo (int) $bm['matched_rows']; ?> across <?php echo (int) $bm['matched_posts']; ?> page/post(s),
							Updated rows=<?php echo (int) $bm['updated_rows']; ?>.
							<?php if ( ! empty( $bm['matched_by_key'] ) ) : ?>
								Keys: <code><?php echo esc_html( implode( ', ', array_map( function ( $k, $v ) { return $k . ' (' . $v . ')'; }, array_keys( $bm['matched_by_key'] ), $bm['matched_by_key'] ) ) ); ?></code>
							<?php endif; ?>
						</p>
					</div>
				<?php elseif ( ! empty( $this->last_report['rollback'] ) ) : ?>
					<div class="notice notice-success">
						<p>Rolled back batch <code><?php echo esc_html( $this->last_report['rollback']['batch_id'] ); ?></code>: deleted <?php echo count( $this->last_report['rollback']['deleted'] ); ?> migrated page(s).</p>
					</div>
				<?php else : ?>
					<div class="notice notice-success">
						<p>
							<strong>Batch <code><?php echo esc_html( $this->last_report['batch_id'] ); ?></code></strong>
							(<?php echo ! empty( $this->last_report['dry_run'] ) ? 'DRY RUN - No changes made' : 'DRAFTS CREATED'; ?>):
							Created=<?php echo (int) $this->last_report['counts']['created']; ?>,
							Dry-Run Ready=<?php echo (int) $this->last_report['counts']['dry_run']; ?>,
							Skipped=<?php echo (int) $this->last_report['counts']['skipped']; ?>,
							Conflicts=<?php echo (int) $this->last_report['counts']['conflicts']; ?>,
							Failed=<?php echo (int) $this->last_report['counts']['failed']; ?>.
						</p>
					</div>
					<h3>Results JSON (copy/save for <code>validate_content.py --import-results</code>)</h3>
					<textarea readonly rows="10" style="width:100%;font-family:monospace;"><?php echo esc_textarea( wp_json_encode( $this->last_report, JSON_PRETTY_PRINT ) ); ?></textarea>
				<?php endif; ?>
			<?php endif; ?>

			<form method="post" enctype="multipart/form-data" style="max-width:800px;background:#fff;padding:20px;border:1px solid #ccd0d4;margin-top:16px;">
				<?php wp_nonce_field( 'wcm_run_import_nonce' ); ?>
				<input type="hidden" name="wcm_action" value="run_import" />
				<table class="form-table">
					<tr>
						<th><label for="wcm_json_file">Extracted JSON File</label></th>
						<td><input type="file" name="wcm_json_file" id="wcm_json_file" accept=".json,application/json" required /></td>
					</tr>
					<tr>
						<th><label for="wcm_post_type">Content Type</label></th>
						<td>
							<select name="wcm_post_type" id="wcm_post_type">
								<option value="page">Service Pages (Elementor Template)</option>
								<option value="post">Blog Posts (Standard WordPress Posts)</option>
							</select>
							&nbsp;&nbsp;Blog Category ID: <input type="number" name="wcm_category_id" value="1" min="1" style="width:70px;" /> (1 = Blog)
						</td>
					</tr>
					<tr>
						<th><label for="wcm_template_page_id">Elementor Template Page ID</label></th>
						<td><input type="number" name="wcm_template_page_id" id="wcm_template_page_id" value="12330" class="regular-text" required /></td>
					</tr>
					<tr>
						<th><label for="wcm_hero_h1_id">Hero H1 Widget ID</label></th>
						<td><input type="text" name="wcm_hero_h1_id" id="wcm_hero_h1_id" value="c3a2d83" class="regular-text" required /></td>
					</tr>
					<tr>
						<th><label for="wcm_hero_sub_id">Hero Subtitle Widget ID (optional)</label></th>
						<td><input type="text" name="wcm_hero_sub_id" id="wcm_hero_sub_id" value="2d1b55e" class="regular-text" /></td>
					</tr>
					<tr>
						<th><label for="wcm_content_id">Main Content Widget ID (HTML or Text-Editor)</label></th>
						<td><input type="text" name="wcm_content_id" id="wcm_content_id" value="5a6436d" class="regular-text" required /></td>
					</tr>
					<tr>
						<th><label for="wcm_remove_ids">Element IDs to Omit (comma-separated)</label></th>
						<td>
							<input type="text" name="wcm_remove_ids" id="wcm_remove_ids" value="" class="large-text" />
							<p class="description">Optional: leave blank for template page 12330 (single HTML content widget).</p>
						</td>
					</tr>
					<tr>
						<th><label for="wcm_permalink_mode">URL Path Strategy</label></th>
						<td>
							<select name="wcm_permalink_mode" id="wcm_permalink_mode">
								<option value="permalink_manager">Permalink Manager Custom URI (Recommended)</option>
								<option value="hierarchical">Hierarchical Parent-Child Pages</option>
							</select>
						</td>
					</tr>
					<tr>
						<th><label for="wcm_limit">Batch Limit / Offset</label></th>
						<td>
							Limit: <input type="number" name="wcm_limit" id="wcm_limit" value="5" min="0" style="width:90px;" /> (0 = all)
							&nbsp;&nbsp;
							Offset: <input type="number" name="wcm_offset" id="wcm_offset" value="0" min="0" style="width:90px;" />
						</td>
					</tr>
					<tr>
						<th>Dry-Run Mode</th>
						<td>
							<label><input type="checkbox" name="wcm_dry_run" value="1" checked /> Run in dry-run mode first (no pages will be created)</label>
						</td>
					</tr>
				</table>
				<?php submit_button( 'Run Migration Importer' ); ?>
			</form>

			<h2 style="margin-top:32px;">Bulk Find &amp; Replace in Elementor Pages (JSON-Safe)</h2>
			<p>Safely decodes <code>_elementor_data</code> JSON (handling escaped quotes/slashes) and <code>post_content</code> across all pages, then clears Elementor CSS cache.</p>
			<form method="post" style="max-width:800px;background:#fff;padding:20px;border:1px solid #ccd0d4;margin-top:12px;">
				<?php wp_nonce_field( 'wcm_bulk_replace_nonce' ); ?>
				<input type="hidden" name="wcm_action" value="bulk_replace" />
				<table class="form-table">
					<tr>
						<th><label for="wcm_search">Find (HTML / URL)</label></th>
						<td><input type="text" name="wcm_search" id="wcm_search" value='href="/request-free-quote-form/"' class="large-text" required /></td>
					</tr>
					<tr>
						<th><label for="wcm_replace">Replace With</label></th>
						<td><input type="text" name="wcm_replace" id="wcm_replace" value='href="/contact/"' class="large-text" required /></td>
					</tr>
					<tr>
						<th>Dry-Run Mode</th>
						<td>
							<label><input type="checkbox" name="wcm_replace_dry_run" value="1" checked /> Preview matched page count without modifying pages</label>
						</td>
					</tr>
				</table>
				<?php submit_button( 'Run Bulk Elementor Replace', 'secondary' ); ?>
			</form>

			<h2 style="margin-top:32px;">Migration Batches &amp; Scoped Rollback</h2>
			<?php if ( empty( $batches ) ) : ?>
				<p>No migration batches have been executed yet.</p>
			<?php else : ?>
				<table class="widefat striped" style="max-width:900px;">
					<thead>
						<tr>
							<th>Batch ID</th>
							<th>Created At (UTC)</th>
							<th>Pages Created</th>
							<th>Status</th>
							<th>Action</th>
						</tr>
					</thead>
					<tbody>
					<?php foreach ( array_reverse( $batches ) as $b ) : ?>
						<tr>
							<td><code><?php echo esc_html( $b['batch_id'] ); ?></code></td>
							<td><?php echo esc_html( $b['created_at'] ); ?></td>
							<td><?php echo count( $b['post_ids'] ); ?></td>
							<td><?php echo ! empty( $b['rolled_back_at'] ) ? 'Rolled back ' . esc_html( $b['rolled_back_at'] ) : 'Active'; ?></td>
							<td>
								<?php if ( empty( $b['rolled_back_at'] ) && ! empty( $b['post_ids'] ) ) : ?>
									<form method="post" onsubmit="return confirm('Permanently delete ONLY the pages created by batch <?php echo esc_js( $b['batch_id'] ); ?>?');">
										<?php wp_nonce_field( 'wcm_rollback_nonce' ); ?>
										<input type="hidden" name="wcm_action" value="rollback_batch" />
										<input type="hidden" name="wcm_batch_id" value="<?php echo esc_attr( $b['batch_id'] ); ?>" />
										<button type="submit" class="button button-link-delete">Rollback Batch</button>
									</form>
								<?php else : ?>
									&mdash;
								<?php endif; ?>
							</td>
						</tr>
					<?php endforeach; ?>
					</tbody>
				</table>
			<?php endif; ?>
		</div>
		<?php
	}
}

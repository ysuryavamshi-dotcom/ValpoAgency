<?php
/**
 * Core WordPress migration import engine:
 * - Safe draft creation (never publishes, never overwrites, never modifies template)
 * - Duplicate & URL/slug conflict prevention
 * - Permalink Manager custom URI support + hierarchical parent-child fallback
 * - Rank Math SEO metadata import (with safe self-canonical handling)
 * - Batch tracking & scoped rollback limited strictly to pages created by this plugin
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

class WCM_Importer {

	const BATCHES_OPTION = 'wcm_migration_batches';

	/**
	 * Run an import or dry-run batch.
	 *
	 * @param array $pages   List of extracted page records from extracted-content.json.
	 * @param array $options Configuration options (dry_run, template_source, template_page_id, widgets, etc.).
	 * @return array Structured batch report.
	 */
	public static function run_batch( array $pages, array $options ) {
		$dry_run        = ! empty( $options['dry_run'] );
		$post_type      = isset( $options['post_type'] ) && 'post' === $options['post_type'] ? 'post' : 'page';
		$category_id    = isset( $options['category_id'] ) ? absint( $options['category_id'] ) : 1;
		$permalink_mode = isset( $options['permalink_mode'] ) ? sanitize_key( $options['permalink_mode'] ) : 'permalink_manager';
		$widgets        = isset( $options['widgets'] ) && is_array( $options['widgets'] ) ? $options['widgets'] : array();
		$remove_ids     = isset( $options['remove_element_ids'] ) && is_array( $options['remove_element_ids'] ) ? $options['remove_element_ids'] : array();
		$batch_id       = 'wcm_' . gmdate( 'Ymd_His' ) . '_' . wp_generate_password( 6, false, false );

		$template_meta = null;
		if ( 'page' === $post_type ) {
			$template_meta = WCM_Elementor::load_template( $options );
			if ( is_wp_error( $template_meta ) ) {
				return array(
					'batch_id' => $batch_id,
					'dry_run'  => $dry_run,
					'error'    => $template_meta->get_error_message(),
					'results'  => array(),
				);
			}
		}

		$results     = array();
		$created_ids = array();
		$counts      = array(
			'created'   => 0,
			'dry_run'   => 0,
			'skipped'   => 0,
			'conflicts' => 0,
			'failed'    => 0,
		);

		foreach ( $pages as $page ) {
			if ( ! is_array( $page ) ) {
				continue;
			}
			$res = self::process_single_page(
				$page,
				$template_meta,
				$widgets,
				$remove_ids,
				$permalink_mode,
				$dry_run,
				$batch_id,
				$post_type,
				$category_id
			);
			$results[] = $res;

			switch ( $res['import_status'] ) {
				case 'created_draft':
					$counts['created']++;
					if ( ! empty( $res['wp_page_id'] ) ) {
						$created_ids[] = (int) $res['wp_page_id'];
					}
					break;
				case 'dry_run_ready':
					$counts['dry_run']++;
					break;
				case 'skipped_already_migrated':
					$counts['skipped']++;
					break;
				case 'skipped_conflict':
					$counts['conflicts']++;
					break;
				default:
					$counts['failed']++;
					break;
			}
		}

		if ( ! $dry_run && ! empty( $created_ids ) ) {
			WCM_Elementor::clear_global_cache();
			self::record_batch( $batch_id, $created_ids, $options );
		}

		return array(
			'batch_id'    => $batch_id,
			'dry_run'     => $dry_run,
			'executed_at' => gmdate( 'c' ),
			'counts'      => $counts,
			'created_ids' => $created_ids,
			'results'     => $results,
		);
	}

	/**
	 * Process a single page record safely.
	 */
	private static function process_single_page(
		array $page,
		$template_meta,
		array $widgets,
		array $remove_ids,
		$permalink_mode,
		$dry_run,
		$batch_id,
		$post_type = 'page',
		$category_id = 1
	) {
		$source_url = isset( $page['source_url'] ) ? esc_url_raw( $page['source_url'] ) : '';
		$dest_uri   = isset( $page['destination_uri'] ) ? trim( (string) $page['destination_uri'], '/' ) : '';
		$wp_slug    = isset( $page['wp_slug'] ) ? sanitize_title( $page['wp_slug'] ) : '';
		$page_title = isset( $page['page_title'] ) ? wp_strip_all_tags( (string) $page['page_title'] ) : '';
		$h1         = isset( $page['h1'] ) ? wp_strip_all_tags( (string) $page['h1'] ) : '';
		$body_html  = isset( $page['body_html'] ) ? (string) $page['body_html'] : '';
		$seo_title  = isset( $page['seo_meta_title'] ) ? wp_strip_all_tags( (string) $page['seo_meta_title'] ) : '';
		$seo_desc   = isset( $page['seo_meta_description'] ) ? wp_strip_all_tags( (string) $page['seo_meta_description'] ) : '';
		$focus_kw   = isset( $page['focus_keyword'] ) ? wp_strip_all_tags( (string) $page['focus_keyword'] ) : '';

		$warnings = array();

		if ( empty( $source_url ) || empty( $page_title ) || empty( $body_html ) ) {
			return array(
				'source_url'      => $source_url,
				'destination_uri' => $dest_uri,
				'wp_slug'         => $wp_slug,
				'wp_page_id'      => '',
				'import_status'   => 'failed',
				'elementor_valid' => false,
				'warnings'        => $warnings,
				'error'           => 'Missing required fields (source_url, page_title, or body_html).',
			);
		}

		// 1. Prevent duplicate migration on re-runs
		$already_migrated_id = self::find_migrated_page_by_source_url( $source_url );
		if ( $already_migrated_id ) {
			return array(
				'source_url'      => $source_url,
				'destination_uri' => $dest_uri,
				'wp_slug'         => $wp_slug,
				'wp_page_id'      => $already_migrated_id,
				'import_status'   => 'skipped_already_migrated',
				'elementor_valid' => true,
				'warnings'        => array( sprintf( 'Already migrated as WP page ID %d.', $already_migrated_id ) ),
				'error'           => '',
			);
		}

		// 2. Resolve existing URL / slug conflicts by appending -2 (-3, ...) instead of overwriting
		$conflict = self::detect_existing_conflict( $dest_uri, $wp_slug );
		if ( $conflict ) {
			$resolved   = self::resolve_unique_uri_and_slug( $dest_uri, $wp_slug );
			$warnings[] = sprintf(
				'%s Generated non-conflicting URI "/%s/" and slug "%s".',
				$conflict['message'],
				$resolved['dest_uri'],
				$resolved['wp_slug']
			);
			$dest_uri = $resolved['dest_uri'];
			$wp_slug  = $resolved['wp_slug'];
		}

		// 3. Clone & inject Elementor content in memory (for Elementor pages only)
		$updated_elements = array();
		if ( 'page' === $post_type && is_array( $template_meta ) ) {
			$found            = array();
			$updated_elements = WCM_Elementor::inject_content(
				$template_meta['elements'],
				$widgets,
				$remove_ids,
				$page,
				$found
			);

			if ( empty( $found['hero_h1'] ) ) {
				$warnings[] = 'Configured hero_h1_widget_id was not found in template.';
			}
			if ( empty( $found['content'] ) ) {
				$warnings[] = 'Configured content_widget_id was not found in template.';
			}
		}

		if ( $dry_run ) {
			return array(
				'source_url'         => $source_url,
				'destination_uri'    => $dest_uri,
				'wp_slug'            => $wp_slug,
				'wp_page_id'         => '',
				'post_type'          => $post_type,
				'import_status'      => 'dry_run_ready',
				'elementor_valid'    => ( 'post' === $post_type ) ? true : ! empty( $updated_elements ),
				'imported_body_html' => $body_html,
				'warnings'           => $warnings,
				'error'              => '',
			);
		}

		// 4. Determine parent page if using hierarchical mode (pages only)
		$parent_id  = 0;
		$final_slug = $wp_slug;
		$use_pm     = ( 'page' === $post_type ) && ( 'permalink_manager' === $permalink_mode ) && self::is_permalink_manager_active();

		if ( 'page' === $post_type && ! $use_pm && ! empty( $dest_uri ) && false !== strpos( $dest_uri, '/' ) ) {
			$segments   = explode( '/', $dest_uri );
			$final_slug = sanitize_title( array_pop( $segments ) );
			$parent_id  = self::ensure_hierarchical_parents( $segments, $batch_id );
		}

		// 5. Create draft post or page (NEVER auto-publish)
		$insert_args = array(
			'post_type'    => $post_type,
			'post_status'  => 'draft',
			'post_title'   => $page_title,
			'post_name'    => $final_slug,
			'post_parent'  => $parent_id,
			'post_content' => wp_kses_post( $body_html ),
		);
		if ( 'post' === $post_type ) {
			$cats = ! empty( $page['category_ids'] ) && is_array( $page['category_ids'] )
				? array_map( 'absint', $page['category_ids'] )
				: array( $category_id );
			$insert_args['post_category'] = $cats;
		}
		$post_id = wp_insert_post( $insert_args, true );

		if ( is_wp_error( $post_id ) ) {
			return array(
				'source_url'      => $source_url,
				'destination_uri' => $dest_uri,
				'wp_slug'         => $final_slug,
				'wp_page_id'      => '',
				'import_status'   => 'failed',
				'elementor_valid' => false,
				'warnings'        => $warnings,
				'error'           => $post_id->get_error_message(),
			);
		}

		// 6. Save Elementor metadata & regenerate CSS cache (pages only)
		if ( 'page' === $post_type && is_array( $template_meta ) ) {
			$el_saved = WCM_Elementor::save_to_post( $post_id, $updated_elements, $template_meta );
			if ( is_wp_error( $el_saved ) ) {
				wp_delete_post( $post_id, true );
				return array(
					'source_url'      => $source_url,
					'destination_uri' => $dest_uri,
					'wp_slug'         => $final_slug,
					'wp_page_id'      => '',
					'import_status'   => 'failed',
					'elementor_valid' => false,
					'warnings'        => $warnings,
					'error'           => $el_saved->get_error_message(),
				);
			}
		}

		// 7. Set custom URI via Permalink Manager if active (pages only)
		if ( $use_pm && ! empty( $dest_uri ) ) {
			self::set_permalink_manager_uri( $post_id, $dest_uri );
		}

		// 8. Save Rank Math SEO metadata (omit canonical so Rank Math generates destination self-canonical)
		if ( '' !== $seo_title ) {
			update_post_meta( $post_id, 'rank_math_title', $seo_title );
		}
		if ( '' !== $seo_desc ) {
			update_post_meta( $post_id, 'rank_math_description', $seo_desc );
		}
		if ( '' !== $focus_kw ) {
			update_post_meta( $post_id, 'rank_math_focus_keyword', $focus_kw );
		}
		// Explicitly ensure no stale canonical URL pointing to the old domain exists.
		delete_post_meta( $post_id, 'rank_math_canonical_url' );

		// 9. Tag page with migration provenance for duplicate protection and scoped rollback
		update_post_meta( $post_id, '_wcm_migrated', '1' );
		update_post_meta( $post_id, '_wcm_migration_batch_id', $batch_id );
		update_post_meta( $post_id, '_wcm_source_url', $source_url );
		update_post_meta( $post_id, '_wcm_source_canonical', isset( $page['canonical_url'] ) ? esc_url_raw( $page['canonical_url'] ) : '' );

		return array(
			'source_url'         => $source_url,
			'destination_uri'    => $dest_uri,
			'destination_url'    => get_permalink( $post_id ),
			'wp_slug'            => get_post_field( 'post_name', $post_id ),
			'wp_page_id'         => (int) $post_id,
			'import_status'      => 'created_draft',
			'elementor_valid'    => true,
			'imported_body_html' => $body_html,
			'warnings'           => $warnings,
			'error'              => '',
		);
	}

	/**
	 * Roll back ONLY pages created by a specific migration batch ID.
	 */
	public static function rollback_batch( $batch_id, $dry_run = false ) {
		$batch_id = sanitize_text_field( (string) $batch_id );
		$batches  = get_option( self::BATCHES_OPTION, array() );

		if ( empty( $batches[ $batch_id ] ) || empty( $batches[ $batch_id ]['post_ids'] ) ) {
			return new WP_Error( 'wcm_batch_not_found', sprintf( 'Migration batch "%s" not found or has no pages.', $batch_id ) );
		}

		$post_ids = array_map( 'absint', $batches[ $batch_id ]['post_ids'] );
		$deleted  = array();
		$skipped  = array();

		foreach ( $post_ids as $pid ) {
			$post = get_post( $pid );
			if ( ! $post ) {
				$skipped[] = array( 'post_id' => $pid, 'reason' => 'Already deleted' );
				continue;
			}
			// Safety check: strictly verify this page was created by this exact batch.
			$meta_batch = get_post_meta( $pid, '_wcm_migration_batch_id', true );
			if ( $meta_batch !== $batch_id ) {
				$skipped[] = array( 'post_id' => $pid, 'reason' => 'Batch ID metadata mismatch; refused to delete' );
				continue;
			}

			if ( ! $dry_run ) {
				self::remove_permalink_manager_uri( $pid );
				wp_delete_post( $pid, true );
			}
			$deleted[] = $pid;
		}

		if ( ! $dry_run ) {
			$batches[ $batch_id ]['rolled_back_at'] = gmdate( 'c' );
			$batches[ $batch_id ]['post_ids']       = array();
			update_option( self::BATCHES_OPTION, $batches, false );
			WCM_Elementor::clear_global_cache();
		}

		return array(
			'batch_id' => $batch_id,
			'dry_run'  => (bool) $dry_run,
			'deleted'  => $deleted,
			'skipped'  => $skipped,
		);
	}

	/**
	 * Return all recorded migration batches.
	 */
	public static function get_batches() {
		$batches = get_option( self::BATCHES_OPTION, array() );
		return is_array( $batches ) ? $batches : array();
	}

	private static function record_batch( $batch_id, array $post_ids, array $options ) {
		$batches              = self::get_batches();
		$batches[ $batch_id ] = array(
			'batch_id'         => $batch_id,
			'created_at'       => gmdate( 'c' ),
			'template_page_id' => isset( $options['template_page_id'] ) ? absint( $options['template_page_id'] ) : 0,
			'post_ids'         => array_values( array_unique( array_map( 'absint', $post_ids ) ) ),
			'rolled_back_at'   => null,
		);
		update_option( self::BATCHES_OPTION, $batches, false );
	}

	private static function find_migrated_page_by_source_url( $source_url ) {
		$query = new WP_Query(
			array(
				'post_type'      => array( 'page', 'post' ),
				'post_status'    => array( 'publish', 'draft', 'pending', 'private', 'future' ),
				'meta_key'       => '_wcm_source_url',
				'meta_value'     => $source_url,
				'posts_per_page' => 1,
				'fields'         => 'ids',
				'no_found_rows'  => true,
			)
		);
		return ! empty( $query->posts ) ? (int) $query->posts[0] : 0;
	}

	private static function detect_existing_conflict( $dest_uri, $wp_slug ) {
		// Check Permalink Manager URI table first
		$pm_uris = get_option( 'permalink-manager-uris', array() );
		if ( is_array( $pm_uris ) && '' !== $dest_uri ) {
			$normalized = trim( $dest_uri, '/' );
			foreach ( $pm_uris as $pid => $uri ) {
				if ( trim( (string) $uri, '/' ) === $normalized && get_post_status( (int) $pid ) ) {
					return array(
						'post_id' => (int) $pid,
						'message' => sprintf( 'Conflict: Permalink Manager URI "/%s/" already belongs to page ID %d.', $normalized, (int) $pid ),
					);
				}
			}
		}

		// Check hierarchical path via get_page_by_path
		if ( '' !== $dest_uri ) {
			$existing = get_page_by_path( $dest_uri, OBJECT, 'page' );
			if ( $existing ) {
				return array(
					'post_id' => (int) $existing->ID,
					'message' => sprintf( 'Conflict: Page path "/%s/" already exists (page ID %d).', $dest_uri, (int) $existing->ID ),
				);
			}
		}

		// Check flat slug conflict
		if ( '' !== $wp_slug ) {
			$existing_slug = get_page_by_path( $wp_slug, OBJECT, 'page' );
			if ( $existing_slug ) {
				return array(
					'post_id' => (int) $existing_slug->ID,
					'message' => sprintf( 'Conflict: Page slug "%s" already exists (page ID %d).', $wp_slug, (int) $existing_slug->ID ),
				);
			}
		}

		return null;
	}

	private static function resolve_unique_uri_and_slug( $dest_uri, $wp_slug ) {
		$suffix = 2;
		while ( $suffix <= 100 ) {
			$cand_uri  = '' !== $dest_uri ? ( $dest_uri . '-' . $suffix ) : '';
			$cand_slug = '' !== $wp_slug ? ( $wp_slug . '-' . $suffix ) : '';
			if ( null === self::detect_existing_conflict( $cand_uri, $cand_slug ) ) {
				return array(
					'dest_uri' => $cand_uri,
					'wp_slug'  => $cand_slug,
				);
			}
			$suffix++;
		}
		return array(
			'dest_uri' => $dest_uri . '-' . time(),
			'wp_slug'  => $wp_slug . '-' . time(),
		);
	}

	private static function is_permalink_manager_active() {
		return defined( 'PERMALINK_MANAGER_VERSION' ) || class_exists( 'Permalink_Manager_Class' );
	}

	private static function set_permalink_manager_uri( $post_id, $uri ) {
		$clean_uri = trim( (string) $uri, '/' );
		if ( class_exists( 'Permalink_Manager_URI_Functions_Post' ) && method_exists( 'Permalink_Manager_URI_Functions_Post', 'save_single_uri' ) ) {
			Permalink_Manager_URI_Functions_Post::save_single_uri( $post_id, $clean_uri, false, true );
			return;
		}
		$uris = get_option( 'permalink-manager-uris', array() );
		if ( ! is_array( $uris ) ) {
			$uris = array();
		}
		$uris[ (int) $post_id ] = $clean_uri;
		update_option( 'permalink-manager-uris', $uris );
	}

	private static function remove_permalink_manager_uri( $post_id ) {
		$uris = get_option( 'permalink-manager-uris', array() );
		if ( is_array( $uris ) && isset( $uris[ (int) $post_id ] ) ) {
			unset( $uris[ (int) $post_id ] );
			update_option( 'permalink-manager-uris', $uris );
		}
	}

	private static function ensure_hierarchical_parents( array $segments, $batch_id ) {
		$parent_id = 0;
		$path_acc  = '';
		foreach ( $segments as $seg ) {
			$slug     = sanitize_title( $seg );
			$path_acc = '' === $path_acc ? $slug : ( $path_acc . '/' . $slug );
			$existing = get_page_by_path( $path_acc, OBJECT, 'page' );
			if ( $existing ) {
				$parent_id = (int) $existing->ID;
				continue;
			}
			$created = wp_insert_post(
				array(
					'post_type'   => 'page',
					'post_status' => 'draft',
					'post_title'  => ucwords( str_replace( '-', ' ', $slug ) ),
					'post_name'   => $slug,
					'post_parent' => $parent_id,
				),
				true
			);
			if ( ! is_wp_error( $created ) ) {
				update_post_meta( $created, '_wcm_migrated', '1' );
				update_post_meta( $created, '_wcm_migration_batch_id', $batch_id );
				$parent_id = (int) $created;
			}
		}
		return $parent_id;
	}
}

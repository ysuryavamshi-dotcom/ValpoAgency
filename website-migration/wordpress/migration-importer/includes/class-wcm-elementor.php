<?php
/**
 * Elementor template cloning, configurable widget injection, and cache regeneration.
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

class WCM_Elementor {

	/**
	 * Load template Elementor elements and metadata without modifying the source template.
	 *
	 * @param array $options Import options.
	 * @return array|WP_Error Array with keys: elements, page_settings, elementor_version, page_template.
	 */
	public static function load_template( array $options ) {
		$source = isset( $options['template_source'] ) ? $options['template_source'] : 'page_id';

		if ( 'json' === $source && ! empty( $options['template_json'] ) ) {
			$decoded = is_string( $options['template_json'] )
				? json_decode( $options['template_json'], true )
				: $options['template_json'];

			if ( ! is_array( $decoded ) || ! isset( $decoded['content'] ) || ! is_array( $decoded['content'] ) ) {
				return new WP_Error( 'wcm_invalid_template_json', 'Elementor template JSON must contain a valid "content" array.' );
			}

			return array(
				'elements'          => $decoded['content'],
				'page_settings'     => isset( $decoded['page_settings'] ) && is_array( $decoded['page_settings'] ) ? $decoded['page_settings'] : array(),
				'elementor_version' => defined( 'ELEMENTOR_VERSION' ) ? ELEMENTOR_VERSION : '3.25.0',
				'page_template'     => ! empty( $options['page_template'] ) ? $options['page_template'] : 'elementor_header_footer',
			);
		}

		$template_page_id = isset( $options['template_page_id'] ) ? absint( $options['template_page_id'] ) : 0;
		if ( ! $template_page_id || ! get_post( $template_page_id ) ) {
			return new WP_Error( 'wcm_missing_template_page', sprintf( 'Template page ID %d was not found.', $template_page_id ) );
		}

		$raw_data = get_post_meta( $template_page_id, '_elementor_data', true );
		if ( empty( $raw_data ) ) {
			return new WP_Error( 'wcm_no_elementor_data', sprintf( 'Template page ID %d has no _elementor_data meta.', $template_page_id ) );
		}

		$elements = is_string( $raw_data ) ? json_decode( $raw_data, true ) : $raw_data;
		if ( ! is_array( $elements ) ) {
			return new WP_Error( 'wcm_corrupt_elementor_data', sprintf( 'Template page ID %d has invalid JSON in _elementor_data.', $template_page_id ) );
		}

		$page_settings = get_post_meta( $template_page_id, '_elementor_page_settings', true );
		$version       = get_post_meta( $template_page_id, '_elementor_version', true );
		$page_template = get_post_meta( $template_page_id, '_wp_page_template', true );

		return array(
			'elements'          => $elements,
			'page_settings'     => is_array( $page_settings ) ? $page_settings : array(),
			'elementor_version' => $version ? $version : ( defined( 'ELEMENTOR_VERSION' ) ? ELEMENTOR_VERSION : '3.25.0' ),
			'page_template'     => $page_template ? $page_template : ( ! empty( $options['page_template'] ) ? $options['page_template'] : 'elementor_header_footer' ),
		);
	}

	/**
	 * Recursively clone template elements and update only the configured target widgets.
	 *
	 * @param array $elements   Template elements array.
	 * @param array $widgets    Widget ID mapping (hero_h1_widget_id, hero_subtitle_widget_id, content_widget_id, etc.).
	 * @param array $remove_ids Optional element IDs to omit from the cloned page (e.g. extra sample containers).
	 * @param array $page_data  Extracted page record.
	 * @param array $found      Output map of matched widget keys.
	 * @return array Cloned & updated elements.
	 */
	public static function inject_content( array $elements, array $widgets, array $remove_ids, array $page_data, array &$found ) {
		$remove_lookup = array_flip( array_filter( array_map( 'strval', $remove_ids ) ) );

		$hero_h1_id  = isset( $widgets['hero_h1_widget_id'] ) ? (string) $widgets['hero_h1_widget_id'] : '';
		$hero_sub_id = isset( $widgets['hero_subtitle_widget_id'] ) ? (string) $widgets['hero_subtitle_widget_id'] : '';
		$content_id  = isset( $widgets['content_widget_id'] ) ? (string) $widgets['content_widget_id'] : '';
		$cta_h_id    = isset( $widgets['cta_heading_widget_id'] ) ? (string) $widgets['cta_heading_widget_id'] : '';
		$cta_c_id    = isset( $widgets['cta_content_widget_id'] ) ? (string) $widgets['cta_content_widget_id'] : '';

		$out = array();
		foreach ( $elements as $el ) {
			if ( ! is_array( $el ) ) {
				continue;
			}
			$eid = isset( $el['id'] ) ? (string) $el['id'] : '';
			if ( '' !== $eid && isset( $remove_lookup[ $eid ] ) ) {
				continue;
			}

			if ( ! isset( $el['settings'] ) || ! is_array( $el['settings'] ) ) {
				$el['settings'] = array();
			}

			if ( '' !== $hero_h1_id && $eid === $hero_h1_id && isset( $page_data['h1'] ) ) {
				$el['settings']['title'] = wp_strip_all_tags( (string) $page_data['h1'] );
				$found['hero_h1']        = true;
			} elseif ( '' !== $hero_sub_id && $eid === $hero_sub_id && ! empty( $page_data['hero_subtitle'] ) ) {
				$el['settings']['title'] = wp_strip_all_tags( (string) $page_data['hero_subtitle'] );
				$found['hero_subtitle']  = true;
			} elseif ( '' !== $content_id && $eid === $content_id && isset( $page_data['body_html'] ) ) {
				$widget_type = isset( $el['widgetType'] ) ? (string) $el['widgetType'] : '';
				$content_key = ( 'html' === $widget_type ) ? 'html' : 'editor';
				$raw_html    = (string) $page_data['body_html'];
				if ( 'html' === $widget_type ) {
					$raw_html = self::ensure_template_section_wrappers( $raw_html );
				}
				$el['settings'][ $content_key ] = wp_kses_post( $raw_html );
				$found['content']               = true;
			} elseif ( '' !== $cta_h_id && $eid === $cta_h_id && ! empty( $page_data['cta_heading'] ) ) {
				$el['settings']['title'] = wp_strip_all_tags( (string) $page_data['cta_heading'] );
				$found['cta_heading']    = true;
			} elseif ( '' !== $cta_c_id && $eid === $cta_c_id && ! empty( $page_data['cta_html'] ) ) {
				$widget_type = isset( $el['widgetType'] ) ? (string) $el['widgetType'] : '';
				$content_key = ( 'html' === $widget_type ) ? 'html' : 'editor';
				$el['settings'][ $content_key ] = wp_kses_post( (string) $page_data['cta_html'] );
				$found['cta_content']           = true;
			}

			if ( ! empty( $el['elements'] ) && is_array( $el['elements'] ) ) {
				$el['elements'] = self::inject_content( $el['elements'], $widgets, $remove_ids, $page_data, $found );
			}

			$out[] = $el;
		}
		return $out;
	}

	/**
	 * Persist Elementor metadata onto a newly created WordPress page and regenerate CSS cache.
	 *
	 * @param int    $post_id       New WordPress page ID.
	 * @param array  $elements      Updated Elementor elements array.
	 * @param array  $template_meta Template metadata array.
	 * @return bool|WP_Error True on success, WP_Error on JSON encoding failure.
	 */
	public static function save_to_post( $post_id, array $elements, array $template_meta ) {
		$json = wp_json_encode( $elements );
		if ( false === $json || '' === $json ) {
			return new WP_Error( 'wcm_elementor_encode_failed', 'Failed to JSON-encode _elementor_data.' );
		}

		// WordPress unslashes post meta on save; wp_slash preserves JSON escaping.
		update_post_meta( $post_id, '_elementor_data', wp_slash( $json ) );
		update_post_meta( $post_id, '_elementor_edit_mode', 'builder' );
		update_post_meta( $post_id, '_elementor_template_type', 'wp-page' );
		update_post_meta( $post_id, '_elementor_version', $template_meta['elementor_version'] );

		if ( ! empty( $template_meta['page_settings'] ) ) {
			update_post_meta( $post_id, '_elementor_page_settings', $template_meta['page_settings'] );
		}

		if ( ! empty( $template_meta['page_template'] ) ) {
			update_post_meta( $post_id, '_wp_page_template', sanitize_text_field( $template_meta['page_template'] ) );
		}

		// Regenerate Elementor CSS cache for the new page if Elementor is active.
		if ( class_exists( '\Elementor\Core\Files\CSS\Post' ) ) {
			$css_file = \Elementor\Core\Files\CSS\Post::create( $post_id );
			if ( $css_file ) {
				$css_file->update();
			}
		}

		return true;
	}

	/**
	 * Ensure HTML widget content matches the template's h2 / .green-bg.text-white /
	 * .black-bg.text-white + .contact-btns structure (idempotent if already formatted).
	 *
	 * @param string $html Extracted body HTML.
	 * @return string Formatted HTML.
	 */
	public static function ensure_template_section_wrappers( $html ) {
		if ( false !== strpos( $html, 'green-bg' ) || false !== strpos( $html, 'black-bg' ) ) {
			return $html;
		}

		// Promote h3 -> h2 if no h2 exists yet.
		if ( false === stripos( $html, '<h2' ) && false !== stripos( $html, '<h3' ) ) {
			$html = preg_replace( '/<(\/?)h3(\b[^>]*)>/i', '<$1h2$2>', $html );
		}

		$parts = preg_split( '/(?=<h2\b[^>]*>)/i', trim( $html ), -1, PREG_SPLIT_NO_EMPTY );
		if ( ! is_array( $parts ) || empty( $parts ) ) {
			return $html;
		}

		$contact_btns = '<div class="contact-btns">' . "\n"
			. '<a class="btn-green" href="/contact/">Request a Free Estimate</a>' . "\n"
			. '<a class="btn-white" href="/general-tree-services/">Our Services</a>' . "\n"
			. '</div>';

		$out = array();
		foreach ( $parts as $section ) {
			$sec = trim( $section );
			if ( preg_match( '/^<h2\b[^>]*>(.*?)<\/h2>/is', $sec, $m ) ) {
				$heading = strtolower( trim( wp_strip_all_tags( $m[1] ) ) );
				if ( false !== strpos( $heading, 'why choose' ) ) {
					$out[] = '<div class="green-bg text-white">' . "\n" . $sec . "\n</div>";
					continue;
				}
				if ( false !== strpos( $heading, 'contact us' ) ) {
					$out[] = '<div class="black-bg text-white">' . "\n" . $sec . "\n" . $contact_btns . "\n</div>";
					continue;
				}
			}
			$out[] = $sec;
		}

		return implode( "\n", $out );
	}

	/**
	 * Safely find and replace strings inside decoded _elementor_data JSON (and post_content)
	 * across all pages, then regenerate Elementor CSS cache.
	 *
	 * @param string $search  Exact string to search for (unescaped HTML).
	 * @param string $replace Replacement string.
	 * @param bool   $dry_run When true, reports matches without modifying the database.
	 * @return array Report with scanned, matched, updated, and page_ids.
	 */
	public static function bulk_replace_in_elementor_pages( $search, $replace, $dry_run = true ) {
		$search  = (string) $search;
		$replace = (string) $replace;
		if ( '' === $search || $search === $replace ) {
			return array(
				'error' => 'Search string must be non-empty and different from replacement.',
			);
		}

		$page_ids = get_posts(
			array(
				'post_type'      => 'page',
				'post_status'    => array( 'publish', 'draft', 'pending', 'private', 'future' ),
				'posts_per_page' => -1,
				'fields'         => 'ids',
				'no_found_rows'  => true,
			)
		);

		$matched_ids = array();
		$updated_ids = array();

		foreach ( $page_ids as $pid ) {
			$pid          = (int) $pid;
			$el_changed   = false;
			$body_changed = false;

			$raw_el = get_post_meta( $pid, '_elementor_data', true );
			if ( is_string( $raw_el ) && '' !== $raw_el ) {
				$elements = json_decode( $raw_el, true );
				if ( is_array( $elements ) ) {
					$updated_el = self::recursive_string_replace( $elements, $search, $replace, $el_changed );
					if ( $el_changed && ! $dry_run ) {
						$encoded = wp_json_encode( $updated_el );
						if ( false !== $encoded ) {
							update_post_meta( $pid, '_elementor_data', wp_slash( $encoded ) );
							if ( class_exists( '\Elementor\Core\Files\CSS\Post' ) ) {
								$css_file = \Elementor\Core\Files\CSS\Post::create( $pid );
								if ( $css_file ) {
									$css_file->update();
								}
							}
						}
					}
				}
			}

			$post_content = get_post_field( 'post_content', $pid );
			if ( is_string( $post_content ) && false !== strpos( $post_content, $search ) ) {
				$body_changed = true;
				if ( ! $dry_run ) {
					wp_update_post(
						array(
							'ID'           => $pid,
							'post_content' => str_replace( $search, $replace, $post_content ),
						)
					);
				}
			}

			if ( $el_changed || $body_changed ) {
				$matched_ids[] = $pid;
				if ( ! $dry_run ) {
					$updated_ids[] = $pid;
				}
			}
		}

		if ( ! $dry_run && ! empty( $updated_ids ) ) {
			self::clear_global_cache();
		}

		return array(
			'dry_run'      => (bool) $dry_run,
			'search'       => $search,
			'replace'      => $replace,
			'scanned'      => count( $page_ids ),
			'matched'      => count( $matched_ids ),
			'updated'      => count( $updated_ids ),
			'matched_ids'  => $matched_ids,
		);
	}

	/**
	 * Find and replace inside ALL post meta values on pages and blog posts
	 * (JSON, PHP-serialized, or plain text). Handles JSON-escaped matches such as
	 * href=\"\/old\/\" as well as raw matches.
	 *
	 * @param string $search  Exact string to search for (unescaped).
	 * @param string $replace Replacement string.
	 * @param bool   $dry_run When true, reports matches without writing.
	 * @return array Report with matched rows, updated rows, and counts per meta key.
	 */
	public static function bulk_replace_post_meta( $search, $replace, $dry_run = true ) {
		global $wpdb;

		$search  = (string) $search;
		$replace = (string) $replace;
		if ( '' === $search || $search === $replace ) {
			return array(
				'error' => 'Search string must be non-empty and different from replacement.',
			);
		}

		$json_escaped = substr( wp_json_encode( $search ), 1, -1 );
		$like_raw     = '%' . $wpdb->esc_like( $search ) . '%';
		$like_json    = '%' . $wpdb->esc_like( $json_escaped ) . '%';

		$rows = $wpdb->get_results(
			$wpdb->prepare(
				"SELECT pm.meta_id, pm.post_id, pm.meta_key, pm.meta_value
				 FROM {$wpdb->postmeta} pm
				 INNER JOIN {$wpdb->posts} p ON p.ID = pm.post_id
				 WHERE p.post_type IN ('page', 'post')
				 AND p.post_status NOT IN ('trash', 'auto-draft')
				 AND (pm.meta_value LIKE %s OR pm.meta_value LIKE %s)",
				$like_raw,
				$like_json
			)
		);

		$by_key      = array();
		$match_posts = array();
		$updated     = 0;
		$upd_posts   = array();

		foreach ( (array) $rows as $row ) {
			$value     = (string) $row->meta_value;
			$new_value = null;

			$decoded = json_decode( $value, true );
			if ( is_array( $decoded ) ) {
				$changed = false;
				$out     = self::recursive_string_replace( $decoded, $search, $replace, $changed );
				if ( $changed ) {
					$encoded   = wp_json_encode( $out );
					$new_value = false !== $encoded ? $encoded : null;
				}
			} elseif ( is_serialized( $value ) ) {
				$data    = maybe_unserialize( $value );
				$changed = false;
				$out     = self::recursive_string_replace( $data, $search, $replace, $changed );
				if ( $changed ) {
					$new_value = $out;
				}
			} elseif ( false !== strpos( $value, $search ) ) {
				$new_value = str_replace( $search, $replace, $value );
			}

			if ( null === $new_value ) {
				continue;
			}

			$by_key[ $row->meta_key ]         = ( $by_key[ $row->meta_key ] ?? 0 ) + 1;
			$match_posts[ (int) $row->post_id ] = true;

			if ( $dry_run ) {
				continue;
			}

			$store = is_string( $new_value ) ? wp_slash( $new_value ) : $new_value;
			update_post_meta( (int) $row->post_id, $row->meta_key, $store );
			$updated++;
			$upd_posts[ (int) $row->post_id ] = true;

			if ( '_elementor_data' === $row->meta_key && class_exists( '\Elementor\Core\Files\CSS\Post' ) ) {
				$css_file = \Elementor\Core\Files\CSS\Post::create( (int) $row->post_id );
				if ( $css_file ) {
					$css_file->update();
				}
			}
		}

		if ( ! $dry_run && $updated > 0 ) {
			self::clear_global_cache();
		}

		ksort( $by_key );

		return array(
			'dry_run'         => (bool) $dry_run,
			'search'          => $search,
			'replace'         => $replace,
			'meta_rows'       => count( $rows ),
			'matched_rows'    => array_sum( $by_key ),
			'matched_posts'   => count( $match_posts ),
			'updated_rows'    => $updated,
			'updated_posts'   => count( $upd_posts ),
			'matched_by_key'  => $by_key,
		);
	}

	private static function recursive_string_replace( $data, $search, $replace, &$changed ) {
		if ( is_string( $data ) ) {
			if ( false !== strpos( $data, $search ) ) {
				$changed = true;
				return str_replace( $search, $replace, $data );
			}
			return $data;
		}
		if ( is_array( $data ) ) {
			foreach ( $data as $k => $v ) {
				$data[ $k ] = self::recursive_string_replace( $v, $search, $replace, $changed );
			}
		}
		return $data;
	}

	/**
	 * Clear Elementor global CSS cache after a batch import finishes.
	 */
	public static function clear_global_cache() {
		if ( class_exists( '\Elementor\Plugin' ) && isset( \Elementor\Plugin::$instance->files_manager ) ) {
			\Elementor\Plugin::$instance->files_manager->clear_cache();
		}
	}
}

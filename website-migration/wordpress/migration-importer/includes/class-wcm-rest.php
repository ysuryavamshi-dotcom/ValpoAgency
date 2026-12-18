<?php
/**
 * Authenticated WordPress REST API endpoints for CLI-driven import & rollback.
 * Requires administrator capability (manage_options) via Application Passwords or cookie auth.
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

class WCM_REST {

	public function __construct() {
		add_action( 'rest_api_init', array( $this, 'register_routes' ) );
	}

	public function register_routes() {
		register_rest_route(
			'wcm/v1',
			'/import',
			array(
				'methods'             => 'POST',
				'callback'            => array( $this, 'handle_import' ),
				'permission_callback' => array( $this, 'check_admin_permission' ),
			)
		);

		register_rest_route(
			'wcm/v1',
			'/batches',
			array(
				'methods'             => 'GET',
				'callback'            => array( $this, 'handle_list_batches' ),
				'permission_callback' => array( $this, 'check_admin_permission' ),
			)
		);

		register_rest_route(
			'wcm/v1',
			'/rollback',
			array(
				'methods'             => 'POST',
				'callback'            => array( $this, 'handle_rollback' ),
				'permission_callback' => array( $this, 'check_admin_permission' ),
			)
		);
	}

	public function check_admin_permission() {
		return current_user_can( 'manage_options' );
	}

	public function handle_import( WP_REST_Request $request ) {
		$params = $request->get_json_params();
		if ( ! is_array( $params ) || empty( $params['pages'] ) || ! is_array( $params['pages'] ) ) {
			return new WP_Error( 'wcm_invalid_payload', 'Request JSON must include a non-empty "pages" array.', array( 'status' => 400 ) );
		}

		$options = array(
			'dry_run'            => ! empty( $params['dry_run'] ),
			'post_type'          => isset( $params['post_type'] ) && 'post' === $params['post_type'] ? 'post' : 'page',
			'category_id'        => isset( $params['category_id'] ) ? absint( $params['category_id'] ) : 1,
			'template_source'    => isset( $params['template_source'] ) ? sanitize_key( $params['template_source'] ) : 'page_id',
			'template_page_id'   => isset( $params['template_page_id'] ) ? absint( $params['template_page_id'] ) : 12330,
			'template_json'      => isset( $params['template_json'] ) ? $params['template_json'] : null,
			'page_template'      => isset( $params['page_template'] ) ? sanitize_text_field( $params['page_template'] ) : 'elementor_header_footer',
			'permalink_mode'     => isset( $params['permalink_mode'] ) ? sanitize_key( $params['permalink_mode'] ) : 'permalink_manager',
			'widgets'            => isset( $params['widgets'] ) && is_array( $params['widgets'] ) ? $params['widgets'] : array(),
			'remove_element_ids' => isset( $params['remove_element_ids'] ) && is_array( $params['remove_element_ids'] ) ? $params['remove_element_ids'] : array(),
		);

		$report = WCM_Importer::run_batch( $params['pages'], $options );
		return rest_ensure_response( $report );
	}

	public function handle_list_batches() {
		return rest_ensure_response( array( 'batches' => WCM_Importer::get_batches() ) );
	}

	public function handle_rollback( WP_REST_Request $request ) {
		$params   = $request->get_json_params();
		$batch_id = isset( $params['batch_id'] ) ? sanitize_text_field( $params['batch_id'] ) : '';
		$dry_run  = ! empty( $params['dry_run'] );

		if ( '' === $batch_id ) {
			return new WP_Error( 'wcm_missing_batch_id', 'Missing batch_id parameter.', array( 'status' => 400 ) );
		}

		$res = WCM_Importer::rollback_batch( $batch_id, $dry_run );
		if ( is_wp_error( $res ) ) {
			return $res;
		}
		return rest_ensure_response( $res );
	}
}

<?php
/**
 * Plugin Name: Website Content Migration Importer (Elementor + Rank Math)
 * Description: Safely imports extracted service page JSON into WordPress draft pages by cloning an Elementor template page or JSON, preserving all template design settings, setting Rank Math SEO metadata, supporting Permalink Manager / hierarchical URLs, dry-run mode, batch processing, and scoped rollback.
 * Version: 1.0.0
 * Author: Website Migration Toolkit
 * Requires PHP: 7.4
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

define( 'WCM_VERSION', '1.0.0' );
define( 'WCM_PLUGIN_DIR', plugin_dir_path( __FILE__ ) );
define( 'WCM_PLUGIN_URL', plugin_dir_url( __FILE__ ) );

require_once WCM_PLUGIN_DIR . 'includes/class-wcm-elementor.php';
require_once WCM_PLUGIN_DIR . 'includes/class-wcm-importer.php';
require_once WCM_PLUGIN_DIR . 'includes/class-wcm-admin.php';
require_once WCM_PLUGIN_DIR . 'includes/class-wcm-rest.php';

add_action( 'plugins_loaded', function () {
	if ( is_admin() ) {
		new WCM_Admin();
	}
	new WCM_REST();
} );

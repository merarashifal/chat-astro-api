<?php
/**
 * Plugin Name: AstroAllAPI Chat & Voice Consultations
 * Plugin URI: https://chat.astroallapi.com
 * Description: Commercial multi-astrologer AI text & voice consultation directory and locked 1-on-1 chat drawer powered by chat.astroallapi.com.
 * Version: 1.0.0
 * Author: AstroAllAPI
 * Author URI: https://astroallapi.com
 * License: GPL2+
 */

if (!defined('ABSPATH')) {
    exit;
}

class AstroAllAPI_Chat_Client {

    const OPTION_KEY = 'astroallapi_chat_client_settings';

    public static function init() {
        add_action('admin_menu', [__CLASS__, 'register_admin_menu']);
        add_action('admin_init', [__CLASS__, 'register_settings']);
        add_action('wp_enqueue_scripts', [__CLASS__, 'enqueue_sdk']);
        add_shortcode('astro_chat_directory', [__CLASS__, 'shortcode_directory']);
        add_shortcode('astro_chat', [__CLASS__, 'shortcode_trigger']);
        register_activation_hook(__FILE__, [__CLASS__, 'on_activate']);
    }

    public static function get_settings() {
        $defaults = [
            'platform_url'      => 'https://chat.astroallapi.com',
            'public_key'        => '',
            'secret_key'        => '',
            'default_lang'      => 'en',
            'floating_enabled'  => 1,
            'floating_slug'     => '',
        ];
        $saved = get_option(self::OPTION_KEY, []);
        if (!is_array($saved)) {
            $saved = [];
        }
        return array_merge($defaults, $saved);
    }

    public static function on_activate() {
        self::ensure_directory_page();
    }

    public static function ensure_directory_page() {
        $existing = get_page_by_path('talk-to-astrologer');
        if ($existing) {
            return $existing->ID;
        }
        return wp_insert_post([
            'post_title'   => 'Talk to Astrologer',
            'post_name'    => 'talk-to-astrologer',
            'post_content' => '[astro_chat_directory]',
            'post_status'  => 'publish',
            'post_type'    => 'page',
        ]);
    }

    public static function register_admin_menu() {
        add_options_page(
            'AstroAllAPI Chat',
            'AstroAllAPI Chat',
            'manage_options',
            'astroallapi-chat-client',
            [__CLASS__, 'render_settings_page']
        );
    }

    public static function register_settings() {
        register_setting('astroallapi_chat_client_group', self::OPTION_KEY, [__CLASS__, 'sanitize_settings']);
    }

    public static function sanitize_settings($input) {
        return [
            'platform_url'     => untrailingslashit(esc_url_raw($input['platform_url'] ?? 'https://chat.astroallapi.com')),
            'public_key'       => sanitize_text_field($input['public_key'] ?? ''),
            'secret_key'       => sanitize_text_field($input['secret_key'] ?? ''),
            'default_lang'     => in_array($input['default_lang'] ?? 'en', ['en', 'hi'], true) ? $input['default_lang'] : 'en',
            'floating_enabled' => !empty($input['floating_enabled']) ? 1 : 0,
            'floating_slug'    => sanitize_text_field($input['floating_slug'] ?? ''),
        ];
    }

    public static function render_settings_page() {
        if (!current_user_can('manage_options')) {
            return;
        }
        if (isset($_POST['create_directory_page']) && check_admin_referer('astro_create_dir_page')) {
            self::ensure_directory_page();
            echo '<div class="notice notice-success"><p>/talk-to-astrologer/ directory page is ready.</p></div>';
        }
        $opts = self::get_settings();
        ?>
        <div class="wrap">
            <h1>AstroAllAPI Chat &amp; Voice Client Settings</h1>
            <p>Manage astrologers, Google Cloud voices, end-user pricing, and cumulative credits in your <a href="<?php echo esc_url($opts['platform_url'] . '/dashboard'); ?>" target="_blank">Chat.AstroAllAPI.com Partner Studio</a>.</p>
            <form method="post" action="options.php">
                <?php settings_fields('astroallapi_chat_client_group'); ?>
                <table class="form-table">
                    <tr>
                        <th scope="row">Platform URL</th>
                        <td><input type="url" name="<?php echo esc_attr(self::OPTION_KEY); ?>[platform_url]" value="<?php echo esc_attr($opts['platform_url']); ?>" class="regular-text" /></td>
                    </tr>
                    <tr>
                        <th scope="row">Publishable Key (pk_live_...)</th>
                        <td><input type="text" name="<?php echo esc_attr(self::OPTION_KEY); ?>[public_key]" value="<?php echo esc_attr($opts['public_key']); ?>" class="regular-text code" required /></td>
                    </tr>
                    <tr>
                        <th scope="row">Secret Key (sk_live_..., Optional)</th>
                        <td><input type="password" name="<?php echo esc_attr(self::OPTION_KEY); ?>[secret_key]" value="<?php echo esc_attr($opts['secret_key']); ?>" class="regular-text code" /></td>
                    </tr>
                    <tr>
                        <th scope="row">Default Language</th>
                        <td>
                            <select name="<?php echo esc_attr(self::OPTION_KEY); ?>[default_lang]">
                                <option value="en" <?php selected($opts['default_lang'], 'en'); ?>>English (en)</option>
                                <option value="hi" <?php selected($opts['default_lang'], 'hi'); ?>>Hindi (hi)</option>
                            </select>
                        </td>
                    </tr>
                    <tr>
                        <th scope="row">Floating Consultation Button</th>
                        <td>
                            <label><input type="checkbox" name="<?php echo esc_attr(self::OPTION_KEY); ?>[floating_enabled]" value="1" <?php checked($opts['floating_enabled'], 1); ?> /> Show floating chat button site-wide</label>
                        </td>
                    </tr>
                    <tr>
                        <th scope="row">Default Astrologer Slug (Optional)</th>
                        <td><input type="text" name="<?php echo esc_attr(self::OPTION_KEY); ?>[floating_slug]" value="<?php echo esc_attr($opts['floating_slug']); ?>" placeholder="maa-niyati" class="regular-text" /></td>
                    </tr>
                </table>
                <?php submit_button('Save Plugin Configuration'); ?>
            </form>
            <hr />
            <form method="post">
                <?php wp_nonce_field('astro_create_dir_page'); ?>
                <p><strong>Shortcodes:</strong> Use <code>[astro_chat_directory]</code> on <code>/talk-to-astrologer/</code> or <code>[astro_chat slug="maa-niyati" label="Talk Now"]</code> anywhere.</p>
                <button type="submit" name="create_directory_page" value="1" class="button button-secondary">Ensure /talk-to-astrologer/ Page Exists</button>
            </form>
        </div>
        <?php
    }

    public static function enqueue_sdk() {
        $opts = self::get_settings();
        if (empty($opts['public_key'])) {
            return;
        }
        $user_id = is_user_logged_in() ? ('wp_user_' . get_current_user_id()) : '';
        $user_name = is_user_logged_in() ? wp_get_current_user()->display_name : '';

        wp_enqueue_script(
            'astroallapi-chat-sdk',
            $opts['platform_url'] . '/sdk/astro-chat.js',
            [],
            '1.0.0',
            true
        );

        $inline_cfg = wp_json_encode([
            'baseUrl'            => $opts['platform_url'],
            'apiKey'             => $opts['public_key'],
            'externalUserId'     => $user_id,
            'name'               => $user_name,
            'lang'               => $opts['default_lang'],
            'floating'           => !empty($opts['floating_enabled']),
            'floatingAstrologer' => $opts['floating_slug'],
        ]);
        wp_add_inline_script(
            'astroallapi-chat-sdk',
            "window.addEventListener('DOMContentLoaded', function(){ if(window.AstroChat){ window.AstroChat.init({$inline_cfg}); } });",
            'after'
        );
    }

    public static function shortcode_directory() {
        return '<div data-astro-directory></div>';
    }

    public static function shortcode_trigger($atts) {
        $a = shortcode_atts([
            'slug'  => '',
            'label' => 'Consult Astrologer',
        ], $atts);
        $slug = esc_attr($a['slug']);
        $label = esc_html($a['label']);
        return '<button type="button" class="button astroallapi-open-btn" onclick="if(window.AstroChat){window.AstroChat.open(\'' . esc_js($slug) . '\');}">' . $label . '</button>';
    }
}

AstroAllAPI_Chat_Client::init();

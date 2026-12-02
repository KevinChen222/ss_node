#!/usr/bin/env python3
"""Cover Navidrome music-server reverse-proxy mode in deploy.sh."""
import base64
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request

REPO = Path(__file__).resolve().parents[1]

BASE_HARNESS = r'''
source "$REPO/deploy.sh"
trap - ERR INT TERM
'''


def _local_navidrome_reachable():
    try:
        with socket.create_connection(('127.0.0.1', 4533), timeout=1.0):
            return True
    except OSError:
        return False


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class NavidromeProxyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='proxyall-navidrome-test-')
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def run_bash(self, body, *args, env=None, input_text=None, expect_ok=True):
        run_env = dict(os.environ, REPO=str(REPO), WORK=str(self.work))
        if env:
            run_env.update(env)
        result = subprocess.run(
            ['bash', '-eu', '-o', 'pipefail', '-c', BASE_HARNESS + '\n' + body, 'test', *args],
            cwd=self.work,
            env=run_env,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=20,
        )
        if expect_ok:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def generate_config(self, cli_args, modern_http2='yes', ipv6='no', extra_setup=''):
        conf_dir = self.work / 'conf.d'
        conf_dir.mkdir(exist_ok=True)
        body = f'''
ensure_http_include() {{ :; }}
backup_file() {{ :; }}
ipv6_stack_available() {{ [[ "{ipv6}" == yes ]]; }}
nginx_supports_http2_directive() {{ [[ "{modern_http2}" == yes ]]; }}
stage_file_install() {{
    local src=$1 dst=$2
    cp "$src" "$WORK/conf.d/$(basename "$dst")"
}}
log_success() {{ :; }}
resolver='1.1.1.1 8.8.8.8'
reset_proxy_inputs
parse_arguments "$@"
{extra_setup}
format_cert_domain=${{cert_domain:-$you_domain}}
generate_nginx_config
'''
        self.run_bash(body, *cli_args)
        site_confs = [
            p for p in sorted(conf_dir.glob('*.conf'))
            if p.name != '00-emby-connection-map.conf'
        ]
        self.assertEqual(len(site_confs), 1, f'Expected 1 site config, got {site_confs}')
        return site_confs[0], site_confs[0].read_text()

    def assert_balanced_braces(self, config_text):
        depth = 0
        for line_no, raw in enumerate(config_text.splitlines(), 1):
            stripped = raw.strip()
            if stripped.startswith('#'):
                continue
            for ch in stripped:
                if ch == '{':
                    depth += 1
                elif ch == '}':
                    depth -= 1
                    self.assertGreaterEqual(depth, 0, f'Negative brace depth at line {line_no}: {raw}')
        self.assertEqual(depth, 0, f'Unbalanced braces in generated Nginx config (depth={depth})')

    # --- CLI & Menu Tests ---

    def test_cli_parse_navidrome_loopback_and_remote_and_haproxy(self):
        result = self.run_bash(r'''
reset_proxy_inputs
parse_arguments --navidrome -y https://music.example.com -r http://127.0.0.1:4533 --frontend-mode haproxy
printf '%s|%s|%s|%s|%s\n' "$proxy_mode" "$you_domain" "$r_domain" "$r_frontend_port" "$frontend_mode"

reset_proxy_inputs
parse_arguments --navidrome -y https://music.example.com:8443/music -r https://remote.music.example:4533 --sni-router
printf '%s|%s|%s|%s|%s|%s\n' "$proxy_mode" "$you_domain" "$you_domain_path" "$r_domain" "$r_frontend_port" "$frontend_mode"
''')
        lines = result.stdout.strip().splitlines()
        self.assertEqual(lines[0], 'navidrome|music.example.com|127.0.0.1|4533|haproxy')
        self.assertEqual(lines[1], 'navidrome|music.example.com|/music|remote.music.example|4533|haproxy')

    def test_cli_navidrome_conflicts_with_local_service_and_stream_domain(self):
        self.run_bash(r'''
reset_proxy_inputs
parse_arguments --navidrome --local-service -y https://music.example.com -r http://127.0.0.1:4533
''', expect_ok=False)

        self.run_bash(r'''
reset_proxy_inputs
parse_arguments --local-service --navidrome -y https://music.example.com -r http://127.0.0.1:4533
''', expect_ok=False)

        self.run_bash(r'''
reset_proxy_inputs
parse_arguments --navidrome -y https://music.example.com -r http://127.0.0.1:4533 -s https://cdn.example.com
validate_navidrome_upstream
''', expect_ok=False)

        # Verify navidrome accepts both loopback and remote upstreams, while local rejects remote
        self.run_bash(r'''
reset_proxy_inputs
parse_arguments --navidrome -y https://music.example.com -r http://127.0.0.1:4533
validate_navidrome_upstream

reset_proxy_inputs
parse_arguments --navidrome -y https://music.example.com -r https://music.remote.example:4533
validate_navidrome_upstream
''')
        self.run_bash(r'''
reset_proxy_inputs
parse_arguments --local-service -y https://app.example.com -r https://remote.example:3000
validate_local_service_upstream
''', expect_ok=False)

    def test_show_help_documents_navidrome(self):
        result = self.run_bash('show_help')
        self.assertIn('--navidrome', result.stdout)
        self.assertIn('Navidrome', result.stdout)

    def test_main_menu_dispatches_navidrome_emby_and_local(self):
        for choice, expected_mode in (('1', 'emby'), ('2', 'local'), ('3', 'navidrome')):
            with self.subTest(choice=choice, expected_mode=expected_mode):
                result = self.run_bash(r'''
QUICK_COMMAND_PATH=/nonexistent
pause_for_menu() { :; }
run_proxy_deployment() { printf 'DEPLOY_MODE=%s\n' "$proxy_mode"; }
main_menu
''', input_text=f'{choice}\n')
                self.assertIn('添加 Navidrome 音乐服反代', result.stdout)
                self.assertIn(f'DEPLOY_MODE={expected_mode}', result.stdout)

        result = self.run_bash(r'''
QUICK_COMMAND_PATH=/nonexistent
pause_for_menu() { :; }
link_transfer_menu() { printf 'CALLED=transfer\n'; }
manage_existing_link() { printf 'CALLED=manage\n'; }
main_menu
''', input_text='4\n5\n0\n')
        self.assertIn('CALLED=transfer', result.stdout)
        self.assertIn('CALLED=manage', result.stdout)

    # --- Nginx Config Generation Tests ---

    def test_navidrome_loopback_root_direct_config(self):
        conf_path, cfg = self.generate_config([
            '--navidrome',
            '-y', 'https://music.test',
            '-r', 'http://127.0.0.1:4533',
        ])
        self.assertEqual(conf_path.name, 'music.test.443.conf')
        self.assert_balanced_braces(cfg)

        # Metadata
        self.assertIn('# Generated by deploy-stream-domains.sh', cfg)
        self.assertIn('# nginxproxy-link-version: 1', cfg)
        self.assertIn('# nginxproxy-mode: navidrome', cfg)
        self.assertIn('# nginxproxy-frontend: https://music.test:443', cfg)
        self.assertIn('# nginxproxy-main: http://127.0.0.1:4533', cfg)
        self.assertNotIn('# nginxproxy-stream:', cfg)

        # Must NOT have Emby-specific blocks
        self.assertNotIn('location = / {', cfg)
        self.assertNotIn('<title>Welcome</title>', cfg)
        self.assertNotIn('# nginxproxy-web-guard-begin', cfg)
        self.assertNotIn('/__emby_stream/', cfg)

        # Loopback upstream specifics
        self.assertIn("set $navidrome_upstream 'http://127.0.0.1:4533';", cfg)
        self.assertIn('proxy_pass $navidrome_upstream;', cfg)
        self.assertIn('proxy_set_header Host $host;', cfg)
        self.assertIn('proxy_connect_timeout 10s;', cfg)
        self.assertNotIn('proxy_ssl_name ', cfg)
        self.assertNotIn('X-Forwarded-Prefix', cfg)

        # Music server streaming / seek / SSE / WS optimizations
        for directive in (
            'proxy_http_version 1.1;',
            'proxy_ssl_server_name on;',
            'proxy_set_header Upgrade $http_upgrade;',
            'proxy_set_header Connection $emby_connection_upgrade;',
            'proxy_set_header X-Real-IP $remote_addr;',
            'proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;',
            'proxy_set_header X-Forwarded-Proto $scheme;',
            'proxy_set_header X-Forwarded-Host $host;',
            'proxy_set_header X-Forwarded-Port $emby_public_port;',
            'proxy_set_header Range $http_range;',
            'proxy_set_header If-Range $http_if_range;',
            'proxy_force_ranges on;',
            'proxy_buffering off;',
            'proxy_request_buffering off;',
            'proxy_max_temp_file_size 0;',
            'proxy_cache off;',
            'add_header X-Accel-Buffering no;',
            'proxy_send_timeout 3600s;',
            'proxy_read_timeout 3600s;',
            "proxy_redirect 'http://127.0.0.1:4533/' '$scheme://$emby_public_host:$emby_public_port/';",
        ):
            self.assertIn(directive, cfg)

        # Connection upgrade map must be staged alongside
        map_conf = self.work / 'conf.d' / '00-emby-connection-map.conf'
        self.assertTrue(map_conf.exists())
        self.assertIn('$emby_connection_upgrade', map_conf.read_text())

    def test_navidrome_remote_https_upstream_config(self):
        _, cfg = self.generate_config([
            '--navidrome',
            '-y', 'https://music.test',
            '-r', 'https://music.example.com:4533',
        ])
        self.assert_balanced_braces(cfg)
        self.assertIn('# nginxproxy-mode: navidrome', cfg)
        self.assertIn("set $navidrome_upstream 'https://music.example.com:4533';", cfg)
        self.assertIn('proxy_set_header Host $proxy_host;', cfg)
        self.assertIn('proxy_connect_timeout 60s;', cfg)
        self.assertIn('proxy_ssl_server_name on;', cfg)
        self.assertIn("proxy_ssl_name 'music.example.com';", cfg)
        self.assertIn('proxy_ssl_verify on;', cfg)
        self.assertIn(
            "proxy_redirect 'https://music.example.com:4533/' '$scheme://$emby_public_host:$emby_public_port/';",
            cfg,
        )

    def test_navidrome_remote_https_default_port_and_flags(self):
        _, cfg = self.generate_config([
            '--navidrome',
            '-y', 'https://music.test',
            '-r', 'https://music.example.com',
            '--no-upstream-tls-verify',
        ])
        self.assert_balanced_braces(cfg)
        self.assertIn('# nginxproxy-upstream-tls-verify: no', cfg)
        self.assertNotIn('proxy_ssl_verify on;', cfg)
        self.assertIn("proxy_ssl_name 'music.example.com';", cfg)
        self.assertIn(
            "proxy_redirect 'https://music.example.com:443/' '$scheme://$emby_public_host:$emby_public_port/';",
            cfg,
        )
        self.assertIn(
            "proxy_redirect 'https://music.example.com/' '$scheme://$emby_public_host:$emby_public_port/';",
            cfg,
        )

        # Remote HTTPS IP upstream should NOT emit proxy_ssl_name
        (self.work / 'conf.d').mkdir(exist_ok=True)
        for old in (self.work / 'conf.d').glob('*.conf'):
            old.unlink()
        _, ip_cfg = self.generate_config([
            '--navidrome',
            '-y', 'https://music.test',
            '-r', 'https://203.0.113.10:4533',
            '--no-proxy-redirect',
        ])
        self.assert_balanced_braces(ip_cfg)
        self.assertIn('# nginxproxy-no-proxy-redirect: yes', ip_cfg)
        self.assertNotIn('proxy_ssl_name ', ip_cfg)
        self.assertNotIn('proxy_redirect ', ip_cfg)

    def test_navidrome_subpath_config_and_redirects(self):
        _, cfg = self.generate_config([
            '--navidrome',
            '-y', 'https://music.test/music',
            '-r', 'http://127.0.0.1:4533',
        ])
        self.assert_balanced_braces(cfg)
        self.assertIn('# nginxproxy-frontend: https://music.test:443/music', cfg)
        self.assertIn('location = "/music" {', cfg)
        self.assertIn('return 308 "/music/$is_args$args";', cfg)
        self.assertIn('location "/music/" {', cfg)
        self.assertIn('rewrite ^/music/(.*)$ "/$1" break;', cfg)
        self.assertIn("proxy_set_header X-Forwarded-Prefix '/music';", cfg)
        self.assertIn(
            "proxy_redirect 'http://127.0.0.1:4533/' '$scheme://$emby_public_host:$emby_public_port/music/';",
            cfg,
        )
        self.assertIn("proxy_redirect '/music/' '/music/';", cfg)
        self.assertIn("proxy_redirect '/' '/music/';", cfg)

    def test_navidrome_subpath_with_upstream_base_path(self):
        _, cfg = self.generate_config([
            '--navidrome',
            '-y', 'https://music.test/music',
            '-r', 'http://127.0.0.1:4533/navidrome',
        ])
        self.assert_balanced_braces(cfg)
        self.assertIn('rewrite ^/music/(.*)$ "/navidrome/$1" break;', cfg)
        self.assertIn("proxy_redirect '/navidrome/' '/music/';", cfg)
        self.assertIn(
            "proxy_redirect 'http://127.0.0.1:4533/navidrome/' '$scheme://$emby_public_host:$emby_public_port/music/';",
            cfg,
        )

    def test_navidrome_haproxy_shared_443_mode(self):
        _, cfg = self.generate_config([
            '--navidrome',
            '-y', 'https://music.test',
            '-r', 'http://127.0.0.1:4533',
            '--frontend-mode', 'haproxy',
        ])
        self.assert_balanced_braces(cfg)
        self.assertIn('# sb-sni-router: music.test nginx-proxy 8444', cfg)
        self.assertIn('listen 127.0.0.1:8444 ssl proxy_protocol;', cfg)
        self.assertIn('http2 on;', cfg)
        self.assertIn('set_real_ip_from 127.0.0.1;', cfg)
        self.assertIn('real_ip_header proxy_protocol;', cfg)
        self.assertIn('server_name music.test;', cfg)

    # --- Lifecycle & Regression Tests ---

    def test_lifecycle_discover_show_export_import_edit_and_regressions(self):
        conf_dir = self.work / 'conf.d'
        conf_dir.mkdir()

        # Generate all 3 modes in the same conf.d directory
        setup_script = r'''
ensure_http_include() { :; }
backup_file() { :; }
ipv6_stack_available() { return 1; }
nginx_supports_http2_directive() { return 0; }
stage_file_install() { cp "$1" "$WORK/conf.d/$(basename "$2")"; }
log_success() { :; }
resolver='1.1.1.1 8.8.8.8'

# 1. Navidrome (loopback + haproxy)
reset_proxy_inputs
parse_arguments --navidrome -y https://nav.test/music -r http://127.0.0.1:4533 --frontend-mode haproxy --no-upstream-tls-verify
format_cert_domain=$you_domain
generate_nginx_config

# 2. Navidrome (remote HTTPS)
reset_proxy_inputs
parse_arguments --navidrome -y https://nav-remote.test -r https://music.example.com:4533
format_cert_domain=$you_domain
generate_nginx_config

# 3. Emby (with stream origin + web guard)
reset_proxy_inputs
parse_arguments -y https://emby.test -r https://origin.emby.test:443 -s https://cdn.emby.test:443
emby_web_access=deny
format_cert_domain=$you_domain
generate_nginx_config

# 4. Local service
reset_proxy_inputs
parse_arguments --local-service -y https://app.test -r http://127.0.0.1:3000
format_cert_domain=$you_domain
generate_nginx_config
'''
        self.run_bash(setup_script)

        # Verify Emby and Local regression expectations
        emby_cfg = (conf_dir / 'emby.test.443.conf').read_text()
        self.assertIn('# nginxproxy-mode: emby', emby_cfg)
        self.assertIn('location = / {', emby_cfg)
        self.assertIn('# nginxproxy-web-guard-begin', emby_cfg)
        self.assertIn('location ^~ /__emby_stream/1/ {', emby_cfg)
        self.assertIn("set $emby_main_upstream 'https://origin.emby.test:443';", emby_cfg)
        self.assert_balanced_braces(emby_cfg)

        local_cfg = (conf_dir / 'app.test.443.conf').read_text()
        self.assertIn('# nginxproxy-mode: local', local_cfg)
        self.assertIn("set $local_service_upstream 'http://127.0.0.1:3000';", local_cfg)
        self.assertIn('proxy_set_header Host $host;', local_cfg)
        self.assertIn('proxy_connect_timeout 10s;', local_cfg)
        self.assertNotIn('location = / {', local_cfg)
        self.assert_balanced_braces(local_cfg)

        # Verify discover_managed_links, show_managed_links, export/decode/validate, load_managed_link_for_edit
        lifecycle = self.run_bash(r'''
discover_managed_links "$WORK/conf.d"
for i in "${!managed_link_configs[@]}"; do
    printf 'LINK|%s|%s|%s\n' "${managed_link_modes[$i]}" "${managed_link_frontends[$i]}" "${managed_link_mains[$i]}"
done

show_managed_links "$WORK/conf.d"

payload=$(build_link_export_payload "$WORK/conf.d")
printf 'PAYLOAD=%s\n' "$payload"
encoded=$(printf '%s' "$payload" | base64 | tr -d '\r\n')
decoded=$(decode_transfer_payload "$encoded")
validate_transfer_payload_urls "$decoded"

# Load the nav.test link for edit and check restored state
for i in "${!managed_link_frontends[@]}"; do
    if [[ ${managed_link_frontends[$i]} == https://nav.test:443/music ]]; then
        load_managed_link_for_edit "$i"
        printf 'EDIT|%s|%s|%s|%s|%s|%s\n' \
            "$proxy_mode" "$frontend_mode" "$you_domain" "$you_domain_path" "$no_proxy_redirect" "$upstream_tls_verify"
    fi
done

# Check display_summary for navidrome
reset_proxy_inputs
parse_arguments --navidrome -y https://nav.test -r http://127.0.0.1:4533
format_cert_domain=$you_domain
display_summary
''')
        out = lifecycle.stdout
        self.assertIn('LINK|navidrome|https://nav.test:443/music|http://127.0.0.1:4533', out)
        self.assertIn('LINK|navidrome|https://nav-remote.test:443|https://music.example.com:4533', out)
        self.assertIn('LINK|emby|https://emby.test:443|https://origin.emby.test:443', out)
        self.assertIn('LINK|local|https://app.test:443|http://127.0.0.1:3000', out)
        self.assertIn('[Navidrome]', out)
        self.assertIn('[Emby]', out)
        self.assertIn('[本机]', out)
        self.assertIn('EDIT|navidrome|haproxy|nav.test|/music|no|no', out)
        self.assertIn('Navidrome 音乐服', out)

        payload_line = [ln for ln in out.splitlines() if ln.startswith('PAYLOAD=')][0]
        payload = json.loads(payload_line.split('=', 1)[1])
        modes = {item['source_frontend']: item['mode'] for item in payload['links']}
        self.assertEqual(modes['https://nav.test:443/music'], 'navidrome')
        self.assertEqual(modes['https://nav-remote.test:443'], 'navidrome')
        self.assertEqual(modes['https://emby.test:443'], 'emby')
        self.assertEqual(modes['https://app.test:443'], 'local')

    def test_validate_transfer_payload_rejects_navidrome_streams_and_remote_local(self):
        bad_navidrome = {
            'schema': 'nginxproxy-links',
            'version': 2,
            'links': [{
                'source_frontend': 'https://music.test:443',
                'main': 'http://127.0.0.1:4533',
                'mode': 'navidrome',
                'streams': ['https://cdn.example.com:443'],
                'no_proxy_redirect': False,
                'upstream_tls_verify': True,
            }],
        }
        encoded_nav = base64.b64encode(json.dumps(bad_navidrome).encode()).decode()
        self.run_bash(r'''
decoded=$(decode_transfer_payload "$1")
validate_transfer_payload_urls "$decoded"
''', encoded_nav, expect_ok=False)

        bad_local = {
            'schema': 'nginxproxy-links',
            'version': 2,
            'links': [{
                'source_frontend': 'https://app.test:443',
                'main': 'https://remote.example.com:3000',
                'mode': 'local',
                'streams': [],
                'no_proxy_redirect': False,
                'upstream_tls_verify': True,
            }],
        }
        encoded_local = base64.b64encode(json.dumps(bad_local).encode()).decode()
        self.run_bash(r'''
decoded=$(decode_transfer_payload "$1")
validate_transfer_payload_urls "$decoded"
''', encoded_local, expect_ok=False)

    def test_verify_https_frontend_allows_navidrome_redirect_and_keeps_emby_check(self):
        # Mock openssl returning TLS 1.3 + h2 + OK, and curl returning 302 (like Navidrome GET /)
        nav_result = self.run_bash(r'''
proxy_mode=navidrome
no_tls=no
frontend_mode=direct
you_domain=music.test
you_frontend_port=443
timeout() {
    cat <<'EOF'
SSL-Session:
    Protocol  : TLSv1.3
ALPN protocol: h2
    Verify return code: 0 (ok)
EOF
}
curl() {
    printf 'HTTP/2 302 \r\nlocation: /app/\r\n\r\n'
}
verify_https_frontend
''')
        self.assertIn('TLS 1.3', nav_result.stderr)

        # In emby mode, 302 on root MUST still fail Reality compatibility check
        self.run_bash(r'''
proxy_mode=emby
no_tls=no
frontend_mode=direct
you_domain=emby.test
you_frontend_port=443
timeout() {
    cat <<'EOF'
SSL-Session:
    Protocol  : TLSv1.3
ALPN protocol: h2
    Verify return code: 0 (ok)
EOF
}
curl() {
    printf 'HTTP/2 302 \r\nlocation: /web/index.html\r\n\r\n'
}
verify_https_frontend
''', expect_ok=False)

    # --- Live Local Navidrome Validation ---

    @unittest.skipUnless(_local_navidrome_reachable(), 'Local Navidrome (127.0.0.1:4533) not reachable')
    def test_live_local_navidrome_http_behaviors(self):
        opener = urllib.request.build_opener(_NoRedirectHandler())

        # GET / -> 302 /app/
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            opener.open('http://127.0.0.1:4533/', timeout=5)
        self.assertEqual(ctx.exception.code, 302)
        self.assertEqual(ctx.exception.headers.get('Location'), '/app/')

        # HEAD / -> 405 Method Not Allowed
        head_req = urllib.request.Request('http://127.0.0.1:4533/', method='HEAD')
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            opener.open(head_req, timeout=5)
        self.assertEqual(ctx.exception.code, 405)

        # GET /app/ -> 200 text/html
        with opener.open('http://127.0.0.1:4533/app/', timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn('text/html', resp.headers.get('Content-Type', ''))

        # GET /rest/ping.view -> OpenSubsonic JSON
        with opener.open('http://127.0.0.1:4533/rest/ping.view?f=json&v=1.16.1&c=test', timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode('utf-8'))
            sub = data.get('subsonic-response', {})
            self.assertEqual(sub.get('type'), 'navidrome')
            self.assertTrue(sub.get('openSubsonic'))

        # Byte-range request -> 206 Partial Content
        range_req = urllib.request.Request(
            'http://127.0.0.1:4533/app/manifest.webmanifest',
            headers={'Range': 'bytes=0-15'},
        )
        with opener.open(range_req, timeout=5) as resp:
            self.assertEqual(resp.status, 206)
            self.assertEqual(len(resp.read()), 16)
            self.assertTrue(resp.headers.get('Content-Range', '').startswith('bytes 0-15/'))


if __name__ == '__main__':
    unittest.main()

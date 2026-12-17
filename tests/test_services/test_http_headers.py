"""Tests for shared HTTP headers.

背景：WAF 会封锁过旧的浏览器 UA（实测 genai.owasp.org 对 Chrome/120
返回 403，Chrome/131+ 返回 200），因此 DEFAULT_USER_AGENT 必须保持
在现代版本范围内。
"""

import re

from cyberpulse.services.http_headers import (
    DEFAULT_HEADERS,
    DEFAULT_USER_AGENT,
    get_browser_headers,
)

# WAF 实测开始封锁的版本阈值（Chrome/120 被封，Chrome/131+ 放行）
MIN_ACCEPTED_CHROME_MAJOR = 131


class TestDefaultUserAgent:
    """Tests for DEFAULT_USER_AGENT currency."""

    def test_ua_contains_chrome_version(self):
        """UA 必须包含可解析的 Chrome 主版本号。"""
        match = re.search(r"Chrome/(\d+)", DEFAULT_USER_AGENT)
        assert match, f"UA 中未找到 Chrome 版本号: {DEFAULT_USER_AGENT}"

    def test_ua_chrome_version_not_outdated(self):
        """UA 主版本不得低于 WAF 封锁阈值（防止回退到过旧版本）。"""
        match = re.search(r"Chrome/(\d+)", DEFAULT_USER_AGENT)
        assert match
        major = int(match.group(1))
        assert major >= MIN_ACCEPTED_CHROME_MAJOR, (
            f"Chrome/{major} 已过旧会被 WAF 封锁 "
            f"（阈值 {MIN_ACCEPTED_CHROME_MAJOR}）: {DEFAULT_USER_AGENT}"
        )

    def test_ua_has_browser_fingerprint_parts(self):
        """UA 需包含平台、引擎、Safari 后缀等浏览器指纹组成。"""
        for part in ("Mozilla/5.0", "AppleWebKit/537.36", "Safari/537.36"):
            assert part in DEFAULT_USER_AGENT


class TestGetBrowserHeaders:
    """Tests for get_browser_headers helper."""

    def test_default_headers_keys(self):
        """默认请求头包含必需键。"""
        headers = get_browser_headers()
        for key in ("User-Agent", "Accept", "Accept-Language", "Accept-Encoding"):
            assert key in headers
            assert headers[key]

    def test_default_headers_uses_shared_ua(self):
        """headers 中的 UA 与 DEFAULT_USER_AGENT 一致（单一事实来源）。"""
        headers = get_browser_headers()
        assert headers["User-Agent"] == DEFAULT_USER_AGENT

    def test_custom_headers_override(self):
        """custom 参数可覆盖默认头。"""
        headers = get_browser_headers({"User-Agent": "custom-agent"})
        assert headers["User-Agent"] == "custom-agent"
        # 其他默认头不受影响
        assert "Accept" in headers

    def test_default_headers_not_mutated_by_custom(self):
        """传入 custom 不得污染模块级 DEFAULT_HEADERS。"""
        get_browser_headers({"User-Agent": "custom-agent"})
        assert DEFAULT_HEADERS["User-Agent"] == DEFAULT_USER_AGENT


class TestRssDiscoveryUserAgent:
    """RSS 自动发现的 UA 应与共享常量保持一致（曾各自硬编码 Chrome/120）。"""

    def test_rss_discovery_ua_is_shared_constant(self):
        from cyberpulse.services.rss_discovery import RSSDiscoveryService

        assert RSSDiscoveryService.DEFAULT_USER_AGENT == DEFAULT_USER_AGENT

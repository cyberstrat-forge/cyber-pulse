"""Tests for JinaAIClient."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from cyberpulse.services.jina_client import JinaAIClient


class TestJinaAIClient:
    """Test cases for JinaAIClient."""

    def test_init(self):
        """Test initialization."""
        client = JinaAIClient()
        # Rate limiter is shared globally
        assert client._rate_limiter is not None
        assert client._rate_limiter._min_interval == 3.0  # 60/20 = 3 seconds

    def test_global_rate_limiter_singleton(self):
        """Test that all instances share the same rate limiter."""
        client1 = JinaAIClient()
        client2 = JinaAIClient()
        assert client1._rate_limiter is client2._rate_limiter

    def test_headers_include_required_params(self):
        """Test headers include X-Return-Format and X-Md-Link-Style."""
        client = JinaAIClient()
        assert client.headers["X-Return-Format"] == "markdown"
        assert client.headers["X-Md-Link-Style"] == "discarded"

    @pytest.mark.asyncio
    async def test_fetch_success(self):
        """Test successful fetch."""
        client = JinaAIClient()

        with patch.object(httpx.AsyncClient, "__aenter__") as mock_enter:
            mock_client = MagicMock()
            mock_enter.return_value = mock_client

            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.text = (
                "Test content that is long enough to pass the minimum "
                "length check of 100 characters required by the "
                "JinaAIClient implementation."
            )
            mock_client.get = AsyncMock(return_value=mock_response)

            result = await client.fetch("https://example.com")

        assert result.success is True
        assert "Test content" in result.content

    @pytest.mark.asyncio
    async def test_fetch_content_too_short(self):
        """Test fetch with content too short."""
        client = JinaAIClient()

        with patch.object(httpx.AsyncClient, "__aenter__") as mock_enter:
            mock_client = MagicMock()
            mock_enter.return_value = mock_client

            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.text = "Short"
            mock_client.get = AsyncMock(return_value=mock_response)

            result = await client.fetch("https://example.com")

        assert result.success is False
        assert "too short" in result.error.lower()

    @pytest.mark.asyncio
    async def test_fetch_429_rate_limit(self):
        """Test handling of rate limit (429)."""
        client = JinaAIClient()

        with patch.object(httpx.AsyncClient, "__aenter__") as mock_enter:
            mock_client = MagicMock()
            mock_enter.return_value = mock_client

            mock_response = MagicMock()
            mock_response.status_code = 429
            mock_response.text = ""
            mock_client.get = AsyncMock(return_value=mock_response)

            result = await client.fetch("https://example.com")

        assert result.success is False
        assert "429" in result.error

    @pytest.mark.asyncio
    async def test_fetch_404(self):
        """Test handling of 404."""
        client = JinaAIClient()

        with patch.object(httpx.AsyncClient, "__aenter__") as mock_enter:
            mock_client = MagicMock()
            mock_enter.return_value = mock_client

            mock_response = MagicMock()
            mock_response.status_code = 404
            mock_response.text = ""
            mock_client.get = AsyncMock(return_value=mock_response)

            result = await client.fetch("https://example.com")

        assert result.success is False
        assert "404" in result.error

    @pytest.mark.asyncio
    async def test_fetch_timeout(self):
        """Test handling of timeout."""
        client = JinaAIClient()

        with patch.object(httpx.AsyncClient, "__aenter__") as mock_enter:
            mock_client = MagicMock()
            mock_enter.return_value = mock_client
            mock_client.get = AsyncMock(side_effect=httpx.TimeoutException("Timeout"))

            result = await client.fetch("https://example.com")

        assert result.success is False
        assert "timeout" in result.error.lower()


class TestJinaAIClientFetchRaw:
    """Test cases for fetch_raw (raw document rescue, e.g. RSS XML).

    与 fetch()（markdown 渲染）的区别：
    - X-Return-Format: text 返回原始文档（feedparser 可解析的 RSS XML）
    - 错误检测只认 Jina 自己的警告前缀；原始文档（如安全资讯 feed）
      正文可能合法包含 "403 Forbidden"、"Access Denied" 等字符串，
      不得被误判为失败（与 #136 质量检查误杀同源的坑）
    """

    @pytest.mark.asyncio
    async def test_fetch_raw_uses_text_return_format(self):
        """fetch_raw 必须使用 X-Return-Format: text（而非 markdown）。"""
        client = JinaAIClient()

        with patch.object(httpx.AsyncClient, "__aenter__") as mock_enter:
            mock_client = MagicMock()
            mock_enter.return_value = mock_client

            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.text = (
                '<?xml version="1.0"?><rss version="2.0"><channel>'
                + "<item>x</item>" * 20
                + "</channel></rss>"
            )
            mock_client.get = AsyncMock(return_value=mock_response)

            result = await client.fetch_raw("https://example.com/feed.xml")

            # 校验请求头
            call_kwargs = mock_client.get.call_args
            headers = call_kwargs.kwargs.get("headers") or call_kwargs[1]["headers"]
            assert headers["X-Return-Format"] == "text"
            assert "X-Md-Link-Style" not in headers

        assert result.success is True

    @pytest.mark.asyncio
    async def test_fetch_raw_success(self):
        """测试成功获取原始内容。"""
        client = JinaAIClient()

        with patch.object(httpx.AsyncClient, "__aenter__") as mock_enter:
            mock_client = MagicMock()
            mock_enter.return_value = mock_client

            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.text = (
                '<?xml version="1.0"?><rss version="2.0"><channel>'
                + "<item>x</item>" * 20
                + "</channel></rss>"
            )
            mock_client.get = AsyncMock(return_value=mock_response)

            result = await client.fetch_raw("https://example.com/feed.xml")

        assert result.success is True
        assert "<rss" in result.content

    @pytest.mark.asyncio
    async def test_fetch_raw_security_content_not_false_positive(self):
        """原始文档正文含 "403 Forbidden"/"Access Denied" 不得误判为失败。

        安资讯 feed 正文引用这些短语是合法内容（#136 同源问题）。
        """
        client = JinaAIClient()

        with patch.object(httpx.AsyncClient, "__aenter__") as mock_enter:
            mock_client = MagicMock()
            mock_enter.return_value = mock_client

            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.text = (
                '<?xml version="1.0"?><rss version="2.0"><channel><item>'
                "<title>WAF bypass notes</title>"
                "<description>Blocked with 403 Forbidden and Access Denied; "
                "error 403: Forbidden responses are common.</description>"
                + "<x>y</x>" * 30
                + "</item></channel></rss>"
            )
            mock_client.get = AsyncMock(return_value=mock_response)

            result = await client.fetch_raw("https://example.com/feed.xml")

        assert result.success is True, (
            f"安全资讯正文引用错误短语不应导致误判: {result.error}"
        )

    @pytest.mark.asyncio
    async def test_fetch_raw_detects_jina_warning_preamble(self):
        """Jina 警告前缀（目标站点仍报错）必须判为失败。"""
        client = JinaAIClient()

        with patch.object(httpx.AsyncClient, "__aenter__") as mock_enter:
            mock_client = MagicMock()
            mock_enter.return_value = mock_client

            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.text = (
                "Warning: Target URL returned error 403: Forbidden. " + "x" * 100
            )
            mock_client.get = AsyncMock(return_value=mock_response)

            result = await client.fetch_raw("https://example.com/feed.xml")

        assert result.success is False
        assert "Target URL returned error" in result.error

    @pytest.mark.asyncio
    async def test_fetch_raw_content_too_short(self):
        """内容过短判为失败。"""
        client = JinaAIClient()

        with patch.object(httpx.AsyncClient, "__aenter__") as mock_enter:
            mock_client = MagicMock()
            mock_enter.return_value = mock_client

            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.text = "Short"
            mock_client.get = AsyncMock(return_value=mock_response)

            result = await client.fetch_raw("https://example.com/feed.xml")

        assert result.success is False
        assert "too short" in result.error.lower()

    @pytest.mark.asyncio
    async def test_fetch_raw_http_error(self):
        """Jina 自身返回非 200 判为失败。"""
        client = JinaAIClient()

        with patch.object(httpx.AsyncClient, "__aenter__") as mock_enter:
            mock_client = MagicMock()
            mock_enter.return_value = mock_client

            mock_response = MagicMock()
            mock_response.status_code = 429
            mock_response.text = ""
            mock_client.get = AsyncMock(return_value=mock_response)

            result = await client.fetch_raw("https://example.com/feed.xml")

        assert result.success is False
        assert "429" in result.error

    @pytest.mark.asyncio
    async def test_fetch_markdown_keeps_strict_error_patterns(self):
        """markdown 路径（全文救援）保持原有严格错误模式不变。"""
        client = JinaAIClient()

        with patch.object(httpx.AsyncClient, "__aenter__") as mock_enter:
            mock_client = MagicMock()
            mock_enter.return_value = mock_client

            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.text = "Access Denied. " + "x" * 100
            mock_client.get = AsyncMock(return_value=mock_response)

            result = await client.fetch("https://example.com/page")

        assert result.success is False
        assert "Access Denied" in result.error

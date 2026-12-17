"""Tests for RSS connector WAF/anti-bot rescue (Level 2: Jina AI Reader).

场景：直连采集遇 403/429（WAF/反爬）时，经 Jina AI Reader 获取原始
RSS XML 后正常解析；救援失败或其它状态码行为保持不变。
"""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from cyberpulse.services import ConnectorError, RSSConnector
from cyberpulse.services.jina_client import JinaResult

RAW_RSS_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<rss version="2.0"><channel><title>Test Feed</title>'
    "<item>"
    "<guid>rescue-guid-1</guid>"
    "<link>https://example.com/article/1</link>"
    "<title>Rescued Article</title>"
    "<description>Rescued via Jina</description>"
    "<pubDate>Thu, 08 Oct 2026 12:07:42 +0000</pubDate>"
    "</item>"
    "</channel></rss>"
)


def _http_status_error(status_code: int) -> httpx.HTTPStatusError:
    mock_response = MagicMock()
    mock_response.status_code = status_code
    return httpx.HTTPStatusError(
        f"HTTP {status_code}", request=MagicMock(), response=mock_response
    )


def _mock_response(status_code: int) -> MagicMock:
    """Mock an httpx response (真实流程：get() 返回响应，raise_for_status() 才抛)。"""
    mock_response = MagicMock()
    mock_response.status_code = status_code
    mock_response.url = "https://example.com/feed.xml"
    mock_response.history = []
    if status_code >= 400:
        mock_response.raise_for_status = MagicMock(
            side_effect=_http_status_error(status_code)
        )
    else:
        mock_response.raise_for_status = MagicMock()
    return mock_response


class TestRSSConnectorJinaRescue:
    """Tests for 403/429 rescue via Jina AI Reader."""

    def _patch_jina(self, result: JinaResult | Exception):
        """Patch JinaAIClient imported into rss_connector."""
        mock_cls = MagicMock()
        instance = MagicMock()
        if isinstance(result, Exception):
            instance.fetch_raw = AsyncMock(side_effect=result)
        else:
            instance.fetch_raw = AsyncMock(return_value=result)
        mock_cls.return_value = instance
        return patch(
            "cyberpulse.services.rss_connector.JinaAIClient", mock_cls
        ), instance

    @pytest.mark.asyncio
    async def test_fetch_403_rescued_by_jina(self):
        """403 → Jina 救援成功 → 原始 XML 被 feedparser 正常解析。"""
        rescue = self._patch_jina(JinaResult(content=RAW_RSS_XML, success=True))
        patcher, jina_instance = rescue

        with patch("httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(return_value=_mock_response(403))
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock()
            mock_client_class.return_value = mock_client

            with patcher:
                connector = RSSConnector({"feed_url": "https://example.com/feed.xml"})
                result = await connector.fetch()

        # Jina 被调用且传入原始 feed URL
        jina_instance.fetch_raw.assert_awaited_once_with("https://example.com/feed.xml")
        # 真实 feedparser 解析救援内容
        assert len(result.items) == 1
        assert result.items[0]["external_id"] == "rescue-guid-1"
        assert result.items[0]["url"] == "https://example.com/article/1"
        assert result.items[0]["title"] == "Rescued Article"
        # 救援路径无重定向信息
        assert result.redirect_info is None

    @pytest.mark.asyncio
    async def test_fetch_429_rescued_by_jina(self):
        """429（限流）同样触发救援。"""
        patcher, jina_instance = self._patch_jina(
            JinaResult(content=RAW_RSS_XML, success=True)
        )

        with patch("httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(return_value=_mock_response(429))
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock()
            mock_client_class.return_value = mock_client

            with patcher:
                connector = RSSConnector({"feed_url": "https://example.com/feed.xml"})
                result = await connector.fetch()

        jina_instance.fetch_raw.assert_awaited_once()
        assert len(result.items) == 1

    @pytest.mark.asyncio
    async def test_fetch_403_rescue_failed_raises_connector_error(self):
        """救援失败 → ConnectorError，保留原始错误前缀（冻结机制不变）。"""
        patcher, jina_instance = self._patch_jina(
            JinaResult(content="", success=False, error="HTTP 403")
        )

        with patch("httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(return_value=_mock_response(403))
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock()
            mock_client_class.return_value = mock_client

            with patcher:
                connector = RSSConnector({"feed_url": "https://example.com/feed.xml"})
                with pytest.raises(ConnectorError, match="Failed to fetch RSS feed"):
                    await connector.fetch()

        jina_instance.fetch_raw.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_fetch_403_rescue_exception_raises_connector_error(self):
        """救援过程抛异常（如 Redis 限流故障）→ ConnectorError。"""
        patcher, _ = self._patch_jina(RuntimeError("redis down"))

        with patch("httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(return_value=_mock_response(403))
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock()
            mock_client_class.return_value = mock_client

            with patcher:
                connector = RSSConnector({"feed_url": "https://example.com/feed.xml"})
                with pytest.raises(ConnectorError, match="Failed to fetch RSS feed"):
                    await connector.fetch()

    @pytest.mark.asyncio
    async def test_fetch_404_does_not_rescue(self):
        """404（feed 已下线）不触发救援，行为与原来一致。"""
        patcher, jina_instance = self._patch_jina(
            JinaResult(content=RAW_RSS_XML, success=True)
        )

        with patch("httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(return_value=_mock_response(404))
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock()
            mock_client_class.return_value = mock_client

            with patcher:
                connector = RSSConnector({"feed_url": "https://example.com/feed.xml"})
                with pytest.raises(ConnectorError, match="Failed to fetch RSS feed"):
                    await connector.fetch()

        jina_instance.fetch_raw.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fetch_500_does_not_rescue(self):
        """5xx 不触发救援。"""
        patcher, jina_instance = self._patch_jina(
            JinaResult(content=RAW_RSS_XML, success=True)
        )

        with patch("httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(return_value=_mock_response(500))
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock()
            mock_client_class.return_value = mock_client

            with patcher:
                connector = RSSConnector({"feed_url": "https://example.com/feed.xml"})
                with pytest.raises(ConnectorError, match="Failed to fetch RSS feed"):
                    await connector.fetch()

        jina_instance.fetch_raw.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fetch_success_does_not_rescue(self):
        """直连成功 → 完全不触发 Jina（不消耗 20 RPM 配额）。"""
        patcher, jina_instance = self._patch_jina(
            JinaResult(content=RAW_RSS_XML, success=True)
        )

        mock_response = MagicMock()
        mock_response.content = RAW_RSS_XML.encode("utf-8")
        mock_response.url = "https://example.com/feed.xml"
        mock_response.status_code = 200
        mock_response.history = []
        mock_response.raise_for_status = MagicMock()

        with patch("httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(return_value=mock_response)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock()
            mock_client_class.return_value = mock_client

            with patcher:
                connector = RSSConnector({"feed_url": "https://example.com/feed.xml"})
                result = await connector.fetch()

        jina_instance.fetch_raw.assert_not_awaited()
        assert len(result.items) == 1
        assert result.redirect_info is None

    @pytest.mark.asyncio
    async def test_rescue_trigger_statuses_are_403_and_429(self):
        """救援状态码集合 = {403, 429}（显式回归锚点）。"""
        assert RSSConnector.RESCUE_STATUS_CODES == (403, 429)

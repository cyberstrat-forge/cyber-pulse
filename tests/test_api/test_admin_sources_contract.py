"""Source 管理 API 契约测试（schema/脚本/handler 三层一致性）。

背景：SourceUpdate/SourceCreate schema 声明的多个字段曾被 update/create
handler 静默忽略（Pydantic 对未知/未应用字段无感知），本文件锚定：
- update 应用 connector_type / schedule_interval / pending_review /
  review_reason / needs_full_fetch
- 解冻（FROZEN→ACTIVE）重置失败计数
- URL 变更按类型比对（rss→feed_url / web、api→base_url /
  youtube→channel_url）触发 URL_UPDATE 采集
- create 应用 needs_full_fetch
- api 类型源的 test/validate 分发（曾误入 RSS 分支）
"""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from cyberpulse.api.auth import get_current_client
from cyberpulse.api.dependencies import get_db
from cyberpulse.api.main import app
from cyberpulse.models import (
    ApiClient,
    ApiClientStatus,
    Job,
    JobTrigger,
    Source,
    SourceStatus,
)


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def mock_admin_client():
    client = Mock(spec=ApiClient)
    client.client_id = "cli_admin"
    client.name = "Admin Client"
    client.status = ApiClientStatus.ACTIVE
    client.permissions = ["admin", "read"]
    return client


def _override(client_fixture, mock_admin_client, db_session):
    app.dependency_overrides[get_current_client] = lambda: mock_admin_client
    app.dependency_overrides[get_db] = lambda: db_session
    return client_fixture


class TestUpdateSourceAppliesAllSchemaFields:
    """update handler 必须应用 SourceUpdate 声明的全部字段。"""

    def _make_rss_source(self, db_session, source_id="src_a0000001"):
        source = Source(
            source_id=source_id,
            name="Contract Source",
            connector_type="rss",
            status=SourceStatus.ACTIVE,
            config={"feed_url": "https://example.com/feed"},
        )
        db_session.add(source)
        db_session.commit()
        return source

    def test_update_applies_connector_type(self, client, db_session, mock_admin_client):
        """connector_type 变更必须生效（Dropzone 改造曾被迫走 DB 的根因）。"""
        source = self._make_rss_source(db_session)
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"connector_type": "web"},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        assert resp.json()["connector_type"] == "web"
        db_session.refresh(source)
        assert source.connector_type == "web"

    def test_update_connector_type_case_normalized(
        self, client, db_session, mock_admin_client
    ):
        """connector_type 大小写归一化到注册表键。"""
        source = self._make_rss_source(db_session, "src_a0000002")
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"connector_type": "WEB"},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        assert resp.json()["connector_type"] == "web"

    def test_update_rejects_unknown_connector_type(
        self, client, db_session, mock_admin_client
    ):
        """未知 connector_type → 422（对齐 tier/status 的错误风格）。"""
        source = self._make_rss_source(db_session, "src_a0000003")
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"connector_type": "no_such_type"},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 422
        assert "connector_type" in resp.json()["detail"]

    def test_update_applies_schedule_interval(
        self, client, db_session, mock_admin_client
    ):
        """schedule_interval 变更必须生效（api.sh --schedule-interval 曾是死 flag）。"""
        source = self._make_rss_source(db_session, "src_a0000004")
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"schedule_interval": 900},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        assert resp.json()["schedule_interval"] == 900

    def test_update_applies_pending_review_and_reason(
        self, client, db_session, mock_admin_client
    ):
        """pending_review/review_reason 必须可经 API 设置与清除。"""
        source = self._make_rss_source(db_session, "src_a0000005")
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"pending_review": True, "review_reason": "manual flag"},
            )
            assert resp.status_code == 200
            assert resp.json()["pending_review"] is True
            assert resp.json()["review_reason"] == "manual flag"

            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"pending_review": False},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        data = resp.json()
        assert data["pending_review"] is False
        # 注：Pydantic 无法区分"省略"与"显式 null"，review_reason 只能置值
        # 不能经 update 清除（清除由 validate 端点负责）——此为已知语义边界
        assert data["review_reason"] == "manual flag"

    def test_update_applies_needs_full_fetch(
        self, client, db_session, mock_admin_client
    ):
        """needs_full_fetch 必须可经 API 更新（api.sh --needs-full-fetch 曾双重丢弃）。"""
        source = self._make_rss_source(db_session, "src_a0000006")
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"needs_full_fetch": True},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        assert resp.json()["needs_full_fetch"] is True

    def test_update_without_optional_fields_keeps_values(
        self, client, db_session, mock_admin_client
    ):
        """只更新 name 时，其余字段保持不变（回归锚点）。"""
        source = self._make_rss_source(db_session, "src_a0000007")
        source.schedule_interval = 3600
        source.pending_review = True
        source.review_reason = "keep me"
        db_session.commit()
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"name": "Renamed"},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "Renamed"
        assert data["schedule_interval"] == 3600
        assert data["pending_review"] is True
        assert data["review_reason"] == "keep me"


class TestUpdateUnfreezeResetsFailureCounters:
    """解冻（FROZEN→ACTIVE）时重置失败计数，残留计数会污染 diagnose。"""

    def _make_frozen_source(self, db_session, source_id="src_b0000001"):
        source = Source(
            source_id=source_id,
            name="Frozen Source",
            connector_type="rss",
            status=SourceStatus.FROZEN,
            config={"feed_url": "https://example.com/feed"},
            consecutive_failures=7,
            last_error_at=datetime(2026, 11, 6, 1, 8, 29),
            last_error_message="HTTP 403: Forbidden",
        )
        db_session.add(source)
        db_session.commit()
        return source

    def test_unfreeze_resets_failure_counters(
        self, client, db_session, mock_admin_client
    ):
        source = self._make_frozen_source(db_session)
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"status": "ACTIVE"},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        db_session.refresh(source)
        assert source.status == SourceStatus.ACTIVE
        assert source.consecutive_failures == 0
        assert source.last_error_at is None
        assert source.last_error_message is None

    def test_refreeze_keeps_counters(self, client, db_session, mock_admin_client):
        """FROZEN→FROZEN（重复设置冻结）不清计数。"""
        source = self._make_frozen_source(db_session, "src_b0000002")
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"status": "FROZEN"},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        db_session.refresh(source)
        assert source.consecutive_failures == 7
        assert source.last_error_message == "HTTP 403: Forbidden"

    def test_active_status_update_keeps_counters(
        self, client, db_session, mock_admin_client
    ):
        """ACTIVE 源带失败计数时更新 status=ACTIVE（非解冻转换）不清计数。"""
        source = self._make_frozen_source(db_session, "src_b0000003")
        source.status = SourceStatus.ACTIVE
        db_session.commit()
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"status": "ACTIVE"},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        db_session.refresh(source)
        assert source.consecutive_failures == 7


class TestUpdateUrlChangeByConnectorType:
    """URL 变更按类型取键比对，命中才触发 URL_UPDATE 采集任务。"""

    def _make_source(self, db_session, source_id, connector_type, config):
        source = Source(
            source_id=source_id,
            name=f"{connector_type} source",
            connector_type=connector_type,
            status=SourceStatus.ACTIVE,
            config=config,
        )
        db_session.add(source)
        db_session.commit()
        return source

    def _url_job(self, db_session, source_id):
        return (
            db_session.query(Job)
            .filter(
                Job.source_id == source_id,
                Job.trigger == JobTrigger.URL_UPDATE,
            )
            .first()
        )

    def test_web_base_url_change_triggers_ingestion(
        self, client, db_session, mock_admin_client
    ):
        """web 源 base_url 变更必须触发重采（曾只认 feed_url）。"""
        source = self._make_source(
            db_session,
            "src_c0000001",
            "web",
            {"base_url": "https://old.example.com/blog"},
        )
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"config": {"base_url": "https://new.example.com/blog"}},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        assert self._url_job(db_session, source.source_id) is not None

    def test_web_base_url_unchanged_no_job(self, client, db_session, mock_admin_client):
        """web 源 base_url 不变、仅改其他配置 → 不触发。"""
        source = self._make_source(
            db_session,
            "src_c0000002",
            "web",
            {"base_url": "https://example.com/blog"},
        )
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={
                    "config": {
                        "base_url": "https://example.com/blog",
                        "link_pattern": "example\\.com/blog/",
                    }
                },
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        assert self._url_job(db_session, source.source_id) is None

    def test_youtube_channel_url_change_triggers_ingestion(
        self, client, db_session, mock_admin_client
    ):
        """youtube 源 channel_url 变更必须触发重采。"""
        source = self._make_source(
            db_session,
            "src_c0000003",
            "youtube",
            {"channel_url": "https://youtube.com/old-channel"},
        )
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"config": {"channel_url": "https://youtube.com/new-channel"}},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        assert self._url_job(db_session, source.source_id) is not None

    def test_api_base_url_change_triggers_ingestion(
        self, client, db_session, mock_admin_client
    ):
        """api 源 base_url 变更触发重采。"""
        source = self._make_source(
            db_session,
            "src_c0000004",
            "api",
            {"base_url": "https://api.old.example.com/v1"},
        )
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.put(
                f"/api/v1/admin/sources/{source.source_id}",
                json={"config": {"base_url": "https://api.new.example.com/v1"}},
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        assert self._url_job(db_session, source.source_id) is not None


class TestCreateSourceAppliesNeedsFullFetch:
    """create 必须应用 needs_full_fetch（曾被 schema 缺字段静默丢弃）。"""

    def test_create_applies_needs_full_fetch(
        self, client, db_session, mock_admin_client
    ):
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.post(
                "/api/v1/admin/sources",
                json={
                    "name": "Full Fetch Source",
                    "connector_type": "rss",
                    "config": {"feed_url": "https://example.com/feed"},
                    "needs_full_fetch": True,
                },
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code in (200, 201)
        data = resp.json()
        assert data["needs_full_fetch"] is True

    def test_create_defaults_needs_full_fetch_false(
        self, client, db_session, mock_admin_client
    ):
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.post(
                "/api/v1/admin/sources",
                json={
                    "name": "Default Fetch Source",
                    "connector_type": "rss",
                    "config": {"feed_url": "https://example.com/feed2"},
                },
            )
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code in (200, 201)
        assert resp.json()["needs_full_fetch"] is False


class TestApiSourceTypeDispatch:
    """api 类型源的 test/validate 分发（曾误入 RSS 分支按 feed_url 处理）。"""

    def _make_api_source(self, db_session, source_id="src_d0000001", config=None):
        source = Source(
            source_id=source_id,
            name="API Source",
            connector_type="api",
            status=SourceStatus.ACTIVE,
            config=config
            if config is not None
            else {"base_url": "https://api.example.com/v1/items"},
        )
        db_session.add(source)
        db_session.commit()
        return source

    def test_api_source_test_success(self, client, db_session, mock_admin_client):
        """api test：GET base_url，JSON 数组长度即 items_found。"""
        source = self._make_api_source(db_session)
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json = MagicMock(return_value=[{"id": 1}, {"id": 2}])

        with patch("httpx.AsyncClient") as mock_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__.return_value = mock_client
            mock_client.__aexit__.return_value = None
            mock_client.get.return_value = mock_resp
            mock_cls.return_value = mock_client

            _override(client, mock_admin_client, db_session)
            try:
                resp = client.post(f"/api/v1/admin/sources/{source.source_id}/test")
            finally:
                app.dependency_overrides.clear()

        assert resp.status_code == 200
        data = resp.json()
        assert data["test_result"] == "success"
        assert data["items_found"] == 2

    def test_api_source_test_missing_base_url(
        self, client, db_session, mock_admin_client
    ):
        """api test 缺 base_url → config 错误（而非 RSS 的 feed_url 错误文案）。"""
        source = self._make_api_source(db_session, "src_d0000002", config={})
        _override(client, mock_admin_client, db_session)
        try:
            resp = client.post(f"/api/v1/admin/sources/{source.source_id}/test")
        finally:
            app.dependency_overrides.clear()

        assert resp.status_code == 200
        data = resp.json()
        assert data["test_result"] == "failed"
        assert data["error_type"] == "config"
        assert "base_url" in data["error_message"]

    def test_api_source_validate_success(self, client, db_session, mock_admin_client):
        """api validate：可达 + JSON 可解析 → valid，且清除 pending_review。"""
        source = self._make_api_source(
            db_session,
            "src_d0000003",
            config={"base_url": "https://api.example.com/v1/items"},
        )
        source.pending_review = True
        source.review_reason = "stale reason"
        db_session.commit()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status = MagicMock()
        mock_resp.text = '[{"id": 1}, {"id": 2}, {"id": 3}]'
        mock_resp.json = MagicMock(return_value=[{"id": 1}, {"id": 2}, {"id": 3}])

        with patch("httpx.AsyncClient") as mock_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__.return_value = mock_client
            mock_client.__aexit__.return_value = None
            mock_client.get.return_value = mock_resp
            mock_cls.return_value = mock_client

            _override(client, mock_admin_client, db_session)
            try:
                resp = client.post(f"/api/v1/admin/sources/{source.source_id}/validate")
            finally:
                app.dependency_overrides.clear()

        assert resp.status_code == 200
        data = resp.json()
        assert data["is_valid"] is True
        assert data["samples_analyzed"] == 3
        db_session.refresh(source)
        assert source.pending_review is False
        assert source.review_reason is None

    def test_api_source_validate_http_error(
        self, client, db_session, mock_admin_client
    ):
        """api validate 不可达 → invalid + pending_review 标记。"""
        source = self._make_api_source(db_session, "src_d0000004")

        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "500", request=MagicMock(), response=mock_resp
        )

        with patch("httpx.AsyncClient") as mock_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__.return_value = mock_client
            mock_client.__aexit__.return_value = None
            mock_client.get.return_value = mock_resp
            mock_cls.return_value = mock_client

            _override(client, mock_admin_client, db_session)
            try:
                resp = client.post(f"/api/v1/admin/sources/{source.source_id}/validate")
            finally:
                app.dependency_overrides.clear()

        assert resp.status_code == 200
        data = resp.json()
        assert data["is_valid"] is False
        db_session.refresh(source)
        assert source.pending_review is True
        assert source.review_reason is not None

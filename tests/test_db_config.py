"""Tests for tests/db_config.py（测试库配置解析与部署机守卫）。

这些测试是纯函数级的，不需要 PostgreSQL——在任何机器（包括部署机）
上裸跑都必须通过，且绝不能触碰真实数据库。
"""

from pathlib import Path

import pytest

from tests.db_config import (
    DEFAULT_TEST_DB_URL,
    INERT_DATABASE_URL,
    DbConfigError,
    load_deploy_env,
    resolve_test_db_config,
)

EXPLICIT_URL = "postgresql://tester:secret@localhost:55432/my_test"


class TestResolveExplicit:
    """规则1：显式 TEST_DATABASE_URL 优先。"""

    def test_explicit_url_wins(self, tmp_path: Path):
        config = resolve_test_db_config(
            environ={"TEST_DATABASE_URL": EXPLICIT_URL},
            deploy_env_path=tmp_path / "missing.env",
        )
        assert config.test_url == EXPLICIT_URL
        assert config.database_url == EXPLICIT_URL
        assert config.unavailable_reason is None

    def test_explicit_url_beats_deploy_env(self, tmp_path: Path):
        deploy_env = tmp_path / ".env"
        deploy_env.write_text("POSTGRES_USER=u\nPOSTGRES_PASSWORD=p\n")
        config = resolve_test_db_config(
            environ={"TEST_DATABASE_URL": EXPLICIT_URL},
            deploy_env_path=deploy_env,
        )
        assert config.test_url == EXPLICIT_URL

    def test_explicit_url_rejects_prod_db_name(self, tmp_path: Path):
        """R1 不变量：库名不以 _test 结尾 → 拒绝（杜绝指向生产库）。"""
        with pytest.raises(DbConfigError, match="_test"):
            resolve_test_db_config(
                environ={
                    "TEST_DATABASE_URL": (
                        "postgresql://cyberpulse:pw@localhost:5432/cyberpulse"
                    )
                },
                deploy_env_path=tmp_path / "missing.env",
            )

    def test_explicit_url_rejects_arbitrary_db_name(self, tmp_path: Path):
        with pytest.raises(DbConfigError, match="_test"):
            resolve_test_db_config(
                environ={"TEST_DATABASE_URL": "postgresql://u:p@localhost:5432/data"},
                deploy_env_path=tmp_path / "missing.env",
            )


class TestResolveDeployMachineGuard:
    """规则2：部署型机器（deploy/.env 含 PG 凭据）拒绝默认回落。"""

    def _deploy_env(self, tmp_path: Path) -> Path:
        path = tmp_path / ".env"
        path.write_text(
            "# prod creds\n"
            "POSTGRES_USER=cyberpulse\n"
            'POSTGRES_PASSWORD="s3cret"\n'
            "POSTGRES_DB=cyberpulse\n"
        )
        return path

    def test_deploy_env_blocks_fallback(self, tmp_path: Path):
        config = resolve_test_db_config(
            environ={}, deploy_env_path=self._deploy_env(tmp_path)
        )
        assert config.test_url is None
        # DATABASE_URL 必须是惰性哨兵，绝不含生产凭据
        assert config.database_url == INERT_DATABASE_URL
        assert "s3cret" not in config.database_url

    def test_unavailable_reason_has_instructions(self, tmp_path: Path):
        config = resolve_test_db_config(
            environ={}, deploy_env_path=self._deploy_env(tmp_path)
        )
        assert config.unavailable_reason is not None
        assert "TEST_DATABASE_URL" in config.unavailable_reason
        assert "_test" in config.unavailable_reason

    def test_deploy_env_without_pg_credentials_allows_default(self, tmp_path: Path):
        """deploy/.env 存在但无 PG 凭据 → 不构成部署机信号，走默认。"""
        path = tmp_path / ".env"
        path.write_text("API_PORT=8000\n")
        config = resolve_test_db_config(environ={}, deploy_env_path=path)
        assert config.test_url == DEFAULT_TEST_DB_URL


class TestResolveContributorDefault:
    """规则3：无 deploy/.env 的贡献者机器保持裸跑工作流。"""

    def test_default_url_without_deploy_env(self, tmp_path: Path):
        config = resolve_test_db_config(
            environ={}, deploy_env_path=tmp_path / "missing.env"
        )
        assert config.test_url == DEFAULT_TEST_DB_URL
        assert config.database_url == DEFAULT_TEST_DB_URL
        assert config.test_url.endswith("_test")


class TestLoadDeployEnv:
    """deploy/.env 解析。"""

    def test_parses_quotes_comments_and_blanks(self, tmp_path: Path):
        path = tmp_path / ".env"
        path.write_text(
            "# comment\n\nPLAIN=value\nDOUBLE=\"quoted\"\nSINGLE='sq'\nWITH_EQ=a=b\n"
        )
        env = load_deploy_env(path)
        assert env["PLAIN"] == "value"
        assert env["DOUBLE"] == "quoted"
        assert env["SINGLE"] == "sq"
        assert env["WITH_EQ"] == "a=b"
        assert "#" not in env

    def test_missing_file_returns_empty(self, tmp_path: Path):
        assert load_deploy_env(tmp_path / "nope.env") == {}

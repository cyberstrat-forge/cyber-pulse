"""测试数据库配置解析与部署机守卫。

解析顺序：
1. ``TEST_DATABASE_URL`` 环境变量（显式指定，库名必须以 ``_test`` 结尾）
2. 部署机检测：``deploy/.env`` 含 PostgreSQL 凭据 → 判定为部署型机器，
   **拒绝回落**——该组合意味着 localhost:5432 上很可能是生产数据库，
   默认回落会以生产凭据在生产库上建测试库（superuser CREATE DATABASE）
3. 默认值：贡献者本地开发工作流（无 deploy/.env 的机器）

背景：tests/conftest.py 曾无条件回落到 deploy/.env 凭据 + localhost:5432，
在部署型机器上裸跑 ``uv run pytest`` 会直接操作生产 PostgreSQL。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEPLOY_ENV = REPO_ROOT / "deploy" / ".env"
DEFAULT_TEST_DB_URL = (
    "postgresql://cyberpulse:cyberpulse123@localhost:5432/cyberpulse_test"
)

# 惰性哨兵：指向不存在的端口，任何意外的数据库访问都会快速连接失败，
# 绝不触碰真实数据库（部署机守卫生效时写入 DATABASE_URL）
INERT_DATABASE_URL = "postgresql://cyberpulse@127.0.0.1:1/inert_test"

_DEPLOY_ENV_REASON = (
    "检测到部署型机器（deploy/.env 含 PostgreSQL 凭据），拒绝默认回落"
    "——localhost:5432 上很可能是生产数据库。\n"
    "请显式指定独立的测试库后重跑，例如：\n"
    "  TEST_DATABASE_URL=postgresql://cyberpulse:<password>"
    "@localhost:5432/cyberpulse_test uv run pytest\n"
    "（测试库需自行创建，且库名必须以 _test 结尾）"
)


class DbConfigError(RuntimeError):
    """测试数据库配置错误（显式配置不合法时抛出）。"""


@dataclass(frozen=True)
class TestDbConfig:
    """解析结果。

    Attributes:
        database_url: 写入 DATABASE_URL 的值（始终安全，绝不指向生产库名）。
        test_url: DB fixture 使用的测试库 URL；None 表示不可用。
        unavailable_reason: test_url 为 None 时的说明（含操作指引）。
    """

    database_url: str
    test_url: str | None = None
    unavailable_reason: str | None = None


def load_deploy_env(path: Path = DEFAULT_DEPLOY_ENV) -> dict[str, str]:
    """从 deploy/.env 加载配置（仅解析，不修改环境）。"""
    env_vars: dict[str, str] = {}
    if path.exists():
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    # 剥离引号（支持单引号和双引号）
                    env_vars[key] = value.strip().strip('"').strip("'")
    return env_vars


def _database_name(url: str) -> str:
    """从连接串中提取数据库名。"""
    return url.rsplit("/", 1)[-1].split("?")[0]


def _require_test_suffix(url: str) -> None:
    """测试库名必须以 _test 结尾（杜绝指向生产库名）。"""
    name = _database_name(url)
    if not name.endswith("_test"):
        raise DbConfigError(
            f"测试库名必须以 '_test' 结尾，当前为 '{name}'：{url.split('@')[-1]}"
        )


def resolve_test_db_config(
    environ: Mapping[str, str] | None = None,
    deploy_env_path: Path = DEFAULT_DEPLOY_ENV,
) -> TestDbConfig:
    """解析测试数据库配置（纯函数，便于单测）。

    Args:
        environ: 环境变量映射，默认 os.environ。
        deploy_env_path: deploy/.env 路径。

    Returns:
        TestDbConfig 解析结果。

    Raises:
        DbConfigError: 显式 TEST_DATABASE_URL 库名不合法。
    """
    env = os.environ if environ is None else environ

    # 1. 显式指定
    explicit = env.get("TEST_DATABASE_URL")
    if explicit:
        _require_test_suffix(explicit)
        return TestDbConfig(database_url=explicit, test_url=explicit)

    # 2. 部署机检测：deploy/.env 含 PG 凭据 → 拒绝回落
    deploy_env = load_deploy_env(deploy_env_path)
    if deploy_env.get("POSTGRES_USER") and deploy_env.get("POSTGRES_PASSWORD"):
        return TestDbConfig(
            database_url=INERT_DATABASE_URL,
            test_url=None,
            unavailable_reason=_DEPLOY_ENV_REASON,
        )

    # 3. 贡献者默认工作流
    _require_test_suffix(DEFAULT_TEST_DB_URL)
    return TestDbConfig(database_url=DEFAULT_TEST_DB_URL, test_url=DEFAULT_TEST_DB_URL)

"""
PostgreSQL 测试配置

测试库解析与部署机守卫的实现见 tests/db_config.py，优先级：
1. TEST_DATABASE_URL 环境变量（库名必须以 _test 结尾）
2. 部署型机器（deploy/.env 含 PostgreSQL 凭据）→ 拒绝回落：
   DATABASE_URL 写入惰性哨兵（快速失败，绝不触碰生产库），
   DB fixture 中止并打印显式指定测试库的指引
3. 默认值 postgresql://cyberpulse:cyberpulse123@localhost:5432/cyberpulse_test
   （贡献者本地工作流，裸跑不受影响）
"""

import os

import pytest

from tests.db_config import DbConfigError, resolve_test_db_config

# 解析测试库配置（在导入任何依赖 DATABASE_URL 的模块之前）
try:
    _test_config = resolve_test_db_config()
except DbConfigError as e:
    # 显式配置不合法（如指向生产库名）→ 立即中止
    pytest.exit(f"测试数据库配置错误: {e}", returncode=4)

# DATABASE_URL 始终写入安全值：守卫生效时为惰性哨兵
os.environ["DATABASE_URL"] = _test_config.database_url
if _test_config.test_url:
    os.environ["TEST_DATABASE_URL"] = _test_config.test_url

from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from cyberpulse.database import Base


def get_admin_database_url(test_db_url: str) -> str:
    """获取管理员数据库 URL（用于创建/删除测试数据库）。"""
    # 替换数据库名为 postgres
    parts = test_db_url.rsplit("/", 1)
    return f"{parts[0]}/postgres"


@pytest.fixture(scope="session")
def db_engine():
    """
    创建测试数据库引擎（session 级别）。

    在测试会话开始时创建数据库，结束时删除。
    """
    config = resolve_test_db_config()
    if config.test_url is None:
        # 部署机守卫：未显式指定测试库，中止并给出指引
        pytest.exit(config.unavailable_reason or "测试库不可用", returncode=4)
    test_db_url = config.test_url
    admin_db_url = get_admin_database_url(test_db_url)
    test_db_name = test_db_url.rsplit("/", 1)[-1]

    # 连接到 postgres 数据库来创建测试数据库
    admin_engine = create_engine(admin_db_url, isolation_level="AUTOCOMMIT")

    try:
        with admin_engine.connect() as conn:
            # 检查数据库是否存在
            result = conn.execute(
                text(f"SELECT 1 FROM pg_database WHERE datname = '{test_db_name}'")
            )
            exists = result.fetchone() is not None

            if not exists:
                # 创建测试数据库
                conn.execute(text(f'CREATE DATABASE "{test_db_name}"'))
    except ProgrammingError:
        # 如果数据库已存在，忽略错误
        pass
    finally:
        admin_engine.dispose()

    # 创建测试数据库引擎
    engine = create_engine(test_db_url)

    # 创建所有表
    Base.metadata.create_all(engine)

    yield engine

    # 清理：删除所有表
    Base.metadata.drop_all(engine)
    engine.dispose()

    # 删除测试数据库
    admin_engine = create_engine(admin_db_url, isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as conn:
            # 断开所有连接
            conn.execute(
                text(f"""
                    SELECT pg_terminate_backend(pg_stat_activity.pid)
                    FROM pg_stat_activity
                    WHERE pg_stat_activity.datname = '{test_db_name}'
                    AND pid <> pg_backend_pid()
                    """)
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{test_db_name}"'))
    finally:
        admin_engine.dispose()


@pytest.fixture
def db_session(db_engine) -> Session:
    """
    创建数据库会话（function 级别）。

    每个测试函数使用独立的事务，测试结束后回滚。
    """
    connection = db_engine.connect()
    transaction = connection.begin()

    session_factory = sessionmaker(bind=connection)
    session = session_factory()

    yield session

    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def db_session_no_rollback(db_engine) -> Session:
    """
    创建数据库会话（无回滚）。

    用于需要测试提交行为的场景。
    """
    session_factory = sessionmaker(bind=db_engine)
    session = session_factory()

    yield session

    session.close()

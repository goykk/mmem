"""数据库连接与初始化。"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector

from .config import settings

ROOT = Path(__file__).resolve().parent.parent
INIT_DIR = ROOT / "db" / "init"


def connect(url: str | None = None) -> psycopg.Connection:
    conn = psycopg.connect(url or settings.database_url, autocommit=False)
    register_vector(conn)
    return conn


@contextmanager
def session(url: str | None = None) -> Iterator[psycopg.Connection]:
    conn = connect(url)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def wait_for_db(url: str | None = None, timeout_s: int = 60) -> None:
    """容器刚起来时 postgres 会拒绝连接，这里做一次有限等待。"""
    deadline = time.time() + timeout_s
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            with psycopg.connect(url or settings.database_url, connect_timeout=3) as conn:
                conn.execute("select 1")
            return
        except psycopg.OperationalError as exc:  # 服务尚未就绪
            last_error = exc
            time.sleep(1)
    raise RuntimeError(f"数据库在 {timeout_s}s 内未就绪: {last_error}")


def apply_schema(url: str | None = None) -> None:
    """按文件名顺序执行 db/init 下的迁移，幂等。"""
    with psycopg.connect(url or settings.database_url, autocommit=True) as conn:
        for path in sorted(INIT_DIR.glob("*.sql")):
            conn.execute(path.read_text(encoding="utf-8"))

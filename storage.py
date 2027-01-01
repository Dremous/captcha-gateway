"""SQLite 持久化：API Key、请求日志与仪表盘统计。"""

from __future__ import annotations

import atexit
import hashlib
import logging
import os
import queue
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(ROOT / "data")))
DB_PATH = Path(os.getenv("DB_PATH", str(DATA_DIR / "captcha-gateway.db")))
# 初始值为安全默认值；启动时由 main._apply_runtime_settings() 按
# WebUI 覆盖 > 环境变量 > 默认值 刷新（非法环境变量在 runtime_settings 中告警并回退）。
LOG_RETENTION_DAYS = 30
LOG_MAX_ROWS = 20000

log = logging.getLogger("captcha-server.storage")

_DB_LOCK = threading.RLock()
_INITIALIZED = False
_LAST_PRUNE = 0.0

_KEY_CACHE_LOCK = threading.RLock()
_ACTIVE_KEY_CACHE: dict[str, tuple[int, str]] | None = None
_HAS_ANY_KEY_CACHE: bool | None = None
_KEY_CACHE_DB_PATH: str | None = None

_LOG_QUEUE_MAX = 8192
_LOG_BATCH_MAX = 200
_LOG_FLUSH = "flush"
_LOG_STOP = object()
_log_queue: queue.Queue | None = None
_log_writer_thread: threading.Thread | None = None
_log_writer_lock = threading.Lock()
_LOG_DROPPED_COUNT = 0
_LOG_DROPPED_LOCK = threading.Lock()
_LOG_LAST_DROP_WARN = 0.0


def log_queue_dropped_count() -> int:
    """返回因队列满而丢弃的请求日志条数。"""
    with _LOG_DROPPED_LOCK:
        return _LOG_DROPPED_COUNT


def _record_log_dropped() -> None:
    global _LOG_DROPPED_COUNT, _LOG_LAST_DROP_WARN
    now = time.monotonic()
    with _LOG_DROPPED_LOCK:
        _LOG_DROPPED_COUNT += 1
        dropped = _LOG_DROPPED_COUNT
        should_warn = now - _LOG_LAST_DROP_WARN >= 10.0
        if should_warn:
            _LOG_LAST_DROP_WARN = now
    if should_warn:
        log.warning(
            "请求日志队列已满，丢弃记录 dropped_total=%d（不阻塞事件循环）",
            dropped,
        )


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def _db():
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_db() -> None:
    global _INITIALIZED
    if _INITIALIZED and DB_PATH.exists():
        return
    with _DB_LOCK:
        if _INITIALIZED and DB_PATH.exists():
            return
        with _db() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS api_keys (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    key_hash TEXT NOT NULL UNIQUE,
                    key_prefix TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_used_at REAL,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    success_count INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL DEFAULT 'admin',
                    purpose TEXT NOT NULL DEFAULT '',
                    created_ip TEXT
                );
                CREATE TABLE IF NOT EXISTS request_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT,
                    key_id INTEGER,
                    key_name TEXT,
                    version TEXT,
                    code INTEGER,
                    http_status INTEGER,
                    success INTEGER NOT NULL DEFAULT 0,
                    attempted INTEGER NOT NULL DEFAULT 0,
                    latency_ms REAL NOT NULL DEFAULT 0,
                    ip TEXT,
                    error TEXT,
                    captcha_type TEXT,
                    error_stage TEXT,
                    challenge_expired INTEGER NOT NULL DEFAULT 0,
                    solver TEXT,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_logs_created ON request_logs(created_at);
                CREATE INDEX IF NOT EXISTS idx_logs_key ON request_logs(key_id);
                CREATE INDEX IF NOT EXISTS idx_logs_code ON request_logs(code);
                CREATE INDEX IF NOT EXISTS idx_logs_version ON request_logs(version);
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            _ensure_column(conn, "api_keys", "source", "TEXT NOT NULL DEFAULT 'admin'")
            _ensure_column(conn, "api_keys", "purpose", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "api_keys", "created_ip", "TEXT")
            _ensure_column(conn, "request_logs", "attempted", "INTEGER NOT NULL DEFAULT 0")
            _ensure_column(conn, "request_logs", "captcha_type", "TEXT")
            _ensure_column(conn, "request_logs", "error_stage", "TEXT")
            _ensure_column(
                conn,
                "request_logs",
                "challenge_expired",
                "INTEGER NOT NULL DEFAULT 0",
            )
            _ensure_column(conn, "request_logs", "solver", "TEXT")
            conn.execute(
                "UPDATE request_logs SET attempted = 1 "
                "WHERE attempted = 0 AND code IN (0, 50001)"
            )
        _INITIALIZED = True


def get_settings(keys: tuple[str, ...] | list[str]) -> dict[str, str]:
    _ensure_db()
    names = list(keys)
    if not names:
        return {}
    placeholders = ",".join("?" for _ in names)
    with _DB_LOCK, _db() as conn:
        rows = conn.execute(
            f"SELECT key, value FROM settings WHERE key IN ({placeholders})", names
        ).fetchall()
    return {row["key"]: row["value"] for row in rows}


def set_settings(values: dict[str, str]) -> None:
    _ensure_db()
    now = time.time()
    with _DB_LOCK, _db() as conn:
        for key, value in values.items():
            conn.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key, value, now),
            )


def replace_settings(upserts: dict[str, str], deletes: list[str]) -> None:
    """在一个事务中写入和删除设置项，保证批量保存要么全部成功要么全部回滚。"""
    _ensure_db()
    now = time.time()
    with _DB_LOCK, _db() as conn:
        for key, value in upserts.items():
            conn.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key, value, now),
            )
        for key in deletes:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    """兼容旧数据库：缺少列时自动 ALTER TABLE 补齐。"""
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def ping() -> bool:
    """健康检查：确认数据库可连接并执行查询。"""
    _ensure_db()
    with _DB_LOCK, _db() as conn:
        conn.execute("SELECT 1").fetchone()
    return True


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _key_cache_valid_locked() -> bool:
    return (
        _ACTIVE_KEY_CACHE is not None
        and _HAS_ANY_KEY_CACHE is not None
        and _KEY_CACHE_DB_PATH == str(DB_PATH)
    )


def _load_key_cache() -> None:
    """重新读取 Key 缓存。

    缓存锁必须覆盖数据库读取和缓存写回全过程：如果 Key 的创建/停用/撤销
    在查询之后、写回之前完成，旧快照不能覆盖已经发生的失效操作。
    """
    global _ACTIVE_KEY_CACHE, _HAS_ANY_KEY_CACHE, _KEY_CACHE_DB_PATH
    with _KEY_CACHE_LOCK:
        _ensure_db()
        with _DB_LOCK, _db() as conn:
            rows = conn.execute(
                "SELECT id, name, key_hash FROM api_keys WHERE enabled = 1"
            ).fetchall()
            any_row = conn.execute("SELECT 1 FROM api_keys LIMIT 1").fetchone()
            active = {
                row["key_hash"]: (int(row["id"]), row["name"])
                for row in rows
            }
            _ACTIVE_KEY_CACHE = active
            _HAS_ANY_KEY_CACHE = any_row is not None
            _KEY_CACHE_DB_PATH = str(DB_PATH)


def _invalidate_key_cache() -> None:
    global _ACTIVE_KEY_CACHE, _HAS_ANY_KEY_CACHE, _KEY_CACHE_DB_PATH
    with _KEY_CACHE_LOCK:
        _ACTIVE_KEY_CACHE = None
        _HAS_ANY_KEY_CACHE = None
        _KEY_CACHE_DB_PATH = None


def _row_to_key(row: sqlite3.Row) -> dict[str, Any]:
    uses = int(row["use_count"] or 0)
    success = int(row["success_count"] or 0)
    return {
        "id": row["id"],
        "name": row["name"],
        "key_prefix": row["key_prefix"],
        "created_at": row["created_at"],
        "enabled": bool(row["enabled"]),
        "last_used_at": row["last_used_at"],
        "use_count": uses,
        "success_count": success,
        "success_rate": round(success / uses, 4) if uses else None,
        "source": row["source"] or "admin",
        "purpose": row["purpose"] or "",
        "created_ip": row["created_ip"],
    }


def has_any_keys() -> bool:
    with _KEY_CACHE_LOCK:
        if not _key_cache_valid_locked():
            _load_key_cache()
        return bool(_HAS_ANY_KEY_CACHE)


def create_api_key(
    name: str,
    *,
    source: str = "admin",
    purpose: str = "",
    created_ip: str | None = None,
) -> tuple[dict[str, Any], str]:
    _ensure_db()
    key = "cgw_" + secrets.token_hex(20)
    prefix = key[:12]
    now = time.time()
    with _DB_LOCK, _db() as conn:
        cur = conn.execute(
            "INSERT INTO api_keys "
            "(name, key_hash, key_prefix, created_at, enabled, source, purpose, created_ip) "
            "VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
            (name, _hash_key(key), prefix, now, source, purpose, created_ip),
        )
        row = conn.execute("SELECT * FROM api_keys WHERE id = ?", (cur.lastrowid,)).fetchone()
    _invalidate_key_cache()
    return _row_to_key(row), key


def create_self_service_key(
    name: str,
    purpose: str,
    created_ip: str,
    *,
    daily_limit: int = 1,
) -> tuple[dict[str, Any] | None, str | None]:
    """创建自助申请 Key；同一 IP 在 24 小时内达到限额时返回 (None, None)。"""
    _ensure_db()
    key = "cgw_" + secrets.token_hex(20)
    prefix = key[:12]
    now = time.time()
    with _DB_LOCK, _db() as conn:
        if daily_limit > 0:
            count = int(
                conn.execute(
                    "SELECT COUNT(*) AS count FROM api_keys "
                    "WHERE source = 'self_service' AND created_ip = ? AND created_at >= ?",
                    (created_ip, now - 86400),
                ).fetchone()["count"]
            )
            if count >= daily_limit:
                return None, None
        cur = conn.execute(
            "INSERT INTO api_keys "
            "(name, key_hash, key_prefix, created_at, enabled, source, purpose, created_ip) "
            "VALUES (?, ?, ?, ?, 1, 'self_service', ?, ?)",
            (name, _hash_key(key), prefix, now, purpose, created_ip),
        )
        row = conn.execute("SELECT * FROM api_keys WHERE id = ?", (cur.lastrowid,)).fetchone()
    _invalidate_key_cache()
    return _row_to_key(row), key


def list_api_keys() -> list[dict[str, Any]]:
    flush_pending()
    _ensure_db()
    with _DB_LOCK, _db() as conn:
        rows = conn.execute("SELECT * FROM api_keys ORDER BY id DESC").fetchall()
    return [_row_to_key(row) for row in rows]


def resolve_api_key(key: str) -> dict[str, Any] | None:
    if not key:
        return None
    digest = _hash_key(key)
    with _KEY_CACHE_LOCK:
        if not _key_cache_valid_locked():
            _load_key_cache()
        item = (_ACTIVE_KEY_CACHE or {}).get(digest)
        if item is None:
            return None
        return {"id": item[0], "name": item[1]}


def set_api_key_enabled(key_id: int, enabled: bool) -> dict[str, Any] | None:
    _ensure_db()
    with _DB_LOCK, _db() as conn:
        cur = conn.execute(
            "UPDATE api_keys SET enabled = ? WHERE id = ?",
            (1 if enabled else 0, key_id),
        )
        if cur.rowcount == 0:
            return None
        row = conn.execute("SELECT * FROM api_keys WHERE id = ?", (key_id,)).fetchone()
    _invalidate_key_cache()
    return _row_to_key(row)


def delete_api_key(key_id: int) -> bool:
    _ensure_db()
    with _DB_LOCK, _db() as conn:
        cur = conn.execute("DELETE FROM api_keys WHERE id = ?", (key_id,))
        deleted = cur.rowcount > 0
    if deleted:
        _invalidate_key_cache()
    return deleted


def _prune_locked(conn: sqlite3.Connection, now: float) -> None:
    global _LAST_PRUNE
    if now - _LAST_PRUNE < 60:
        return
    _LAST_PRUNE = now
    if LOG_RETENTION_DAYS > 0:
        cutoff = now - LOG_RETENTION_DAYS * 86400
        conn.execute("DELETE FROM request_logs WHERE created_at < ?", (cutoff,))
    if LOG_MAX_ROWS > 0:
        conn.execute(
            "DELETE FROM request_logs WHERE id NOT IN "
            "(SELECT id FROM request_logs ORDER BY id DESC LIMIT ?)",
            (LOG_MAX_ROWS,),
        )


def _write_records_sync(records: list[dict[str, Any]]) -> None:
    if not records:
        return
    _ensure_db()
    now = time.time()
    rows = []
    key_seen: set[int] = set()
    key_updates: dict[int, list[int]] = {}
    for record in records:
        key_id = record.get("key_id")
        success = bool(record.get("success"))
        attempted = bool(record.get("attempted"))
        rows.append(
            (
                record.get("request_id"),
                key_id,
                record.get("key_name"),
                record.get("version"),
                record.get("code"),
                record.get("http_status"),
                1 if success else 0,
                1 if record.get("attempted") else 0,
                float(record.get("latency_ms") or 0),
                record.get("ip"),
                record.get("error"),
                record.get("captcha_type"),
                record.get("error_stage"),
                1 if record.get("challenge_expired") else 0,
                record.get("solver"),
                float(record.get("created_at") or now),
            )
        )
        if key_id is not None:
            key_seen.add(int(key_id))
            # Key 成功率与仪表盘口径一致：只统计真正进入识别流程的请求；
            # last_used_at 仍对任意已鉴权请求更新。
            if attempted:
                counts = key_updates.setdefault(int(key_id), [0, 0])
                counts[0] += 1
                if success:
                    counts[1] += 1
    with _DB_LOCK, _db() as conn:
        conn.executemany(
            "INSERT INTO request_logs "
            "(request_id, key_id, key_name, version, code, http_status, success, "
            " attempted, latency_ms, ip, error, captcha_type, error_stage, "
            " challenge_expired, solver, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        for key_id in key_seen:
            counts = key_updates.get(key_id, [0, 0])
            conn.execute(
                "UPDATE api_keys SET last_used_at = ?, use_count = use_count + ?, "
                "success_count = success_count + ? WHERE id = ?",
                (now, counts[0], counts[1], key_id),
            )
        _prune_locked(conn, now)


def _log_writer_loop() -> None:
    q = _log_queue
    if q is None:
        return
    while True:
        item = q.get()
        if item is _LOG_STOP:
            break
        if isinstance(item, tuple) and item and item[0] == _LOG_FLUSH:
            item[1].set()
            continue
        batch = [item]
        control = None
        while len(batch) < _LOG_BATCH_MAX:
            try:
                nxt = q.get_nowait()
            except queue.Empty:
                break
            if isinstance(nxt, dict):
                batch.append(nxt)
            else:
                control = nxt
                break
        try:
            _write_records_sync(batch)
        except Exception:
            log.exception("批量写入请求日志失败 count=%d", len(batch))
        if control is _LOG_STOP:
            break
        if isinstance(control, tuple) and control and control[0] == _LOG_FLUSH:
            control[1].set()


def _ensure_writer_locked() -> queue.Queue:
    global _log_queue, _log_writer_thread
    if _log_queue is None:
        _log_queue = queue.Queue(maxsize=_LOG_QUEUE_MAX)
    if _log_writer_thread is None or not _log_writer_thread.is_alive():
        _log_writer_thread = threading.Thread(
            target=_log_writer_loop,
            name="captcha-log-writer",
            daemon=True,
        )
        _log_writer_thread.start()
    return _log_queue


def flush_pending(timeout: float = 10.0) -> None:
    """等待此前入队的请求日志全部落盘；管理后台读取前调用。"""
    with _log_writer_lock:
        q = _log_queue
        thread = _log_writer_thread
    if q is None or thread is None or not thread.is_alive():
        return
    if threading.current_thread() is thread:
        return
    event = threading.Event()
    try:
        q.put((_LOG_FLUSH, event), timeout=timeout)
    except queue.Full:
        log.warning("刷新请求日志队列超时：队列已满")
        return
    if not event.wait(timeout):
        log.warning("等待请求日志写入完成超时")


def shutdown(timeout: float = 5.0) -> None:
    """停止后台写线程并刷新尚未写入的日志（进程退出时自动调用）。"""
    global _log_queue, _log_writer_thread
    with _log_writer_lock:
        q = _log_queue
        thread = _log_writer_thread
    if q is None or thread is None:
        return
    if not thread.is_alive():
        with _log_writer_lock:
            if _log_writer_thread is thread:
                _log_writer_thread = None
                _log_queue = None
        return
    flush_pending(timeout)
    try:
        q.put(_LOG_STOP, timeout=1.0)
    except queue.Full:
        return
    thread.join(timeout)
    if not thread.is_alive():
        with _log_writer_lock:
            if _log_writer_thread is thread:
                _log_writer_thread = None
                _log_queue = None


atexit.register(shutdown)


def record_request(
    *,
    request_id: str,
    key_id: int | None,
    key_name: str | None,
    version: str | None,
    code: int,
    http_status: int,
    success: bool,
    latency_ms: float,
    ip: str | None,
    error: str | None,
    attempted: bool = False,
    captcha_type: str | None = None,
    error_stage: str | None = None,
    challenge_expired: bool = False,
    solver: str | None = None,
) -> None:
    """把请求日志放入有界队列，由后台线程批量写入 SQLite。"""
    record = {
        "request_id": request_id,
        "key_id": key_id,
        "key_name": key_name,
        "version": version,
        "code": code,
        "http_status": http_status,
        "success": success,
        "latency_ms": latency_ms,
        "ip": ip,
        "error": error,
        "attempted": attempted,
        "captcha_type": captcha_type,
        "error_stage": error_stage,
        "challenge_expired": challenge_expired,
        "solver": solver,
        "created_at": time.time(),
    }
    with _log_writer_lock:
        q = _ensure_writer_locked()
    try:
        q.put_nowait(record)
    except queue.Full:
        # 过载时绝不回退到事件循环同步写 SQLite，直接丢弃并计数
        _record_log_dropped()


def _today_start() -> float:
    now = datetime.now()
    return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _period_stats(conn: sqlite3.Connection, since: float | None = None) -> dict[str, Any]:
    clauses = ["attempted = 1"]
    params: list[Any] = []
    if since is not None:
        clauses.append("created_at >= ?")
        params.append(since)
    where = " WHERE " + " AND ".join(clauses)
    row = conn.execute(
        "SELECT COUNT(*) AS total, COALESCE(SUM(success), 0) AS success, "
        "COALESCE(AVG(latency_ms), 0) AS avg_latency FROM request_logs" + where,
        params,
    ).fetchone()
    total = int(row["total"] or 0)
    success = int(row["success"] or 0)
    return {
        "total": total,
        "success": success,
        "failed": total - success,
        "success_rate": round(success / total, 4) if total else None,
        "avg_latency_ms": round(float(row["avg_latency"] or 0), 1) if total else None,
    }


def _log_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "request_id": row["request_id"],
        "key_id": row["key_id"],
        "key_name": row["key_name"],
        "version": row["version"],
        "code": row["code"],
        "http_status": row["http_status"],
        "success": bool(row["success"]),
        "attempted": bool(row["attempted"]),
        "latency_ms": round(float(row["latency_ms"] or 0), 1),
        "ip": row["ip"],
        "error": row["error"],
        "captcha_type": row["captcha_type"],
        "error_stage": row["error_stage"],
        "challenge_expired": bool(row["challenge_expired"]),
        "solver": row["solver"],
        "created_at": row["created_at"],
    }


def overview() -> dict[str, Any]:
    flush_pending()
    _ensure_db()
    today = _today_start()
    with _DB_LOCK, _db() as conn:
        today_stats = _period_stats(conn, today)
        all_stats = _period_stats(conn)
        versions = {
            row["version"] or "unknown": int(row["count"])
            for row in conn.execute(
                "SELECT version, COUNT(*) AS count FROM request_logs "
                "WHERE attempted = 1 AND created_at >= ? GROUP BY version ORDER BY count DESC",
                (today,),
            ).fetchall()
        }
        codes = [
            {
                "code": row["code"],
                "count": int(row["count"]),
                "success": bool(row["success"]),
            }
            for row in conn.execute(
                "SELECT code, success, COUNT(*) AS count FROM request_logs "
                "WHERE attempted = 1 AND created_at >= ? GROUP BY code, success ORDER BY count DESC",
                (today,),
            ).fetchall()
        ]
        key_counts = conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(enabled), 0) AS enabled FROM api_keys"
        ).fetchone()
        recent = [
            _log_row(row)
            for row in conn.execute(
                "SELECT * FROM request_logs WHERE attempted = 1 ORDER BY id DESC LIMIT 8"
            ).fetchall()
        ]
    return {
        "today": today_stats,
        "all": all_stats,
        "versions": versions,
        "codes": codes,
        "keys": {
            "total": int(key_counts["total"] or 0),
            "enabled": int(key_counts["enabled"] or 0),
        },
        "recent": recent,
    }


def timeseries(range_name: str = "24h") -> dict[str, Any]:
    flush_pending()
    _ensure_db()
    now = time.time()
    local_now = datetime.fromtimestamp(now)
    buckets: list[dict[str, Any]] = []
    if range_name == "7d":
        today_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        start_dt = today_midnight - timedelta(days=6)
        width = 86400.0
        count = 7
        start = start_dt.timestamp()
        labels = [
            (start_dt + timedelta(days=i)).strftime("%m-%d") for i in range(count)
        ]
    else:
        range_name = "24h"
        hour_start = local_now.replace(minute=0, second=0, microsecond=0)
        start_dt = hour_start - timedelta(hours=23)
        width = 3600.0
        count = 24
        start = start_dt.timestamp()
        labels = [
            (start_dt + timedelta(hours=i)).strftime("%H:00") for i in range(count)
        ]
    end = start + width * count
    raw = [[0, 0, 0.0] for _ in range(count)]  # total, success, latency_sum
    with _DB_LOCK, _db() as conn:
        rows = conn.execute(
            "SELECT created_at, success, latency_ms FROM request_logs "
            "WHERE attempted = 1 AND created_at >= ? AND created_at < ?",
            (start, end),
        ).fetchall()
    for row in rows:
        idx = int((float(row["created_at"]) - start) // width)
        if 0 <= idx < count:
            raw[idx][0] += 1
            raw[idx][1] += int(row["success"] or 0)
            raw[idx][2] += float(row["latency_ms"] or 0)
    for i in range(count):
        total, success, latency_sum = raw[i]
        buckets.append(
            {
                "label": labels[i],
                "total": total,
                "success": success,
                "failed": total - success,
                "success_rate": round(success / total, 4) if total else None,
                "avg_latency_ms": round(latency_sum / total, 1) if total else None,
            }
        )
    return {"range": range_name, "buckets": buckets}


def list_requests(
    *,
    limit: int = 20,
    offset: int = 0,
    version: str | None = None,
    status: str | None = None,
    key_id: int | None = None,
    scope: str | None = None,
) -> dict[str, Any]:
    flush_pending()
    _ensure_db()
    clauses: list[str] = []
    params: list[Any] = []
    if scope == "attempted":
        clauses.append("attempted = 1")
    elif scope == "invalid":
        clauses.append("attempted = 0")
    if version:
        clauses.append("version = ?")
        params.append(version)
    if status == "success":
        clauses.append("success = 1")
    elif status == "fail":
        clauses.append("success = 0")
    if key_id is not None:
        clauses.append("key_id = ?")
        params.append(key_id)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    with _DB_LOCK, _db() as conn:
        total = int(
            conn.execute(
                "SELECT COUNT(*) AS count FROM request_logs" + where, params
            ).fetchone()["count"]
        )
        rows = conn.execute(
            "SELECT * FROM request_logs" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
    return {"total": total, "limit": limit, "offset": offset, "items": [_log_row(r) for r in rows]}
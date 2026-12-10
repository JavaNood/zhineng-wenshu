"""DuckDB 连接与视图注册：启动时把两张日表注册为英文别名视图。"""
from __future__ import annotations
import duckdb
from .config import DATA_DIR

# 中文表名 -> 英文别名（SQL 中建议用英文别名，避免引号负担）
ALIASES = {
    "fact_企业日": ("enterprise_day", "fact_企业日.csv"),
    "fact_用户日": ("user_day", "fact_用户日.csv"),
}

_ENTERPRISE_INT = {
    "enterprise_user_count", "daily_login_user_count", "daily_login_cnt",
    "c2c_msg_cnt", "group_msg_cnt", "ai_official_comm_user_cnt", "ai_official_call_cnt",
    "contact_chg_cnt", "quick_notice_msg_cnt", "ct_total_reach_cnt",
    "group_invt_cnt", "friend_req_cnt", "login_dev_cnt",
}

_conn: duckdb.DuckDBPyConnection | None = None


def _view_sql(alias: str, path: str, integer_columns: set[str]) -> str:
    describe = duckdb.connect().execute(
        "DESCRIBE SELECT * FROM read_csv_auto(?, header=true, all_varchar=true)",
        [path],
    ).fetchall()
    pieces = []
    for name, *_rest in describe:
        if name in integer_columns:
            pieces.append(f'TRY_CAST("{name}" AS INTEGER) AS "{name}"')
        else:
            pieces.append(f'"{name}"')
    select = ", ".join(pieces)
    return (
        f"CREATE OR REPLACE VIEW {alias} AS "
        f"SELECT {select} FROM read_csv_auto('{path}', header=true, all_varchar=true)"
    )


def init_db() -> duckdb.DuckDBPyConnection:
    global _conn
    if _conn is not None:
        return _conn
    _conn = duckdb.connect(":memory:")
    for _cn, (alias, fname) in ALIASES.items():
        integers = _ENTERPRISE_INT if alias == "enterprise_day" else set()
        _conn.execute(_view_sql(alias, str(DATA_DIR / fname), integers))
    return _conn


def get_connection() -> duckdb.DuckDBPyConnection:
    if _conn is None:
        return init_db()
    return _conn


def new_cursor() -> duckdb.DuckDBPyConnection:
    """每个子 Agent 独立 cursor（DuckDB 连接非线程安全）。"""
    return get_connection().cursor()


# 给 LLM 的表别名与关键字段说明（写进工具提示，避免猜表名）
ALIAS_DOC = {
    "enterprise_day": "fact_企业日（一家企业一天，dt 为 yyyyMMdd）",
    "user_day": "fact_用户日（一个用户一天，dt 为 yyyy-MM-dd，计数字段是字符串）",
}

#!/usr/bin/env python3
"""PostgreSQL MCP Server — explore any configured database from Claude."""

import json
import os
import re
import decimal
import datetime
from pathlib import Path
from typing import Any

import asyncpg
from fastmcp import FastMCP

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def _resolve_config_path() -> Path:
    """
    Locate databases.json in priority order:
      1. PG_MCP_CONFIG env var (absolute or relative path)
      2. ~/.config/pg-readonly-mcp/databases.json  (XDG-style user config)
      3. ./databases.json  (CWD fallback, for local dev)
    """
    if env := os.environ.get("PG_MCP_CONFIG"):
        return Path(env).expanduser().resolve()

    xdg = Path.home() / ".config" / "pg-readonly-mcp" / "databases.json"
    if xdg.exists():
        return xdg

    return Path.cwd() / "databases.json"


def _load_databases() -> dict[str, str]:
    config_path = _resolve_config_path()
    if not config_path.exists():
        raise FileNotFoundError(
            "No databases.json found. Searched in order:\n"
            "  1. $PG_MCP_CONFIG env var\n"
            f"  2. {Path.home() / '.config' / 'pg-readonly-mcp' / 'databases.json'}\n"
            f"  3. {Path.cwd() / 'databases.json'}\n"
            "Create one of the above or set PG_MCP_CONFIG=/path/to/databases.json."
        )
    try:
        with open(config_path) as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"databases.json at {config_path} is not valid JSON: {e}")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_SAFE_IDENT = re.compile(r"^[A-Za-z0-9_]+$")


def _check_ident(name: str) -> None:
    """Reject identifiers that could be used for SQL injection."""
    if not _SAFE_IDENT.match(name):
        raise ValueError(
            f"Unsafe identifier '{name}'. Only letters, digits, and underscores are allowed."
        )


def _serialize(value: Any) -> Any:
    """Convert asyncpg types that aren't JSON-serializable."""
    if isinstance(value, (datetime.date, datetime.datetime, datetime.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (bytes, memoryview)):
        return value.hex() if isinstance(value, bytes) else bytes(value).hex()
    if isinstance(value, list):
        return [_serialize(v) for v in value]
    return value


def _to_dicts(rows: list[asyncpg.Record]) -> list[dict[str, Any]]:
    return [{k: _serialize(v) for k, v in dict(r).items()} for r in rows]


async def _connect(db: str) -> asyncpg.Connection:
    databases = _load_databases()
    if db not in databases:
        available = ", ".join(databases) or "(none configured)"
        raise ValueError(f"Unknown database '{db}'. Configured names: {available}")
    try:
        return await asyncpg.connect(databases[db])
    except (asyncpg.InvalidPasswordError, asyncpg.InvalidAuthorizationSpecificationError) as e:
        raise ConnectionError(f"Authentication failed for '{db}': {e}")
    except OSError as e:
        raise ConnectionError(f"Could not reach host for '{db}': {e}")
    except Exception as e:
        raise ConnectionError(f"Connection error for '{db}': {e}")


# ---------------------------------------------------------------------------
# MCP Server
# ---------------------------------------------------------------------------

mcp = FastMCP(
    "PostgreSQL Explorer",
    instructions=(
        "Use these tools to explore PostgreSQL databases. "
        "All queries are read-only. Start with list_databases, then list_tables, "
        "then describe_table or get_sample_rows to understand a schema."
    ),
)


# -- Tool 1 ------------------------------------------------------------------

@mcp.tool()
async def list_databases() -> list[str]:
    """List all database names that are configured in databases.json."""
    return list(_load_databases().keys())


# -- Tool 2 ------------------------------------------------------------------

@mcp.tool()
async def list_tables(db: str) -> list[dict[str, str]]:
    """
    List all user tables in a database.

    Args:
        db: The database name as defined in databases.json.

    Returns:
        A list of {schema, table} objects, sorted by schema then table name.
    """
    conn = await _connect(db)
    try:
        rows = await conn.fetch("""
            SELECT table_schema, table_name
            FROM information_schema.tables
            WHERE table_type = 'BASE TABLE'
              AND table_schema NOT IN ('pg_catalog', 'information_schema')
            ORDER BY table_schema, table_name
        """)
        return [{"schema": r["table_schema"], "table": r["table_name"]} for r in rows]
    finally:
        await conn.close()


# -- Tool 3 ------------------------------------------------------------------

@mcp.tool()
async def describe_table(db: str, table: str) -> dict[str, Any]:
    """
    Describe a table: columns, data types, nullability, defaults,
    primary keys, and foreign keys.

    Args:
        db:    Database name (from databases.json).
        table: Table name. Use 'schema.table' notation or just 'table'
               (defaults to the 'public' schema).

    Returns:
        A dict with 'schema', 'table', 'columns', and 'foreign_keys'.
    """
    schema, tname = ("public", table) if "." not in table else table.split(".", 1)
    conn = await _connect(db)
    try:
        columns = await conn.fetch("""
            SELECT
                c.column_name,
                c.data_type,
                c.character_maximum_length,
                c.numeric_precision,
                c.is_nullable,
                c.column_default,
                COALESCE(pk.is_pk, false) AS is_primary_key
            FROM information_schema.columns c
            LEFT JOIN (
                SELECT kcu.column_name, true AS is_pk
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                    ON tc.constraint_name = kcu.constraint_name
                   AND tc.table_schema    = kcu.table_schema
                   AND tc.table_name      = kcu.table_name
                WHERE tc.constraint_type = 'PRIMARY KEY'
                  AND tc.table_schema    = $1
                  AND tc.table_name      = $2
            ) pk USING (column_name)
            WHERE c.table_schema = $1 AND c.table_name = $2
            ORDER BY c.ordinal_position
        """, schema, tname)

        if not columns:
            raise ValueError(f"Table '{schema}.{tname}' not found in database '{db}'.")

        fkeys = await conn.fetch("""
            SELECT
                kcu.column_name,
                ccu.table_schema AS foreign_schema,
                ccu.table_name   AS foreign_table,
                ccu.column_name  AS foreign_column,
                tc.constraint_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
                ON tc.constraint_name = kcu.constraint_name
               AND tc.table_schema    = kcu.table_schema
            JOIN information_schema.constraint_column_usage ccu
                ON ccu.constraint_name = tc.constraint_name
               AND ccu.table_schema    = tc.table_schema
            WHERE tc.constraint_type = 'FOREIGN KEY'
              AND tc.table_schema    = $1
              AND tc.table_name      = $2
        """, schema, tname)

        def _col_type(r: asyncpg.Record) -> str:
            t = r["data_type"]
            if r["character_maximum_length"]:
                return f"{t}({r['character_maximum_length']})"
            if r["numeric_precision"] and t in ("numeric", "decimal"):
                return f"{t}({r['numeric_precision']})"
            return t

        return {
            "schema": schema,
            "table": tname,
            "columns": [
                {
                    "name": r["column_name"],
                    "type": _col_type(r),
                    "nullable": r["is_nullable"] == "YES",
                    "default": r["column_default"],
                    "primary_key": bool(r["is_primary_key"]),
                }
                for r in columns
            ],
            "foreign_keys": [
                {
                    "column": r["column_name"],
                    "references": f"{r['foreign_schema']}.{r['foreign_table']}({r['foreign_column']})",
                    "constraint_name": r["constraint_name"],
                }
                for r in fkeys
            ],
        }
    finally:
        await conn.close()


# -- Tool 4 ------------------------------------------------------------------

@mcp.tool()
async def get_sample_rows(db: str, table: str, limit: int = 5) -> list[dict[str, Any]]:
    """
    Fetch sample rows from a table.

    Args:
        db:    Database name (from databases.json).
        table: Table name. Supports 'schema.table' notation.
        limit: Number of rows to return (1–100, default 5).

    Returns:
        A list of row dicts. Values are JSON-serializable.
    """
    limit = max(1, min(limit, 100))
    schema, tname = ("public", table) if "." not in table else table.split(".", 1)
    _check_ident(schema)
    _check_ident(tname)

    conn = await _connect(db)
    try:
        rows = await conn.fetch(f'SELECT * FROM "{schema}"."{tname}" LIMIT $1', limit)
        return _to_dicts(rows)
    except asyncpg.UndefinedTableError:
        raise ValueError(f"Table '{schema}.{tname}' not found in database '{db}'.")
    finally:
        await conn.close()


# -- Tool 5 ------------------------------------------------------------------

@mcp.tool()
async def run_query(db: str, sql: str) -> list[dict[str, Any]]:
    """
    Execute a read-only SQL SELECT query.

    The query runs inside a READ ONLY transaction that is always rolled back,
    making it impossible for any mutation (INSERT/UPDATE/DELETE/DDL) to persist,
    even if the SQL attempts it.

    Args:
        db:  Database name (from databases.json).
        sql: A SQL query string. Only SELECT and read-only CTEs are safe to use.

    Returns:
        A list of row dicts, or an error message if the query fails.
    """
    conn = await _connect(db)
    try:
        txn = conn.transaction(readonly=True)
        await txn.start()
        try:
            rows = await conn.fetch(sql)
            return _to_dicts(rows)
        except asyncpg.PostgresError as e:
            raise ValueError(f"Query failed: {e}")
        finally:
            await txn.rollback()
    finally:
        await conn.close()

    return []


# -- Tool 6 ------------------------------------------------------------------

@mcp.tool()
async def get_table_stats(db: str, table: str) -> dict[str, Any]:
    """
    Return storage statistics for a table: estimated row count and sizes.

    Args:
        db:    Database name (from databases.json).
        table: Table name. Supports 'schema.table' notation.

    Returns:
        A dict with estimated_row_count, total_size, table_size, indexes_size.
    """
    schema, tname = ("public", table) if "." not in table else table.split(".", 1)
    _check_ident(schema)
    _check_ident(tname)

    conn = await _connect(db)
    try:
        row = await conn.fetchrow("""
            SELECT
                c.reltuples::bigint                                          AS estimated_row_count,
                pg_size_pretty(pg_total_relation_size(c.oid))                AS total_size,
                pg_size_pretty(pg_relation_size(c.oid))                      AS table_size,
                pg_size_pretty(
                    pg_total_relation_size(c.oid) - pg_relation_size(c.oid)
                )                                                            AS indexes_size
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = $1 AND c.relname = $2
        """, schema, tname)

        if row is None:
            raise ValueError(f"Table '{schema}.{tname}' not found in database '{db}'.")

        return {
            "schema": schema,
            "table": tname,
            "estimated_row_count": row["estimated_row_count"],
            "total_size": row["total_size"],
            "table_size": row["table_size"],
            "indexes_size": row["indexes_size"],
        }
    finally:
        await conn.close()


# -- Tool 7 ------------------------------------------------------------------

@mcp.tool()
async def find_relationships(db: str) -> list[dict[str, str]]:
    """
    List every foreign key relationship in the database.

    Args:
        db: Database name (from databases.json).

    Returns:
        A list of {from, to, constraint_name} dicts, e.g.
        {"from": "public.orders.user_id", "to": "public.users.id", ...}
    """
    conn = await _connect(db)
    try:
        rows = await conn.fetch("""
            SELECT
                tc.table_schema   AS from_schema,
                tc.table_name     AS from_table,
                kcu.column_name   AS from_column,
                ccu.table_schema  AS to_schema,
                ccu.table_name    AS to_table,
                ccu.column_name   AS to_column,
                tc.constraint_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
                ON tc.constraint_name = kcu.constraint_name
               AND tc.table_schema    = kcu.table_schema
            JOIN information_schema.constraint_column_usage ccu
                ON ccu.constraint_name = tc.constraint_name
               AND ccu.table_schema    = tc.table_schema
            WHERE tc.constraint_type = 'FOREIGN KEY'
            ORDER BY from_schema, from_table, from_column
        """)
        return [
            {
                "from": f"{r['from_schema']}.{r['from_table']}.{r['from_column']}",
                "to":   f"{r['to_schema']}.{r['to_table']}.{r['to_column']}",
                "constraint_name": r["constraint_name"],
            }
            for r in rows
        ]
    finally:
        await conn.close()


# -- Tool 8 ------------------------------------------------------------------

@mcp.tool()
async def search_column_names(db: str, keyword: str) -> list[dict[str, str]]:
    """
    Find tables and columns whose names contain a keyword (case-insensitive).
    Useful for navigating large schemas where you know part of a column or table name.

    Args:
        db:      Database name (from databases.json).
        keyword: Substring to search for in table names and column names.

    Returns:
        A list of {schema, table, column, type} dicts.
    """
    conn = await _connect(db)
    try:
        rows = await conn.fetch("""
            SELECT
                table_schema,
                table_name,
                column_name,
                data_type
            FROM information_schema.columns
            WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
              AND (column_name ILIKE $1 OR table_name ILIKE $1)
            ORDER BY table_schema, table_name, column_name
        """, f"%{keyword}%")
        return [
            {
                "schema": r["table_schema"],
                "table":  r["table_name"],
                "column": r["column_name"],
                "type":   r["data_type"],
            }
            for r in rows
        ]
    finally:
        await conn.close()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()

# PostgreSQL MCP Server

A production-ready MCP server built with [FastMCP](https://github.com/jlowin/fastmcp) that lets Claude explore any PostgreSQL database you point it at.

## Features

| Tool | Description |
|---|---|
| `list_databases` | List all configured database names |
| `list_tables(db)` | List every user table with schema |
| `describe_table(db, table)` | Columns, types, nullability, PKs, FKs |
| `get_sample_rows(db, table, limit)` | Fetch up to 100 sample rows |
| `run_query(db, sql)` | Run any read-only SELECT (enforced at the DB level) |
| `get_table_stats(db, table)` | Estimated row count + sizes on disk |
| `find_relationships(db)` | All foreign key relationships in the DB |
| `search_column_names(db, keyword)` | Find tables/columns matching a keyword |

All queries are strictly **read-only**. `run_query` wraps every execution in a `READ ONLY` transaction that is always rolled back, so no mutation can ever persist.

---

## Setup

### 1. Install dependencies

```bash
uv sync
```

### 2. Configure your databases

Edit `databases.json` with named connections:

```json
{
  "mydb":    "postgresql://user:password@localhost:5432/mydbname",
  "staging": "postgresql://user:password@staging-host:5432/stagingdb"
}
```

The keys (`"mydb"`, `"staging"`) are the names you pass to every tool as the `db` argument.

### 3. Run the server

```bash
uv run server.py
```

FastMCP defaults to stdio transport, which is what Claude Desktop expects.

---

## Wiring into Claude Desktop

Find (or create) your Claude Desktop config file:

- **macOS**: `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Windows**: `%APPDATA%\Claude\claude_desktop_config.json`

Add the server under `mcpServers`:

```json
{
  "mcpServers": {
    "postgres": {
      "command": "uv",
      "args": [
        "run",
        "--project", "/absolute/path/to/my_postgresql_mcp",
        "/absolute/path/to/my_postgresql_mcp/server.py"
      ]
    }
  }
}
```

Restart Claude Desktop and the tools will appear automatically.

---

## Wiring into Claude Code (claude.ai)

Run the server with the `streamable-http` transport:

```python
# at the bottom of server.py, swap mcp.run() for:
mcp.run(transport="streamable-http", host="127.0.0.1", port=8000)
```

Start it:

```bash
uv run server.py
```

Then register it with Claude Code:

```bash
claude mcp add postgres --transport http http://127.0.0.1:8000/mcp
```

---

## Security notes

- **`run_query`** runs inside a `readonly=True` transaction that is always rolled back. DML is blocked at the engine level; DDL is undone by the rollback (PostgreSQL DDL is transactional).
- **`get_sample_rows`** and **`get_table_stats`** validate table/schema identifiers against `[A-Za-z0-9_]` before interpolating them into SQL.
- Connection credentials live only in `databases.json`. Do not commit that file if it contains real passwords — add it to `.gitignore`.

---

## Example session with Claude

```
You: What databases do you have access to?
Claude: [calls list_databases] → ["mydb", "staging"]

You: List the tables in mydb
Claude: [calls list_tables("mydb")] → [{schema: "public", table: "users"}, ...]

You: Describe the orders table
Claude: [calls describe_table("mydb", "orders")] → columns, PKs, FKs ...

You: How big is the orders table?
Claude: [calls get_table_stats("mydb", "orders")] → {estimated_row_count: 1200000, total_size: "843 MB", ...}

You: Find all columns related to "email"
Claude: [calls search_column_names("mydb", "email")] → [{table: "users", column: "email"}, ...]

You: Run SELECT count(*) FROM users WHERE created_at > now() - interval '7 days'
Claude: [calls run_query("mydb", "SELECT count(*) FROM users ...")] → [{count: 1423}]
```

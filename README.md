# pg-readonly-mcp

A read-only PostgreSQL MCP server for Claude. Lets Claude explore any PostgreSQL database you point it at — schema, data, statistics, relationships — without being able to mutate anything.

Install directly from GitHub with `uvx`. No local clone required.

---

## Tools

| Tool | Description |
|---|---|
| `list_databases` | List all configured database names |
| `list_tables(db)` | List every user table with schema |
| `describe_table(db, table)` | Columns, types, nullability, PKs, FKs |
| `get_sample_rows(db, table, limit)` | Fetch up to 100 sample rows |
| `run_query(db, sql)` | Run any SELECT (enforced read-only at DB level) |
| `get_table_stats(db, table)` | Estimated row count + sizes on disk |
| `find_relationships(db)` | All foreign key relationships in the DB |
| `search_column_names(db, keyword)` | Find tables/columns matching a keyword |

All queries are strictly **read-only**. `run_query` wraps every execution in a `READ ONLY` transaction that is always rolled back — no mutation can ever persist.

---

## Step 1 — Create your databases.json

Create the config file with your PostgreSQL connection strings (no clone needed):

```bash
mkdir -p ~/.config/pg-readonly-mcp
cat > ~/.config/pg-readonly-mcp/databases.json << 'EOF'
{
  "mydb":    "postgresql://user:password@localhost:5432/mydbname",
  "staging": "postgresql://readonly_user:password@staging-host:5432/stagingdb"
}
EOF
```

The keys (`"mydb"`, `"staging"`) are the names passed to every tool as the `db` argument.

### Where the server looks for databases.json

| Priority | Location |
|---|---|
| 1 | Path in `PG_MCP_CONFIG` env var |
| 2 | `~/.config/pg-readonly-mcp/databases.json` |
| 3 | `./databases.json` (current working directory) |

`~/.config/pg-readonly-mcp/databases.json` is the recommended location for any persistent install.

---

## Step 2 — Add to Claude

### Claude Desktop

Edit `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or `%APPDATA%\Claude\claude_desktop_config.json` (Windows):

```json
{
  "mcpServers": {
    "postgres": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/kennedybacelar/my_postgresql_mcp",
        "pg-readonly-mcp"
      ],
      "env": {
        "PG_MCP_CONFIG": "/Users/yourname/.config/pg-readonly-mcp/databases.json"
      }
    }
  }
}
```

Replace `/Users/yourname/` with your actual home directory. Restart Claude Desktop.

### Claude Code (CLI)

Add to the current project only:

```bash
claude mcp add postgres \
  -e PG_MCP_CONFIG=$HOME/.config/pg-readonly-mcp/databases.json \
  -- uvx --from git+https://github.com/kennedybacelar/my_postgresql_mcp pg-readonly-mcp
```

Add globally across all your projects (`-s user`):

```bash
claude mcp add postgres -s user \
  -e PG_MCP_CONFIG=$HOME/.config/pg-readonly-mcp/databases.json \
  -- uvx --from git+https://github.com/kennedybacelar/my_postgresql_mcp pg-readonly-mcp
```

Verify it was added:

```bash
claude mcp list
```

---

## Pinning to a specific version

For production stability, pin to a tag or commit instead of tracking `HEAD`:

```bash
# by tag
"git+https://github.com/kennedybacelar/my_postgresql_mcp@v0.1.0"

# by commit
"git+https://github.com/kennedybacelar/my_postgresql_mcp@<commit-sha>"
```

---

## Local development

```bash
git clone git@github.com:kennedybacelar/my_postgresql_mcp.git
cd my_postgresql_mcp
uv sync
cp databases.example.json databases.json   # then edit with your credentials
uv run pg-readonly-mcp                     # starts the stdio server
```

Test the local build with uvx before pushing:

```bash
uvx --from . pg-readonly-mcp
```

---

## Security

- **`run_query`** executes inside a `readonly=True` transaction that is always rolled back. DML is blocked at the PostgreSQL engine level; DDL is undone by the rollback (PostgreSQL DDL is transactional).
- **`get_sample_rows`** and **`get_table_stats`** validate schema and table identifiers against `[A-Za-z0-9_]` before interpolating them into SQL.
- `databases.json` is gitignored. Never commit a file containing real credentials.

---

## Example session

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
Claude: [calls run_query("mydb", "...")] → [{count: 1423}]
```

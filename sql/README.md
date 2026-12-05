# ConnectSafe SQL

- `schema.sql` — base tables (Stage 3) plus Stage 4 `TripAlerts` / `TripRiskSnapshots`
- `advanced_queries.sql` — Stage 3 ad-hoc advanced queries
- `stage4_migration.sql` — Stage 4 tables, triggers, stored procedure, indexes

## Apply Stage 4 migration (Cloud SQL)

With Auth Proxy on port 3307:

```bash
source ../app/.env
MYSQL_PWD="$DB_PASSWORD" mysql --get-server-public-key \
  -h "$DB_HOST" -P "$DB_PORT" -u "$DB_USER" "$DB_NAME" < stage4_migration.sql
```

Docs copy of the same programs: `../doc/advanced_db_programs.sql`.

from flask import Flask, jsonify, request
from flask_cors import CORS
import psycopg
from psycopg import sql
from psycopg.types.json import Json


def create_app() -> Flask:
    app = Flask(__name__)

    # Enable CORS for development - allow Vite dev server (5173 by default)
    CORS(
        app,
        resources={r"/*": {"origins": ["http://localhost:5173", "http://127.0.0.1:5173"]}},
        supports_credentials=False,
    )

    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    @app.post("/api/auth/login")
    def login():
        data = request.get_json(silent=True) or {}
        username = (data.get("username") or "").strip()
        password = (data.get("password") or "").strip()

        if username == "admin" and password == "admin":
            # Normally you'd issue a JWT. Here we return a mock token.
            return jsonify({
                "token": "dev-mock-token",
                "user": {
                    "username": "admin",
                    "role": "Administrator"
                }
            })

        return jsonify({"message": "Invalid credentials"}), 401

    @app.get("/api/auth/verify")
    def verify():
        auth_header = request.headers.get("Authorization", "")
        # Expecting: Authorization: Bearer dev-mock-token
        prefix = "Bearer "
        token = auth_header[len(prefix):] if auth_header.startswith(prefix) else None
        if token == "dev-mock-token":
            return jsonify({
                "valid": True,
                "user": {
                    "username": "admin",
                    "role": "Administrator"
                }
            })
        return jsonify({"valid": False}), 401

    @app.post("/api/db/test")
    def db_test():
        payload = request.get_json(silent=True) or {}
        # Expected Postgres fields
        host = (payload.get("host") or "").strip()
        port = int(payload.get("port") or 5432)
        database = (payload.get("database") or payload.get("dbname") or "").strip()
        user = (payload.get("user") or payload.get("username") or "").strip()
        password = (payload.get("password") or "").strip()
        sslmode = (payload.get("sslmode") or "prefer").strip()
        target_type = (payload.get("type") or "source").strip()  # 'source' or 'target'

        if not host or not database or not user:
            return jsonify({"ok": False, "message": "host, database and user are required"}), 400
        if not (1 <= port <= 65535):
            return jsonify({"ok": False, "message": "invalid port"}), 400

        # Mock logic: fail if host contains 'fail'
        if "fail" in host.lower():
            return jsonify({"ok": False, "message": f"Cannot connect to {target_type} database"}), 200

        # In real impl: attempt psycopg connection here
        # Simulate success
        return jsonify({
            "ok": True,
            "latencyMs": 37,
            "details": {
                "host": host,
                "port": port,
                "database": database,
                "user": user,
                "sslmode": sslmode,
                "type": target_type,
            },
            "message": f"Connected to {target_type} database"
        })

    def _pg_conninfo(cfg: dict) -> str:
        return (
            f"host={cfg['host']} port={cfg['port']} dbname={cfg['database']} user={cfg['user']} "
            f"password={cfg.get('password','')} sslmode={cfg.get('sslmode','prefer')}"
        )

    @app.post("/api/db/schemas")
    def list_schemas():
        payload = request.get_json(silent=True) or {}
        required = ["host", "port", "database", "user"]
        if not all(payload.get(k) for k in required):
            return jsonify({"ok": False, "message": "missing connection fields"}), 400
        try:
            with psycopg.connect(_pg_conninfo(payload), connect_timeout=3) as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        select schema_name
                        from information_schema.schemata
                        where schema_name not in ('pg_catalog','information_schema')
                        order by schema_name
                    """)
                    rows = [r[0] for r in cur.fetchall()]
            return jsonify({"ok": True, "schemas": rows})
        except Exception as e:
            return jsonify({"ok": False, "message": str(e)}), 200

    @app.post("/api/db/tables")
    def list_tables():
        payload = request.get_json(silent=True) or {}
        schema = (payload.get("schema") or "").strip()
        required = ["host", "port", "database", "user", "schema"]
        if not schema or not all(payload.get(k) for k in ["host", "port", "database", "user"]):
            return jsonify({"ok": False, "message": "missing connection fields or schema"}), 400
        try:
            with psycopg.connect(_pg_conninfo(payload), connect_timeout=3) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select table_name from information_schema.tables
                        where table_schema = %s and table_type='BASE TABLE'
                        order by table_name
                        """,
                        (schema,),
                    )
                    rows = [r[0] for r in cur.fetchall()]
            return jsonify({"ok": True, "tables": rows})
        except Exception as e:
            return jsonify({"ok": False, "message": str(e)}), 200

    # ---- Transformation workflow ----
    def _get_transform_conn(payload: dict) -> dict:
        # Prefer explicit transform connection, fallback to payload itself
        t = payload.get("transformConn") or payload
        return {
            "host": (t.get("host") or "").strip(),
            "port": int(t.get("port") or 5432),
            "database": (t.get("database") or "").strip(),
            "user": (t.get("user") or "").strip(),
            "password": t.get("password") or "",
            "sslmode": (t.get("sslmode") or "prefer").strip(),
        }

    @app.post("/api/transform/init")
    def transform_init():
        payload = request.get_json(silent=True) or {}
        cfg = _get_transform_conn(payload)
        if not all([cfg["host"], cfg["database"], cfg["user"]]):
            return jsonify({"ok": False, "message": "missing transform connection fields"}), 400
        temp_schema = payload.get("tempSchema") or "tmp_transform"
        temp_table = payload.get("tempTable") or "temp_table"
        try:
            with psycopg.connect(_pg_conninfo(cfg), connect_timeout=3) as conn:
                with conn.cursor() as cur:
                    cur.execute(f"create schema if not exists {psycopg.sql.Identifier(temp_schema).as_string(conn)}")
                    conn.commit()
            return jsonify({"ok": True, "tempSchema": temp_schema, "tempTable": temp_table})
        except Exception as e:
            return jsonify({"ok": False, "message": str(e)}), 200

    @app.post("/api/transform/validate")
    def transform_validate():
        payload = request.get_json(silent=True) or {}
        cfg = _get_transform_conn(payload)
        sql_text = (payload.get("sql") or "").strip()
        if not sql_text:
            return jsonify({"ok": False, "message": "sql is required"}), 400
        try:
            with psycopg.connect(_pg_conninfo(cfg), connect_timeout=3) as conn:
                with conn.cursor() as cur:
                    cur.execute("EXPLAIN " + sql_text)
            return jsonify({"ok": True})
        except Exception as e:
            return jsonify({"ok": False, "message": str(e)}), 200

    @app.post("/api/transform/execute")
    def transform_execute():
        payload = request.get_json(silent=True) or {}
        cfg = _get_transform_conn(payload)
        sql_text = (payload.get("sql") or "").strip()
        temp_schema = payload.get("tempSchema") or "tmp_transform"
        temp_table = payload.get("tempTable") or "temp_table"
        if not sql_text:
            return jsonify({"ok": False, "message": "sql is required"}), 400
        try:
            with psycopg.connect(_pg_conninfo(cfg)) as conn:
                with conn.cursor() as cur:
                    # Ensure schema exists
                    cur.execute(f"create schema if not exists {psycopg.sql.Identifier(temp_schema).as_string(conn)}")
                    # Replace temp table with current result
                    cur.execute(f"drop table if exists {psycopg.sql.Identifier(temp_schema).as_string(conn)}.{psycopg.sql.Identifier(temp_table).as_string(conn)}")
                    cur.execute(
                        f"create table {psycopg.sql.Identifier(temp_schema).as_string(conn)}.{psycopg.sql.Identifier(temp_table).as_string(conn)} as " + sql_text
                    )
                conn.commit()
            return jsonify({"ok": True, "tempSchema": temp_schema, "tempTable": temp_table})
        except Exception as e:
            return jsonify({"ok": False, "message": str(e)}), 200

    @app.post("/api/transform/output")
    def transform_output():
        payload = request.get_json(silent=True) or {}
        cfg = _get_transform_conn(payload)
        temp_schema = payload.get("tempSchema") or "tmp_transform"
        temp_table = payload.get("tempTable") or "temp_table"
        limit = int(payload.get("limit") or 100)
        try:
            with psycopg.connect(_pg_conninfo(cfg)) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"select * from {psycopg.sql.Identifier(temp_schema).as_string(conn)}.{psycopg.sql.Identifier(temp_table).as_string(conn)} limit %s",
                        (limit,),
                    )
                    rows = cur.fetchall()
                    cols = [d[0] for d in cur.description]
            data = [dict(zip(cols, r)) for r in rows]
            return jsonify({"ok": True, "columns": cols, "rows": data})
        except Exception as e:
            return jsonify({"ok": False, "message": str(e)}), 200

    @app.post("/api/transform/seed")
    def transform_seed():
        payload = request.get_json(silent=True) or {}
        cfg = _get_transform_conn(payload)
        src_schema = (payload.get("schema") or "").strip()
        tables = payload.get("tables") or []
        meta_table = "selected_tables"
        temp_schema = payload.get("tempSchema") or "tmp_transform"
        if not src_schema or not isinstance(tables, list) or not tables:
            return jsonify({"ok": False, "message": "schema and tables are required"}), 400
        try:
            with psycopg.connect(_pg_conninfo(cfg)) as conn:
                with conn.cursor() as cur:
                    cur.execute(f"create schema if not exists {psycopg.sql.Identifier(temp_schema).as_string(conn)}")
                    cur.execute(
                        f"create table if not exists {psycopg.sql.Identifier(temp_schema).as_string(conn)}.{meta_table} (schema_name text not null, table_name text not null)"
                    )
                    cur.execute(f"delete from {psycopg.sql.Identifier(temp_schema).as_string(conn)}.{meta_table}")
                    for t in tables:
                        cur.execute(
                            f"insert into {psycopg.sql.Identifier(temp_schema).as_string(conn)}.{meta_table} (schema_name, table_name) values (%s, %s)",
                            (src_schema, t),
                        )
                conn.commit()
            return jsonify({"ok": True})
        except Exception as e:
            return jsonify({"ok": False, "message": str(e)}), 200

    def _map_pg_type(data_type: str) -> str:
        t = (data_type or '').lower()
        # Simplified mapping
        if t in ('smallint', 'integer', 'int', 'int2', 'int4'): return 'integer'
        if t in ('bigint', 'int8'): return 'bigint'
        if 'numeric' in t or 'decimal' in t: return 'numeric'
        if t in ('real', 'float4'): return 'real'
        if 'double' in t or t == 'float8': return 'double precision'
        if 'timestamp' in t: return 'timestamp'
        if t == 'date': return 'date'
        if t == 'time': return 'time'
        if 'bool' in t: return 'boolean'
        if 'jsonb' in t: return 'jsonb'
        if 'json' in t: return 'json'
        if t == 'uuid': return 'uuid'
        if 'text' in t: return 'text'
        if 'char' in t or 'character' in t or 'varchar' in t: return 'text'
        # Fallback
        return 'text'

    def _normalize_conn(c: dict) -> dict:
        if not isinstance(c, dict):
            return {}
        return {
            "host": (c.get("host") or "").strip(),
            "port": int(c.get("port") or 5432),
            "database": (c.get("database") or c.get("dbname") or "").strip(),
            "user": (c.get("user") or c.get("username") or "").strip(),
            "password": c.get("password") or "",
            "sslmode": (c.get("sslmode") or "prefer").strip(),
        }

    @app.post("/api/transform/load")
    def transform_load():
        payload = request.get_json(silent=True) or {}
        src = _normalize_conn(payload.get("sourceConn") or {})
        dst = _normalize_conn(payload.get("transformConn") or {})
        src_schema = (payload.get("schema") or "").strip()
        
        tables = payload.get("tables") or []
        target_schema = payload.get("targetSchema") or "transformations"


        if not all([(src.get('host')), (src.get('database')), (src.get('user'))]):
            return jsonify({"ok": False, "message": "missing source connection fields"}), 400
        if not all([(dst.get('host')), (dst.get('database')), (dst.get('user'))]):
            return jsonify({"ok": False, "message": "missing transform connection fields"}), 400
        if not src_schema or not tables:
            return jsonify({"ok": False, "message": "schema and tables are required"}), 400

        loaded = []
        try:
            # Reset target schema: drop all objects by recreating the schema cleanly
            with psycopg.connect(_pg_conninfo(dst)) as tconn:
                with tconn.cursor() as tcur:
                    tcur.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(target_schema)))
                    tcur.execute(sql.SQL("create schema {}" ).format(sql.Identifier(target_schema)))
                tconn.commit()

            # 1) Collect column metadata for all tables first
            cols_map: dict[str, list[tuple[str, str]]] = {}
            with psycopg.connect(_pg_conninfo(src)) as sconn:
                with sconn.cursor() as scur:
                    for table in tables:
                        scur.execute(
                            """
                            select column_name, data_type
                            from information_schema.columns
                            where table_schema = %s and table_name = %s
                            order by ordinal_position
                            """,
                            (src_schema, table),
                        )
                        cols = scur.fetchall()
                        if cols:
                            cols_map[table] = cols

            # 2) Drop/create all tables ahead of loading
            with psycopg.connect(_pg_conninfo(dst)) as tconn:
                with tconn.cursor() as tcur:
                    for table, cols in cols_map.items():
                        col_defs = sql.SQL(', ').join([
                            sql.SQL("{} {}").format(sql.Identifier(cn), sql.SQL(_map_pg_type(dt))) for (cn, dt) in cols
                        ])
                        tcur.execute(sql.SQL("drop table if exists {}.{} cascade;").format(
                            sql.Identifier(target_schema), sql.Identifier(table)
                        ))
                        tcur.execute(sql.SQL("create table {}.{} ({});").format(
                            sql.Identifier(target_schema), sql.Identifier(table), col_defs
                        ))
                tconn.commit()

            # 3) Load data for each table
            for table, cols in cols_map.items():
                with psycopg.connect(_pg_conninfo(src)) as sconn, psycopg.connect(_pg_conninfo(dst)) as tconn:
                    with sconn.cursor() as scur:
                        scur.execute(sql.SQL("select {} from {}.{}" ).format(
                            sql.SQL(', ').join([sql.Identifier(cn) for (cn, _dt) in cols]),
                            sql.Identifier(src_schema), sql.Identifier(table)
                        ))
                        batch = scur.fetchmany(1000)
                        placeholders = sql.SQL(', ').join([sql.Placeholder() for _ in cols])
                        insert_sql = sql.SQL("insert into {}.{} ({}) values ({})").format(
                            sql.Identifier(target_schema), sql.Identifier(table),
                            sql.SQL(', ').join([sql.Identifier(cn) for (cn, _dt) in cols]),
                            placeholders
                        )
                        with tconn.cursor() as tcur:
                            while batch:
                                adapted = [
                                    tuple(Json(v) if isinstance(v, (dict, list)) else v for v in row)
                                    for row in batch
                                ]
                                tcur.executemany(insert_sql, adapted)
                                batch = scur.fetchmany(1000)
                        tconn.commit()
                        loaded.append(table)

            return jsonify({
                "ok": True,
                "loadedTables": loaded,
                "targetSchema": target_schema,
                "sourceDb": src.get("database"),
                "targetDb": dst.get("database"),
            })
        except Exception as e:
            return jsonify({"ok": False, "message": str(e), "loadedTables": loaded}), 200

    @app.post("/api/transform/list-tables")
    def transform_list_tables():
        payload = request.get_json(silent=True) or {}
        cfg = _get_transform_conn(payload)
        target_schema = payload.get("targetSchema") or "transformations"
        try:
            with psycopg.connect(_pg_conninfo(cfg)) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select table_name
                        from information_schema.tables
                        where table_schema = %s and table_type = 'BASE TABLE'
                        order by table_name
                        """,
                        (target_schema,),
                    )
                    rows = [r[0] for r in cur.fetchall()]
            return jsonify({"ok": True, "tables": rows, "schema": target_schema})
        except Exception as e:
            return jsonify({"ok": False, "message": str(e)}), 200

    @app.post("/api/transform/columns")
    def transform_columns():
        payload = request.get_json(silent=True) or {}
        cfg = _get_transform_conn(payload)
        target_schema = payload.get("targetSchema") or "transformations"
        table = (payload.get("table") or "").strip()
        if not table:
            return jsonify({"ok": False, "message": "table is required"}), 400
        try:
            with psycopg.connect(_pg_conninfo(cfg)) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select column_name, data_type
                        from information_schema.columns
                        where table_schema = %s and table_name = %s
                        order by ordinal_position
                        """,
                        (target_schema, table),
                    )
                    rows = cur.fetchall()
            return jsonify({"ok": True, "columns": rows, "schema": target_schema, "table": table})
        except Exception as e:
            return jsonify({"ok": False, "message": str(e)}), 200

    @app.post("/api/transform/publish")
    def transform_publish():
        payload = request.get_json(silent=True) or {}
        src_cfg = _get_transform_conn(payload)  # transformation DB
        dst_cfg = _normalize_conn(payload.get("targetConn") or {})  # target DB
        temp_schema = payload.get("tempSchema") or "tmp_transform"
        temp_table = payload.get("tempTable") or "temp_table"
        target_schema = payload.get("targetSchema") or "public"
        target_table = (payload.get("targetTable") or "transformation_output").strip()

        if not all([dst_cfg.get("host"), dst_cfg.get("database"), dst_cfg.get("user")]):
            return jsonify({"ok": False, "message": "missing target connection fields"}), 400
        if not target_table:
            return jsonify({"ok": False, "message": "targetTable is required"}), 400

        try:
            # Read columns from temp table in transformation DB
            with psycopg.connect(_pg_conninfo(src_cfg)) as sconn:
                with sconn.cursor() as scur:
                    scur.execute(
                        """
                        select column_name, data_type
                        from information_schema.columns
                        where table_schema = %s and table_name = %s
                        order by ordinal_position
                        """,
                        (temp_schema, temp_table),
                    )
                    cols = scur.fetchall()
                    if not cols:
                        return jsonify({"ok": False, "message": "temp table has no columns"}), 200

            # Create target schema/table and load data
            with psycopg.connect(_pg_conninfo(dst_cfg)) as tconn:
                with tconn.cursor() as tcur:
                    tcur.execute(sql.SQL("create schema if not exists {}" ).format(sql.Identifier(target_schema)))
                    # drop/replace table
                    tcur.execute(sql.SQL("drop table if exists {}.{} cascade;").format(
                        sql.Identifier(target_schema), sql.Identifier(target_table)
                    ))
                    col_defs = sql.SQL(', ').join([
                        sql.SQL("{} {}").format(sql.Identifier(cn), sql.SQL(_map_pg_type(dt))) for (cn, dt) in cols
                    ])
                    tcur.execute(sql.SQL("create table {}.{} ({})").format(
                        sql.Identifier(target_schema), sql.Identifier(target_table), col_defs
                    ))
                tconn.commit()

                # Insert data from temp table
                with psycopg.connect(_pg_conninfo(src_cfg)) as sconn:
                    with sconn.cursor() as scur:
                        scur.execute(sql.SQL("select {} from {}.{}" ).format(
                            sql.SQL(', ').join([sql.Identifier(cn) for (cn, _dt) in cols]),
                            sql.Identifier(temp_schema), sql.Identifier(temp_table)
                        ))
                        batch = scur.fetchmany(1000)
                        placeholders = sql.SQL(', ').join([sql.Placeholder() for _ in cols])
                        insert_sql = sql.SQL("insert into {}.{} ({}) values ({})").format(
                            sql.Identifier(target_schema), sql.Identifier(target_table),
                            sql.SQL(', ').join([sql.Identifier(cn) for (cn, _dt) in cols]),
                            placeholders
                        )
                        with tconn.cursor() as tcur:
                            while batch:
                                adapted = [
                                    tuple(Json(v) if isinstance(v, (dict, list)) else v for v in row)
                                    for row in batch
                                ]
                                tcur.executemany(insert_sql, adapted)
                                batch = scur.fetchmany(1000)
                        tconn.commit()

            return jsonify({"ok": True, "targetSchema": target_schema, "targetTable": target_table})
        except Exception as e:
            return jsonify({"ok": False, "message": str(e)}), 200

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5001, debug=True)



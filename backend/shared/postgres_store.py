import time
from functools import lru_cache

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .models import Session, to_dict


@lru_cache(maxsize=1)
def pool(url: str) -> ConnectionPool:
    return ConnectionPool(url, min_size=0, max_size=4, timeout=10,
                          check=ConnectionPool.check_connection,
                          kwargs={"row_factory": dict_row, "connect_timeout": 8,
                                  "prepare_threshold": None})


class PostgresStore:
    def __init__(self, url: str):
        self.pool = pool(url)

    def put(self, session: Session) -> None:
        with self.pool.connection() as conn:
            conn.execute("""
                insert into scout.sessions(id, data) values (%s, %s)
                on conflict (id) do update set data = excluded.data
            """, (session.session_id, Jsonb(to_dict(session))))

    update = put

    def get(self, session_id: str) -> Session | None:
        with self.pool.connection() as conn:
            row = conn.execute("select data from scout.sessions where id = %s",
                               (session_id,)).fetchone()
            return Session.from_dict(row["data"]) if row else None

    def list_pending_for_agent(self, agent_code: str) -> list[Session]:
        if not agent_code.strip():
            return []
        with self.pool.connection() as conn:
            rows = conn.execute("""
                select data from scout.sessions
                where data->>'agent_code' = %s and data->>'status' = 'awaiting_agent'
            """, (agent_code.strip().lower(),))
            return [Session.from_dict(row["data"]) for row in rows]

    def put_agent_heartbeat(self, agent_code: str, *, stop=None, fingerprint=None) -> None:
        with self.pool.connection() as conn:
            conn.execute("""
                insert into scout.agents as a(code, last_seen, stop, fingerprint)
                values (%s, %s, %s, %s)
                on conflict (code) do update set
                    last_seen = excluded.last_seen,
                    stop = coalesce(%s, a.stop),
                    fingerprint = coalesce(excluded.fingerprint, a.fingerprint)
            """, (agent_code.strip().lower(), time.time(), bool(stop),
                  Jsonb(fingerprint) if fingerprint is not None else None, stop))

    def request_agent_stop(self, agent_code: str) -> None:
        with self.pool.connection() as conn:
            conn.execute("""
                insert into scout.agents(code, stop) values (%s, true)
                on conflict (code) do update set stop = true
            """, (agent_code.strip().lower(),))

    def get_agent_heartbeat(self, agent_code: str) -> dict | None:
        with self.pool.connection() as conn:
            return conn.execute("select * from scout.agents where code = %s",
                                (agent_code.strip().lower(),)).fetchone()

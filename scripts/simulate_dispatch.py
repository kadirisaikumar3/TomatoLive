"""Run as a fresh process with python -m scripts.simulate_dispatch SCENARIO."""
import argparse
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field
from concurrent.futures import Future
import json
import os
from pathlib import Path
import random
import secrets
import socket
import sys
from threading import Lock, Thread
from time import monotonic, sleep
from uuid import uuid4

from alembic import command
from alembic.config import Config as Alembic
from dotenv import dotenv_values
import psycopg
from sqlalchemy import event
import uvicorn


def configure():
    if Path.cwd().resolve() != Path(__file__).resolve().parents[1] or "app.core.db" in sys.modules:
        raise RuntimeError("Run in a fresh process from the repository root")
    if any(os.getenv(k) for k in ("PGHOSTADDR", "PGSERVICE", "PGOPTIONS", "PGSERVICEFILE")):
        raise RuntimeError("Remove libpq overrides")
    env = dotenv_values(".env", interpolate=False)
    if (env.get("POSTGRES_HOST", "127.0.0.1"), env.get("POSTGRES_PORT", "5433"),
            env.get("POSTGRES_DB")) != ("127.0.0.1", "5433", "tomatolive"):
        raise RuntimeError("Expected dedicated local TomatoLive database")
    signing = secrets.token_hex(32)
    os.environ.update(POSTGRES_HOST="127.0.0.1", POSTGRES_PORT="5433", POSTGRES_DB="tomatolive",
                      POSTGRES_USER=env["POSTGRES_USER"], POSTGRES_PASSWORD=env["POSTGRES_PASSWORD"],
                      SUPPORT_PROVIDER="disabled", SUPPORT_GEMINI_KEY="", SUPPORT_GEMINI_MODEL="",
                      JWT_SECRET_KEY=secrets.token_hex(32), PAYMENT_WEBHOOK_SECRET=signing,
                      ENABLE_EVAL_ENDPOINTS="true", DISPATCH_RADIUS_KM="5")
    return signing.encode()


class CleanupUnsafe(RuntimeError):
    pass


@dataclass
class Lifetime:
    server_stopped: bool = True
    driver_stopped: bool = True
    connections: int = 0
    lock: Lock = field(default_factory=Lock)

    def verify(self):
        if not self.server_stopped or not self.driver_stopped or self.connections:
            raise CleanupUnsafe("Cannot confirm quiescence. Retaining simulator schema.")


@contextmanager
def database(life):
    from app.core.db import engine, SessionFactory

    schema = "sim_tomatolive_" + uuid4().hex
    if (engine.url.host, engine.url.port, engine.url.database) != ("127.0.0.1", 5433, "tomatolive"):
        raise RuntimeError("Wrong database")
    with psycopg.connect(host="127.0.0.1", port=5433, dbname="tomatolive", user=engine.url.username,
                         password=engine.url.password, connect_timeout=3, autocommit=True) as admin:
        if (admin.info.hostaddr, admin.info.port, admin.info.dbname) != ("127.0.0.1", 5433, "tomatolive"):
            raise RuntimeError("Wrong physical connection")
        admin.execute("SET lock_timeout='3s'")
        admin.execute("SET statement_timeout='10s'")
        admin.execute(f"CREATE SCHEMA {schema}")
        try:
            @event.listens_for(engine, "checkout")
            def opened(*args):
                with life.lock:
                    life.connections += 1

            @event.listens_for(engine, "checkin")
            def returned(*args):
                with life.lock:
                    life.connections -= 1

            @event.listens_for(engine, "do_connect")
            def restrict(dialect, record, args, params):
                params["options"] = f"-c timezone=UTC -c search_path={schema} -c statement_timeout=10000"

            @event.listens_for(engine, "begin")
            def check_path(conn):
                info = conn.connection.driver_connection.info
                if (info.hostaddr, info.port, info.dbname) != ("127.0.0.1", 5433, "tomatolive"):
                    raise RuntimeError("Unexpected target")
                if conn.exec_driver_sql("SELECT current_schemas(false)").scalar_one() != [schema]:
                    raise RuntimeError("Unsafe search path")

            from scripts.simulator.metrics import instrument
            with engine.begin() as conn:
                config = Alembic("alembic.ini")
                config.attributes["connection"] = conn
                command.upgrade(config, "0002_support_provider_attempts")
                instrument(conn)
            yield SessionFactory
        finally:
            life.verify()
            engine.dispose()
            admin.execute(f"DROP SCHEMA {schema} CASCADE")
            if admin.execute("SELECT to_regnamespace(%s)", (schema,)).fetchone()[0] is not None:
                raise RuntimeError("Schema cleanup failed")
            print("Simulator schema cleanup verified", file=sys.stderr)


def stop_server(server, thread, life):
    server.should_exit = True
    thread.join(timeout=15)
    if thread.is_alive():
        raise CleanupUnsafe("API server did not stop")
    life.server_stopped = True


@contextmanager
def serve(life):
    from app.main import app

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False,
                                lifespan="on", timeout_graceful_shutdown=12, proxy_headers=False))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, name="sim-api", daemon=True)
        thread.start()
        life.server_stopped = False
        try:
            deadline = monotonic()+10
            while not server.started:
                if not thread.is_alive() or monotonic() >= deadline:
                    raise RuntimeError("Local API startup failed")
                sleep(.025)
            yield port
        finally:
            stop_server(server, thread, life)


async def simulate(port, cfg, factory, signing):
    from scripts.simulator.client import Client
    from scripts.simulator.metrics import Metrics
    from scripts.simulator.scenarios import Scenario

    api = Client(port, cfg, Metrics(), signing)
    async with api.http:
        return await Scenario(cfg, factory, api).run()


def bounded_driver(life, port, cfg, factory, signing):
    """Bound setup plus cancellation and audit separately from the workload clock."""
    result = Future()

    def drive():
        try:
            result.set_result(asyncio.run(simulate(port, cfg, factory, signing)))
        except BaseException as exc:
            result.set_exception(exc)

    driver = Thread(target=drive, name="sim-driver", daemon=True)
    life.driver_stopped = False
    driver.start()
    driver.join(timeout=cfg.duration + 30)
    if driver.is_alive():
        raise CleanupUnsafe("Driver or observer still running")
    life.driver_stopped = True
    return result.result()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=["throughput", "saturation", "g2"])
    for name in ("orders", "riders", "capacity", "concurrency", "subscribers", "seed"):
        parser.add_argument("--"+name, type=int)
    for name in ("rate", "ping", "speed", "poll", "accept-delay", "delivery", "duration"):
        parser.add_argument("--"+name, type=float)
    args = {k: v for k,v in vars(parser.parse_args()).items() if v is not None}
    signing = configure()
    from scripts.simulator.scenarios import Config

    cfg = Config.preset(**args)
    random.seed(cfg.seed)
    from scripts.simulator.metrics import Metrics, audit, distribution, measure_database, reconcile
    life = Lifetime()
    probes = Metrics()
    with database(life) as factory:
        with measure_database(factory.kw["bind"], probes), serve(life) as port:
            result = bounded_driver(life, port, cfg, factory, signing)
        life.verify()
        result["database_probes_ms"] = {k: distribution(v) for k, v in probes.times.items()}
        result["pool_max_checked_out"] = probes.counts["pool_peak_sampled"]
        reconcile(result, audit(factory))
        life.verify()
    result["cleanup_verified"] = True
    print(json.dumps(result, sort_keys=True))
    print(f"{cfg.scenario} {'PASS' if result['passed'] else 'FAIL'} "
          f"{result['database']} elapsed={result['duration_s']}s failures={result['failures']}",
          file=sys.stderr)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    try:
        sys.exit(main())
    except Exception as exc:
        # Never print request bodies, DSNs, signatures, actor tokens or SQL parameters.
        while isinstance(exc, BaseExceptionGroup):
            exc = exc.exceptions[0]
        import traceback
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if "scripts" in f.filename]
        location = f"{Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else "setup"
        print(json.dumps({"passed": False, "error": type(exc).__name__, "at": location,
                          "cleanup_unconfirmed": isinstance(exc, CleanupUnsafe)}))
        sys.exit(2)

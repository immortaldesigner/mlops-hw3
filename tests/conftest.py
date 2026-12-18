import os
import socket
import threading
import time
from uuid import uuid4

import httpx
import pytest
import uvicorn


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


os.environ.update(
    NIMBUS_FAKE="1",
    NIMBUS_SPACE="test_" + uuid4().hex,
    NIMBUS_FAULT="lost_write_response_once",
    DOMAIN_URL=f"http://127.0.0.1:{free_port()}",
    AGENT_URL=f"http://127.0.0.1:{free_port()}",
)
from nimbus import api, config, domain, storage
from nimbus.client import headers


@pytest.fixture(scope="session", autouse=True)
def database():
    storage.initialize()
    yield
    with storage.connect() as db:
        assert config.SPACE.startswith("test_")
        db.execute(f'DROP SCHEMA "{config.SPACE}" CASCADE')


@pytest.fixture
def conn(database):
    with storage.connect() as db:
        yield db
        db.rollback()


@pytest.fixture(scope="session")
def services(database):
    processes = []
    try:
        for app, url in [(domain.app, config.DOMAIN), (api.app, config.API)]:
            srv = uvicorn.Server(
                uvicorn.Config(
                    app, host="127.0.0.1", port=int(url.split(":")[-1]), log_level="critical"
                )
            )
            worker = threading.Thread(target=srv.run, daemon=True)
            worker.start()
            processes.append((srv, worker))
            for _ in range(200):
                if srv.started:
                    break
                time.sleep(0.025)
            assert srv.started
        yield
    finally:
        for srv, worker in reversed(processes):
            srv.should_exit = True
            worker.join(timeout=5)


@pytest.fixture
def client(services):
    with httpx.Client(
        base_url=config.API, headers=headers("alice"), timeout=15, trust_env=False
    ) as c:
        yield c

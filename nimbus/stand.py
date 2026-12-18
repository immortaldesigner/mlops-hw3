"""Управление собственными процессами и изолированной схемой эксперимента."""

import os
import socket
import subprocess
import sys
import time
from uuid import uuid4

import httpx

from . import config, storage
from .config import HOME, ROOT


def wait_ready(url, process=None, timeout=60):
    until = time.monotonic() + timeout
    with httpx.Client(timeout=4, trust_env=False) as http:
        while time.monotonic() < until:
            if process and process.poll() is not None:
                raise RuntimeError(f"Ошибка запуска {url}. Проверьте журналы в {HOME}")
            try:
                response = http.get(url + "/health")
                if response.is_success:
                    return response.json()
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
    raise RuntimeError(f"Таймаут запуска {url}")


def spawn(name, cmd, env):
    with (HOME / (name + ".log")).open("ab") as log:
        return subprocess.Popen(
            cmd,
            env=env,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


def server(name, url, env, prefix=""):
    port = int(url.rsplit(":", 1)[1])
    process = spawn(
        prefix + name,
        [
            sys.executable,
            "-m",
            "uvicorn",
            "nimbus." + name + ":app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-access-log",
        ],
        env,
    )
    try:
        wait_ready(url, process)
        return process
    except BaseException:
        process.terminate()
        raise


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{sock.getsockname()[1]}"


class Trial:
    def __init__(self):
        if config.FAKE:
            raise RuntimeError("Имитатор запрещён в экспериментах")
        self.space = "trial_" + uuid4().hex
        self.api, self.domain = port(), port()
        self.env = os.environ.copy()
        self.env.update(
            NIMBUS_SPACE=self.space, AGENT_URL=self.api, DOMAIN_URL=self.domain, NIMBUS_FAULT=""
        )
        self.agent = None
        self.service = None
        self.http = httpx.Client(base_url=self.api, timeout=90, trust_env=False)
        self.old = config.SPACE

    def stop(self, p):
        if p:
            p.terminate()
            p.wait(timeout=12)

    def restart(self):
        self.stop(self.agent)
        self.agent = server("api", self.api, self.env, self.space)
        return self.agent.pid

    def __enter__(self):
        config.SPACE = storage.SPACE = self.space
        return self

    def drop(self):
        assert self.space.startswith("trial_") and self.space == storage.SPACE
        with storage.connect() as db:
            db.execute(f'DROP SCHEMA IF EXISTS "{self.space}" CASCADE')

    def reset(self, fault=""):
        self.drop()
        seed = storage.initialize()
        if not self.service or fault != self.env["NIMBUS_FAULT"]:
            self.stop(self.service)
            self.env["NIMBUS_FAULT"] = fault
            self.service = server("domain", self.domain, self.env, self.space)
        if not self.agent:
            self.restart()
        return seed

    def quiesce(self):
        self.stop(self.agent)
        self.agent = None
        self.stop(self.service)
        self.service = None

    def __exit__(self, *args):
        self.http.close()
        self.quiesce()
        self.drop()
        config.SPACE = storage.SPACE = self.old

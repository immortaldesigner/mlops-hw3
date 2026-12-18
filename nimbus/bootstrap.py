"""Создание секретов и нативный PostgreSQL без системной установки."""

import hashlib
import os
import secrets
import subprocess
import sys
import zipfile

import requests

from .config import HOME, STATE

PORT = 15432
PG = HOME / "pgsql" / "bin"
DATA = HOME / "pgdata"


def setup():
    HOME.mkdir(parents=True, exist_ok=True)
    path = HOME / ".env"
    if not path.exists():
        password = secrets.token_urlsafe(24)
        env = {
            "POSTGRES_PASSWORD": password,
            "SERVICE_SECRET": secrets.token_hex(24),
            "DATABASE_URL": f"postgresql://nimbus:{password}@127.0.0.1:{PORT}/postgres",
        }
        for row in STATE["identities"]:
            env["TOKEN_" + row["user_id"].upper()] = secrets.token_hex(24)
        with path.open("x", encoding="utf8") as f:
            for k, v in env.items():
                print(k + "=" + v, file=f)


def pg(*args, check=True):
    return subprocess.run(
        [str(PG / "pg_ctl"), "-D", str(DATA), *args],
        check=check,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def database():
    if os.name != "nt":
        raise RuntimeError("Укажите DATABASE_URL внешнего PostgreSQL или запустите Compose")
    if not (PG / "initdb.exe").exists():
        archive = HOME / "pgsql.zip"
        if not archive.exists():
            url = (
                "https://get.enterprisedb.com/postgresql/postgresql-17.5-1-windows-x64-binaries.zip"
            )
            with (
                requests.get(url, stream=True, timeout=90) as r,
                archive.with_suffix(".part").open("wb") as out,
            ):
                r.raise_for_status()
                for b in r.iter_content(2**20):
                    out.write(b)
            archive.with_suffix(".part").replace(archive)
        with archive.open("rb") as f:
            if (
                hashlib.file_digest(f, "sha256").hexdigest()
                != "795196df1b2855fd0c7fb52629c6cc16acaa85819912e732bd4c46863e77eb30"
            ):
                raise ValueError("SHA256 PostgreSQL")
        with zipfile.ZipFile(archive) as z:
            for item in z.namelist():
                if item.startswith(("pgsql/bin/", "pgsql/lib/", "pgsql/share/")):
                    z.extract(item, HOME)
    if not (DATA / "PG_VERSION").exists():
        password = HOME / ".init"
        try:
            password.write_text(os.environ["POSTGRES_PASSWORD"] + "\n", encoding="ascii")
            subprocess.run(
                [
                    str(PG / "initdb"),
                    "-D",
                    str(DATA),
                    "-U",
                    "nimbus",
                    "-A",
                    "scram-sha-256",
                    "--pwfile=" + str(password),
                    "--locale=C",
                    "-E",
                    "UTF8",
                ],
                check=True,
            )
        finally:
            password.unlink(missing_ok=True)
    if pg("status", check=False).returncode:
        pg("-l", str(HOME / "postgres.log"), "-o", f"-p {PORT} -h 127.0.0.1", "-w", "start")


if __name__ == "__main__":
    from dotenv import load_dotenv

    setup()
    load_dotenv(HOME / ".env")
    if "db" in sys.argv:
        database()
    if "stop" in sys.argv and (DATA / "PG_VERSION").exists():
        pg("stop", "-m", "fast", check=False)

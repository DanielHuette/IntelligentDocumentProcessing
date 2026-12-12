from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from belegerfassung.config import Settings
from belegerfassung.corpus.stacks import SAMPLE_STACK_ID, sample_stack, stack_pdf
from belegerfassung.errors import BelegerfassungError
from belegerfassung.vendors import VENDORS
from belegerfassung.workflow import ANTHROPIC_CREDENTIAL, DATABASE_CREDENTIAL, build_workflows

ROOT = Path("/opt/privat/belegerfassung")
WEB_DIR = ROOT / "web"
N8N_CONTAINER = "n8n-privat-n8n-1"
N8N_DATA_DIR = Path("/opt/privat/n8n/daten/n8n")
N8N_IMPORT_DIR = "belegerfassung-import"
N8N_USER_ID = 1000
N8N_FIGURES_URL = "http://10.88.0.1:5679/webhook/belegerfassung-kennzahlen"
DB_CONTAINER = "belegerfassung-db"
TRAEFIK_FILE = Path("/data/coolify/proxy/dynamic/belegerfassung.yaml")
WAIT_SECONDS = 120
POLL_SECONDS = 2


def run(args: list[str], *, stdin: str | None = None, env: dict[str, str] | None = None) -> str:
    try:
        completed = subprocess.run(
            args,
            input=stdin,
            capture_output=True,
            text=True,
            check=True,
            env=None if env is None else {**os.environ, **env},
        )
    except subprocess.CalledProcessError as error:
        output = f"{error.stdout}\n{error.stderr}".strip()[-800:]
        raise BelegerfassungError(f"{' '.join(args[:4])} failed: {output}") from error
    return completed.stdout


def wait_until(check: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(POLL_SECONDS)
    raise BelegerfassungError(f"{what} not ready after {WAIT_SECONDS} seconds")


def database_ready() -> bool:
    try:
        run(
            [
                "docker",
                "exec",
                DB_CONTAINER,
                "pg_isready",
                "-h",
                "127.0.0.1",
                "-U",
                "belegerfassung",
                "-d",
                "belegerfassung",
            ]
        )
    except BelegerfassungError:
        return False
    return True


def n8n_ready() -> bool:
    try:
        with urllib.request.urlopen(N8N_FIGURES_URL, timeout=5) as response:
            return bool(response.status == 200)
    except (urllib.error.URLError, TimeoutError):
        return False


def start_services(code_dir: Path, settings: Settings) -> None:
    password = settings.require("belegerfassung_db_passwort")
    (ROOT / "daten" / "db").mkdir(parents=True, exist_ok=True)
    WEB_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(code_dir / "deploy" / "nginx.conf", ROOT / "nginx.conf")
    run(
        ["docker", "compose", "-f", str(code_dir / "deploy" / "compose.yaml"), "up", "-d"],
        env={"BELEGERFASSUNG_DB_PASSWORT": password},
    )
    wait_until(database_ready, "database")
    schema = (code_dir / "deploy" / "schema.sql").read_text(encoding="utf-8")
    run(
        [
            "docker",
            "exec",
            "-i",
            DB_CONTAINER,
            "psql",
            "-U",
            "belegerfassung",
            "-d",
            "belegerfassung",
            "-q",
            "-v",
            "ON_ERROR_STOP=1",
        ],
        stdin=schema + "\n" + customer_seed_sql(),
    )


def _sql_text(value: str | None) -> str:
    return "null" if value is None else "'" + value.replace("'", "''") + "'"


def customer_seed_sql() -> str:
    rows = ",\n".join(
        f"({_sql_text(v.key)}, {_sql_text(v.party.name)}, {_sql_text(v.party.street)}, "
        f"{_sql_text(v.party.city)}, {_sql_text(v.party.vat_id)})"
        for v in VENDORS
    )
    keys = ", ".join(_sql_text(v.key) for v in VENDORS)
    return (
        "insert into belegerfassung.customers (key, name, street, city, vat_id) values\n"
        f"{rows}\n"
        "on conflict (key) do update set name = excluded.name, street = excluded.street, "
        "city = excluded.city, vat_id = excluded.vat_id;\n"
        f"delete from belegerfassung.customers where key not in ({keys});\n"
    )


def install_routes(code_dir: Path) -> None:
    source = (code_dir / "deploy" / "traefik-belegerfassung.yaml").read_text(encoding="utf-8")
    if TRAEFIK_FILE.exists() and TRAEFIK_FILE.read_text(encoding="utf-8") == source:
        return
    temporary = TRAEFIK_FILE.with_suffix(".tmp")
    temporary.write_text(source, encoding="utf-8")
    temporary.replace(TRAEFIK_FILE)


def credentials(settings: Settings) -> list[dict[str, Any]]:
    return [
        {
            **DATABASE_CREDENTIAL,
            "type": "postgres",
            "data": {
                "host": DB_CONTAINER,
                "port": 5432,
                "database": "belegerfassung",
                "user": "belegerfassung",
                "password": settings.require("belegerfassung_db_passwort"),
                "ssl": "disable",
            },
        },
        {
            **ANTHROPIC_CREDENTIAL,
            "type": "httpHeaderAuth",
            "data": {"name": "x-api-key", "value": settings.require("anthropic_api_key")},
        },
    ]


def write_for_n8n(name: str, content: object) -> str:
    directory = N8N_DATA_DIR / N8N_IMPORT_DIR
    directory.mkdir(mode=0o700, exist_ok=True)
    os.chown(directory, N8N_USER_ID, N8N_USER_ID)
    path = directory / name
    path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    path.chmod(0o600)
    os.chown(path, N8N_USER_ID, N8N_USER_ID)
    return f"/home/node/.n8n/{N8N_IMPORT_DIR}/{name}"


def update_n8n(settings: Settings) -> None:
    workflows = build_workflows()
    try:
        run(
            [
                "docker",
                "exec",
                N8N_CONTAINER,
                "n8n",
                "import:credentials",
                f"--input={write_for_n8n('credentials.json', credentials(settings))}",
            ]
        )
        run(
            [
                "docker",
                "exec",
                N8N_CONTAINER,
                "n8n",
                "import:workflow",
                f"--input={write_for_n8n('workflows.json', workflows)}",
            ]
        )
    finally:
        shutil.rmtree(N8N_DATA_DIR / N8N_IMPORT_DIR, ignore_errors=True)
    for workflow in workflows:
        run(["docker", "exec", N8N_CONTAINER, "n8n", "publish:workflow", f"--id={workflow['id']}"])
    run(["docker", "restart", N8N_CONTAINER])
    wait_until(n8n_ready, "n8n webhook")


def _publish_bytes(name: str, content: bytes) -> None:
    temporary = WEB_DIR / f".{name}.tmp"
    temporary.write_bytes(content)
    temporary.replace(WEB_DIR / name)


def publish_page(code_dir: Path) -> None:
    files = {
        "index.html": code_dir / "web" / "index.html",
        "messung.json": code_dir / "results" / "summary.json",
        "stapelmessung.json": code_dir / "results" / "stapel" / "summary.json",
    }
    for name, source in files.items():
        _publish_bytes(name, source.read_bytes())
    _publish_bytes(f"{SAMPLE_STACK_ID}.pdf", stack_pdf(sample_stack()))


def write_status(passed: bool, commit: str) -> None:
    WEB_DIR.mkdir(parents=True, exist_ok=True)
    status = {
        "schemaVersion": 1,
        "label": "tests",
        "message": "passed" if passed else "failed",
        "color": "brightgreen" if passed else "red",
        "commit": commit[:12],
    }
    temporary = WEB_DIR / ".status.json.tmp"
    temporary.write_text(json.dumps(status) + "\n", encoding="utf-8")
    temporary.replace(WEB_DIR / "status.json")


def deploy(code_dir: Path, settings: Settings) -> None:
    start_services(code_dir, settings)
    install_routes(code_dir)
    update_n8n(settings)
    publish_page(code_dir)

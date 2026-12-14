"""The FastAPI container must start after its outbound filter is active."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_runtime_startup_does_not_invoke_uv_dependency_resolution() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    migration_script = (ROOT / "src/scripts/db_migrate.sh").read_text()

    command = next(line for line in dockerfile.splitlines() if line.startswith("CMD "))
    assert "uv run" not in command
    assert ".venv/bin/uvicorn" in command
    assert "uv run" not in migration_script
    assert ".venv/bin/python" in migration_script
    assert ".venv/bin/alembic" in migration_script


def test_startup_command_order_is_egress_then_migrate_then_serve() -> None:
    """P12 security contract: egress rules must be loaded BEFORE uvicorn
    binds; migrations run in between (see the Dockerfile comment)."""
    command = next(
        line
        for line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
        if line.startswith("CMD ")
    )
    assert (
        command.index("egress_filter.sh")
        < command.index("db_migrate.sh")
        < command.index("uvicorn")
    )


def test_startup_runner_loads_all_alka_sql_migrations_in_order() -> None:
    runner = (ROOT / "src/scripts/db_migrate.sh").read_text(encoding="utf-8")
    migration_code = runner.split("<<'PYEOF'\n", 1)[1].split("\nPYEOF", 1)[0]
    assignments = {
        node.targets[0].id: node.value
        for node in ast.parse(migration_code).body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
    }

    migration_directory = ast.literal_eval(assignments["MIGRATIONS_DIR"].args[0])
    assert migration_directory == "src/db/versions/alka"
    filenames = ast.literal_eval(assignments["SQL_FILES"])
    assert filenames
    assert filenames == sorted(path.name for path in (ROOT / migration_directory).glob("*.sql"))

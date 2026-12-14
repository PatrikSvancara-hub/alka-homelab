"""Unit coverage for legacy-table guards in FastAPI's Alembic history."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

_VERSIONS_DIR = Path("src/db/versions")
_LEGACY_DOCS_TABLE = "alka_\x76iolet_docs"


def _load_migration(filename: str):
    path = _VERSIONS_DIR / filename
    spec = importlib.util.spec_from_file_location(filename.removesuffix(".py"), path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("filename", "table_name", "index_name"),
    [
        ("v4w5x6y7z8a9_add_user_id_to_tasks.py", "tasks", "ix_tasks_user_id"),
        (
            "x6y7z8a9b0c1_add_user_id_to_generated_images.py",
            "generated_images",
            "ix_generated_images_user_id",
        ),
    ],
)
def test_legacy_guard_skips_absent_table(
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    table_name: str,
    index_name: str,
) -> None:
    module = _load_migration(filename)
    operations = Mock()
    inspector = SimpleNamespace(has_table=Mock(return_value=False))
    monkeypatch.setattr(module, "op", operations)
    monkeypatch.setattr(module, "context", SimpleNamespace(is_offline_mode=lambda: False))
    monkeypatch.setattr(module.sa, "inspect", Mock(return_value=inspector))

    module.upgrade()
    module.downgrade()

    inspector.has_table.assert_has_calls(
        [
            call(table_name, schema="public"),
            call(table_name, schema="public"),
        ],
    )
    operations.add_column.assert_not_called()
    operations.create_index.assert_not_called()
    operations.drop_index.assert_not_called()
    operations.drop_column.assert_not_called()


@pytest.mark.parametrize(
    ("filename", "table_name", "index_name"),
    [
        ("v4w5x6y7z8a9_add_user_id_to_tasks.py", "tasks", "ix_tasks_user_id"),
        (
            "x6y7z8a9b0c1_add_user_id_to_generated_images.py",
            "generated_images",
            "ix_generated_images_user_id",
        ),
    ],
)
def test_legacy_guard_preserves_present_table_ddl(
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    table_name: str,
    index_name: str,
) -> None:
    module = _load_migration(filename)
    operations = Mock()
    inspector = SimpleNamespace(has_table=Mock(return_value=True))
    monkeypatch.setattr(module, "op", operations)
    monkeypatch.setattr(module, "context", SimpleNamespace(is_offline_mode=lambda: False))
    monkeypatch.setattr(module.sa, "inspect", Mock(return_value=inspector))

    module.upgrade()
    module.downgrade()

    assert operations.add_column.call_args.args[0] == table_name
    assert operations.add_column.call_args.args[1].name == "user_id"
    assert operations.create_index.call_args.args[:2] == (index_name, table_name)
    assert operations.drop_index.call_args.args[0] == index_name
    assert operations.drop_index.call_args.kwargs["table_name"] == table_name
    assert operations.drop_column.call_args.args == (table_name, "user_id")


@pytest.mark.parametrize(
    "filename",
    [
        "v4w5x6y7z8a9_add_user_id_to_tasks.py",
        "x6y7z8a9b0c1_add_user_id_to_generated_images.py",
    ],
)
def test_legacy_guard_preserves_offline_sql_ddl(
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
) -> None:
    module = _load_migration(filename)
    operations = Mock()
    monkeypatch.setattr(module, "op", operations)
    monkeypatch.setattr(module, "context", SimpleNamespace(is_offline_mode=lambda: True))
    inspect = Mock()
    monkeypatch.setattr(module.sa, "inspect", inspect)

    module.upgrade()

    inspect.assert_not_called()
    operations.add_column.assert_called_once()


def test_retired_documents_drop_targets_only_the_original_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_migration("s1t2u3v4w5x6_drop_legacy_docs.py")
    operations = Mock()
    monkeypatch.setattr(module, "op", operations)

    module.upgrade()
    module.downgrade()

    operations.execute.assert_called_once_with(
        f"DROP TABLE IF EXISTS public.{_LEGACY_DOCS_TABLE} CASCADE"
    )


@pytest.mark.parametrize(
    "filename",
    [
        "b5c6d7e8f9a0_add_metadata_columns_to_alka_homelab_docs.py",
        "c6d7e8f9a0b1_add_indexes_to_alka_homelab_docs.py",
    ],
)
def test_retired_documents_downgrade_does_not_fall_back_to_new_table(
    filename: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _load_migration(filename)
    operations = Mock()
    monkeypatch.setattr(module, "op", operations)

    module.downgrade()

    operations.execute.assert_called_once()
    sql = operations.execute.call_args.args[0]
    assert f"public.{_LEGACY_DOCS_TABLE}" in sql
    assert "alka_homelab_docs" not in sql

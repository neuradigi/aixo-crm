"""Pin test: ``src/app/model_imports.py`` imports every model module.

Alembic autogenerate and the ``create_all`` test fixtures both build
from ``Base.metadata`` after importing ``src.app.model_imports``. A model
module it misses is invisible to both: autogenerate would propose
dropping its table, and test teardown can't drop tables that reference
it. This test finds every module under ``src/app`` declaring
``__tablename__`` and requires ``model_imports.py`` to import it by name
(read from its source, so modules other tests happened to import don't
count).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

_SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
_APP_ROOT = _SRC_ROOT / "app"
_TABLENAME_ASSIGN = re.compile(r"^\s+__tablename__\s*=", re.MULTILINE)


def _table_modules() -> set[str]:
    modules = set()
    for path in _APP_ROOT.rglob("*.py"):
        if _TABLENAME_ASSIGN.search(path.read_text(encoding="utf-8")):
            relative = path.relative_to(_SRC_ROOT.parent).with_suffix("")
            modules.add(".".join(relative.parts))
    return modules


def _imported_modules() -> set[str]:
    tree = ast.parse((_APP_ROOT / "model_imports.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
    return imported


def test_every_table_module_is_imported():
    table_modules = _table_modules()
    assert table_modules, "expected model modules under src/app"
    missing = sorted(table_modules - _imported_modules())
    assert missing == [], f"add these to src/app/model_imports.py: {missing}"

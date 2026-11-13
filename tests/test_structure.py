"""The structure stays as it is meant to be: who may import whom. Each breach is named as `<module> imports <module>`.

1. core imports nothing else of ffdrive.
2. db imports only core and db, and no other package imports psycopg or holds SQL.
3. An engine imports only core (never db), the families' interfaces, and its own folder.
4. Outside engines/, code imports only the loader and the interfaces, never an engine's own folder.
5. Nothing imports web or cli, except cli starting the app.
"""
import ast
import re
import subprocess
import sys
from pathlib import Path

import ffdrive
from ffdrive.core.settings import DEFAULT_ENGINES
from ffdrive.engines import FAMILIES, available

SOURCE = Path(ffdrive.__file__).parent
TESTS = Path(__file__).parent
_SQL = re.compile(r"\b(SELECT\s|INSERT\s+INTO\b|UPDATE\s+\w+\s+SET\b|DELETE\s+FROM\b|CREATE\s+TABLE\b|ALTER\s+TABLE\b|DROP\s+TABLE\b)")


def _modules() -> dict[str, Path]:
    found = {}
    for path in sorted(SOURCE.rglob("*.py")):
        parts = path.relative_to(SOURCE.parent).with_suffix("").parts
        found[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = path
    return found


MODULES = _modules()


def _imports(name: str, path: Path) -> set[str]:
    """The ffdrive modules a module imports, at its top or inside functions."""
    package = name if path.name == "__init__.py" else name.rsplit(".", 1)[0]
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = package.rsplit(".", node.level - 1)[0] if node.level else ""
            module = ".".join(part for part in (base, node.module or "") if part)
            for alias in node.names:  # `from ffdrive.search import documents` imports a module
                found.add(f"{module}.{alias.name}" if f"{module}.{alias.name}" in MODULES else module)
    return {module for module in found if module.split(".")[0] == "ffdrive"}


IMPORTS = {name: _imports(name, path) for name, path in MODULES.items()}


def _under(module: str, package: str) -> bool:
    return module == package or module.startswith(package + ".")


def _engine_folder(module: str) -> str | None:
    """ffdrive.engines.<family>.<name> for a module in an engine's own folder, else None."""
    parts = module.split(".")
    if len(parts) >= 4 and parts[1] == "engines" and parts[2] in FAMILIES and parts[3] != "interface":
        return ".".join(parts[:4])
    return None


def _is_interface(module: str) -> bool:
    parts = module.split(".")
    return len(parts) == 4 and parts[1] == "engines" and parts[2] in FAMILIES and parts[3] == "interface"


def _breaches(rule) -> list[str]:
    return sorted(f"{module} imports {imported}" for module, imported_all in IMPORTS.items()
                  for imported in imported_all if not rule(module, imported))


def test_core_imports_nothing_else_of_ffdrive():
    assert _breaches(lambda module, imported: not _under(module, "ffdrive.core")
                     or _under(imported, "ffdrive.core")) == []


def test_db_imports_only_core_and_itself():
    assert _breaches(lambda module, imported: not _under(module, "ffdrive.db")
                     or _under(imported, "ffdrive.core") or _under(imported, "ffdrive.db")) == []


def test_no_sql_or_psycopg_outside_db():
    breaches = []
    for name, path in MODULES.items():
        if _under(name, "ffdrive.db"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _under(alias.name, "psycopg"):
                        breaches.append(f"{name}:{node.lineno} imports {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module and _under(node.module, "psycopg"):
                breaches.append(f"{name}:{node.lineno} imports {node.module}")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("execute", "executemany", "cursor"):
                breaches.append(f"{name}:{node.lineno} calls .{node.func.attr}()")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and _SQL.search(node.value):
                breaches.append(f"{name}:{node.lineno} holds SQL")
    assert breaches == []


def test_an_engine_imports_only_core_the_interfaces_and_its_own_folder():
    def allowed(module, imported):
        folder = _engine_folder(module)
        if folder is None:
            return True
        return _under(imported, "ffdrive.core") or _is_interface(imported) or _under(imported, folder)
    assert _breaches(allowed) == []


def test_outside_engines_only_the_loader_and_the_interfaces_are_imported():
    def allowed(module, imported):
        if _under(module, "ffdrive.engines") or not _under(imported, "ffdrive.engines"):
            return True
        return imported == "ffdrive.engines" or _is_interface(imported)
    assert _breaches(allowed) == []


def test_nothing_imports_web_or_cli_but_cli_starting_the_app():
    def allowed(module, imported):
        if _under(module, "ffdrive.web") or module == "ffdrive.cli":
            return not _under(imported, "ffdrive.cli") or module == "ffdrive.cli"
        return not (_under(imported, "ffdrive.web") or imported == "ffdrive.cli")
    assert _breaches(allowed) == []


def test_importing_the_command_line_loads_no_heavy_library():
    # the speech process imports the command line again: OpenCV, torch or PyMuPDF there would slow or break it
    code = ("import sys, ffdrive.cli; heavy = [m for m in ('cv2', 'torch', 'pymupdf', 'pytesseract', 'scenedetect', "
            "'faster_whisper', 'sentence_transformers') if m in sys.modules]; print(heavy); sys.exit(bool(heavy))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def test_every_family_has_an_interface_a_default_engine_and_a_contract_test():
    for family in FAMILIES:
        assert f"ffdrive.engines.{family}.interface" in MODULES, family
        assert DEFAULT_ENGINES[family] in available(family), family
        assert (TESTS / "engines" / family / f"test_{family}_contract.py").is_file(), family

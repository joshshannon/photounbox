"""PhotoUnbox: Unbox, merge & deduplicate Google Photos Takeout archives."""

from importlib.metadata import PackageNotFoundError, version as _pkg_version
from pathlib import Path
import tomllib


def _resolve_version() -> str:
    try:
        return _pkg_version("photounbox")
    except PackageNotFoundError:
        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        if pyproject.is_file():
            try:
                data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
                ver = data.get("project", {}).get("version")
                if isinstance(ver, str) and ver.strip():
                    return ver.strip()
            except Exception:
                pass
        return "0.0.0+dev"


__version__ = _resolve_version()

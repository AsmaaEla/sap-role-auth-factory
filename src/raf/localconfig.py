"""Settings kept on the computer running the factory: files in ~/.raf, secrets in the OS credential store.

Used only when the factory runs locally (setup from the web pages); a hosted site uses its environment.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

SECRET_SERVICE = "Role & Auth Factory"


def config_dir() -> Path:
    return Path(os.environ.get("RAF_CONFIG_DIR", "").strip() or Path.home() / ".raf")


def hosted() -> bool:
    return bool(os.environ.get("FLY_APP_NAME") or os.environ.get("RAF_HOSTED"))


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def read_json(name: str) -> dict[str, Any]:
    try:
        data = json.loads((config_dir() / name).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(name: str, data: dict[str, Any]) -> None:
    write_private(config_dir() / name, json.dumps(data, indent=1))


def secret_get(account: str) -> str | None:
    if hosted():
        return None
    try:
        import keyring

        return keyring.get_password(SECRET_SERVICE, account)
    except Exception:  # no credential store on this computer
        return None


def secret_set(account: str, value: str) -> None:
    import keyring

    keyring.set_password(SECRET_SERVICE, account, value)


def secret_delete(account: str) -> None:
    try:
        import keyring

        keyring.delete_password(SECRET_SERVICE, account)
    except Exception:
        pass

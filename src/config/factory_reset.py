"""Safely clear persisted Twitch Drops Miner state for a fresh deployment."""

from __future__ import annotations

import json
import os
import shutil
import socket
from pathlib import Path

from src.config.paths import APP_STATE_DIR, DATA_DIR, PROJECT_ROOT
from src.web.auth_reset import reset_web_password_setup


_PROTECTED_PATHS = (
    Path("/"),
    Path("/etc"),
    Path("/home"),
    Path("/media"),
    Path("/mnt"),
    Path("/opt"),
    Path("/proc"),
    Path("/root"),
    Path("/run"),
    Path("/sys"),
    Path("/tmp"),
    Path("/usr"),
    Path("/var"),
    Path("/var/lib"),
)


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _validate_data_dir(data_dir: Path) -> Path:
    if data_dir.is_symlink():
        raise ValueError(f"Refusing to reset a symlinked data directory: {data_dir}")

    root = data_dir.resolve()
    project_root = PROJECT_ROOT.resolve()
    home = Path.home().resolve()
    if (
        len(root.parts) < 3
        or root in {project_root, home}
        or _is_relative_to(project_root, root)
        or _is_relative_to(home, root)
        or root in {path.resolve() for path in _PROTECTED_PATHS if path.exists()}
    ):
        raise ValueError(f"Refusing to reset an unsafe data directory: {root}")
    if root.exists() and not root.is_dir():
        raise ValueError(f"Data directory is not a directory: {root}")
    return root


def _port_in_use(port: int) -> bool:
    for family, address in (
        (socket.AF_INET, ("127.0.0.1", port)),
        (socket.AF_INET6, ("::1", port, 0, 0)),
    ):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as connection:
                connection.settimeout(0.2)
                if connection.connect_ex(address) == 0:
                    return True
        except OSError:
            continue
    return False


def _valid_port(value: object, source: str) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"Invalid port in {source}: {value!r}") from error
    if not 1 <= port <= 65535:
        raise ValueError(f"Invalid port in {source}: {port}")
    return port


def _registry_ports(registry_paths: set[Path]) -> set[int]:
    ports = set()
    for path in sorted(registry_paths):
        if not path.is_file():
            continue
        try:
            registry = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise ValueError(f"Cannot safely reset with an invalid Instances registry: {path}") from error
        if not isinstance(registry, dict) or not isinstance(registry.get("instances", []), list):
            raise ValueError(f"Invalid Instances registry structure: {path}")
        for instance in registry.get("instances", []):
            if not isinstance(instance, dict):
                raise ValueError(f"Invalid Instance entry in registry: {path}")
            if instance.get("spawned"):
                ports.add(_valid_port(instance.get("port"), str(path)))
    return ports


def _ensure_stopped(registry_paths: set[Path]) -> None:
    raw_port = os.environ.get("TDM_PORT") or os.environ.get("PORT") or "8080"
    ports = _registry_ports(registry_paths)
    ports.add(_valid_port(raw_port, "TDM_PORT/PORT"))
    active_ports = sorted(port for port in ports if _port_in_use(port))
    if active_ports:
        ports_text = ", ".join(str(port) for port in active_ports)
        raise RuntimeError(
            f"Twitch Drops Miner is still listening on port(s) {ports_text}. "
            "Stop the main process and all managed Instances before resetting."
        )


def _clear_directory(root: Path) -> list[Path]:
    removed = []
    if root.exists():
        for child in root.iterdir():
            if child.is_symlink() or not child.is_dir():
                child.unlink()
            else:
                shutil.rmtree(child)
            removed.append(child)
    root.mkdir(parents=True, exist_ok=True)
    return removed


def _validate_owned_file(path: Path, expected_name: str) -> None:
    if path.name != expected_name:
        raise ValueError(f"Refusing to remove unexpected application state path: {path}")
    if path.is_dir() and not path.is_symlink():
        raise ValueError(f"Expected an application state file, found a directory: {path}")


def _remove_owned_file(path: Path, expected_name: str) -> bool:
    _validate_owned_file(path, expected_name)
    if path.is_file() or path.is_symlink():
        path.unlink()
        return True
    return False


def reset_to_defaults(data_dir: Path | None = None) -> list[Path]:
    """Clear app-owned mutable state without touching source code or environment files."""
    root = _validate_data_dir(data_dir or DATA_DIR)
    instances_env = os.environ.get("TDM_INSTANCES_FILE")
    instances_file = Path(instances_env) if instances_env else root / "instances.json"
    if instances_file.name != "instances.json":
        raise ValueError(f"TDM_INSTANCES_FILE must point to an instances.json file: {instances_file}")
    legacy_instances_file = APP_STATE_DIR / "instances.json"
    pairings_file = APP_STATE_DIR / "discord_bot" / "pairings.json"
    registry_paths = {instances_file, legacy_instances_file}
    for registry_path in registry_paths:
        _validate_owned_file(registry_path, "instances.json")
    _validate_owned_file(pairings_file, "pairings.json")

    auth_file_env = os.environ.get("TDM_WEB_AUTH_FILE")
    auth_file = Path(auth_file_env) if auth_file_env else None
    if auth_file is not None and auth_file.is_dir():
        raise ValueError(f"Expected an authentication file, found a directory: {auth_file}")

    _ensure_stopped(registry_paths)

    updated_auth = reset_web_password_setup(root, auth_file)

    removed = _clear_directory(root)
    for registry_path in registry_paths:
        if _remove_owned_file(registry_path, "instances.json"):
            removed.append(registry_path)

    if _remove_owned_file(pairings_file, "pairings.json"):
        removed.append(pairings_file)

    removed.extend(updated_auth)
    return list(dict.fromkeys(removed))

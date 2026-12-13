import json
import os
import subprocess
import sys
from pathlib import Path

from src.web.auth_reset import reset_web_password_setup


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_reset_clears_dashboard_auth_for_all_instances_and_preserves_settings(tmp_path):
    main_config = tmp_path / "web_config.json"
    child_config = tmp_path / "instances" / "2" / "web_config.json"
    shared_auth = tmp_path / "shared" / "web_auth.json"
    configs = {
        main_config: {
            "setup_done": True,
            "password": "main-password",
            "active_account": "primary",
            "theme": "dark",
        },
        child_config: {
            "setup_done": True,
            "password": "child-password",
            "active_account": "secondary",
            "language": "Русский",
        },
        shared_auth: {
            "setup_done": True,
            "password": "shared-password",
            "other": "keep",
        },
    }
    for path, config in configs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config), encoding="utf-8")

    updated = reset_web_password_setup(tmp_path, shared_auth)

    assert set(updated) == set(configs)
    for path, original in configs.items():
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert "setup_done" not in saved
        assert "password" not in saved
        assert {key: value for key, value in original.items() if key not in {"setup_done", "password"}} == saved


def test_reset_is_idempotent_when_no_auth_setup_is_saved(tmp_path):
    config = tmp_path / "web_config.json"
    config.write_text(json.dumps({"active_account": "primary"}), encoding="utf-8")

    assert reset_web_password_setup(tmp_path) == []
    assert json.loads(config.read_text(encoding="utf-8")) == {"active_account": "primary"}


def test_main_cli_resets_password_without_starting_the_miner(tmp_path):
    config = tmp_path / "web_config.json"
    config.write_text(json.dumps({"setup_done": True, "password": "secret", "active_account": "primary"}), encoding="utf-8")
    env = {**os.environ, "TDM_DATA_DIR": str(tmp_path)}

    result = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "main.py"), "--reset-web-password"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 0
    assert "first-run password setup page" in result.stdout
    assert json.loads(config.read_text(encoding="utf-8")) == {"active_account": "primary"}

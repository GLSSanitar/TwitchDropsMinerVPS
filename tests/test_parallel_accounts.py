import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from src.desktop import parallel
from src.web import app as web_app


def _request(headers=None, host="127.0.0.1", json_body=True):
    request = MagicMock()
    request.headers = {**({"content-type": "application/json"} if json_body else {}), **(headers or {})}
    request.client.host = host
    return request


class SlotTests(unittest.TestCase):
    def test_skips_registered_and_busy_ports_and_existing_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "TwitchDropsMiner"
            (Path(tmp) / "TwitchDropsMiner2").mkdir()
            with (
                patch.object(parallel, "DATA_DIR", data),
                patch.object(parallel, "port_in_use", side_effect=lambda p: p == 8082),
            ):
                port, folder = parallel.pick_slot([{"n": 1, "port": 8080}, {"n": 2, "port": 8081}])
        self.assertEqual(port, 8083)
        self.assertEqual(folder, Path(tmp) / "TwitchDropsMiner3")


class LaunchTests(unittest.TestCase):
    def test_child_env_and_args(self):
        with (
            patch.dict(os.environ, {parallel.RESTARTED_ENV: "1", "TDM_HOST": "0.0.0.0"}),  # noqa: S104
            patch.object(sys, "argv", ["app", "--no-tray", "--minimized", "-v"]),
            patch.object(parallel.subprocess, "Popen") as popen,
            patch.object(Path, "mkdir") as mkdir,
        ):
            parallel.launch(8081, Path("/d/TwitchDropsMiner2"), "Account 2", minimized=True)
        args, kwargs = popen.call_args
        mkdir.assert_called_once()  # Windows refuses a missing working directory (WinError 267)
        self.assertEqual(kwargs["cwd"], str(Path("/d/TwitchDropsMiner2")))
        self.assertEqual(args[0], [sys.executable, "--no-tray", "--minimized"])
        env = kwargs["env"]
        self.assertEqual(env["TDM_PORT"], "8081")
        self.assertEqual(env["TDM_DATA_DIR"], str(Path("/d/TwitchDropsMiner2")))
        self.assertEqual(env["TDM_LABEL"], "Account 2")
        self.assertEqual(env["TDM_HOST"], "127.0.0.1")
        self.assertEqual(env[parallel.SPAWNED_ENV], "1")
        self.assertEqual(env["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        self.assertNotIn(parallel.RESTARTED_ENV, env)

    def test_vps_child_uses_shared_registry_auth_and_its_own_data_folder(self):
        project = Path("/app/tdm")
        instances_file = Path("/app/data/instances.json")
        auth_file = Path("/app/data/web_config.json")
        child_data = Path("/app/data/instances/2")
        with (
            patch.object(parallel, "PROJECT_ROOT", project),
            patch.object(parallel.sys, "platform", "linux"),
            patch.object(parallel.subprocess, "Popen") as popen,
            patch.object(Path, "mkdir"),
        ):
            parallel.launch(
                8091,
                child_data,
                "Second",
                instances_file=instances_file,
                web_auth_file=auth_file,
                instance_n=2,
                bind_host="127.0.0.1",
                source=True,
            )
        args, kwargs = popen.call_args
        self.assertEqual(args[0], [sys.executable, str(project / "main.py")])
        self.assertEqual(kwargs["cwd"], str(project))
        env = kwargs["env"]
        self.assertEqual(env["TDM_PORT"], "8091")
        self.assertEqual(env["TDM_DATA_DIR"], str(child_data))
        self.assertEqual(env["TDM_INSTANCES_FILE"], str(instances_file))
        self.assertEqual(env["TDM_WEB_AUTH_FILE"], str(auth_file))
        self.assertEqual(env["TDM_INSTANCE_N"], "2")
        self.assertEqual(env["TDM_HOST"], "127.0.0.1")
        self.assertEqual(kwargs["stdin"], parallel.subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"], parallel.subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], parallel.subprocess.DEVNULL)

    def test_autostart_only_starts_spawned_copies_that_do_not_answer(self):
        instances = [
            {"n": 1, "port": 8080},
            {"n": 2, "port": 8081, "spawned": True, "data_dir": "/d/2", "label": "Account 2"},
            {"n": 3, "port": 8082, "spawned": True, "data_dir": "/d/3", "label": "Account 3"},
            {"n": 4, "base_url": "http://localhost:9000"},
        ]
        with (
            patch.object(parallel, "port_in_use", side_effect=lambda p: p == 8081),
            patch.object(parallel, "launch") as launch,
        ):
            parallel.autostart(instances, minimized=True)
        launch.assert_called_once_with(8082, Path("/d/3"), "Account 3", True)
        self.assertEqual(instances[2]["pid"], launch.return_value)

    def test_vps_autostart_reuses_registry_and_web_auth_paths(self):
        instances_file = Path("/data/instances.json")
        auth_file = Path("/data/web_config.json")
        instances = [{"n": 2, "port": 8091, "spawned": True, "data_dir": "/data/instances/2", "label": "Second"}]
        with (
            patch.object(parallel, "port_in_use", return_value=False),
            patch.object(parallel, "launch") as launch,
        ):
            parallel.autostart(
                instances,
                minimized=False,
                instances_file=instances_file,
                web_auth_file=auth_file,
            )
        launch.assert_called_once_with(
            8091,
            Path("/data/instances/2"),
            "Second",
            False,
            instances_file=instances_file,
            web_auth_file=auth_file,
            instance_n=2,
            bind_host="127.0.0.1",
            source=True,
        )
        self.assertEqual(instances[0]["pid"], launch.return_value)

    def test_terminate_only_our_own_executable(self):
        with (
            patch.object(parallel, "is_our_copy", return_value=False),
            patch.object(parallel.os, "kill") as kill,
        ):
            parallel.terminate(4242)
        kill.assert_not_called()
        with (
            patch.object(parallel.sys, "platform", "win32"),
            patch.object(parallel, "is_our_copy", side_effect=(True, False)),
            patch.object(parallel.os, "kill") as kill,
        ):
            parallel.terminate(4242)
            parallel.terminate(None)
        kill.assert_called_once_with(4242, parallel.signal.SIGTERM)

    def test_shutdown_stops_only_managed_vps_children(self):
        instances = [
            {"n": 2, "port": 8091, "spawned": True, "managed": True, "pid": 4242},
            {"n": 3, "port": 8092, "spawned": True, "pid": 4343},
            {"n": 4, "port": 8093, "base_url": "http://localhost:8093"},
        ]
        with (
            patch.object(parallel.sys, "platform", "linux"),
            patch.object(parallel, "is_our_copy", return_value=True),
            patch.object(parallel.os, "getpgid", return_value=4242, create=True),
            patch.object(parallel.os, "killpg", side_effect=ProcessLookupError, create=True),
            patch.object(parallel, "terminate") as terminate,
        ):
            asyncio.run(parallel.stop_managed_instances(instances, timeout=1))
        terminate.assert_called_once_with(4242)

    def test_shutdown_force_kills_a_verified_child_that_does_not_exit(self):
        instances = [{"n": 2, "spawned": True, "managed": True, "pid": 4242}]
        with (
            patch.object(parallel.sys, "platform", "linux"),
            patch.object(parallel, "is_our_copy", return_value=True),
            patch.object(parallel.os, "getpgid", return_value=4242, create=True),
            patch.object(parallel, "_process_group_exists", return_value=True),
            patch.object(parallel, "terminate"),
            patch.object(parallel.os, "killpg", create=True) as killpg,
        ):
            asyncio.run(parallel.stop_managed_instances(instances, timeout=0))
        killpg.assert_called_once_with(
            4242,
            getattr(parallel.signal, "SIGKILL", parallel.signal.SIGTERM),
        )

    def test_process_group_with_only_zombies_is_not_running(self):
        stat = "4242 (python) Z 1 4242 4242 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0"
        with (
            patch.object(parallel.os, "killpg"),
            patch.object(Path, "iterdir", return_value=[Path("/proc/4242")]),
            patch.object(Path, "read_text", return_value=stat),
        ):
            self.assertFalse(parallel._process_group_exists(4242))


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._get_password = web_app._get_password
        self.file = Path(self.tmp.name) / "instances.json"
        self.file.write_text(json.dumps({"instances": [{"n": 1, "port": 8080, "label": "Account 1"}]}))
        for p in (
            patch.object(web_app, "_INSTANCES_FILE", self.file),
            patch.object(web_app, "IS_FROZEN", True),
            patch.object(web_app, "_get_password", return_value=""),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    async def test_spawn_launches_and_registers(self):
        with (
            patch.object(web_app.parallel_accounts, "pick_slot", return_value=(8081, Path("/d/TwitchDropsMiner2"))),
            patch.object(web_app.parallel_accounts, "launch", return_value=4242) as launch,
        ):
            result = await web_app.spawn_instance(_request())
        launch.assert_called_once_with(8081, Path("/d/TwitchDropsMiner2"), "Account 2")
        entry = result["instances"][1]
        self.assertEqual(entry["pid"], 4242)
        self.assertEqual(entry["base_url"], "http://127.0.0.1:8081")
        self.assertTrue(entry["spawned"])
        self.assertEqual(entry["data_dir"], str(Path("/d/TwitchDropsMiner2")))
        self.assertEqual(json.loads(self.file.read_text())["instances"][1]["port"], 8081)

    async def test_spawn_refused_outside_the_desktop_app(self):
        with patch.object(web_app, "IS_FROZEN", False), self.assertRaises(HTTPException) as ctx:
            await web_app.spawn_instance(_request())
        self.assertEqual(ctx.exception.status_code, 400)

    async def test_spawn_refused_for_bot_and_fleet_headers(self):
        for header in ("X-Bot-Token", "X-Fleet-Password"):
            with self.assertRaises(HTTPException) as ctx:
                await web_app.spawn_instance(_request({header: "x"}))
            self.assertEqual(ctx.exception.status_code, 403)

    async def test_spawn_needs_a_json_body(self):
        with self.assertRaises(HTTPException) as ctx:
            await web_app.spawn_instance(_request(json_body=False))
        self.assertEqual(ctx.exception.status_code, 415)

    async def test_spawn_is_capped(self):
        spawned = [{"n": n, "port": 8070 + n, "spawned": True} for n in range(2, 2 + parallel.MAX_SPAWNED)]
        self.file.write_text(json.dumps({"instances": [{"n": 1, "port": 8080}, *spawned]}))
        with patch.object(web_app.parallel_accounts, "launch") as launch, self.assertRaises(HTTPException):
            await web_app.spawn_instance(_request())
        launch.assert_not_called()

    async def test_remove_spawned_refused_for_bot_and_fleet_headers(self):
        self.file.write_text(json.dumps({"instances": [{"n": 1, "port": 8080}, {"n": 2, "port": 8081, "spawned": True}]}))
        with self.assertRaises(HTTPException) as ctx:
            await web_app.remove_instance(2, _request({"X-Fleet-Password": "x"}))
        self.assertEqual(ctx.exception.status_code, 403)

    async def test_remove_terminates_a_copy_that_ignores_close(self):
        entry = {"n": 2, "port": 8081, "spawned": True, "pid": 4242}
        self.file.write_text(json.dumps({"instances": [{"n": 1, "port": 8080}, entry]}))
        with (
            patch("aiohttp.ClientSession", side_effect=OSError),
            patch.object(web_app.parallel_accounts, "is_our_copy", return_value=True),
            patch.object(web_app.parallel_accounts, "terminate") as terminate,
            patch.object(web_app.asyncio, "sleep", AsyncMock()),
        ):
            await web_app.remove_instance(2, _request())
        terminate.assert_called_once_with(4242)

    async def test_remove_spawned_asks_the_copy_to_close(self):
        entry = {"n": 2, "port": 8081, "base_url": "http://127.0.0.1:8081", "spawned": True, "label": "Account 2"}
        self.file.write_text(json.dumps({"instances": [{"n": 1, "port": 8080}, entry]}))
        post = AsyncMock()
        session = MagicMock()
        session.__aenter__.return_value.post = post
        with patch("aiohttp.ClientSession", return_value=session):
            result = await web_app.remove_instance(2, _request())
        self.assertEqual(post.call_args.args[0], "http://127.0.0.1:8081/api/close")
        self.assertNotIn("headers", post.call_args.kwargs)
        self.assertEqual([i["n"] for i in result["instances"]], [1])

    async def test_remove_spawned_survives_an_unreachable_copy(self):
        entry = {"n": 2, "port": 8081, "spawned": True, "label": "Account 2"}
        self.file.write_text(json.dumps({"instances": [{"n": 1, "port": 8080}, entry]}))
        with patch("aiohttp.ClientSession", side_effect=OSError):
            result = await web_app.remove_instance(2, _request())
        self.assertEqual(len(result["instances"]), 1)

    async def test_instances_flag_spawn_support(self):
        self.assertTrue((await web_app.get_instances())["spawn_supported"])

    async def test_vps_spawn_creates_one_isolated_instance_with_proxy_path(self):
        data_dir = Path(self.tmp.name) / "data"
        auth_file = Path(self.tmp.name) / "web_config.json"
        with (
            patch.object(web_app, "IS_FROZEN", False),
            patch.object(web_app.sys, "platform", "linux"),
            patch.object(web_app, "_DATA_DIR", data_dir),
            patch.object(web_app, "_WEB_AUTH_FILE", auth_file),
            patch.object(web_app, "_get_password", return_value="dashboard-secret"),
            patch.object(web_app.parallel_accounts, "port_in_use", return_value=False),
            patch.object(web_app.parallel_accounts, "launch", return_value=4242) as launch,
            patch.object(web_app, "_wait_for_vps_instance", AsyncMock(return_value=True)),
        ):
            result = await web_app.spawn_instance(
                _request(),
                web_app.SpawnInstanceRequest(port=8091, label="Second"),
            )
        entry = result["instances"][1]
        self.assertEqual(entry["port"], 8091)
        self.assertEqual(entry["label"], "Second")
        self.assertEqual(entry["proxy_path"], "/acc2")
        self.assertEqual(entry["data_dir"], str(data_dir / "instances" / "2"))
        self.assertTrue(entry["managed"])
        launch.assert_called_once_with(
            8091,
            data_dir / "instances" / "2",
            "Second",
            instances_file=self.file,
            web_auth_file=auth_file,
            instance_n=2,
            bind_host="127.0.0.1",
            source=True,
        )

    async def test_vps_spawn_rolls_back_if_process_does_not_start(self):
        data_dir = Path(self.tmp.name) / "data"
        with (
            patch.object(web_app, "IS_FROZEN", False),
            patch.object(web_app.sys, "platform", "linux"),
            patch.object(web_app, "_DATA_DIR", data_dir),
            patch.object(web_app, "_get_password", return_value="dashboard-secret"),
            patch.object(web_app.parallel_accounts, "port_in_use", return_value=False),
            patch.object(web_app.parallel_accounts, "launch", return_value=4242),
            patch.object(web_app.parallel_accounts, "terminate") as terminate,
            patch.object(web_app, "_wait_for_vps_instance", AsyncMock(return_value=False)),
            self.assertRaises(HTTPException) as ctx,
        ):
            await web_app.spawn_instance(
                _request(),
                web_app.SpawnInstanceRequest(port=8091),
            )
        self.assertEqual(ctx.exception.status_code, 500)
        terminate.assert_called_once_with(4242)
        self.assertEqual(json.loads(self.file.read_text())["instances"], [{"n": 1, "port": 8080, "label": "Account 1"}])

    async def test_vps_spawn_requires_password_and_rejects_assigned_port(self):
        request = _request()
        with (
            patch.object(web_app, "IS_FROZEN", False),
            patch.object(web_app.sys, "platform", "linux"),
            patch.object(web_app, "_get_password", return_value=""),
            patch.object(web_app.parallel_accounts, "launch") as launch,
            self.assertRaises(HTTPException) as ctx,
        ):
            await web_app.spawn_instance(
                request,
                web_app.SpawnInstanceRequest(port=8091),
            )
        self.assertEqual(ctx.exception.status_code, 403)
        launch.assert_not_called()

        with (
            patch.object(web_app, "IS_FROZEN", False),
            patch.object(web_app.sys, "platform", "linux"),
            patch.object(web_app, "_get_password", return_value="secret"),
            patch.object(web_app.parallel_accounts, "port_in_use", return_value=False),
            self.assertRaises(HTTPException) as ctx,
        ):
            await web_app.spawn_instance(
                request,
                web_app.SpawnInstanceRequest(port=8080),
            )
        self.assertEqual(ctx.exception.status_code, 409)

    def test_child_processes_share_dashboard_auth_but_not_account_settings(self):
        local_config = Path(self.tmp.name) / "child" / "web_config.json"
        shared_config = Path(self.tmp.name) / "parent" / "web_config.json"
        with (
            patch.object(web_app, "_WEB_CONFIG_FILE", local_config),
            patch.object(web_app, "_WEB_AUTH_FILE", shared_config),
            patch.object(web_app, "_get_password", self._get_password),
        ):
            web_app._save_web_config({
                "setup_done": True,
                "password": "first-password",
                "active_account": "local-only",
            })
            self.assertEqual(web_app._get_password(), "first-password")
            self.assertTrue(web_app._is_setup_done())
            web_app._save_web_config({
                "setup_done": True,
                "password": "updated-password",
                "active_account": "local-only",
            })
            shared = json.loads(shared_config.read_text())
            local = json.loads(local_config.read_text())
        self.assertEqual(shared, {"setup_done": True, "password": "updated-password"})
        self.assertEqual(local["active_account"], "local-only")


def test_update_stops_spawned_copies_first():
    # The copies run from the folder the update replaces; on Windows that fails while they hold its files.
    import asyncio
    from pathlib import Path
    from unittest.mock import AsyncMock, patch

    from src.desktop import updater

    calls = []
    with patch.object(updater, "_fetch_sources", AsyncMock(side_effect=updater.UpdateError("stop"))):
        asyncio.run(updater.run_update(Path("/tmp/x"), Path("/tmp"), lambda: calls.append(1)))
    assert calls == []  # a failed download never stops the other accounts

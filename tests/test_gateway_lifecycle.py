"""Regression checks for owner cutover, task exclusion and migration failure reporting."""

import fcntl
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "imageroot/pypkg"))
import gateway_lifecycle as lifecycle

OWNER = "92f681d9-03ad-4937-8203-ad48da03c3a6"
OTHER = "b696a2e3-0399-4edd-a840-5e20663d64c7"
APPLY = ROOT / "imageroot/actions/configure-module/09apply"


class GatewayLifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(temp))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "AGENT_TASK_ID": "current",
                    "AGENT_ID": "module/hermes-agent1",
                    "XDG_RUNTIME_DIR": temp,
                    "HERMES_AGENT_AUTH_IMAGE": "test/oidc",
                },
            )
        )
        self.settings = {
            "host": "dashboard.example.test",
            "issuer": "https://id.example.test/realms/users",
            "client_id": "hermes-agent1",
            "client_secret": "fixture",
            "agents": [{"id": 2, "status": "start", "allowed_user": "alice", "owner_uuid": OWNER}],
        }

    def test_change_closes_old_policy_before_new_agent_credential_is_written(self):
        success = subprocess.CompletedProcess([], 0)
        with patch("subprocess.run", return_value=success):
            lifecycle.stage_gateway(self.settings)
            lifecycle.activate_gateway()
            envfile = Path("gateway/agents/2.env")
            first = envfile.read_text()
            self.assertEqual(envfile.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(self.settings["client_secret"], first)
            with patch.object(lifecycle, "close_gateway") as stop:
                lifecycle.stage_gateway(self.settings)
                stop.assert_not_called()
            self.assertEqual(envfile.read_text(), first)
            self.settings["agents"][0].update(owner_uuid=OTHER, allowed_user="bob")
            real_close = lifecycle.close_gateway

            def check_before_stop():
                self.assertEqual(envfile.read_text(), first)
                real_close()

            with patch.object(lifecycle, "close_gateway", side_effect=check_before_stop) as stop:
                lifecycle.stage_gateway(self.settings)
                stop.assert_called_once()
            self.assertFalse(lifecycle.GATEWAY_CONFIG.exists())
            self.assertNotEqual(envfile.read_text(), first)
            lifecycle.activate_gateway()
            self.assertIn(OTHER, lifecycle.GATEWAY_CONFIG.read_text())
            self.assertNotIn(OWNER, lifecycle.GATEWAY_CONFIG.read_text())

    def test_recreated_id_gets_new_credentials_even_for_the_same_owner(self):
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)):
            lifecycle.stage_gateway(self.settings)
            envfile = Path("gateway/agents/2.env")
            first = envfile.read_text()
            envfile.unlink()
            lifecycle.stage_gateway(self.settings)
            self.assertNotEqual(first, envfile.read_text())

    def test_invalid_candidate_does_not_close_working_gateway(self):
        lifecycle.GATEWAY_DIR.mkdir()
        lifecycle.GATEWAY_CONFIG.write_text("working")
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1)), self.assertRaises(ValueError):
            lifecycle.stage_gateway(self.settings)
        self.assertEqual(lifecycle.GATEWAY_CONFIG.read_text(), "working")
        self.assertFalse(Path("gateway/agents/2.env").exists())

    def test_backend_readiness_requires_authenticated_native_session(self):
        envfile = Path("gateway/agents/2.env")
        envfile.parent.mkdir(parents=True)
        envfile.write_text("HERMES_DASHBOARD_SESSION_TOKEN=fixture-token\n")
        with patch("socket.socket"), patch("http.client.HTTPConnection") as constructor:
            http = constructor.return_value
            response = http.getresponse.return_value
            for status, body, ready in [
                (401, {}, False),
                (200, {"provider": "loopback"}, False),
                (200, {"provider": "session-token"}, True),
            ]:
                response.status = status
                response.read.return_value = json.dumps(body).encode()
                self.assertEqual(lifecycle.backend_ready(2), ready)
            http.request.assert_called_with("GET", "/api/auth/me", headers={"X-Hermes-Session-Token": "fixture-token"})

    def test_concurrent_save_returns_validation_error_before_reading_input(self):
        agent = Mock()
        output = io.StringIO()
        with lifecycle.runtime_file("configure.lock").open("a") as lock, patch.dict(sys.modules, {"agent": agent}):
            fcntl.flock(lock, fcntl.LOCK_EX)
            with redirect_stdout(output), self.assertRaises(SystemExit) as result:
                runpy.run_path(str(APPLY), run_name="__main__")
            self.assertEqual(result.exception.code, 2)
            self.assertEqual(json.loads(output.getvalue())[0]["error"], "configuration_in_progress")
            agent.read_envfile.assert_not_called()

    def test_recovery_checks_privileged_task_status_and_tolerates_finished_task(self):
        lifecycle.runtime_file("recovery-task").write_text("restore")
        agent = Mock()
        with patch.dict(sys.modules, {"agent": agent}):
            db = agent.redis_connect.return_value
            for statuses, expected in [([1, 0], True), ([1, 1], False), ([0], False)]:
                db.exists.side_effect = statuses
                self.assertEqual(lifecycle.recovery_in_progress(), expected)
                agent.redis_connect.assert_called_with(privileged=True)

    def test_failed_migration_stops_later_steps_and_surfaces_to_core(self):
        runner = ROOT / "imageroot/update-module.d/10apply"
        verifier = ROOT / "imageroot/actions/update-module/55verify-cutover"
        stamp = lifecycle.runtime_file("upgrade-complete")
        stamp.write_text("earlier-success")
        with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, ["migration"])) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                runpy.run_path(str(runner), run_name="__main__")
            self.assertEqual(run.call_count, 1)
        self.assertFalse(stamp.exists())
        with self.assertRaisesRegex(SystemExit, "did not complete"):
            runpy.run_path(str(verifier), run_name="__main__")
        with patch("subprocess.run"):
            runpy.run_path(str(runner), run_name="__main__")
        runpy.run_path(str(verifier), run_name="__main__")
        self.assertFalse(stamp.exists())

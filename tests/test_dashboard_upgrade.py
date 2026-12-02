import json
import os
import runpy
import sys
import tempfile
import unittest
from contextlib import chdir
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "imageroot" / "pypkg"))
import hermes_upgrade as upgrade
from hermes_identity import IdentityError, assigned_agents

from hermes_agent_state import read_agent_state_report, write_jsonfile

AGENT = {"id": 2, "name": "Assistant", "role": "developer", "status": "start", "allowed_user": "alice"}
UUID = "efd08bac-c502-4ec1-be02-5700d1e49b98"
REPLACEMENT_UUID = "def1c17d-9f8c-4368-8ee8-fa0be7ddc0ee"
DOMAIN = "users.example.org"


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(chdir(temp.name))
        self.enterContext(
            patch.dict(os.environ, {"BASE_VIRTUALHOST": "hermes.example.org", "USER_DOMAIN": DOMAIN}, clear=True)
        )
        write_jsonfile("agents/2/metadata.json", AGENT)
        self.staged = {
            "host": "hermes.example.org",
            "domain": DOMAIN,
            "idp": "02e3994a-fafc-455b-a3b6-a76d8e94354b",
            "issuer": "https://sso.example.org/realms/" + DOMAIN,
            "client_secret": "fixture",
            "agents": [dict(AGENT, owner_uuid=UUID, owner_domain=DOMAIN)],
        }
        self.stage = self.enterContext(patch.object(upgrade, "stage_identity", return_value=self.staged))

    def test_prepare_preserves_legacy_state_and_verifies_again_at_update(self):
        result = upgrade.prepare_dashboard(self.staged["idp"])
        self.assertEqual(result["owners"]["2"], {"user": "alice", "uuid": UUID})
        self.assertNotIn("fixture", upgrade.PREPARATION.read_text())
        self.assertEqual(read_agent_state_report(include_identity=True)["agents"], [AGENT])
        self.assertEqual(upgrade.verify_preparation()["idp"], self.staged["idp"])
        self.staged["agents"][0]["owner_uuid"] = REPLACEMENT_UUID
        with self.assertRaisesRegex(ValueError, "changed since preparation"):
            upgrade.verify_preparation()
        self.assertEqual(read_agent_state_report(include_identity=True)["agents"], [AGENT])

    def test_direct_jump_keeps_gateway_closed_without_adopting_names(self):
        with patch("gateway_lifecycle.close_gateway") as close:
            with self.assertRaisesRegex(ValueError, "prepare-dashboard"):
                upgrade.upgrade_configuration()
        close.assert_called_once()
        self.stage.assert_not_called()
        self.assertEqual(read_agent_state_report(include_identity=True)["agents"], [AGENT])

    def test_successful_cutover_imports_proven_bindings_and_retains_record_for_retry(self):
        upgrade.prepare_dashboard(None)
        agent = Mock()
        with patch("gateway_lifecycle.close_gateway"), patch.dict(sys.modules, {"agent": agent}):
            request = upgrade.upgrade_configuration()
        self.assertEqual(request["idp"], self.staged["idp"])
        self.assertEqual(read_agent_state_report(include_identity=True)["agents"], self.staged["agents"])
        agent.set_env.assert_any_call("HERMES_OIDC_ISSUER", self.staged["issuer"])
        self.assertTrue(upgrade.PREPARATION.exists())

    def test_headless_upgrades_without_directory_or_idp(self):
        os.environ["BASE_VIRTUALHOST"] = ""
        with patch("gateway_lifecycle.close_gateway"):
            self.assertEqual(upgrade.upgrade_configuration()["agents"], [AGENT])
        self.stage.assert_not_called()

    def test_target_image_guard_skips_legacy_and_requires_preparation_for_oidc(self):
        path = ROOT / "upgrades/prepare/actions/update-module/03require-preparation"
        agent = Mock()
        with patch.dict(sys.modules, {"agent": agent}), patch("hermes_upgrade.verify_preparation") as check:
            for labels, count in (({}, 0), ({"org.nethserver.hermes.dashboard": "oidc"}, 1)):
                with (
                    patch("subprocess.check_output", return_value=json.dumps([{"Labels": labels}]).encode()),
                    patch("sys.stdin", StringIO('{"module_url":"example.test/hermes-agent:target"}')),
                ):
                    runpy.run_path(str(path), run_name="__main__")
                self.assertEqual(check.call_count, count)

    def test_no_automatic_same_name_adoption_after_direct_jump(self):
        client = Mock()
        client.get_user_entry.return_value = {"attributes": {"entryUUID": UUID}}
        ldap = Mock()
        ldap.Ldapclient.factory.return_value = client
        with patch.dict(sys.modules, {"agent.ldapclient": ldap}):
            with self.assertRaisesRegex(IdentityError, "owner_identity_changed"):
                assigned_agents([AGENT], [AGENT], DOMAIN, {"schema": "rfc2307"}, publishing=True)

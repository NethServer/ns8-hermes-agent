import io
import json
import os
import runpy
import sys
import tempfile
import types
import unittest
from contextlib import chdir, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID

IMAGE = Path(__file__).resolve().parents[1] / "imageroot"
sys.path.insert(0, str(IMAGE / "pypkg"))
import hermes_identity as identity

from hermes_agent_state import read_agent_state_report, write_jsonfile

ALICE = "9a27cf2c-ce1d-4489-9b3b-c3e8c651292c"
BOB = "d4515478-c19d-4c50-a66a-49e4522c56e7"
PROVIDER = "7cf97959-e3ec-4597-bf40-4f613a1590fd"
USER = {"id": 2, "name": "Assistant", "role": "default", "status": "start", "allowed_user": "alice"}
SAVED = dict(USER, owner_uuid=ALICE, owner_domain="users.test")
PROPOSAL = {"base_virtualhost": "agents.test", "user_domain": "users.test", "agents": [USER]}
SERVICE = {
    "module_uuid": PROVIDER,
    "module_id": "idp1",
    "issuer_url_prefix": "https://sso.test/realms/",
    "node": "1",
}
ENV = {"AGENT_ID": "module/hermes-agent2", "MODULE_ID": "hermes-agent2", "NODE_ID": "1", "AGENT_TASK_ID": "task-a"}


class IdentityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(chdir(temp.name))
        self.enterContext(patch.dict(os.environ, ENV, clear=True))
        self.ldap = Mock()
        self.ldap.get_user_entry.return_value = {"attributes": {"entryUUID": ALICE}}
        self.sdk = types.ModuleType("agent")
        ldap = types.ModuleType("agent.ldapclient")
        ldap.Ldapclient = Mock()
        ldap.Ldapclient.factory.return_value = self.ldap
        tasks = types.ModuleType("agent.tasks")
        self.register = tasks.run = Mock(
            return_value={
                "exit_code": 0,
                "output": {
                    "client_id": "hermes-agent2",
                    "issuer": "https://sso.test/realms/users.test",
                    "realm": "users.test",
                    "client_secret": "generated-secret",
                },
            }
        )
        self.introspection = self.enterContext(
            patch(
                "hermes_identity.subprocess.run",
                return_value=types.SimpleNamespace(
                    stdout='{"active": false}',
                    returncode=0,
                ),
            )
        )
        self.sdk.tasks = tasks
        self.sdk.list_service_providers = Mock(return_value=[SERVICE])
        self.sdk.redis_connect = Mock()
        self.sdk.get_bound_domain_list = Mock(return_value=[])
        self.sdk.bind_user_domains = Mock(return_value=True)
        self.sdk.set_status = Mock()
        self.enterContext(patch.dict(sys.modules, {"agent": self.sdk, "agent.tasks": tasks, "agent.ldapclient": ldap}))
        self.enterContext(patch.object(identity, "get_domain_details", return_value={"schema": "rfc2307"}))

    def action(self, relative, request):
        path = IMAGE / "actions" / relative
        if not path.exists() and relative.startswith("configure-module/"):
            path = IMAGE / "configure" / "steps" / path.name
        with patch("sys.stdin", io.StringIO(json.dumps(request))), redirect_stdout(io.StringIO()) as output:
            runpy.run_path(str(path), run_name="__main__")
        return output.getvalue()

    def test_published_staging_and_private_metadata(self):
        self.assertEqual(self.action("configure-module/15stage-identity", PROPOSAL), "")
        staged = identity.read_pending_identity()
        self.assertEqual(staged["agents"], [SAVED])
        self.assertEqual(staged["idp_loopback_host"], "sso.test")
        self.assertEqual(identity.PENDING_FILE.stat().st_mode & 0o777, 0o600)
        self.register.assert_called_once_with(
            agent_id="module/idp1",
            action="register-client",
            data={
                "domain": "users.test",
                "redirect_uris": ["https://agents.test/oidc/callback"],
                "post_logout_redirect_uris": ["https://agents.test/signed-out"],
                "web_origins": [],
            },
        )
        self.action("configure-module/50write-agent-metadata", PROPOSAL)
        self.assertEqual(read_agent_state_report()["agents"], [USER])
        self.assertEqual(read_agent_state_report(include_identity=True)["agents"], [SAVED])
        with patch.dict(os.environ, {"AGENT_TASK_ID": "task-b"}), self.assertRaises(ValueError):
            identity.read_pending_identity()

    def test_name_reuse_requires_explicit_reassignment(self):
        write_jsonfile("agents/2/metadata.json", SAVED)
        self.ldap.get_user_entry.return_value = {"attributes": {"entryUUID": BOB}}
        with self.assertRaisesRegex(identity.IdentityError, "owner_identity_changed"):
            identity.stage_identity(PROPOSAL)
        self.register.assert_not_called()
        staged = identity.stage_identity(dict(PROPOSAL, agents=[dict(USER, reassign_owner=True)]))
        self.assertEqual(staged["agents"][0]["owner_uuid"], BOB)
        self.assertEqual(read_agent_state_report(include_identity=True)["agents"], [SAVED])

    def test_unpublishing_preserves_uuid_even_when_unbinding_domain(self):
        write_jsonfile("agents/2/metadata.json", SAVED)
        self.assertEqual(identity.stage_identity({"agents": [USER]})["agents"], [SAVED])
        self.ldap.get_user_entry.assert_not_called()
        self.sdk.list_service_providers.assert_not_called()

    def test_locked_and_duplicate_directory_identities_are_denied(self):
        self.ldap.get_user_entry.return_value = {"attributes": {"entryUUID": ALICE, "pwdAccountLockedTime": ["now"]}}
        with self.assertRaisesRegex(identity.IdentityError, "owner_account_locked"):
            identity.stage_identity(PROPOSAL)
        self.ldap.get_user_entry.return_value = {"attributes": {"entryUUID": ALICE}}
        with self.assertRaisesRegex(identity.IdentityError, "agent_allowed_user_duplicated"):
            identity.stage_identity(dict(PROPOSAL, agents=[USER, dict(USER, id=1, allowed_user="alias")]))

    def test_ad_guid_uses_little_endian_directory_format(self):
        self.ldap.get_user_entry.return_value = {"attributes": {"objectGUID": [UUID(ALICE).bytes_le]}}
        self.assertEqual(identity.directory_owner(self.ldap, "ad", "alice", "owner"), ALICE)

    def test_list_providers_returns_only_public_fields(self):
        self.assertEqual(
            json.loads(self.action("list-oidc-providers/10read", {})),
            {
                "providers": [{"uuid": PROVIDER, "host": "sso.test"}],
            },
        )
        self.sdk.list_service_providers.return_value = [dict(SERVICE, issuer_url_prefix="http://sso.test/realms/")]
        self.assertEqual(identity.oidc_providers(), [])
        with self.assertRaisesRegex(identity.IdentityError, "identity_provider_unavailable"):
            identity.stage_identity(PROPOSAL)

    def test_provider_selection_rejects_ambiguity_and_missing_saved_provider(self):
        self.sdk.list_service_providers.return_value = [SERVICE, dict(SERVICE, module_id="idp2", module_uuid=BOB)]
        with self.assertRaisesRegex(identity.IdentityError, "identity_provider_required"):
            identity.stage_identity(PROPOSAL)
        with self.assertRaisesRegex(identity.IdentityError, "identity_provider_unavailable"):
            identity.stage_identity(dict(PROPOSAL, idp=ALICE))
        self.assertEqual(identity.stage_identity(dict(PROPOSAL, idp=BOB))["provider_id"], "idp2")

    def test_registration_failure_preserves_previous_binding_and_redacts_response(self):
        self.sdk.get_bound_domain_list.return_value = ["old.test"]
        self.register.return_value = {"exit_code": 1, "output": {"client_secret": "should-not-be-printed"}}
        with self.assertRaisesRegex(identity.IdentityError, "^oidc_client_registration_failed$"):
            identity.stage_identity(PROPOSAL)
        self.assertEqual(self.sdk.bind_user_domains.call_args_list[-1].args, (["old.test"],))
        self.assertFalse(identity.PENDING_FILE.exists())

    def test_host_preflight_keeps_old_callback_until_cutover(self):
        os.environ.update({"BASE_VIRTUALHOST": "old.test", identity.ISSUER_ENV: "https://sso.test/realms/users.test"})
        staged = identity.stage_identity(PROPOSAL)
        self.assertTrue(staged["prune_callbacks"])
        self.assertEqual(
            self.register.call_args.kwargs["data"]["redirect_uris"],
            [
                "https://agents.test/oidc/callback",
                "https://old.test/oidc/callback",
            ],
        )

    def test_restore_cannot_silently_adopt_a_new_issuer_or_legacy_owner(self):
        os.environ.update(
            {
                "BASE_VIRTUALHOST": "agents.test",
                "USER_DOMAIN": "users.test",
                identity.IDP_ENV: PROVIDER,
                identity.ISSUER_ENV: "https://old.test/realms/users.test",
            }
        )
        write_jsonfile("agents/2/metadata.json", SAVED)
        with self.assertRaisesRegex(ValueError, "restored issuer differs"):
            identity.recovered_configuration()
        os.environ[identity.ISSUER_ENV] = "https://sso.test/realms/users.test"
        self.assertEqual(identity.recovered_configuration()["idp"], PROVIDER)
        write_jsonfile("agents/2/metadata.json", USER)
        with self.assertRaisesRegex(ValueError, "confirm restored agent owners"):
            identity.recovered_configuration()

    def test_domain_change_requires_explicit_same_name_assignment(self):
        write_jsonfile("agents/2/metadata.json", dict(SAVED, owner_domain="old.test"))
        with self.assertRaisesRegex(identity.IdentityError, "owner_identity_changed"):
            identity.stage_identity(PROPOSAL)

    def test_clone_uses_destination_policy_and_cannot_clean_source_certificate(self):
        os.environ.update(
            {
                "BASE_VIRTUALHOST": "owned-by-source.test",
                "LETS_ENCRYPT": "true",
                "_HERMES_BASE_VIRTUALHOST_PREVIOUS": "formerly-owned-by-source.test",
                "_HERMES_LETS_ENCRYPT_PREVIOUS": "true",
                "USER_DOMAIN": "users.test",
            }
        )
        self.sdk.munset_env = Mock()
        write_jsonfile("agents/2/metadata.json", SAVED)
        recovered = identity.recovered_configuration(publish=False)
        self.assertEqual(recovered["base_virtualhost"], "")
        self.assertFalse(recovered["lets_encrypt"])
        self.assertNotIn("BASE_VIRTUALHOST", os.environ)
        self.assertNotIn("_HERMES_BASE_VIRTUALHOST_PREVIOUS", os.environ)
        self.sdk.list_service_providers.assert_not_called()

    def test_clone_excludes_source_gateway_from_core_enable_list(self):
        units = Path("default-target.clone-module")
        units.write_text("hermes@2.service hermes-auth.service hermes-socket@2.service\n")
        with patch("os.execl") as run:
            self.action("clone-module/20configure", {"replace": False})
        self.assertEqual(units.read_text().split(), ["hermes@2.service", "hermes-socket@2.service"])
        self.assertEqual(run.call_args.args[-1], "--clone-unpublished")

    def test_disabled_client_or_untrusted_tls_blocks_cutover_without_leaking_secret(self):
        for result in (
            types.SimpleNamespace(stdout="", returncode=22),
            types.SimpleNamespace(stdout="{}", returncode=0),
        ):
            self.introspection.return_value = result
            with self.assertRaisesRegex(identity.IdentityError, "oidc_client_unavailable"):
                identity.stage_identity(PROPOSAL)
        call = self.introspection.call_args
        self.assertIn("sso.test:443:127.0.0.1", call.args[0])
        self.assertNotIn("generated-secret", " ".join(call.args[0]))
        self.assertIn("client_secret=generated-secret", call.kwargs["input"])
        self.assertNotIn("--insecure", call.args[0])

    def test_dashboard_status_distinguishes_policy_from_runtime(self):
        write_jsonfile("agents/2/metadata.json", SAVED)

        def status():
            return json.loads(self.action("get-configuration/20read", {}))["dashboard_status"]

        self.assertEqual(status(), "headless")
        os.environ["BASE_VIRTUALHOST"] = "agents.test"
        self.assertEqual(status(), "setup-required")
        Path("gateway").mkdir()
        Path("gateway/gateway.conf").touch()
        self.assertEqual(status(), "ready")

    def test_nonreplacing_restore_publishes_only_when_source_is_absent(self):
        self.sdk.resolve_agent_id = Mock(return_value="module/traefik1")
        self.register.return_value = {"exit_code": 0, "output": []}
        redis = self.sdk.redis_connect.return_value
        request = {"environment": {"MODULE_UUID": ALICE, "BASE_VIRTUALHOST": "agents.test"}, "replace": False}
        for registered, mode in (
            ({"hermes-agent1": ALICE, "hermes-agent2": BOB}, "--clone-unpublished"),
            ({"hermes-agent2": BOB}, "--restore"),
            ({"hermes-agent2": ALICE}, "--restore"),
        ):
            redis.hgetall.return_value = registered
            with patch("os.execl") as run:
                self.action("restore-module/20configure", request)
            self.assertEqual(run.call_args.args[-1], mode)
        # An older snapshot without a module UUID and without an identifiable
        # source path must not implicitly claim its old hostname.
        del request["environment"]["MODULE_UUID"]
        with patch("os.execl") as run:
            self.action("restore-module/20configure", request)
        self.assertEqual(run.call_args.args[-1], "--clone-unpublished")
        request["path"] = "hermes-agent/" + ALICE
        redis.hgetall.return_value = {"hermes-agent1": ALICE}
        with patch("os.execl") as run:
            self.action("restore-module/20configure", request)
        self.assertEqual(run.call_args.args[-1], "--clone-unpublished")

    def test_source_transfer_reserves_configuration_without_disabling_gateway(self):
        with (
            patch.dict(os.environ, {"XDG_RUNTIME_DIR": os.getcwd()}),
            patch("gateway_lifecycle.close_gateway") as close,
        ):
            self.action("transfer-state/04fence-gateway", {})
            self.assertEqual(Path("hermes-recovery-task").read_text(), ENV["AGENT_TASK_ID"])
            close.assert_not_called()

    def test_restore_with_conflicting_or_unverifiable_hostname_stays_unpublished(self):
        self.sdk.resolve_agent_id = Mock(return_value="module/traefik1")
        self.sdk.redis_connect.return_value.hgetall.return_value = {"hermes-agent2": ALICE}
        own = {"instance": "hermes-agent2-hermes-auth", "host": "agents.test"}
        foreign = {"instance": "nextcloud1", "host": "AGENTS.TEST."}
        path_route = {"instance": "webtop1", "path": "/webtop"}
        request = {"environment": {"MODULE_UUID": ALICE, "BASE_VIRTUALHOST": "agents.test"}, "replace": False}
        for routes, mode in (
            ([path_route, own], "--restore"),
            ([foreign], "--clone-unpublished"),
            ([own, foreign], "--clone-unpublished"),
            ([{}], "--clone-unpublished"),
            (["nextcloud1"], "--clone-unpublished"),
            ([{"instance": "incomplete"}], "--clone-unpublished"),
        ):
            self.register.return_value = {"exit_code": 0, "output": routes}
            with self.subTest(routes=routes), patch("os.execl") as run:
                self.action("restore-module/20configure", request)
                self.assertEqual(run.call_args.args[-1], mode)
        self.register.side_effect = OSError("Traefik unavailable")
        with patch("os.execl") as run:
            self.action("restore-module/20configure", request)
            self.assertEqual(run.call_args.args[-1], "--clone-unpublished")

    def test_destroy_keeps_shared_and_unverified_certificates(self):
        os.environ.update({"LETS_ENCRYPT": "true", "BASE_VIRTUALHOST": "agents.test"})
        self.sdk.resolve_agent_id = Mock(return_value="module/traefik1")
        own = {"instance": "hermes-agent2-hermes-auth", "host": "agents.test"}
        new = {"instance": "hermes-agent3-hermes-auth", "host": "agents.test"}
        for inventory, cleanup in (
            ({"exit_code": 0, "output": [own]}, True),
            ({"exit_code": 0, "output": [new, own]}, False),
            ({"exit_code": 0, "output": [new]}, False),
            ({"exit_code": 1, "output": []}, False),
        ):
            self.register.side_effect = [inventory, {"exit_code": 0}]
            with self.subTest(inventory=inventory):
                self.action("destroy-module/10remove-routes", {})
                data = self.register.call_args.kwargs["data"]
                self.assertEqual(data["instance"], own["instance"])
                self.assertEqual(data.get("lets_encrypt_cleanup", False), cleanup)

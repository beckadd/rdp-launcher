"""Unit tests for Azure cloud detection, OAuth PKCE, keyring store, and AVD feed parsing."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from rdp_launcher.auth import AuthError, build_authorize_url, generate_pkce_pair, parse_redirect_code
from rdp_launcher.avd_feed import parse_feed_discovery_urls, parse_resource_collection_xml
from rdp_launcher.clouds import get_cloud, guess_cloud_for_upn
from rdp_launcher.config import (
    AccountProfile,
    AvdResource,
    get_account_profiles,
    load_config,
    remove_account_profile,
    save_config,
    upsert_account_profile,
)
from rdp_launcher.keyring import MemoryTokenStore, TokenBundle


class TestCloudsAndAuth(unittest.TestCase):
    def test_guess_cloud_for_upn(self):
        self.assertEqual(guess_cloud_for_upn("alice@example.mil"), "usgov")
        self.assertEqual(guess_cloud_for_upn("bob@agency.gov"), "usgov")
        self.assertEqual(guess_cloud_for_upn("carol@contoso.com"), "commercial")

    def test_pkce_and_authorize_url(self):
        verifier, challenge = generate_pkce_pair()
        self.assertGreaterEqual(len(verifier), 40)
        self.assertNotEqual(verifier, challenge)
        url = build_authorize_url(
            get_cloud("usgov"),
            state="sess123.nonce",
            code_challenge=challenge,
            login_hint="user@example.mil",
        )
        self.assertTrue(url.startswith("https://login.microsoftonline.us/organizations/oauth2/v2.0/authorize?"))
        self.assertIn("code_challenge_method=S256", url)
        self.assertIn("login_hint=user%40example.mil", url)

    def test_parse_redirect_code(self):
        code = parse_redirect_code(
            "ms-appx-web://Microsoft.AAD.BrokerPlugin/cid?code=secretcode&state=s1.n1",
            expected_state="s1.n1",
        )
        self.assertEqual(code, "secretcode")

        with self.assertRaises(AuthError):
            parse_redirect_code(
                "ms-appx-web://Microsoft.AAD.BrokerPlugin/cid?code=secretcode&state=wrong",
                expected_state="s1.n1",
            )

        with self.assertRaises(AuthError):
            parse_redirect_code(
                "ms-appx-web://Microsoft.AAD.BrokerPlugin/cid?error=access_denied&error_description=Cancelled",
                expected_state="s1.n1",
            )


class TestKeyringAndConfig(unittest.TestCase):
    def test_token_bundle_expiry_and_memory_store(self):
        store = MemoryTokenStore()
        valid = TokenBundle(access_token="tok1", refresh_token="ref1", expires_at=time.time() + 3600)
        expired = TokenBundle(access_token="tok2", refresh_token="ref2", expires_at=time.time() - 10)
        self.assertFalse(valid.is_expired())
        self.assertTrue(expired.is_expired())

        store.save("User@Example.MIL", "usgov", valid)
        loaded = store.load("user@example.mil", "usgov")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.access_token, "tok1")
        self.assertTrue(store.delete("user@example.mil", "usgov"))
        self.assertIsNone(store.load("user@example.mil", "usgov"))

    def test_config_migration_and_account_crud(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg_path.write_text('{"accounts": ["legacy@example.mil"], "scale": 150}\n', encoding="utf-8")
            cfg = load_config(cfg_path)
            profiles = get_account_profiles(cfg)
            self.assertEqual(len(profiles), 1)
            self.assertEqual(profiles[0].upn, "legacy@example.mil")
            self.assertEqual(profiles[0].cloud, "usgov")

            prof = AccountProfile(
                upn="work@contoso.com",
                cloud="commercial",
                resources=[
                    AvdResource(
                        resource_id="res1",
                        title="Dev Desktop",
                        workspace="Engineering",
                        rdp_url="https://rdweb.wvd.microsoft.com/rdp/res1.rdp",
                    )
                ],
            )
            upsert_account_profile(cfg, prof)
            save_config(cfg, cfg_path)
            reloaded = load_config(cfg_path)
            self.assertEqual(len(get_account_profiles(reloaded)), 2)

            remove_account_profile(reloaded, "legacy@example.mil")
            self.assertEqual([p.upn for p in get_account_profiles(reloaded)], ["work@contoso.com"])


class TestAvdFeedParsing(unittest.TestCase):
    def test_parse_feed_discovery_xml(self):
        xml = "\ufeff" + """<?xml version="1.0" encoding="utf-8"?>
        <TenantFeedURLs xmlns="http://schemas.microsoft.com/ts/2014/03/tswfdiscovery">
          <TenantFeedURL WorkspaceName="WS1" FeedURL="https://rdweb.wvd.azure.us/api/arm/feeddiscovery/tenants/1/webfeed?geo=USG" />
          <TenantFeedURL WorkspaceName="WS2" FeedURL="/api/arm/feeddiscovery/tenants/2/webfeed?geo=USG" />
        </TenantFeedURLs>
        """
        urls = parse_feed_discovery_urls(xml, "https://rdweb.wvd.azure.us/api/arm/feeddiscovery")
        self.assertEqual(
            urls,
            [
                "https://rdweb.wvd.azure.us/api/arm/feeddiscovery/tenants/1/webfeed?geo=USG",
                "https://rdweb.wvd.azure.us/api/arm/feeddiscovery/tenants/2/webfeed?geo=USG",
            ],
        )

    def test_parse_resource_collection_xml(self):
        xml = """<?xml version="1.0" encoding="utf-8"?>
        <ResourceCollection xmlns="http://schemas.microsoft.com/ts/2007/05/tswf">
          <Publisher ID="ws1" Name="Production Workspace">
            <Resources>
              <Resource ID="desk-1" Alias="desk1" Title="Primary Desktop" Type="Desktop">
                <HostingTerminalServers>
                  <HostingTerminalServer>
                    <ResourceFile FileExtension=".rdp" URL="/api/arm/v2/rdp/desk-1.rdp" />
                  </HostingTerminalServer>
                </HostingTerminalServers>
              </Resource>
            </Resources>
          </Publisher>
        </ResourceCollection>
        """
        items = parse_resource_collection_xml(xml, "https://rdweb.wvd.azure.us/api/arm/feeddiscovery")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "Primary Desktop")
        self.assertEqual(items[0].workspace, "Production Workspace")
        self.assertEqual(items[0].rdp_url, "https://rdweb.wvd.azure.us/api/arm/v2/rdp/desk-1.rdp")


if __name__ == "__main__":
    unittest.main()

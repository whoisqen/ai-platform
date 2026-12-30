#!/usr/bin/env python3
"""Keeps docs/runbooks/admin-access.md in step with the code it tells the administrator to run (003 T023)."""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs" / "runbooks" / "admin-access.md"


class Runbook(unittest.TestCase):
    def text(self):
        self.assertTrue(RUNBOOK.is_file(), f"{RUNBOOK.relative_to(ROOT)} is missing")
        return RUNBOOK.read_text(encoding="utf-8")

    def test_covers_login_without_keycloak_closing_and_vpn_recovery(self):
        text = self.text()
        for heading in ("Log in without Keycloak and VPN", "Close the access", "Restore the VPN", "Not verified"):
            self.assertRegex(text, rf"(?m)^## {heading}$")

    def test_named_variables_and_resources_exist(self):
        text = self.text()
        variables = (ROOT / "infra/envs/prod/cluster/variables.tf").read_text(encoding="utf-8")
        for name in set(re.findall(r"TF_VAR_(\w+)", text)):
            self.assertIn(f'variable "{name}"', variables)
        addresses = set(re.findall(r"module\.(\w+)\.(nebius_\w+)\.(\w+)", text))
        self.assertTrue(addresses)
        for module, kind, name in addresses:
            code = (ROOT / "infra/modules" / module / "main.tf").read_text(encoding="utf-8")
            self.assertIn(f'resource "{kind}" "{name}"', code)

    def test_vpn_restore_sets_every_variable_an_untargeted_apply_needs(self):
        section = self.text().split("## Restore the VPN", 1)[1].split("\n## ", 1)[0]
        for name in ("system_user_data", "vpn_user_data", "state_replication_secrets"):
            self.assertIn(f"export TF_VAR_{name}=", section)

    def test_local_links_resolve(self):
        for target in re.findall(r"\]\((?!https?:)([^)#]+)", self.text()):
            self.assertTrue((RUNBOOK.parent / target).exists(), target)


if __name__ == "__main__":
    unittest.main()

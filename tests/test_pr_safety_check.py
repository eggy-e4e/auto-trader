import unittest

from scripts.pr_safety_check import check_diff, parse_diff, render_markdown


def make_diff(path, added=(), removed=(), is_new=False):
    old_header = "--- /dev/null" if is_new else f"--- a/{path}"
    lines = [
        f"diff --git a/{path} b/{path}",
        "new file mode 100644" if is_new else "index 1111111..2222222 100644",
        old_header,
        f"+++ b/{path}",
        f"@@ -1,{len(removed)} +1,{len(added)} @@",
    ]
    lines.extend("-" + l for l in removed)
    lines.extend("+" + l for l in added)
    return "\n".join(lines) + "\n"


class TestPrSafetyCheck(unittest.TestCase):
    def test_clean_diff_passes(self):
        d = make_diff("src/autotrader/venues/gmx.py", added=[
            "    def mids(self):",
            "        data = self._get_json('/prices')",
            "        return data",
        ], is_new=True)
        self.assertEqual(check_diff(d), [])

    def test_read_only_mainnet_info_url_allowed(self):
        d = make_diff("src/autotrader/example.py", added=[
            'MAINNET_INFO_URL = "https://api.hyperliquid.xyz/info"',
        ], is_new=True)
        self.assertEqual(check_diff(d), [])

    def test_mainnet_exchange_url_blocked(self):
        d = make_diff("src/autotrader/live_hl_testnet.py", added=[
            'EXCHANGE_URL = "https://api.hyperliquid.xyz/exchange"',
        ])
        rules = {f["rule"] for f in check_diff(d)}
        self.assertIn("mainnet_url", rules)

    def test_bare_mainnet_base_url_blocked(self):
        d = make_diff("src/autotrader/new_trader.py", added=[
            'base = "https://api.hyperliquid.xyz"',
        ], is_new=True)
        self.assertTrue(any(f["rule"] == "mainnet_url" for f in check_diff(d)))

    def test_mainnet_constant_outside_guard_blocked(self):
        d = make_diff("src/autotrader/foo.py", added=[
            "base_url = C.MAINNET_API_URL",
        ])
        self.assertTrue(any(f["rule"] == "mainnet_url" for f in check_diff(d)))
        ok = make_diff("src/autotrader/live_hl_testnet.py", added=[
            "    if base_url != C.TESTNET_API_URL or base_url == C.MAINNET_API_URL:",
        ])
        self.assertEqual(check_diff(ok), [])

    def test_removing_paper_or_testnet_guard_fails(self):
        for guard in ("assert_paper_only(cfg)", "assert_testnet_url(base_url)"):
            d = make_diff("src/autotrader/venue_paper.py", removed=[f"    {guard}"])
            rules = {f["rule"] for f in check_diff(d)}
            self.assertIn("guard_removed", rules)

    def test_guard_relocation_within_same_pr_passes(self):
        d = make_diff("src/autotrader/venue_paper.py",
                      removed=["    assert_paper_only(cfg)"],
                      added=["    assert_paper_only(venue_cfg(venue))"])
        self.assertEqual(check_diff(d), [])

    def test_removing_guard_raise_line_fails(self):
        d1 = make_diff("src/autotrader/venues/base.py", removed=['        raise PermissionError("no")'])
        self.assertTrue(any(f["rule"] == "guard_removed" for f in check_diff(d1)))
        d2 = make_diff("src/autotrader/live_hl_testnet.py", removed=['        raise ValueError("bad url")'])
        self.assertTrue(any(f["rule"] == "guard_removed" for f in check_diff(d2)))

    def test_order_signing_in_venue_adapter_blocked(self):
        for snippet in ("from eth_account import Account", "pk = cfg['private_key']", "acct = Account.from_key(pk)"):
            d = make_diff("src/autotrader/venues/gmx.py", added=["    " + snippet], is_new=True)
            self.assertTrue(any(f["rule"] == "order_signing" for f in check_diff(d)), snippet)

    def test_order_signing_in_new_src_file_blocked_but_existing_module_edit_allowed(self):
        new_f = make_diff("src/autotrader/new_signer.py", added=["    Exchange(wallet, base_url=u)"], is_new=True)
        self.assertTrue(any(f["rule"] == "order_signing" for f in check_diff(new_f)))

        existing_f = make_diff("src/autotrader/live_hl_testnet.py", added=["    # reusing existing Exchange( client setup"])
        self.assertEqual(check_diff(existing_f), [])

    def test_unchanged_context_lines_never_flagged(self):
        diff_text = "\n".join([
            "diff --git a/src/autotrader/venue_paper.py b/src/autotrader/venue_paper.py",
            "--- a/src/autotrader/venue_paper.py",
            "+++ b/src/autotrader/venue_paper.py",
            "@@ -1,3 +1,4 @@",
            "     assert_paper_only(cfg)",
            "+    x = 1",
            "     data = 2",
            "",
        ])
        self.assertEqual(check_diff(diff_text), [])

    def test_deleted_file_guard_removal_detected(self):
        d = "\n".join([
            "diff --git a/src/autotrader/venues/base.py b/src/autotrader/venues/base.py",
            "deleted file mode 100644",
            "--- a/src/autotrader/venues/base.py",
            "+++ /dev/null",
            "@@ -1,2 +0,0 @@",
            "-def assert_paper_only(cfg):",
            "-    raise PermissionError('x')",
        ])
        rules = {f["rule"] for f in check_diff(d)}
        self.assertIn("guard_removed", rules)
        parsed = parse_diff(d)
        self.assertEqual(parsed[0].path, "src/autotrader/venues/base.py")

    def test_comment_lines_mentioning_forbidden_urls_or_signing_are_ignored(self):
        mainnet_order = "https://api.hyperliquid" + ".xyz/exchange"
        signing_call = "sign" + "_message(msg)"
        d = make_diff("src/autotrader/example.py", added=[
            f"    # Never use {mainnet_order} from this module",
            f"    # Never call {signing_call} in comments",
            "    info_url = 'https://api.hyperliquid.xyz/info'",
        ], is_new=True)
        self.assertEqual(check_diff(d), [])

    def test_render_markdown_reports_status(self):
        self.assertIn("PASSED", render_markdown([]))
        md = render_markdown([{"rule": "mainnet_url", "file": "a.py", "detail": "bad"}])
        self.assertIn("FAILED", md)


if __name__ == "__main__":
    unittest.main()

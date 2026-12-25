import unittest

from autotrader.hl_status import _coin_cluster, _feed_row, _local_hms


class TestHlStatusHelpers(unittest.TestCase):
    def test_coin_cluster_lookup(self):
        clusters = {"l1_majors": ["BTC", "ETH"], "idiosyncratic": ["HYPE", "XMR"]}
        self.assertEqual(_coin_cluster("BTC", clusters), "l1_majors")
        self.assertEqual(_coin_cluster("XMR", clusters), "idiosyncratic")
        self.assertEqual(_coin_cluster("DOGE", clusters), "other")

    def test_local_hms_format(self):
        out = _local_hms("2026-12-25T20:54:15.134Z")
        self.assertRegex(out, r"^\d{2}:\d{2}:\d{2}$")

    def test_feed_row_labels_and_tones(self):
        base = {"id": 1, "ts": "2026-12-25T03:54:15Z", "ref": "NEAR", "detail": "sl=2.186"}
        self.assertEqual(_feed_row(dict(base, action="HL_TN_OPEN", reason="BUY 45.6 @ 2.19"))["tone"], "good")
        tp = _feed_row(dict(base, action="HL_TN_CLOSE", reason="take_profit", detail="pnl=+0.5"))
        self.assertEqual((tp["label"], tp["tone"]), ("TP HIT", "good"))
        sl = _feed_row(dict(base, action="HL_TN_CLOSE", reason="stop_loss", detail="pnl=-0.3"))
        self.assertEqual((sl["label"], sl["tone"]), ("SL HIT", "bad"))
        self.assertEqual(_feed_row(dict(base, action="HL_TN_ERR", reason="boom"))["tone"], "bad")
        st = _feed_row(dict(base, action="HL_TN_BOT_START", reason="running", ref=None))
        self.assertEqual(st["label"], "STARTED")
        self.assertEqual(st["coin"], "HL")


if __name__ == "__main__":
    unittest.main()

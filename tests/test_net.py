import os
import socket
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ql import util  # noqa: E402


class NetTests(unittest.TestCase):
    def test_ipv4_goes_first(self):
        fake = [(socket.AF_INET6, 1, 6, "", ("::1", 80, 0, 0)), (socket.AF_INET, 1, 6, "", ("127.0.0.1", 80))]
        orig = util._orig_getaddrinfo
        util._orig_getaddrinfo = lambda *a, **k: list(fake)
        try:
            res = util._ipv4_first("x", 80)
        finally:
            util._orig_getaddrinfo = orig
        self.assertEqual([r[0] for r in res], [socket.AF_INET, socket.AF_INET6])
        self.assertIs(socket.getaddrinfo, util._ipv4_first)

    def test_explain(self):
        self.assertIn("дату и время", util.explain_network_error("certificate verify failed: certificate is not yet valid"))
        self.assertIn("DNS", util.explain_network_error("[Errno -2] Name or service not known"))
        self.assertIn("не ответил", util.explain_network_error("timed out"))
        self.assertIn("ca-certificates", util.explain_network_error("SSL: CERTIFICATE_VERIFY_FAILED"))
        self.assertEqual(util.explain_network_error("что-то странное"), "")

    def test_request_error_has_hint(self):
        with self.assertRaises(util.HttpError) as c:
            util.request("https://no-such-host.invalid/", retries=1, timeout=3)
        self.assertIn("Нет связи", str(c.exception))


if __name__ == "__main__":
    unittest.main()

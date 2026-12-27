import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ql import auth
from ql.util import HttpError


class OfflineAuth(unittest.TestCase):
    def setUp(self):
        self._orig = auth.post_json

    def tearDown(self):
        auth.post_json = self._orig

    def _acc(self):
        return {"type": "elyby", "name": "Steve", "uuid": "u" * 32, "access_token": "t", "client_token": "c"}

    def test_no_network_is_service_unavailable(self):
        def boom(*a, **k):
            raise HttpError("нет связи", None)
        auth.post_json = boom
        with self.assertRaises(auth.ServiceUnavailable):
            auth.ely_ensure(self._acc())

    def test_rejected_token_is_plain_error(self):
        def rej(url, *a, **k):
            raise HttpError("no", 401, '{"errorMessage": "bad"}')
        auth.post_json = rej
        with self.assertRaises(auth.AuthError) as c:
            auth.ely_ensure(self._acc())
        self.assertNotIsInstance(c.exception, auth.ServiceUnavailable)

    def test_offline_identity_keeps_name_and_uuid(self):
        i = auth.offline_identity(self._acc())
        self.assertEqual((i["username"], i["uuid"], i["user_type"], i["access_token"]), ("Steve", "u" * 32, "legacy", "0"))


if __name__ == "__main__":
    unittest.main()

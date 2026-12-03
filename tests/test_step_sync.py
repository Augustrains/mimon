import base64
import json
import unittest
from datetime import datetime
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

import main
from util import zepp_helper as helper

DEVICE = "0011223344556677"
OTHER_DEVICE = "8899AABBCCDDEEFF"
DAY = "2026-12-03"


def response(body, status=200):
    return Mock(status_code=status, json=Mock(return_value=body))


def saved_record(device=DEVICE, step=10000, day=DAY, encoded=False):
    summary = json.dumps({"stp": {"ttl": step}})
    if encoded:
        summary = base64.b64encode(summary.encode()).decode()
    return {"date_time": day, "device_id": device, "summary": summary}


class StepSyncTests(unittest.TestCase):
    def setUp(self):
        main.user_tokens = {}

    @patch.object(helper.requests, "get")
    def test_current_bound_device_endpoint_uses_device_id(self, get):
        get.return_value = response({"items": [
            {"deviceType": 0, "bindingStatus": 0, "deviceId": OTHER_DEVICE},
            {"deviceType": 0, "bindingStatus": 1, "activeStatus": 0,
             "deviceId": DEVICE.lower(), "macAddress": "88:99:AA:BB:CC:DD"}
        ]})
        self.assertEqual(helper.get_user_device_id("test-token", "test-user"), DEVICE)
        self.assertTrue(get.call_args.args[0].endswith("/users/test-user/devices"))
        self.assertEqual(get.call_args.kwargs["params"]["userid"], "test-user")

    @patch.object(helper.requests, "get")
    def test_ambiguous_or_missing_binding_is_rejected(self, get):
        get.return_value = response({"items": [
            {"deviceType": 0, "bindingStatus": 1, "deviceId": DEVICE},
            {"deviceType": 0, "bindingStatus": 1, "deviceId": OTHER_DEVICE}
        ]})
        self.assertIsNone(helper.get_user_device_id("test-token", "test-user"))
        get.return_value = response({"items": [
            {"deviceType": 0, "bindingStatus": 0, "deviceId": DEVICE}
        ]})
        self.assertIsNone(helper.get_user_device_id("test-token", "test-user"))

    @patch.object(helper.requests, "post")
    @patch.object(helper.requests, "get")
    @patch.object(helper.time, "sleep")
    def test_lookup_500_does_not_submit_even_with_cached_device(self, sleep, get, post):
        get.return_value = response({"message": "error"}, status=500)
        runner = main.MiMotionRunner("test@example.invalid", "not-a-password")
        runner.user_id = "test-user"
        main.user_tokens[runner.user] = {"bound_device_id": DEVICE}
        with patch.object(runner, "login", return_value="test-token"):
            message, ok = runner.login_and_post_step(10000, 10000)
        self.assertFalse(ok)
        post.assert_not_called()

    @patch.object(helper.requests, "post")
    def test_submission_without_bound_device_has_no_fallback(self, post):
        for device in (None, "", "invalid"):
            with self.subTest(device=device):
                self.assertFalse(helper.post_fake_brand_data("10000", "test-token", "test-user", device)[0])
        post.assert_not_called()

    @patch.object(helper, "get_beijing_time", return_value=datetime(2026, 12, 3, 8, 0))
    @patch.object(helper.requests, "get")
    @patch.object(helper.requests, "post")
    def test_one_submission_uses_bound_device_and_verifies_daily_record(self, post, get, now):
        post.return_value = response({"message": "success"})
        get.side_effect = [response({"message": "success", "data": []}),
                           response({"message": "success", "data": [saved_record(encoded=True)]})]
        ok, message = helper.post_fake_brand_data("10000", "test-token", "test-user", DEVICE)
        self.assertTrue(ok)
        self.assertIn("微信同步尚未核验", message)
        post.assert_called_once()
        fields = parse_qs(post.call_args.kwargs["data"])
        self.assertEqual(fields["last_deviceid"], [DEVICE])
        payload = fields["data_json"][0]
        self.assertIn(DEVICE, payload)
        self.assertNotIn("DA932FFFFE8816E7", payload)
        self.assertIn(DAY, payload)
        self.assertIn("10000", payload)
        self.assertEqual(get.call_args.kwargs["params"]["from_date"], DAY)

    @patch.object(helper.time, "sleep")
    @patch.object(helper, "get_beijing_time", return_value=datetime(2026, 12, 3, 8, 0))
    @patch.object(helper.requests, "get")
    @patch.object(helper.requests, "post")
    def test_api_success_with_wrong_date_device_or_steps_fails_without_repost(self, post, get, now, sleep):
        for record in (saved_record(device=OTHER_DEVICE), saved_record(step=9999), saved_record(day="2026-12-02")):
            with self.subTest(record=record):
                post.reset_mock()
                get.reset_mock()
                post.return_value = response({"message": "success"})
                get.return_value = response({"message": "success", "data": [record]})
                self.assertFalse(helper.post_fake_brand_data("10000", "test-token", "test-user", DEVICE)[0])
                post.assert_called_once()
                self.assertEqual(get.call_count, 4)

    @patch.object(helper.time, "sleep")
    @patch.object(helper.requests, "get")
    def test_readback_can_wait_for_storage_but_not_change_data(self, get, sleep):
        get.side_effect = [response({"message": "success", "data": []}),
                           response({"message": "success", "data": [saved_record()]})]
        self.assertTrue(helper.verify_saved_steps("10000", "test-token", "test-user", DEVICE, DAY)[0])
        self.assertEqual(get.call_count, 2)

    @patch.object(helper, "get_beijing_time", return_value=datetime(2026, 12, 3, 20, 17))
    @patch.object(helper.requests, "post")
    @patch.object(helper.requests, "get")
    def test_backup_skips_existing_matching_steps(self, get, post, now):
        get.return_value = response({"message": "success", "data": [saved_record()]})
        ok, message = helper.post_fake_brand_data("10000", "test-token", "test-user", DEVICE)
        self.assertTrue(ok)
        self.assertIn("跳过重复提交", message)
        post.assert_not_called()
        get.assert_called_once()

    @patch.object(helper, "get_beijing_time", return_value=datetime(2026, 12, 3, 12, 17))
    @patch.object(helper.requests, "post")
    @patch.object(helper.requests, "get")
    @patch.object(helper.time, "sleep")
    def test_unknown_existing_state_does_not_submit(self, sleep, get, post, now):
        get.return_value = response({"message": "error"}, status=500)
        ok, message = helper.post_fake_brand_data("10000", "test-token", "test-user", DEVICE)
        self.assertFalse(ok)
        self.assertIn("HTTP 500", message)
        post.assert_not_called()

    @patch.object(helper.time, "sleep")
    @patch.object(helper, "get_beijing_time", return_value=datetime(2026, 12, 3, 12, 17))
    @patch.object(helper.requests, "post")
    @patch.object(helper.requests, "get")
    def test_transient_read_error_then_matching_record_skips_write(self, get, post, now, sleep):
        get.side_effect = [response({}, status=503),
                           response({"message": "success", "data": [saved_record()]})]
        ok, message = helper.post_fake_brand_data("10000", "test-token", "test-user", DEVICE)
        self.assertTrue(ok)
        post.assert_not_called()
        self.assertEqual(get.call_count, 2)

    @patch.object(helper, "get_beijing_time", return_value=datetime(2026, 12, 3, 12, 17))
    @patch.object(helper.requests, "post")
    @patch.object(helper.requests, "get")
    def test_wrong_device_record_does_not_count_as_daily_completion(self, get, post, now):
        get.side_effect = [response({"message": "success", "data": [saved_record(device=OTHER_DEVICE)]}),
                           response({"message": "success", "data": [saved_record()]})]
        post.return_value = response({"message": "success"})
        self.assertTrue(helper.post_fake_brand_data("10000", "test-token", "test-user", DEVICE)[0])
        post.assert_called_once()

    @patch.object(helper.requests, "get")
    def test_token_check_queries_current_account(self, get):
        get.return_value = response({"items": []})
        self.assertTrue(helper.check_app_token("test-token", "current-test-user")[0])
        self.assertEqual(get.call_args.kwargs["params"]["userid"], "current-test-user")

    @patch.object(helper.time, "sleep")
    @patch.object(helper.requests, "post")
    @patch.object(helper.requests, "get", side_effect=helper.requests.ReadTimeout())
    def test_network_timeout_does_not_refresh_tokens_or_submit(self, get, post, sleep):
        runner = main.MiMotionRunner("test@example.invalid", "not-a-password")
        main.user_tokens[runner.user] = {"app_token": "test-token", "user_id": "test-user"}
        with patch.object(helper, "grant_app_token") as refresh, patch.object(helper, "login_access_token") as login:
            self.assertIsNone(runner.login())
        refresh.assert_not_called()
        login.assert_not_called()
        post.assert_not_called()
        self.assertEqual(get.call_count, 3)

    @patch.object(helper.requests, "get")
    def test_expired_login_is_distinct_from_network_failure(self, get):
        get.return_value = response({}, status=401)
        self.assertIs(helper.check_app_token("test-token", "test-user")[0], False)



if __name__ == "__main__":
    unittest.main()

import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from unittest.mock import patch

from scripts import sync_epic_free_games as sync


def at(value):
    return datetime.fromisoformat(value)


NOW = at("2026-12-28T18:43:00Z")
POST_ROTATION = "2026-12-28T16:13:00Z"
BEFORE_ROTATION = "2026-12-28T15:59:59Z"
OFFER = {"title": "Fixture", "claimUrl": "https://store.epicgames.com/en-US/p/fixture",
         "deadline": "2026-12-29T16:00:00Z", "subscriptionRequired": None}


def snapshot(stamp, offers=None, status="complete"):
    offers = [OFFER] if offers is None else offers
    return {"schemaVersion": 2, "status": status, "checkedAt": stamp,
            "lastSuccessfulCheck": stamp, "lastAttemptAt": stamp,
            "lastComplete": {"checkedAt": stamp, "offers": offers}}


class FallbackTests(unittest.TestCase):
    def test_complete_and_confirmed_empty_skip(self):
        for previous in (snapshot(POST_ROTATION), snapshot(POST_ROTATION, [], "confirmed_empty")):
            self.assertTrue(sync.has_post_rotation_checkpoint(previous, NOW))

    def test_stale_or_legacy_checkpoint_does_not_skip(self):
        for previous in (None, snapshot(BEFORE_ROTATION), {"schemaVersion": 2, "lastComplete": None},
                         {"checkedAt": POST_ROTATION, "offers": []},
                         {"checkedAt": POST_ROTATION, "offers": [OFFER]}):
            self.assertFalse(sync.has_post_rotation_checkpoint(previous, NOW))

    def test_degraded_attempt_only_skips_with_recent_complete(self):
        for status in ("partial", "unavailable"):
            for stamp, expected in ((POST_ROTATION, True), (BEFORE_ROTATION, False)):
                previous = snapshot(stamp, status=status)
                previous["lastAttemptAt"] = "2026-12-28T18:30:00Z"
                self.assertEqual(sync.has_post_rotation_checkpoint(previous, NOW), expected)

    def test_malformed_future_or_inconsistent_checkpoint_does_not_skip(self):
        bad_offer = dict(OFFER, claimUrl="https://example.invalid")
        previous = snapshot(POST_ROTATION)
        previous["lastSuccessfulCheck"] = BEFORE_ROTATION
        for candidate in (snapshot("2026-12-28T19:00:00Z"), snapshot(POST_ROTATION, [bad_offer]),
                          snapshot(POST_ROTATION, [{}]), previous):
            self.assertFalse(sync.has_post_rotation_checkpoint(candidate, NOW))

    def test_latest_rotation_crosses_utc_midnight(self):
        previous = snapshot(POST_ROTATION)
        self.assertTrue(sync.has_post_rotation_checkpoint(previous, at("2026-12-29T01:00:00Z")))
        self.assertFalse(sync.has_post_rotation_checkpoint(previous, at("2026-12-29T16:00:00Z")))
        self.assertTrue(sync.has_post_rotation_checkpoint(
            snapshot("2026-12-29T16:00:00Z"), at("2026-12-29T16:00:00Z")))

    def run_main(self, args, previous, should_refresh):
        with (patch.object(sync, "SNAPSHOT") as path,
              patch.object(sync, "datetime") as time,
              patch.object(sync, "refresh") as refresh,
              patch.object(sync, "save") as save,
              patch("sys.argv", ["sync_epic_free_games.py", *args]),
              patch.dict("os.environ", {}, clear=True),
              redirect_stdout(StringIO())):
            time.now.return_value = NOW
            time.fromisoformat.side_effect = datetime.fromisoformat
            path.exists.return_value = previous is not None
            path.read_text.return_value = json.dumps(previous)
            refresh.return_value = {"status": "complete", "checkedAt": POST_ROTATION,
                                    "diagnostics": {"verified": 1, "pending": 0, "error": None, "cached": 0}}
            sync.main()
            if should_refresh:
                refresh.assert_called_once_with(NOW, previous)
                save.assert_called_once_with(path, refresh.return_value)
            else:
                refresh.assert_not_called()
                save.assert_not_called()

    def test_fallback_entrypoint_skips_without_fetching_or_writing(self):
        self.run_main(["--fallback-if-needed"], snapshot(POST_ROTATION), False)

    def test_fallback_entrypoint_refreshes_when_needed(self):
        self.run_main(["--fallback-if-needed"], snapshot(BEFORE_ROTATION), True)
        self.run_main(["--fallback-if-needed"], None, True)

    def test_normal_entrypoint_still_refreshes_even_with_complete_checkpoint(self):
        self.run_main([], snapshot(POST_ROTATION), True)

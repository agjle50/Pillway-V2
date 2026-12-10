"""Audit B15: with the internet down, a chat message took 81 s and a call reply 111 s, with no notice.

Every message tried the AI safety check 3 times and the reply twice, 20 s each, before the simple
offline reply. Now: once the AI service can't be reached (refused, or timed out twice in a row),
the app answers with the offline replies at once for [ai] offline_cooldown_seconds, doesn't retry
a network error, and tells the patient once.
"""
import time
import unittest
from types import SimpleNamespace

from tests.helpers import use_temp_settings

from pillway.ai.client import AIClient


class DeadSDK:
    def __init__(self, error):
        self.error, self.calls = error, 0
        self.models = SimpleNamespace(generate_content=self.generate_content)

    def generate_content(self, model, contents, config):
        self.calls += 1
        raise self.error


def client_with(error, cooldown=30):
    settings = use_temp_settings(demo_mode=False)
    settings.ai.offline_cooldown_seconds = cooldown
    settings.ai.retry_pause_seconds = 0
    client = AIClient()
    client._sdk = DeadSDK(error)
    return client


class OfflineTests(unittest.TestCase):
    def ask(self, client, job="chat"):
        return client.complete(job, "system", "hello", "flag")

    def test_a_refused_connection_is_not_retried(self):
        client = client_with(ConnectionError("couldn't reach the AI service"))
        self.assertEqual(self.ask(client)[0], None)
        self.assertEqual(client._sdk.calls, 1)

    def test_after_it_the_ai_is_skipped_for_a_while(self):
        client = client_with(ConnectionError("couldn't reach the AI service"))
        self.ask(client)
        started = time.monotonic()
        for job in ("flag", "chat", "memory", "call"):
            self.assertEqual(self.ask(client, job)[0], None)
        self.assertEqual(client._sdk.calls, 1)                  # nothing else was sent
        self.assertLess(time.monotonic() - started, 0.5)        # answered at once

    def test_one_timeout_is_not_enough(self):
        client = client_with(TimeoutError("timed out"))
        self.ask(client)
        self.assertFalse(client.offline())                      # a slow reply now and then is normal
        self.ask(client)
        self.assertTrue(client.offline())                       # twice in a row: the internet is hanging

    def test_it_tries_again_after_the_cooldown(self):
        client = client_with(ConnectionError("down"), cooldown=0)
        self.ask(client)
        self.ask(client)
        self.assertEqual(client._sdk.calls, 2)

    def test_the_patient_is_told_once(self):
        client = client_with(ConnectionError("down"))
        self.ask(client)
        self.ask(client)
        self.assertTrue(client.take_offline_notice())
        self.assertFalse(client.take_offline_notice())

    def test_still_down_means_a_longer_pause(self):
        client = client_with(ConnectionError("down"), cooldown=30)
        self.ask(client)
        first = client._offline_until - time.monotonic()
        client._offline_until = 0                               # the pause is over, still down
        self.ask(client)
        second = client._offline_until - time.monotonic()
        self.assertAlmostEqual(first, 30, delta=1)
        self.assertAlmostEqual(second, 60, delta=1)
        self.assertTrue(client.take_offline_notice())
        self.assertFalse(client.take_offline_notice())          # told once, not at every pause

    def test_a_working_reply_clears_it(self):
        client = client_with(TimeoutError("timed out"))
        self.ask(client)
        client._sdk = SimpleNamespace(models=SimpleNamespace(generate_content=lambda **_: SimpleNamespace(
            text='{"is_concern": false, "tier": null, "reason": "", "ask_next": ""}')))
        self.assertIsNotNone(self.ask(client, "flag")[0])
        client._sdk = DeadSDK(TimeoutError("timed out"))
        self.ask(client)
        self.assertFalse(client.offline())                      # the count started again


if __name__ == "__main__":
    unittest.main()

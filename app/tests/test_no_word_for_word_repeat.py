"""From a robot call (Dec 10): Sarah gave the SAME reply twice, word for word ("Yeah, pasta and bread
are the easy ones to reach for. Here's a small trick..."). A person never repeats themselves like
that. A reply that's nearly the same as one of her last few is sent back to the AI once, with what
she already said ([ai] reply_repeat_similarity)."""
import unittest

from tests.test_natural_conversation import FakeSDK, natural_service, talk

SAME = ("Yeah, pasta and bread are the easy ones to reach for. Here's a small trick: keep the pasta "
        "portion a bit smaller. Quick one, what was the last blood sugar number you saw?")


class NoRepeatTests(unittest.TestCase):
    def test_a_word_for_word_repeat_is_rewritten(self):
        sdk = FakeSDK([talk(SAME), talk(SAME), talk("Fair enough. Different question: what did your meter say last?")])
        service = natural_service(sdk)
        service.handle_message("maria", "I mostly eat pasta and bread")
        record = service.handle_message("maria", "I mostly eat pasta and bread")
        said = [m["text"] for m in record["messages"] if m["role"] == "sarah"]
        self.assertEqual(said[-1], "Fair enough. Different question: what did your meter say last?")
        resent = [c for c in sdk.calls if "How this conversation works" in c["system"]][-1]["contents"]
        self.assertIn("you_just_said_this", resent)

    def test_a_different_reply_is_kept(self):
        sdk = FakeSDK([talk(SAME), talk("Got it. How about walking, how much this week?")])
        service = natural_service(sdk)
        service.handle_message("maria", "I mostly eat pasta and bread")
        record = service.handle_message("maria", "I mostly eat pasta and bread")
        self.assertEqual([m["text"] for m in record["messages"] if m["role"] == "sarah"][-1],
                         "Got it. How about walking, how much this week?")
        self.assertEqual(len([c for c in sdk.calls if "How this conversation works" in c["system"]]), 2)


if __name__ == "__main__":
    unittest.main()

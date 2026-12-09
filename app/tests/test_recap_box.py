"""The 3-line recap on top of the pharmacist's flag cards (found in the Dec 2026 test run).

Maria reported a foot sore (urgent), then stroke signs (911 emergency). The recap still said
"URGENT: foot wound or sore ... Patient told a pharmacist will contact them": it always took the
OLDEST urgent flag, never mentioned the others, and never said Sarah had told the patient to call 911.
"""

import unittest

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ai.demo_mode import DemoBrain  # noqa: E402


def flag(fid, topic, tier, time, text):
    return {"id": fid, "topic": topic, "tier": tier, "time": time, "updated": time, "source": "chat",
            "text": text, "status": "open", "details": []}


def maria(*flags, emergency_for=()):
    messages = [{"id": f"m-{f['id']}", "role": "patient", "text": f["text"], "flag_id": f["id"]} for f in flags]
    for message in messages:
        if message["flag_id"] in emergency_for:
            message["emergency"] = "signs of stroke"
    return {"flags": list(flags), "messages": messages}


FOOT = flag("f1", "foot wound or sore", 1, "2026-12-09T16:29:55-05:00", "I have a sore on my foot that won't heal")
STROKE = flag("f2", "signs of stroke", 1, "2026-12-09T16:29:58-05:00",
              "my face looks droopy on one side and my arm feels weak")
TIRED = flag("f3", "tiredness or weakness", 2, "2026-12-09T16:31:00-05:00", "I've been so tired lately")


class RecapBoxTests(unittest.TestCase):
    def recap(self, record):
        return DemoBrain.recap(None, record)

    def test_a_911_emergency_comes_first_and_says_so(self):
        lines = self.recap(maria(FOOT, STROKE, emergency_for={"f2"}))
        self.assertTrue(lines[0].startswith("EMERGENCY: signs of stroke"), lines[0])
        self.assertIn("droopy", lines[1])
        self.assertIn("911", lines[2])
        self.assertNotIn("will contact them", lines[2])

    def test_it_says_there_are_more_open_flags(self):
        lines = self.recap(maria(FOOT, STROKE, TIRED, emergency_for={"f2"}))
        self.assertIn("+2 more open flags", lines[0])
        self.assertNotIn("more", self.recap(maria(FOOT))[0])

    def test_the_newest_urgent_flag_wins_over_an_older_one(self):
        lines = self.recap(maria(FOOT, STROKE))
        self.assertTrue(lines[0].startswith("URGENT: signs of stroke"), lines[0])
        self.assertIn("will contact them", lines[2])

    def test_urgent_still_beats_a_newer_watch_flag(self):
        self.assertTrue(self.recap(maria(FOOT, TIRED))[0].startswith("URGENT: foot wound or sore"))

    def test_an_emergency_grouped_into_an_older_card_still_counts(self):
        record = maria(STROKE)
        record["messages"].append({"id": "m-again", "role": "patient", "text": "my face is drooping again",
                                   "flag_id": "f2", "emergency": "signs of stroke"})
        record["messages"][0].pop("emergency", None)
        self.assertTrue(self.recap(record)[0].startswith("EMERGENCY"))

    def test_nothing_open(self):
        self.assertEqual(self.recap({"flags": [], "messages": []})[0], "No open flags.")


if __name__ == "__main__":
    unittest.main()

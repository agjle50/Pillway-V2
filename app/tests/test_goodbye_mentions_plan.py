"""On a call Maria never heard that her care plan and tasks were coming: the "your care plan draft is
ready in the Care plan tab... daily tasks in Tasks" message is written ~15 s AFTER the goodbye (the AI
drafts the plan), so on purpose it only goes to the chat (speaking after "Take care" was a bug). So
Sarah's own goodbye now tells her where to find them, out loud, before the call ends."""
import unittest
from pathlib import Path

INSTRUCTIONS = Path(__file__).resolve().parents[2] / "ai_instructions" / "conversation.md"


class GoodbyeTests(unittest.TestCase):
    def test_the_goodbye_says_where_the_plan_and_tasks_will_be(self):
        text = INSTRUCTIONS.read_text(encoding="utf-8")
        goodbye = text[text.index("When they say\n  that's everything"):][:600]
        self.assertIn("Care plan tab", goodbye)
        self.assertIn("Tasks", goodbye)


if __name__ == "__main__":
    unittest.main()

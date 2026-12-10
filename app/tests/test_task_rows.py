"""Bug 17: on the Tasks tab each task's words sat UNDER the line that separates it from the next
task, so "Check and write down your blood pressure" looked like it belonged to the time below it.

The row height was squeezed to fit the window (down to 70 px) while the words were always drawn
84 px below the row's top. Now everything in a row is placed as a share of the row's height and
the big time shrinks when rows are tight.
"""
import unittest

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ui.patient.tasks import task_row_layout  # noqa: E402


class TaskRowTests(unittest.TestCase):
    def test_everything_stays_inside_its_own_row(self):
        for count in range(1, 10):
            for space in (300, 500, 700, 900):
                layout = task_row_layout(count, space, scale=1.0)
                row = layout["row"]
                self.assertLess(layout["label_y"] + layout["label_size"] * 0.8, row,
                                f"{count} tasks in {space}px: the words cross into the next row")
                self.assertLess(layout["time_y"] + layout["time_size"] * 0.7, layout["label_y"] + 2,
                                f"{count} tasks in {space}px: the time runs into the words")

    def test_roomy_rows_keep_the_big_alarm_look(self):
        layout = task_row_layout(3, 900, scale=1.0)
        self.assertGreaterEqual(layout["time_size"], 34)


if __name__ == "__main__":
    unittest.main()

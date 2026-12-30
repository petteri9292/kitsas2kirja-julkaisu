"""Opt-in smoke test of the actual Tk buttons. Requires a local display, no user input."""
import os
from pathlib import Path
import runpy
import tempfile
import time
import unittest

from fixture_books import create_scenario


@unittest.skipUnless(os.getenv("K2K_TEST_GUI") and os.getenv("KIRJA_CLI"), "Set K2K_TEST_GUI and KIRJA_CLI")
class WindowTest(unittest.TestCase):
    def test_check_cancel_and_approve(self):
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        window = runpy.run_path(str(Path(__file__).resolve().parents[1] / "Muunna.pyw"))["Window"](root)

        def until(condition):
            deadline = time.monotonic() + 60
            while not condition():
                root.update()
                if time.monotonic() > deadline:
                    self.fail("Window did not finish")
                time.sleep(0.01)

        with tempfile.TemporaryDirectory() as folder:
            source = create_scenario(Path(folder), "ostoreskontra")
            target = source.with_suffix(".kirja")
            window.source.set(str(source))
            window.target.set(str(target))
            try:
                window.review_button.invoke()
                until(lambda: window.task is None)
                self.assertIn("Ostoreskontra", window.info.get("1.0", "end"))
                self.assertFalse(target.exists())
                window.start_button.invoke()
                until(lambda: window.reply is not None)
                self.assertEqual(window.start_button.cget("text"), "Jatka muunnosta")
                self.assertEqual(window.review_button.cget("text"), "Peruuta")
                window.review_button.invoke()
                until(lambda: window.task is None)
                self.assertIn("peruttiin", window.info.get("1.0", "end"))
                self.assertFalse(target.exists())
                window.start_button.invoke()
                until(lambda: window.reply is not None)
                window.start_button.invoke()
                until(lambda: window.task is None)
                self.assertIn("Muunnos valmis", window.info.get("1.0", "end"))
                self.assertEqual(set(Path(folder).iterdir()), {source, target})
            finally:
                window.close()

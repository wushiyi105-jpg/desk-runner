import os
import tempfile
import unittest
from app import domain


class DeskRunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DESK_ROOT"] = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_writes_file_inside_root(self):
        result = domain.create({"task": "t", "root": "proj", "steps": "write a.txt | hello"})
        run = domain.act({"result": result}, "run", {})
        self.assertEqual(run["status"], "completed")
        self.assertTrue((__import__("pathlib").Path(self.tmp.name) / "proj" / "a.txt").exists())

    def test_path_escape_rejected(self):
        with self.assertRaises(ValueError):
            domain.create({"task": "t", "root": "../escape", "steps": "write a | x"})

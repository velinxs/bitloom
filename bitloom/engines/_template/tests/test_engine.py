"""Checks that this engine's example job agrees with its original code, in Rust and in C++.

Run from the Bitloom repository: python3 -m unittest discover -s ENGINE_FOLDER/tests
"""

import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

HERE = Path(__file__).resolve().parents[1]


class ExampleTest(unittest.TestCase):
    def test_example_job_checks_in_both_languages(self):
        job = json.loads((HERE / "examples/job.json").read_text())
        with TemporaryDirectory() as temp:
            for language in json.loads((HERE / "manifest.json").read_text())["languages"]:
                folder = Path(temp) / language
                folder.mkdir()
                (folder / "job.json").write_text(json.dumps({**job, "language": language}))
                (folder / "original.rs").write_text((HERE / "examples/original.rs").read_text())
                # A copy of this engine under a name the registry accepts: the template's
                # own name starts with _, so the registry skips it.
                name = HERE.name if not HERE.name.startswith("_") else "template_check"
                (folder / "engines").mkdir()
                shutil.copytree(HERE, folder / "engines" / name, ignore=shutil.ignore_patterns("__pycache__"))
                manifest = folder / "engines" / name / "manifest.json"
                manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "name": name}))
                (folder / "job.json").write_text(json.dumps({**job, "language": language, "engine": name}))
                done = subprocess.run([sys.executable, "-m", "bitloom", "check", folder / "job.json"],
                                      capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()

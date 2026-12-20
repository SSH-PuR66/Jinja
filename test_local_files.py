import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import jinja_local


class LocalFiles(unittest.TestCase):
    def test_presence_only(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            for count, name in enumerate(("config.json", "private_map.json", None)):
                lines = []
                with patch.object(jinja_local, "ROOT", base), patch.object(
                    Path, "open", side_effect=AssertionError("unexpected read")
                ), patch.object(jinja_local.sp, "Popen", side_effect=AssertionError):
                    code = jinja_local.bridge("/nb", " files ", lines.append)
                self.assertEqual(code, int(count < 2))
                self.assertEqual(lines, [
                    "config.json  " + ("present" if count else "missing"),
                    "private_map.json  " + ("present" if count == 2 else "missing"),
                ])
                if name:
                    (base / name).touch()


class AliasBindings(unittest.TestCase):
    def test_local_mapping_and_path_validation(self):
        import json
        import jinja_aliases as ja
        def section(names, prefix):
            direct = {name: f"{prefix}_{i:02}" for i, name in enumerate(reversed(names), 1)}
            return {"forward": direct, "reverse": {v: k for k, v in direct.items()}}
        data = {"fields": section(ja.FIELDS, "field"), "tasks": section(ja.TASKS, "task")}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.json"
            path.write_text(json.dumps(data))
            tasks, fields = ja.local_bindings(path)
            self.assertEqual(tasks[ja.TASKS[0]], "task_04")
            self.assertEqual(fields[ja.FIELDS[0]], "field_05")
            data["tasks"]["forward"][ja.TASKS[0]] = "../unsafe"
            path.write_text(json.dumps(data))
            with self.assertRaises(RuntimeError):
                ja.local_bindings(path)

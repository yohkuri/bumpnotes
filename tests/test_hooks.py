"""Run the Claude Code hooks against a throwaway repository."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / ".claude" / "hooks"
CONFIG = (
    ".gitignore",
    ".markdownlint-cli2.yaml",
    ".python-version",
    "pyproject.toml",
    "scripts/check-markdown",
    "uv.lock",
)


class HookTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name).resolve()
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            # Reuse the synced environment, so that nothing is downloaded.
            "UV_PROJECT_ENVIRONMENT": str(ROOT / ".venv"),
            # Without this, uv would install the throwaway project into it.
            "UV_NO_SYNC": "1",
        }
        # Set when the tests themselves run from a Git hook.
        for name in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"):
            self.env.pop(name, None)
        self.repo = self.temp / "repo"
        (self.repo / "scripts").mkdir(parents=True)
        self.git("init", "--quiet")
        for name in CONFIG:
            shutil.copy(ROOT / name, self.repo / name)
        (self.repo / "node_modules").symlink_to(ROOT / "node_modules")
        self.git("add", ".")
        self.git("commit", "--quiet", "--message", "chore: start")

    def git(self, *args):
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
        subprocess.run(
            ["git", *identity, *args], cwd=self.repo, env=self.env, check=True
        )

    def write(self, name, text, base=None):
        path = (base or self.repo) / name
        path.write_text(text)
        return path

    def run_hook(self, name, event):
        return subprocess.run(
            ["sh", str(HOOKS / name)],
            input=json.dumps(event),
            env={**self.env, "CLAUDE_PROJECT_DIR": str(self.repo)},
            cwd=self.repo,
            capture_output=True,
            text=True,
        )

    def hide_tool(self, hidden, *needed):
        """Leave only the needed commands on PATH."""
        bin_dir = self.temp / "bin"
        bin_dir.mkdir()
        for name in needed:
            found = shutil.which(name)
            assert found, name
            (bin_dir / name).symlink_to(found)
        self.env["PATH"] = str(bin_dir)
        self.assertIsNone(shutil.which(hidden, path=str(bin_dir)))


class FormatPythonTest(HookTest):
    def format(self, path):
        return self.run_hook(
            "format-python.sh", {"tool_input": {"file_path": str(path)}}
        )

    def test_formats_and_sorts_but_keeps_an_unused_import(self):
        path = self.write("a.py", "import sys\nimport os\nx = {'a':1}\n")
        result = self.format(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(path.read_text(), 'import os\nimport sys\n\nx = {"a": 1}\n')

    def test_formats_in_a_linked_worktree(self):
        worktree = self.temp / "worktree"
        self.git("worktree", "add", "--quiet", str(worktree))
        path = self.write("a.py", "x = 'a'\n", worktree)
        result = self.format(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(path.read_text(), 'x = "a"\n')

    def test_leaves_other_files_alone(self):
        ignored = self.repo / ".venv"
        ignored.mkdir()
        other = self.temp / "other"
        other.mkdir()
        subprocess.run(["git", "init", "--quiet"], cwd=other, env=self.env, check=True)
        link = self.repo / "link.py"
        link.symlink_to(self.write("target.py", "x = 'a'\n", other))
        for path in (
            link,
            self.write("a.txt", "x = 'a'\n"),
            self.write("a.py", "x = 'a'\n", ignored),
            self.write("a.py", "x = 'a'\n", other),
            self.write("a.py", "x = 'a'\n", self.temp),
        ):
            with self.subTest(path=path):
                result = self.format(path)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(path.read_text(), "x = 'a'\n")

    def test_reports_a_syntax_error(self):
        result = self.format(self.write("a.py", "def f(:\n"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("a.py", result.stderr)

    def test_reports_a_missing_uv(self):
        self.hide_tool("uv", "sh", "cat", "jq", "git", "dirname", "basename")
        result = self.format(self.write("a.py", "x = 'a'\n"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("uv is not installed", result.stderr)


class CheckChangesTest(HookTest):
    def stop(self, active=False, cwd=None):
        event = {"stop_hook_active": active, "cwd": str(cwd or self.repo)}
        return self.run_hook("check-changes.sh", event)

    def assert_passes(self, result):
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def assert_blocks(self, result, *reasons):
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        output = json.loads(result.stdout)
        self.assertEqual(output["decision"], "block")
        for reason in reasons:
            self.assertIn(reason, output["reason"])

    def test_does_nothing_without_python_or_markdown_changes(self):
        self.write("a.py", "x: int = 'a'\n")
        self.git("add", ".")
        self.git("commit", "--quiet", "--message", "feat: add a type error")
        self.write("a.txt", "changed\n")
        self.assert_passes(self.stop())

    def test_passes_clean_changes(self):
        self.write("a.py", "x: int = 1\n")
        self.write("a.md", "# Title\n")
        self.assert_passes(self.stop())

    def test_continues_once_for_a_type_error(self):
        self.write("a.py", 'x: int = "a"\n')
        self.assert_blocks(self.stop(), "a.py", "invalid-assignment")
        self.assert_passes(self.stop(active=True))

    def test_does_not_block_without_jq(self):
        self.hide_tool("jq", "sh", "cat")
        result = self.stop()
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("jq is not installed", result.stderr)

    def test_reports_an_unused_import(self):
        self.write("a.py", "import os\n")
        self.assert_blocks(self.stop(), "F401")

    def test_reports_a_markdown_error(self):
        self.write("#a.md", "# Title\n\n\n\nText\n")
        self.assert_blocks(self.stop(), "#a.md", "MD012")

    def test_reports_an_unformatted_code_block_in_markdown(self):
        self.write("a.md", "# Title\n\n```python\nx = 'a'\n```\n")
        self.assert_blocks(self.stop(), "a.md", "ruff format")

    def test_reports_markdown_that_git_cannot_list(self):
        result = subprocess.run(
            [ROOT / "scripts" / "check-markdown"],
            env={**self.env, "GIT_DIR": str(self.temp / "missing")},
            capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)

    def test_checks_the_worktree_the_session_is_in(self):
        worktree = self.temp / "worktree"
        self.git("worktree", "add", "--quiet", str(worktree))
        self.write("a.py", "import os\n", worktree)
        self.assert_blocks(self.stop(cwd=worktree), "a.py", "F401")
        self.assert_passes(self.stop())

    def test_reports_missing_tools(self):
        self.hide_tool("uv", "sh", "cat", "jq", "git", "dirname")
        (self.repo / "node_modules").unlink()
        self.write("a.py", "x = 1\n")
        self.write("a.md", "# Title\n")
        self.assert_blocks(self.stop(), "uv is not installed", "npm ci")


if __name__ == "__main__":
    unittest.main()

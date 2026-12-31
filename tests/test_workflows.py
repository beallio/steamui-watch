"""Run the real shell steps of the GitHub workflows against local Git remotes and a fake `gh`."""

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
BOT = "41898282+github-actions[bot]@users.noreply.github.com"

# Minimal `gh`: serves canned API data from a JSON state file and records issues.
# `--jq` is applied with real jq, so the workflow's filters are exercised too.
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
path = os.environ["FAKE_GH_STATE"]
state = json.load(open(path))
args = sys.argv[1:]
def opt(name):
    return args[args.index(name) + 1] if name in args else None
def out(data):
    jq = opt("--jq")
    if jq is None:
        print(json.dumps(data))
    else:
        sys.stdout.write(subprocess.run(["jq", "-r", jq], input=json.dumps(data), text=True,
                                        capture_output=True, check=True).stdout)
if " ".join(args[:2]) in state["fail"]:
    sys.exit("simulated gh failure")
issues = state["issues"]
if args[:2] == ["auth", "setup-git"]:
    pass
elif args[:2] == ["repo", "clone"] and args[2] == os.environ["GITHUB_REPOSITORY"]:
    subprocess.run(["git", "clone", "-q", *args[args.index("--") + 1:], state["remote"], args[3]], check=True)
elif args[0] == "api" and args[1] in state["api"]:
    out(state["api"][args[1]])
elif args[:2] == ["issue", "list"]:
    out([i for i in issues if opt("--state") in ("all", i["state"])])
elif args[:2] == ["issue", "create"]:
    body = opt("--body") if "--body" in args else open(opt("--body-file")).read()
    issues.append({"number": len(issues) + 1, "title": opt("--title"), "body": body,
                   "state": "open", "assignee": opt("--assignee"),
                   "labels": [opt("--label")] if opt("--label") else []})
elif args[:2] == ["issue", "edit"]:
    issue = next(i for i in issues if i["number"] == int(args[2]))
    issue["body"] = open(opt("--body-file")).read()
elif args[:2] == ["issue", "close"]:
    next(i for i in issues if i["number"] == int(args[2]))["state"] = "closed"
elif args[:2] == ["run", "list"]:
    out([r for r in state["runs"] if opt("--status") in (None, r["conclusion"])])
else:
    sys.exit(f"unexpected gh call: {args}")
json.dump(state, open(path, "w"))
'''

# `uv run [--options] python ARGS` without uv or a Python download: the tests already run on Python.
FAKE_UV = r'''#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
python = args.index("python")
if args[0] != "run" or not all(a.startswith("--") for a in args[1:python]):
    sys.exit(f"unexpected uv call: {args}")
os.execv(sys.executable, [sys.executable, *args[python + 1:]])
'''


def step_script(workflow, name):
    """Return the dedented `run: |` block of the named step."""
    lines = (WORKFLOWS / workflow).read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {name}")
    run = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
    indent = len(lines[run]) - len(lines[run].lstrip())
    body = []
    for line in lines[run + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        body.append(line)
    return textwrap.dedent("\n".join(body)) + "\n"


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def iso(hours_ago):
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


BASELINE = "b" * 40  # stands in for the DeckThemes commit in .github/upstream-baseline


def write_baseline(workspace, sha=BASELINE):
    (workspace / ".github").mkdir(exist_ok=True)
    (workspace / ".github" / "upstream-baseline").write_text(sha + "\n")


@unittest.skipUnless(shutil.which("jq") and shutil.which("git"), "needs jq and git")
class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "bin").mkdir()
        for name, script in (("gh", FAKE_GH), ("uv", FAKE_UV)):
            (self.tmp / "bin" / name).write_text(script)
            (self.tmp / "bin" / name).chmod(0o755)
        self.state: dict[str, Any] = {"fail": [], "issues": [], "api": {}, "runs": [], "remote": ""}
        self.runners = 0

    def run_step(self, workflow, name, cwd=None, prepare=None, **env):
        """Run a step on a fresh runner, as GitHub does: bash -eo pipefail."""
        self.runners += 1
        runner_temp = self.tmp / f"runner{self.runners}"
        runner_temp.mkdir()
        if prepare:
            prepare(runner_temp)
        (self.tmp / "state.json").write_text(json.dumps(self.state))
        result = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step_script(workflow, name)],
            cwd=cwd or runner_temp, capture_output=True, text=True,
            env={**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}",
                 "FAKE_GH_STATE": str(self.tmp / "state.json"), "RUNNER_TEMP": str(runner_temp),
                 "GITHUB_REPOSITORY": "o/r", "GITHUB_REPOSITORY_OWNER": "o",
                 "GITHUB_SERVER_URL": "https://github.test", "GITHUB_RUN_ID": "1", "GH_TOKEN": "x", **env})
        self.state = json.loads((self.tmp / "state.json").read_text())
        return result, runner_temp


class HistoryPersistenceTest(WorkflowTest):
    """Each clean runner must extend the retained history, not restart from the seed."""

    def setUp(self):
        super().setUp()
        seed = self.tmp / "seed"
        (seed / "webpack").mkdir(parents=True)
        (seed / "webpack-mappings").mkdir()
        (seed / "webpack" / "100.stable.json").write_text("{}")
        (seed / "webpack-mappings" / "seed.json").write_text("{}")
        (seed / "LICENSE").write_text("MIT")
        (seed / "emit_mappings.py").write_text(textwrap.dedent('''
            import json
            from pathlib import Path
            versions = {p.stem.split(".")[0]: ["stable"] for p in Path("webpack").glob("*.json")}
            module = {"name": None, "ids": {v: "1" for v in versions}, "ignore_webpack_keys": [],
                      "classname_mappings": {"Button": {v: "_button" for v in versions}}}
            Path("mappings.json").write_text(json.dumps({"versions": versions, "module_mappings": {"id": module}}))
        '''))
        git("init", "-q", "-b", "mapping-data", cwd=seed)
        git("add", ".", cwd=seed)
        git("-c", "user.name=seed", "-c", "user.email=seed@test", "commit", "-qm", "seed", cwd=seed)
        git("clone", "-q", "--bare", str(seed), str(self.tmp / "remote.git"), cwd=self.tmp)
        self.state["remote"] = f"file://{self.tmp / 'remote.git'}"
        # Stand-in for css_mappings.py: adds this release, then derives outputs from all retained dumps.
        self.workspace = self.tmp / "workspace"
        self.workspace.mkdir()
        (self.workspace / "css_mappings.py").write_text(textwrap.dedent('''
            import json, os, subprocess, sys
            from pathlib import Path
            repo, release = Path(sys.argv[1]), os.environ["RELEASE"]
            dump = repo / "webpack" / f"{release}.stable.json"
            if not dump.exists():
                previous = sorted(p.stem.split(".")[0] for p in (repo / "webpack").glob("*.json"))[-1]
                dump.write_text("{}")
                (repo / "webpack-mappings" / f"{previous}to{release}.json").write_text("{}")
                (repo / "webpack-literals").mkdir(exist_ok=True)
                (repo / "webpack-literals" / f"{release}.stable.json").write_text("[]")
                (repo / "css-fingerprints").mkdir(exist_ok=True)
                (repo / "css-fingerprints" / "stable.json.gz").write_bytes(b"fp-" + release.encode())
            history = sorted(p.stem for p in (repo / "webpack").glob("*.json"))
            for branch in ("stable", "beta"):
                (repo / f"{branch}.json").write_text(json.dumps({"id": history}))
            subprocess.run([sys.executable, "emit_mappings.py"], cwd=repo, check=True)
        '''))

    def publish(self, release):
        result, runner_temp = self.run_step("publish-mappings.yml", "Generate and retain stable and beta mappings",
                                            cwd=self.workspace, RELEASE=release)
        self.assertEqual(result.returncode, 0, result.stderr)
        return runner_temp / "steamui-watch" / "site"

    def remote_files(self):
        return subprocess.run(["git", "ls-tree", "-r", "--name-only", "mapping-data"], cwd=self.tmp / "remote.git",
                              check=True, capture_output=True, text=True).stdout.split()

    def commits(self):
        return subprocess.run(["git", "rev-list", "--count", "mapping-data"], cwd=self.tmp / "remote.git",
                              check=True, capture_output=True, text=True).stdout.strip()

    def test_consecutive_releases_on_clean_runners_keep_history(self):
        self.publish("200")
        site = self.publish("300")
        self.assertEqual(json.loads((site / "stable.json").read_text()), {"id": ["100.stable", "200.stable", "300.stable"]})
        self.assertEqual(json.loads((site / "beta.json").read_text()), {"id": ["100.stable", "200.stable", "300.stable"]})
        self.assertEqual(json.loads((site / "mappings.json").read_text())["versions"],
                         {"100": ["stable"], "200": ["stable"], "300": ["stable"]})
        self.assertEqual((site / "LICENSE.txt").read_text(), "MIT")
        self.assertTrue({"webpack/200.stable.json", "webpack/300.stable.json", "webpack-mappings/100to200.json",
                         "webpack-mappings/200to300.json", "webpack-literals/200.stable.json",
                         "webpack-literals/300.stable.json", "css-fingerprints/stable.json.gz"} <= set(self.remote_files()))

    def test_rerun_without_a_new_release_makes_no_commit(self):
        self.publish("200")
        before = self.commits()
        self.publish("200")
        self.assertEqual(self.commits(), before)


class MappingHistoryPublicationTest(WorkflowTest):
    def test_missing_history_only_retains_valid_published_copy(self):
        previous = json.dumps({"versions": {"100": ["beta"]}, "module_mappings": {"id": {
            "name": "Menu", "ids": {"100": "1"}, "classname_mappings": {"Button": {"100": "_old"}},
            "ignore_webpack_keys": [],
        }}})
        curl = self.tmp / "bin" / "curl"
        curl.write_text('#!/bin/bash\ncp "$PUBLISHED_HISTORY" "${!#}"\n')
        curl.chmod(0o755)

        def prepare(runner):
            site = runner / "steamui-watch" / "site"
            site.mkdir(parents=True)
            (site / "stable.json").write_text('{"id":["fresh-stable"]}')
            (site / "beta.json").write_text('{"id":["fresh-beta"]}')

        for body in (previous, '{"versions":{"100":"beta"}}', "not JSON", None):
            with self.subTest(body=body):
                published = self.tmp / "published-history.json"
                if body is None:
                    published.unlink(missing_ok=True)
                else:
                    published.write_text(body)
                result, runner = self.run_step(
                    "publish-mappings.yml", "Retain published mapping history if missing",
                    cwd=WORKFLOWS.parent.parent, prepare=prepare, PUBLISHED_HISTORY=str(published),
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("::warning::", result.stdout)
                site = runner / "steamui-watch" / "site"
                self.assertEqual(json.loads((site / "stable.json").read_text()), {"id": ["fresh-stable"]})
                self.assertEqual(json.loads((site / "beta.json").read_text()), {"id": ["fresh-beta"]})
                if body == previous:
                    self.assertEqual((site / "mappings.json").read_text(), previous)
                else:
                    self.assertFalse((site / "mappings.json").exists())


class CssClassesPublicationTest(WorkflowTest):
    PREVIOUS_FEED = {
        "schema": 1,
        "revision": 1797451000,
        "versions": {"stable": "1794536281", "beta": "1797451000"},
        "classes": {
            "cuOVbdpY_GameStatsSection": ["DX26wbzR1iU-", "_1mDAVT4sTzFRwJtlKCw2Ws"],
        },
    }

    def _install_fake_curl(self, body, status):
        published = self.tmp / "published-css-classes.json"
        published.write_text(body)
        curl = self.tmp / "bin" / "curl"
        curl.write_text(
            "#!/usr/bin/env python3\n"
            "import os, shutil, sys\n"
            'out = sys.argv[sys.argv.index("--output") + 1]\n'
            'status = os.environ["FEED_STATUS"]\n'
            'if status == "000": print(status, end=""); sys.exit(7)\n'
            'if status != "404": shutil.copyfile(os.environ["PUBLISHED_FEED"], out)\n'
            'print(status, end="")\n'
        )
        curl.chmod(0o755)
        return published

    def _run_generate(self, body, status="200", *, stable_cls="DX26wbzR1iU-", beta_cls="DX26wbzR1iU-"):
        published = self._install_fake_curl(body, status)

        def prepare(runner):
            mappings = runner / "steamui-watch" / "mappings"
            (mappings / "webpack").mkdir(parents=True)
            (mappings / "webpack" / "1797451042.stable.json").write_text("{}")
            (mappings / "webpack" / "1797451042.beta.json").write_text("{}")
            (mappings / "stable.json").write_text(json.dumps({
                "cuOVbdpY_GameStatsSection": ["GameStatsSection", stable_cls],
            }))
            (mappings / "beta.json").write_text(json.dumps({
                "cuOVbdpY_GameStatsSection": ["GameStatsSection", beta_cls],
            }))
            site = runner / "steamui-watch" / "site"
            site.mkdir(parents=True)
            (site / "stable.json").write_text('{"stable":"new"}')
            (site / "beta.json").write_text('{"beta":"new"}')

        result, runner = self.run_step(
            "publish-mappings.yml",
            "Generate and stage Decky CSS classes",
            cwd=WORKFLOWS.parent.parent,
            prepare=prepare,
            FEED_STATUS=status,
            PUBLISHED_FEED=str(published),
        )
        return result, runner / "steamui-watch" / "site"

    def _run_fallback(self, body, status="200"):
        published = self._install_fake_curl(body, status)

        def prepare(runner):
            site = runner / "steamui-watch" / "site"
            site.mkdir(parents=True)
            (site / "stable.json").write_text('{"stable":"new"}')
            (site / "beta.json").write_text('{"beta":"new"}')
            # Unvalidated candidate must be removed on failure.
            (site / "decky-css-classes.json").write_text('{"schema":999,"unvalidated":true}')

        result, runner = self.run_step(
            "publish-mappings.yml",
            "Retain published Decky CSS classes after generation failure",
            cwd=WORKFLOWS.parent.parent,
            prepare=prepare,
            FEED_STATUS=status,
            PUBLISHED_FEED=str(published),
        )
        return result, runner / "steamui-watch" / "site"

    def test_generate_merges_previous_200_feed_and_bootstraps_on_404(self):
        res200, site200 = self._run_generate(json.dumps(self.PREVIOUS_FEED), "200")
        self.assertEqual(res200.returncode, 0, res200.stderr)
        staged = json.loads((site200 / "decky-css-classes.json").read_text())
        self.assertEqual(staged["revision"], self.PREVIOUS_FEED["revision"])
        self.assertEqual(
            staged["classes"]["cuOVbdpY_GameStatsSection"],
            ["DX26wbzR1iU-", "_1mDAVT4sTzFRwJtlKCw2Ws"],
        )

        res404, site404 = self._run_generate("Not Found", "404")
        self.assertEqual(res404.returncode, 0, res404.stderr)
        boot = json.loads((site404 / "decky-css-classes.json").read_text())
        self.assertEqual(boot["classes"]["cuOVbdpY_GameStatsSection"], ["DX26wbzR1iU-"])

    def test_failed_generation_retains_published_feed_and_fresh_css(self):
        result, site = self._run_fallback(json.dumps(self.PREVIOUS_FEED), "200")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads((site / "decky-css-classes.json").read_text()), self.PREVIOUS_FEED)
        self.assertEqual(json.loads((site / "stable.json").read_text()), {"stable": "new"})
        self.assertEqual(json.loads((site / "beta.json").read_text()), {"beta": "new"})

    def test_failed_generation_leaves_feed_out_on_404_and_keeps_fresh_css(self):
        result, site = self._run_fallback("Not Found", "404")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((site / "decky-css-classes.json").exists())
        self.assertEqual(json.loads((site / "stable.json").read_text()), {"stable": "new"})
        self.assertEqual(json.loads((site / "beta.json").read_text()), {"beta": "new"})

    def test_unreadable_or_invalid_published_css_classes_feed_stops_deployment(self):
        for body, status in [
            (json.dumps(self.PREVIOUS_FEED), "503"),
            ("", "000"),
            ('{"schema":1}', "200"),
            ('{"schema":1,"revision":1,"versions":{"stable":"1","beta":"1"},"classes":{"a":["-1bad"]}}', "200"),
        ]:
            with self.subTest(status=status, body=body[:24]):
                result, _ = self._run_fallback(body, status)
                self.assertNotEqual(result.returncode, 0)


@unittest.skipUnless(shutil.which("bun"), "needs Bun for extras manifest validation")
class ExtrasPublicationTest(WorkflowTest):
    PREVIOUS_V2 = {"schema": 2, "revision": 2, "extras": {
        "RadioButton": {"kind": "component", "title": "Radio", "description": "", "find": [[{"text": "previous"}]]}}}
    PREVIOUS_ICONS = {"schema": 1,
                      "stable": {"version": "100", "names": ["Arrow"], "directional": ["Arrow"]},
                      "beta": {"version": "200", "names": ["Spinner"], "directional": []}}

    def run_fallback(self, v2_body, v2_status="200", icons_body=None, icons_status="200"):
        """v2_status "000" is a network failure (curl exit 7)."""
        previous = {"schema": 1, "revision": 2, "components": {
            "RadioButton": {"title": "Radio", "description": "", "find": [[{"text": "previous"}]]}}}
        old = self.tmp / "published.json"
        old.write_text(json.dumps(previous))
        old_v2 = self.tmp / "published-v2.json"
        old_v2.write_text(v2_body)
        icons = self.tmp / "published-icons.json"
        icons.write_text(icons_body if icons_body is not None else json.dumps(self.PREVIOUS_ICONS))
        curl = self.tmp / "bin" / "curl"
        curl.write_text("#!/usr/bin/env python3\nimport os, shutil, sys\n"
                        'out = sys.argv[sys.argv.index("--output") + 1]\n'
                        'if any(a.endswith("decky-icons.json") for a in sys.argv):\n'
                        '    status = os.environ["ICONS_STATUS"]\n'
                        '    if status == "000": print(status, end=""); sys.exit(7)\n'
                        '    if status != "404": shutil.copyfile(os.environ["PUBLISHED_ICONS"], out)\n'
                        '    print(status, end=""); sys.exit(0)\n'
                        'if not any(a.endswith("-v2.json") for a in sys.argv):\n'
                        '    shutil.copyfile(os.environ["PUBLISHED_EXTRAS"], out); sys.exit(0)\n'
                        'status = os.environ["V2_STATUS"]\n'
                        'if status == "000": print(status, end=""); sys.exit(7)\n'
                        'shutil.copyfile(os.environ["PUBLISHED_EXTRAS_V2"], out)\n'
                        'print(status, end="")\n')
        curl.chmod(0o755)

        def prepare(runner):
            site = runner / "steamui-watch" / "site"
            site.mkdir(parents=True)
            (site / "stable.json").write_text('{"stable":"new"}')
            (site / "beta.json").write_text('{"beta":"new"}')
            # Unvalidated candidates must not be served after the probe fails.
            (site / "decky-extras.json").write_text('{"revision":999,"unvalidated":true}')
            (site / "decky-extras-v2.json").write_text('{"revision":999,"unvalidated":true}')
            (site / "decky-icons.json").write_text('{"schema":999,"unvalidated":true}')

        result, runner = self.run_step("publish-mappings.yml", "Retain published extras after validation failure",
                                      cwd=WORKFLOWS.parent.parent, prepare=prepare, V2_STATUS=v2_status,
                                      ICONS_STATUS=icons_status, PUBLISHED_EXTRAS=str(old), PUBLISHED_EXTRAS_V2=str(old_v2),
                                      PUBLISHED_ICONS=str(icons))
        site = runner / "steamui-watch" / "site"
        if result.returncode == 0:
            self.assertEqual(json.loads((site / "decky-extras.json").read_text()), previous)
            self.assertEqual(json.loads((site / "stable.json").read_text()), {"stable": "new"})
            self.assertEqual(json.loads((site / "beta.json").read_text()), {"beta": "new"})
            if icons_status == "200":
                self.assertEqual(json.loads((site / "decky-icons.json").read_text()), self.PREVIOUS_ICONS)
            else:
                self.assertFalse((site / "decky-icons.json").exists())
        return result, site

    def test_failed_extras_check_keeps_both_published_feeds_and_fresh_css(self):
        result, site = self.run_fallback(json.dumps(self.PREVIOUS_V2))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads((site / "decky-extras-v2.json").read_text()), self.PREVIOUS_V2)
        self.assertEqual(json.loads((site / "decky-icons.json").read_text()), self.PREVIOUS_ICONS)

    def test_v2_feed_never_published_is_left_out(self):
        result, site = self.run_fallback("Not Found", "404")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((site / "decky-extras-v2.json").exists())
    def test_icon_feed_never_published_is_left_out(self):
        result, site = self.run_fallback(json.dumps(self.PREVIOUS_V2), icons_status="404")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((site / "decky-icons.json").exists())

    def test_unreadable_or_invalid_published_icon_feed_stops_deployment(self):
        for body, status in [(json.dumps(self.PREVIOUS_ICONS), "503"), ("", "000"), ('{"schema":1}', "200")]:
            with self.subTest(status=status):
                result, _ = self.run_fallback(json.dumps(self.PREVIOUS_V2), icons_body=body, icons_status=status)
                self.assertNotEqual(result.returncode, 0)

    def test_unreadable_or_invalid_published_v2_feed_stops_deployment(self):
        # The step failing skips the Pages upload, so the published pair stays live.
        for body, status in [(json.dumps(self.PREVIOUS_V2), "503"), ("", "000"), ('{"schema":2}', "200")]:
            with self.subTest(status=status):
                result, _ = self.run_fallback(body, status)
                self.assertNotEqual(result.returncode, 0)


@unittest.skipUnless(shutil.which("bun"), "needs Bun for the link updater")
class InstallLinksTest(WorkflowTest):
    STEP = "Update the Decky extras install links"
    LINK = "npm install https://github.com/o/r/releases/download/decky-extras-v{0}/beallio-decky-extras-{0}.tgz\n"

    def setUp(self):
        super().setUp()
        package = self.tmp / "seed" / "packages" / "decky-extras"
        package.mkdir(parents=True)
        shutil.copy(WORKFLOWS.parent.parent / "packages" / "decky-extras" / "install_links.ts", package)
        (package / "package.json").write_text('{"version": "0.10.0"}')
        (package / "README.md").write_text(self.LINK.format("0.7.1") + "Packages before 0.7.1 differ.\n")
        (package / "GUIDE.md").write_text(self.LINK.format("0.6.0"))
        self.workspace = self.tmp / "seed"
        git("init", "-q", "-b", "main", cwd=self.workspace)
        git("add", ".", cwd=self.workspace)
        git("-c", "user.name=seed", "-c", "user.email=seed@test", "commit", "-qm", "seed", cwd=self.workspace)
        self.remote = self.tmp / "remote.git"
        git("clone", "-q", "--bare", str(self.workspace), str(self.remote), cwd=self.tmp)
        self.state["remote"] = f"file://{self.remote}"

    def remote_git(self, *args):
        return subprocess.run(["git", *args], cwd=self.remote, check=True, capture_output=True, text=True).stdout

    def test_links_follow_the_release_once(self):
        for _ in range(2):  # the second run finds current links and commits nothing
            result, _runner = self.run_step("publish-mappings.yml", self.STEP, cwd=self.workspace)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.remote_git("show", "main:packages/decky-extras/README.md"),
                         self.LINK.format("0.10.0") + "Packages before 0.7.1 differ.\n")
        self.assertEqual(self.remote_git("show", "main:packages/decky-extras/GUIDE.md"), self.LINK.format("0.10.0"))
        self.assertEqual(self.remote_git("log", "-1", "--format=%ae", "main").strip(), BOT)
        self.assertEqual(self.remote_git("rev-list", "--count", "main").strip(), "2")

    def test_rerun_of_an_older_version_keeps_newer_links(self):
        stale = self.tmp / "stale"
        (stale / "packages" / "decky-extras").mkdir(parents=True)
        (stale / "packages" / "decky-extras" / "package.json").write_text('{"version": "0.9.0"}')
        for workspace in (self.workspace, stale):
            result, _runner = self.run_step("publish-mappings.yml", self.STEP, cwd=workspace)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.remote_git("show", "main:packages/decky-extras/GUIDE.md"), self.LINK.format("0.10.0"))
        self.assertEqual(self.remote_git("rev-list", "--count", "main").strip(), "2")

    def test_rejected_push_only_warns(self):
        hook = self.remote / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        result, _runner = self.run_step("publish-mappings.yml", self.STEP, cwd=self.workspace)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("::warning::Could not push the install links", result.stdout)
        self.assertEqual(self.remote_git("rev-list", "--count", "main").strip(), "1")


@unittest.skipUnless(shutil.which("bun"), "needs Bun for guide metadata validation")
class GuidePublicationTest(WorkflowTest):
    def _valid_guide_data(self):
        return {
            "schemaVersion": 1,
            "generatedAt": "2026-11-19T00:00:00.000Z",
            "beta": {"branch": "publicbeta", "version": "1795048523", "isVite": True, "chunkCount": 1, "moduleCount": 1},
            "webpackBaseline": {"branch": "stable", "version": "1794536281", "exportCount": 1},
            "stats": {
                "cssModules": 0, "cssClasses": 0, "cssMatched": 0, "cssUnmatched": 0, "plainClasses": 0,
                "exports": 0, "verifiedExports": 0, "inferredExports": 0, "unmatchedExports": 0,
                "webpackMatchedExports": 0, "icons": 0, "chunks": 0,
            },
            "featureAreas": [],
            "cssModules": [],
            "cssClasses": [],
            "plainClasses": [],
            "exports": [],
            "icons": [],
            "chunks": [],
        }

    def test_failed_guide_build_keeps_published_guide_and_fresh_css(self):
        prev_dir = self.tmp / "published-guide"
        prev_dir.mkdir()
        prev_data = self._valid_guide_data()
        (prev_dir / "index.html").write_text("<!DOCTYPE html><title>Published Guide</title>")
        (prev_dir / "data.json").write_text(json.dumps(prev_data))

        curl = self.tmp / "bin" / "curl"
        curl.write_text(
            "#!/usr/bin/env python3\n"
            "import os, pathlib, shutil, sys\n"
            "url = [a for a in sys.argv[1:] if a.startswith('http')][0]\n"
            "out = sys.argv[sys.argv.index('--output') + 1]\n"
            "name = url.rsplit('/', 1)[-1]\n"
            "shutil.copyfile(pathlib.Path(os.environ['PUBLISHED_GUIDE_DIR']) / name, out)\n"
        )
        curl.chmod(0o755)

        def prepare(runner):
            site = runner / "steamui-watch" / "site"
            (site / "guide").mkdir(parents=True)
            (site / "stable.json").write_text('{"stable":"new"}')
            (site / "beta.json").write_text('{"beta":"new"}')
            (site / "decky-extras.json").write_text('{"revision":3}')
            # Partial/corrupt candidate must be replaced with the last valid published guide.
            (site / "guide" / "data.json").write_text('{"schemaVersion":999}')
            (site / "guide" / "index.html").write_text("corrupt")

        result, runner = self.run_step(
            "publish-mappings.yml",
            "Retain published developer guide after generation failure",
            cwd=WORKFLOWS.parent.parent,
            prepare=prepare,
            PUBLISHED_GUIDE_DIR=str(prev_dir),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        site = runner / "steamui-watch" / "site"
        self.assertEqual(json.loads((site / "guide" / "data.json").read_text()), prev_data)
        self.assertIn("Published Guide", (site / "guide" / "index.html").read_text())
        self.assertEqual(json.loads((site / "stable.json").read_text()), {"stable": "new"})
        self.assertEqual(json.loads((site / "beta.json").read_text()), {"beta": "new"})

    def test_failed_guide_build_without_prior_publication_does_not_block_css(self):
        curl = self.tmp / "bin" / "curl"
        curl.write_text("#!/bin/sh\nexit 22\n")
        curl.chmod(0o755)

        def prepare(runner):
            site = runner / "steamui-watch" / "site"
            (site / "guide").mkdir(parents=True)
            (site / "stable.json").write_text('{"stable":"new"}')
            (site / "beta.json").write_text('{"beta":"new"}')
            (site / "guide" / "index.html").write_text("partial")

        result, runner = self.run_step(
            "publish-mappings.yml",
            "Retain published developer guide after generation failure",
            cwd=WORKFLOWS.parent.parent,
            prepare=prepare,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        site = runner / "steamui-watch" / "site"
        self.assertFalse((site / "guide").exists())
        self.assertEqual(json.loads((site / "stable.json").read_text()), {"stable": "new"})
        self.assertEqual(json.loads((site / "beta.json").read_text()), {"beta": "new"})

    def test_guide_workflow_step_is_isolated_and_public_only(self):
        wf = (WORKFLOWS / "publish-mappings.yml").read_text()
        self.assertIn("name: Generate and stage developer guide", wf)
        step_section = wf.split("name: Generate and stage developer guide", 1)[1].split("actions/upload-pages-artifact", 1)[0]
        self.assertIn("continue-on-error: true", step_section)
        code_only = "\n".join(line for line in step_section.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotIn("--with-previews", code_only)


class NewMappingIssueTest(WorkflowTest):
    STEP = "Open an issue for new mappings"

    def setUp(self):
        super().setUp()
        self.baseline_call = f"api repos/o/r/contents/webpack?ref={BASELINE}"
        self.state["api"][self.baseline_call.split()[1]] = [{"name": "100.stable.json"}, {"name": "101.beta.json"}]
        self.versions = ["100.stable", "101.beta", "200.stable", "201.beta"]
        self.dumps = {}
        self.reject_diff_push = False

    def announce(self, deployment="success"):
        def prepare(runner_temp):
            write_baseline(runner_temp)
            shutil.copy(WORKFLOWS.parent.parent / "mapping_changes.py", runner_temp)
            webpack = runner_temp / "steamui-watch" / "mappings" / "webpack"
            webpack.mkdir(parents=True)
            for version in self.versions:
                (webpack / f"{version}.json").write_text(json.dumps(self.dumps.get(version, {})))
            repo = webpack.parent
            git("init", "-q", "-b", "mapping-data", cwd=repo)
            git("add", ".", cwd=repo)
            git("-c", "user.name=seed", "-c", "user.email=seed@test", "commit", "-qm", "seed", cwd=repo)
            remote = runner_temp / "remote.git"
            git("clone", "-q", "--bare", str(repo), str(remote), cwd=runner_temp)
            if self.reject_diff_push:
                hook = remote / "hooks" / "pre-receive"
                hook.write_text("#!/bin/sh\nexit 1\n")
                hook.chmod(0o755)
            git("remote", "add", "origin", str(remote), cwd=repo)
        result, self.last_runner = self.run_step(
            "publish-mappings.yml", self.STEP, prepare=prepare, DEPLOYMENT=deployment)
        return result

    def titles(self):
        return [issue["title"] for issue in self.state["issues"]]

    def test_failed_creation_is_retried_even_after_upstream_adds_the_version(self):
        self.state["fail"] = ["issue create"]
        self.assertNotEqual(self.announce().returncode, 0)
        self.assertEqual(self.titles(), [])
        # Upstream later publishes the same versions; the pinned baseline must ignore that.
        self.state["api"]["repos/DeckThemes/CSSLoader-Mappings/contents/webpack"] = [
            {"name": f"{v}.json"} for v in self.versions]
        self.state["fail"] = []
        result = self.announce()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.titles()), 1)
        self.assertEqual(re.findall(r"\d+\.(?:stable|beta)", self.titles()[0]), ["200.stable", "201.beta"])
        self.assertEqual(self.state["issues"][0]["assignee"], "o")

    def test_closed_issue_still_counts_and_only_later_versions_are_announced(self):
        self.announce()
        self.state["issues"][0]["state"] = "closed"
        self.assertEqual(self.announce().returncode, 0)
        self.assertEqual(len(self.titles()), 1)
        self.versions.append("1200.stable")
        self.announce()
        self.assertEqual(re.findall(r"\d+\.(?:stable|beta)", self.titles()[-1]), ["1200.stable"])

    def test_baseline_lookup_failure_announces_nothing(self):
        self.state["fail"] = [self.baseline_call]
        self.assertNotEqual(self.announce().returncode, 0)
        self.assertEqual(self.titles(), [])

    def test_version_only_notice_does_not_request_theme_checks(self):
        self.dumps = {v: {"1": {"Button": "same"}} for v in self.versions}
        result = self.announce()
        self.assertEqual(result.returncode, 0, result.stderr)
        issue = self.state["issues"][0]
        self.assertIn("version only", issue["title"])
        self.assertNotIn("Check themes", issue["body"])
        self.assertEqual(issue["labels"], ["No change"])

    def test_changed_class_notice_links_a_diff_already_pushed_to_the_data_branch(self):
        self.dumps = {v: {"1": {"Button": "old"}} for v in self.versions}
        self.dumps["200.stable"] = {"1": {"Button": "new"}}
        result = self.announce()
        self.assertEqual(result.returncode, 0, result.stderr)
        issue = self.state["issues"][0]
        self.assertIn("class changes", issue["title"])
        self.assertEqual(issue["labels"], ["Changes"])
        self.assertIn("<code>old</code>", issue["body"])
        self.assertIn("<code>new</code>", issue["body"])
        diff_path = "class-diffs/100.stable-to-200.stable.diff"
        self.assertIn(f"https://github.test/o/r/blob/mapping-data/{diff_path}", issue["body"])
        diff = subprocess.run(
            ["git", "show", f"mapping-data:{diff_path}"], cwd=self.last_runner / "remote.git",
            check=True, capture_output=True, text=True).stdout
        self.assertIn('-    "Button": "old"', diff)
        self.assertIn('+    "Button": "new"', diff)
        issue["state"] = "closed"
        self.assertEqual(self.announce().returncode, 0)
        self.assertEqual(len(self.state["issues"]), 1)

    def test_failed_diff_push_does_not_open_an_issue_with_a_broken_link(self):
        self.dumps["100.stable"] = {"1": {"Button": "old"}}
        self.dumps["200.stable"] = {"1": {"Button": "new"}}
        self.reject_diff_push = True
        result = self.announce()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.state["issues"], [])

    def test_failed_deployment_does_not_claim_the_published_lists_are_updated(self):
        result = self.announce(deployment="failure")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Do not test the published lists", self.state["issues"][0]["body"])

    def test_unknown_comparison_is_not_labeled_as_no_change(self):
        self.versions.remove("101.beta")
        result = self.announce()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.state["issues"][0]["labels"], [])

    def test_known_changes_are_labeled_even_if_another_branch_has_no_baseline(self):
        self.versions.remove("101.beta")
        self.dumps["100.stable"] = {"1": {"Button": "old"}}
        self.dumps["200.stable"] = {"1": {"Button": "new"}}
        result = self.announce()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.state["issues"][0]["labels"], ["Changes"])


class WatchdogTest(WorkflowTest):
    TITLE = "CSS mappings are overdue"

    def setUp(self):
        super().setUp()
        self.state["api"]["repos/o/r/actions/workflows/publish-mappings.yml"] = {"state": "active"}
        self.deploy()

    def deploy(self, *statuses):
        """Pages deployments, oldest first, as (state, hours ago of their latest status)."""
        self.state["api"]["graphql"] = {"data": {"repository": {"deployments": {"nodes": [
            {"latestStatus": {"state": state, "createdAt": iso(hours)}} for state, hours in statuses]}}}}

    def check(self):
        result, _ = self.run_step("watchdog.yml", "Report overdue publishing")
        self.assertEqual(result.returncode, 0, result.stderr)
        return [(issue["title"], issue["state"]) for issue in self.state["issues"]]

    def test_deployed_run_that_failed_later_is_not_overdue(self):
        # The run failed (e.g. in the issue step) after Pages deployed: publication is healthy.
        self.state["runs"] = [{"createdAt": iso(1), "conclusion": "failure"},
                              {"createdAt": iso(40), "conclusion": "success"}]
        self.deploy(("SUCCESS", 40), ("SUCCESS", 1))
        self.assertEqual(self.check(), [])

    def test_rerun_deployment_counts_from_its_own_time(self):
        # A re-run of a 40-hour-old run deploys now; its run createdAt stays old.
        self.state["runs"] = [{"createdAt": iso(40), "conclusion": "success"}]
        self.deploy(("SUCCESS", 40), ("SUCCESS", 0))
        self.assertEqual(self.check(), [])

    def test_stale_deployment_opens_one_issue_and_recovery_closes_it(self):
        # A recent failed deployment must not count as a publication.
        self.deploy(("SUCCESS", 30), ("FAILURE", 1))
        self.assertEqual(self.check(), [(self.TITLE, "open")])
        self.assertIn("`active`", self.state["issues"][0]["body"])
        self.assertEqual(self.check(), [(self.TITLE, "open")])
        self.deploy(("SUCCESS", 30), ("FAILURE", 1), ("SUCCESS", 0))
        self.assertEqual(self.check(), [(self.TITLE, "closed")])
        self.assertEqual(self.check(), [(self.TITLE, "closed")])

    def test_never_published_is_overdue(self):
        self.assertEqual(self.check(), [(self.TITLE, "open")])
        self.assertIn("`never`", self.state["issues"][0]["body"])


class UpstreamWatchTest(WorkflowTest):
    UPSTREAM = "repos/DeckThemes/CSSLoader-Mappings"

    def setUp(self):
        super().setUp()
        self.state["api"]["repos/o/r/contents/webpack?ref=mapping-data"] = [{"name": "300.beta.json"}]
        self.upstream_head(BASELINE)

    def upstream_head(self, sha):
        self.state["api"][f"{self.UPSTREAM}/commits/main"] = {"sha": sha}
        self.state["api"][f"{self.UPSTREAM}/compare/{BASELINE}...{sha}"] = {
            "commits": [{"sha": sha, "commit": {"message": "New versions\n\ndetails",
                                                "committer": {"date": "2026-11-01T00:00:00Z"}}}],
            "files": [{"filename": "webpack/300.beta.json", "status": "modified"},
                      {"filename": "webpack/400.beta.json", "status": "added"},
                      {"filename": "README.md", "status": "modified"}]}

    def watch(self):
        result, _ = self.run_step("upstream-watch.yml", "Adopt or report new upstream commits", prepare=write_baseline)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [(issue["title"], issue["state"]) for issue in self.state["issues"]]

    def test_unchanged_upstream_opens_nothing(self):
        self.assertEqual(self.watch(), [])

    def test_new_upstream_commits_open_one_issue_per_head(self):
        self.upstream_head("c" * 40)
        self.assertEqual(self.watch(), [("DeckThemes mappings changed: ccccccc", "open")])
        body = self.state["issues"][0]["body"]
        self.assertIn(f"compare/{BASELINE}...{'c' * 40}", body)
        self.assertIn("- `ccccccc` New versions (2026-11-01)", body)
        self.assertIn("not merged automatically because it changes files other than dumps and matches: "
                      "`README.md` (modified).", body)
        self.assertIn("- `webpack/300.beta.json` (also in mapping-data)", body)
        self.assertIn("- `webpack/400.beta.json`\n", body)
        self.assertEqual(self.watch(), [("DeckThemes mappings changed: ccccccc", "open")], "no duplicate")
        # Closing means "reviewed, not merged": the same head must not reopen an issue.
        self.state["issues"][0]["state"] = "closed"
        self.assertEqual(self.watch(), [("DeckThemes mappings changed: ccccccc", "closed")])
        self.upstream_head("d" * 40)
        self.assertEqual(self.watch()[-1], ("DeckThemes mappings changed: ddddddd", "open"))

    def test_truncated_file_list_is_reported(self):
        # GitHub stops at 300 files; the hidden rest may change scripts, so even data-only pages need review.
        self.upstream_head("c" * 40)
        self.state["api"][f"{self.UPSTREAM}/compare/{BASELINE}...{'c' * 40}"]["files"] = [
            {"filename": f"webpack/{n}.beta.json", "status": "added"} for n in range(1000, 1300)]
        self.assertEqual(self.watch(), [("DeckThemes mappings changed: ccccccc", "open")])
        self.assertIn("because it changes 300 or more files", self.state["issues"][0]["body"])


class DeckyWatchTest(WorkflowTest):
    STEP = "Open and close issues for Decky finders"

    @staticmethod
    def reports(failed, passed):
        """Write <check>/<name>.md reports and <check>/<name>.ok passes where the checks leave them."""
        def prepare(runner_temp):
            for marks, suffix in ((failed, "md"), (passed, "ok")):
                for check, names in marks.items():
                    folder = runner_temp / "steamui-watch" / "reports" / check
                    folder.mkdir(parents=True, exist_ok=True)
                    for name in names.split():
                        (folder / f"{name}.{suffix}").write_text(f"{check} {name}\n" if suffix == "md" else "")
        return prepare

    def watch(self, failed=None, passed=None):
        result, _ = self.run_step("decky-watch.yml", self.STEP, prepare=self.reports(failed or {}, passed or {}))
        self.assertEqual(result.returncode, 0, result.stderr)
        return [(issue["title"], issue["state"]) for issue in self.state["issues"]]

    def test_one_issue_per_check_and_client_version(self):
        self.assertEqual(self.watch(), [])
        self.assertEqual(self.watch({"static": "beta-200 stable-100", "runtime": "beta-200", "upgrade/4.16.0": "beta-200"}), [
            ("Decky finders missing in beta 200", "open"), ("Decky finders missing in stable 100", "open"),
            ("Decky runtime finders failing in beta 200", "open"),
            ("Decky finders failing with @decky/ui 4.16.0 in beta 200", "open")])
        self.assertEqual(self.state["issues"][2]["body"], "runtime beta-200\n")
        self.state["issues"][0]["state"] = "closed"
        self.assertEqual(self.watch({"static": "beta-200 stable-100 beta-2001", "runtime": "beta-200"})[4:], [
            ("Decky finders missing in beta 2001", "open")],
            "a closed issue is not reopened, and a version that extends another's number is not a duplicate")

    def test_runtime_and_upgrade_evidence_refreshes_open_issues_only(self):
        self.watch({"runtime": "beta-200", "upgrade/4.16.0": "stable-100"})
        self.state["issues"][1]["state"] = "closed"
        self.state["issues"][0]["body"] = "Warning without repair evidence"
        self.state["issues"][1]["body"] = "Reviewed evidence"
        result, _ = self.run_step(
            "decky-watch.yml", self.STEP,
            prepare=self.reports({"runtime": "beta-200", "upgrade/4.16.0": "stable-100"}, {}))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.state["issues"]), 2)
        self.assertEqual(self.state["issues"][0]["body"], "runtime beta-200\n")
        self.assertEqual(self.state["issues"][1]["body"], "Reviewed evidence")
        self.assertEqual([issue["state"] for issue in self.state["issues"]], ["open", "closed"])

    def test_a_pass_closes_reports_of_the_same_check_and_branch_up_to_its_version(self):
        self.watch({"static": "beta-200 stable-100", "runtime": "beta-200 stable-100", "upgrade/4.16.0": "beta-200"})
        self.assertEqual(self.watch(passed={"runtime": "beta-201 stable-99", "upgrade/4.17.0": "beta-200"}), [
            ("Decky finders missing in beta 200", "open"), ("Decky finders missing in stable 100", "open"),
            ("Decky runtime finders failing in beta 200", "closed"), ("Decky runtime finders failing in stable 100", "open"),
            ("Decky finders failing with @decky/ui 4.16.0 in beta 200", "closed")],
            "only the passing check closes; an older version's pass does not; a newer latest closes an older one's report")

    def test_icon_name_issue_is_not_auto_closed(self):
        self.watch({"icons": "stable-200"})
        self.assertEqual(self.watch(passed={"icons": "stable-300"}),
                         [("Steam icon names changed in stable 200", "open")])


class DeckyCopiesTest(WorkflowTest):
    """Report when the decky-loader fork moves past the loader finder copies in this repo."""

    FORK = "repos/beallio/decky-loader"

    def setUp(self):
        super().setUp()
        self.workspace = self.tmp / "workspace"
        self.workspace.mkdir()
        (self.workspace / "decky_watch.py").write_text('LOADER = "decky-loader aaaaaaa"\n')
        self.fork(files=[])

    def fork(self, files):
        self.state["api"][f"{self.FORK}/compare/aaaaaaa...main"] = {"files": files}

    def watch(self):
        result, runner = self.run_step("decky-watch.yml", "Compare the finder copies with the decky-loader fork", cwd=self.workspace)
        self.assertEqual(result.returncode, 0, result.stderr)
        copy = lambda temp: shutil.copytree(runner / "steamui-watch", temp / "steamui-watch")
        result, _ = self.run_step("decky-watch.yml", DeckyWatchTest.STEP, prepare=copy)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [issue["title"] for issue in self.state["issues"]]

    def test_unrelated_changes_open_nothing(self):
        self.fork(files=[
            {"filename": "frontend/src/components/Store.tsx", "patch": "@@ -1 +1 @@\n-const a = 1;\n+const a = 2;"},
            {"filename": "backend-rust/src/main.rs", "patch": "@@ -1 +1 @@\n-findModule(\n+findModule(x"}])
        self.assertEqual(self.watch(), [])

    def test_finder_change_opens_one_issue_that_closes_when_the_copies_match(self):
        toaster = {"filename": "frontend/src/toaster.tsx",
                   "patch": "@@ -1,2 +1,2 @@\n context\n-    window.NotificationStore.Remove(group);\n+    window.NotificationStore.RemoveWhere(id);"}
        self.fork(files=[toaster])
        [title] = self.watch()
        self.assertRegex(title, r"^Decky finder copies out of date \([0-9a-f]{8}\)$")
        body = self.state["issues"][0]["body"]
        self.assertIn("frontend/src/toaster.tsx: +    window.NotificationStore.RemoveWhere(id);", body)
        self.assertIn("frontend/src/toaster.tsx: -    window.NotificationStore.Remove(group);", body)
        self.assertNotIn("context", body)
        self.assertEqual(self.watch(), [title], "the same difference opens no second issue")
        self.fork(files=[])
        self.watch()
        self.assertEqual(self.state["issues"][0]["state"], "closed", "copies that match the fork again close the open report")

    LOCK = textwrap.dedent("""\
        importers:

          .:
            dependencies:
              '@decky/ui':
                specifier: ^5.0.0
                version: 5.0.0
              '@decky/ui-legacy':
                specifier: npm:@decky/ui@4.16.4
                version: '@decky/ui@4.16.4'
              '@decky/ui-v5':
                specifier: npm:@decky/ui@5.0.1
                version: '@decky/ui@5.0.1(typescript@5.9.3)'
        """)

    def get_ui(self, lock):
        self.state["api"][f"{self.FORK}/contents/frontend/pnpm-lock.yaml"] = {"content": base64.b64encode(lock.encode()).decode()}
        # `npm view` answers the latest version; `npm pack` writes a package tarball, as the registry would.
        npm = self.tmp / "bin" / "npm"
        npm.write_text("#!/usr/bin/env python3\nimport io, json, sys, tarfile\nargs = sys.argv[1:]\n"
                       "if args[0] == 'view':\n    print('5.0.2')\n    sys.exit()\n"
                       "version = args[1].split('@')[-1]\n"
                       "dest = args[args.index('--pack-destination') + 1]\n"
                       "data = json.dumps({'version': version}).encode()\n"
                       "with tarfile.open(f'{dest}/decky-ui-{version}.tgz', 'w:gz') as tar:\n"
                       "    info = tarfile.TarInfo('package/package.json'); info.size = len(data); tar.addfile(info, io.BytesIO(data))\n")
        npm.chmod(0o755)
        env = self.tmp / "github_env"
        env.write_text("")
        result, runner = self.run_step("decky-watch.yml", "Get @decky/ui", GITHUB_ENV=str(env))
        return result, runner, env.read_text()

    def test_lock_gives_the_package_for_each_bundle_format(self):
        result, runner, env = self.get_ui(self.LOCK)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(env, "DECKY_UI_WEBPACK=4.16.4\nDECKY_UI_ESM=5.0.1\nDECKY_UI_LATEST=5.0.2\n",
                         "the aliases the fork boots, not the plain @decky/ui it only type-checks against")
        for version in ("4.16.4", "5.0.1", "5.0.2"):
            self.assertTrue((runner / "steamui-watch" / "decky-ui" / version / "package" / "package.json").exists())

    def test_lock_without_both_boot_packages_fails(self):
        old_layout = "importers:\n  .:\n    dependencies:\n      '@decky/ui':\n        specifier: 4.16.4\n        version: 4.16.4\n"
        result, _, _ = self.get_ui(old_layout)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no @decky/ui-legacy or @decky/ui-v5 version", result.stderr)


class FinderSnapshotTest(WorkflowTest):
    """Retain first finder snapshots and prop and icon observations, creating the branch on the first run."""

    def setUp(self):
        super().setUp()
        seed = self.tmp / "seed"
        seed.mkdir()
        (seed / "README.md").write_text("main")
        git("init", "-q", "-b", "main", cwd=seed)
        git("add", ".", cwd=seed)
        git("-c", "user.name=seed", "-c", "user.email=seed@test", "commit", "-qm", "seed", cwd=seed)
        git("clone", "-q", "--bare", str(seed), str(self.tmp / "remote.git"), cwd=self.tmp)
        self.state["remote"] = f"file://{self.tmp / 'remote.git'}"

    def save(self, props=None, icons=None, **snapshots):
        def prepare(runner_temp):
            folder = runner_temp / "steamui-watch" / "snapshots"
            folder.mkdir(parents=True)
            for name, content in snapshots.items():
                (folder / f"{name}.json").write_text(content)
            if props is not None:
                folder = runner_temp / "steamui-watch" / "props"
                folder.mkdir()
                for name, content in props.items():
                    (folder / f"{name}.json").write_text(content)
            if icons is not None:
                folder = runner_temp / "steamui-watch" / "icons"
                folder.mkdir()
                for name, content in icons.items():
                    (folder / f"{name}.json").write_text(content)
        result, runner = self.run_step("decky-watch.yml", "Save finder snapshots",
                                       cwd=WORKFLOWS.parent.parent, prepare=prepare)
        self.assertEqual(result.returncode, 0, result.stderr)
        return runner

    def branch(self, *args):
        return subprocess.run(["git", *args], cwd=self.tmp / "remote.git", check=True, capture_output=True, text=True).stdout

    def props_json(self, version, radio_props):
        manifest = json.loads((WORKFLOWS.parent.parent / "packages" / "decky-extras" / "extras.json").read_text())
        return json.dumps({
            "schema": 1, "branch": "stable", "version": str(version), "revision": 1,
            "components": {
                name: {"at": ["50777:abc"], "props": radio_props if name == "RadioButton" else ["children"], "notes": []}
                for name, extra in manifest["extras"].items() if extra["kind"] == "component"
            },
        })
    def icons_json(self, version, names, directional=()):
        return json.dumps({"schema": 1, "branch": "stable", "version": str(version),
                           "names": sorted(names), "directional": sorted(directional)})

    def open_reports(self, runner):
        def prepare(runner_temp):
            source = runner / "steamui-watch" / "reports"
            target = runner_temp / "steamui-watch" / "reports"
            target.parent.mkdir(parents=True)
            shutil.copytree(source, target)
        result, _ = self.run_step("decky-watch.yml", DeckyWatchTest.STEP, prepare=prepare)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("bun"), "needs Bun for props report integration")
    def test_first_prop_snapshot_is_a_baseline_and_rerun_retains_first_evidence(self):
        first = self.save(props={"stable-100": self.props_json(100, ["children", "checked"])})
        self.assertEqual(self.branch("ls-tree", "-r", "--name-only", "finder-data").split(),
                         ["props/stable-100.json", "props/stable-100.reference.md"])
        self.assertEqual(list((first / "steamui-watch" / "reports" / "props").glob("*.md")),
                         [first / "steamui-watch" / "reports" / "props" / "stable-100.reference.md"])
        first_reference = self.branch("show", "finder-data:props/stable-100.reference.md").strip()
        before = self.branch("rev-list", "--count", "finder-data")

        rerun = self.save(props={"stable-100": self.props_json(100, ["children", "replacement"])})
        self.assertEqual(self.branch("show", "finder-data:props/stable-100.json").strip(),
                         self.props_json(100, ["children", "checked"]))
        self.assertEqual(self.branch("show", "finder-data:props/stable-100.reference.md").strip(), first_reference)
        self.assertIn("`checked`", first_reference)
        self.assertNotIn("`replacement`", first_reference)
        self.assertEqual(self.branch("rev-list", "--count", "finder-data"), before)
        self.assertFalse((rerun / "steamui-watch" / "reports" / "props" / "stable-100.md").exists())

    @unittest.skipUnless(shutil.which("bun"), "needs Bun for props report integration")
    def test_prop_change_opens_one_review_issue_and_is_not_auto_closed(self):
        first = self.save(props={"stable-100": self.props_json(100, ["children", "checked"])})
        self.open_reports(first)
        self.assertEqual(self.state["issues"], [])

        changed = self.save(props={"stable-200": self.props_json(200, ["children", "value"])})
        report = changed / "steamui-watch" / "reports" / "props" / "stable-200.md"
        self.assertTrue(report.exists())
        self.open_reports(changed)
        self.assertEqual([(issue["title"], issue["state"]) for issue in self.state["issues"]],
                         [("Decky extra props changed in stable 200", "open")])
        self.assertIn("finder-data/props/stable-200.reference.md", self.state["issues"][0]["body"])

        rerun = self.save(props={"stable-200": self.props_json(200, ["children", "value", "rerun"])})
        self.assertEqual(self.branch("show", "finder-data:props/stable-200.json").strip(),
                         self.props_json(200, ["children", "value"]))
        self.assertIn("stable 100", (rerun / "steamui-watch" / "reports" / "props" / "stable-200.md").read_text())
        self.open_reports(rerun)
        self.assertEqual(len(self.state["issues"]), 1, "a rerun uses the older baseline and opens no duplicate issue")

        later = self.save(props={"stable-300": self.props_json(300, ["children", "value"])})
        self.open_reports(later)
        self.assertEqual(self.state["issues"][0]["state"], "open")
    @unittest.skipUnless(shutil.which("bun"), "needs Bun for icon report integration")
    def test_first_icon_snapshot_is_a_baseline_and_rerun_commits_nothing(self):
        first = self.save(icons={"stable-100": self.icons_json(100, ["Arrow", "Spinner"], ["Arrow"])})
        self.assertEqual(self.branch("ls-tree", "-r", "--name-only", "finder-data").split(),
                         ["icons/stable-100.json"])
        self.open_reports(first)
        self.assertEqual(self.state["issues"], [])
        before = self.branch("rev-list", "--count", "finder-data")

        rerun = self.save(icons={"stable-100": self.icons_json(100, ["Changed"])})
        self.assertEqual(self.branch("show", "finder-data:icons/stable-100.json"),
                         self.icons_json(100, ["Arrow", "Spinner"], ["Arrow"]))
        self.assertEqual(self.branch("rev-list", "--count", "finder-data"), before)
        self.assertFalse((rerun / "steamui-watch" / "reports" / "icons" / "stable-100.md").exists())

    @unittest.skipUnless(shutil.which("bun"), "needs Bun for icon report integration")
    def test_icon_name_change_opens_one_review_issue_and_stays_open(self):
        first = self.save(icons={"stable-100": self.icons_json(100, ["Arrow", "Spinner"], ["Arrow"])})
        self.open_reports(first)
        self.assertEqual(self.state["issues"], [])

        changed = self.save(icons={"stable-200": self.icons_json(200, ["DoubleCarat", "Spinner"], ["DoubleCarat"])})
        report = changed / "steamui-watch" / "reports" / "icons" / "stable-200.md"
        self.assertTrue(report.exists())
        self.assertIn("Added names: `DoubleCarat`", report.read_text())
        self.open_reports(changed)
        self.assertEqual([(issue["title"], issue["state"]) for issue in self.state["issues"]],
                         [("Steam icon names changed in stable 200", "open")])

        before = self.branch("rev-list", "--count", "finder-data")
        rerun = self.save(icons={"stable-200": self.icons_json(200, ["Arrow", "DoubleCarat", "Spinner"], ["Arrow"])})
        self.assertEqual(self.branch("show", "finder-data:icons/stable-200.json"),
                         self.icons_json(200, ["DoubleCarat", "Spinner"], ["DoubleCarat"]))
        self.assertEqual(self.branch("rev-list", "--count", "finder-data"), before)
        self.open_reports(rerun)
        self.assertEqual(len(self.state["issues"]), 1, "a rerun opens no duplicate issue")

        later = self.save(icons={"stable-300": self.icons_json(300, ["DoubleCarat", "Spinner"], ["DoubleCarat"])})
        self.open_reports(later)
        self.assertEqual(self.state["issues"][0]["state"], "open")

    @unittest.skipUnless(shutil.which("bun"), "needs Bun for props report integration")
    def test_failed_prop_publication_does_not_announce_an_unpublished_reference(self):
        self.save(props={"stable-100": self.props_json(100, ["checked"])})
        hook = self.tmp / "remote.git" / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)

        def prepare(runner_temp):
            props = runner_temp / "steamui-watch" / "props"
            props.mkdir(parents=True)
            (props / "stable-200.json").write_text(self.props_json(200, ["value"]))

        result, runner = self.run_step("decky-watch.yml", "Save finder snapshots",
                                       cwd=WORKFLOWS.parent.parent, prepare=prepare)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((runner / "steamui-watch" / "reports" / "props").exists())
        self.assertEqual(self.branch("ls-tree", "-r", "--name-only", "finder-data").split(),
                         ["props/stable-100.json", "props/stable-100.reference.md"])

    def test_first_snapshot_per_version_is_kept_and_reruns_commit_nothing(self):
        self.save(stable_100="first")
        self.assertEqual(self.branch("ls-tree", "-r", "--name-only", "finder-data").split(), ["snapshots/stable_100.json"],
                         "the new branch holds only snapshots, not main's files")
        self.save(stable_100="second", beta_200="beta")
        self.assertEqual(self.branch("show", "finder-data:snapshots/stable_100.json"), "first")
        self.assertEqual(self.branch("show", "finder-data:snapshots/beta_200.json"), "beta")
        before = self.branch("rev-list", "--count", "finder-data")
        self.save(stable_100="third", beta_200="beta")
        self.assertEqual(self.branch("rev-list", "--count", "finder-data"), before)
        self.assertEqual(self.branch("log", "-1", "--format=%ae", "finder-data").strip(), BOT)

    def test_fetch_baseline_distinguishes_missing_branch_and_retains_snapshots_and_icons(self):
        result, empty = self.run_step("decky-watch.yml", "Fetch finder baseline")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list((empty / "steamui-watch" / "finder-baseline" / "snapshots").iterdir()), [])
        self.assertEqual(list((empty / "steamui-watch" / "finder-baseline" / "icons").iterdir()), [])

        icons = {"stable-100": self.icons_json(100, ["Arrow"])} if shutil.which("bun") else None
        self.save(stable_100='{"client":"1"}', icons=icons)
        result, retained = self.run_step("decky-watch.yml", "Fetch finder baseline")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (retained / "steamui-watch" / "finder-baseline" / "snapshots" / "stable_100.json").read_text(),
            '{"client":"1"}')
        if icons:
            self.assertEqual(
                (retained / "steamui-watch" / "finder-baseline" / "icons" / "stable-100.json").read_text(),
                self.icons_json(100, ["Arrow"]))

    def test_fetch_error_is_not_treated_as_missing_branch(self):
        self.state["remote"] = f"file://{self.tmp / 'not-a-repository.git'}"
        result, runner = self.run_step("decky-watch.yml", "Fetch finder baseline")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list((runner / "steamui-watch" / "finder-baseline" / "snapshots").iterdir()), [])

    def test_failed_run_saves_nothing_and_the_retry_sets_the_baseline(self):
        # runtime_probe.ts writes no snapshot when a finder fails.
        self.save()
        self.assertNotIn("finder-data", self.branch("branch"))
        self.save(stable_100="clean")
        self.assertEqual(self.branch("show", "finder-data:snapshots/stable_100.json"), "clean")



class UpstreamAdoptTest(WorkflowTest):
    """New upstream dumps and matches merge into mapping-data; riskier changes still open an issue."""

    def commit(self, repo, files, message):
        for name, text in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text)
        git("add", ".", cwd=repo)
        git("-c", "user.name=t", "-c", "user.email=t@test", "commit", "-qm", message, cwd=repo)
        return self.rev("HEAD", repo)

    def rev(self, ref, repo):
        return subprocess.run(["git", "rev-parse", ref], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    def setUp(self):
        super().setUp()
        self.upstream = self.tmp / "upstream"
        self.upstream.mkdir()
        git("init", "-q", "-b", "main", cwd=self.upstream)
        self.baseline = self.commit(self.upstream, {"webpack/100.stable.json": "{}", "webpack-mappings/shared.json": "a"}, "seed")
        self.upstream_git = self.tmp / "gh" / "DeckThemes" / "CSSLoader-Mappings.git"
        git("clone", "-q", "--bare", str(self.upstream), str(self.upstream_git), cwd=self.tmp)
        # mapping-data: the upstream snapshot plus a retained release with our reviewed matches.
        data = self.tmp / "data"
        git("clone", "-q", "-b", "main", str(self.upstream), str(data), cwd=self.tmp)
        git("checkout", "-qb", "mapping-data", cwd=data)
        self.commit(data, {"webpack/200.stable.json": "{}", "webpack-mappings/100to200.json": "reviewed"}, "ours")
        self.data_git = self.tmp / "data.git"
        git("clone", "-q", "--bare", str(data), str(self.data_git), cwd=self.tmp)
        self.data_tip = self.rev("mapping-data", self.data_git)
        self.state["remote"] = f"file://{self.data_git}"
        self.state["api"]["repos/o/r/contents/webpack?ref=mapping-data"] = [{"name": "100.stable.json"},
                                                                            {"name": "200.stable.json"}]
        self.state["api"]["repos/DeckThemes/CSSLoader-Mappings/commits/main"] = {"sha": self.baseline}
        main = self.tmp / "main"
        main.mkdir()
        git("init", "-q", "-b", "main", cwd=main)
        # Stand-in for css_mappings.py: checks the merged checkout, fails on request.
        self.commit(main, {".github/upstream-baseline": self.baseline + "\n", "css_mappings.py": textwrap.dedent('''
            import os, sys
            from pathlib import Path
            assert (Path(sys.argv[1]) / "webpack" / "200.stable.json").exists()
            sys.exit(int(os.environ.get("PIPELINE_EXIT", "0")))
        ''')}, "seed")
        self.main_git = self.tmp / "main.git"
        git("clone", "-q", "--bare", str(main), str(self.main_git), cwd=self.tmp)

    def upstream_change(self, files, message="New versions"):
        head = self.commit(self.upstream, files, message)
        git("push", "-q", str(self.upstream_git), "main", cwd=self.upstream)
        status = {"A": "added", "M": "modified", "D": "removed"}
        diff = subprocess.run(["git", "diff", "--name-status", self.baseline, head], cwd=self.upstream,
                              check=True, capture_output=True, text=True).stdout.splitlines()
        self.state["api"]["repos/DeckThemes/CSSLoader-Mappings/commits/main"] = {"sha": head}
        self.state["api"][f"repos/DeckThemes/CSSLoader-Mappings/compare/{self.baseline}...{head}"] = {
            "commits": [{"sha": head, "commit": {"message": message, "committer": {"date": "2026-11-01T00:00:00Z"}}}],
            "files": [{"filename": name, "status": status[code]} for code, name in (line.split("\t") for line in diff)]}
        return head

    def watch(self, **env):
        workspace = self.tmp / f"workspace{self.runners}"
        git("clone", "-q", "--depth", "1", f"file://{self.main_git}", str(workspace), cwd=self.tmp)
        result, _ = self.run_step("upstream-watch.yml", "Adopt or report new upstream commits", cwd=workspace,
                                  GITHUB_SERVER_URL=f"file://{self.tmp / 'gh'}", **env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def remote_baseline(self):
        return subprocess.run(["git", "show", "main:.github/upstream-baseline"], cwd=self.main_git,
                              check=True, capture_output=True, text=True).stdout.strip()

    def show(self, path):
        return subprocess.run(["git", "show", f"mapping-data:{path}"], cwd=self.data_git,
                              check=True, capture_output=True, text=True).stdout

    def assert_reported(self, head, reason):
        self.assertEqual([i["title"] for i in self.state["issues"]], [f"DeckThemes mappings changed: {head[:7]}"])
        self.assertIn(f"not merged automatically because {reason}", self.state["issues"][0]["body"])
        self.assertEqual(self.remote_baseline(), self.baseline)
        self.assertEqual(self.show("webpack-mappings/100to200.json"), "reviewed")
        self.assertEqual(self.rev("mapping-data", self.data_git), self.data_tip)

    def test_newer_dumps_and_match_fixes_merge_without_an_issue(self):
        head = self.upstream_change({"webpack/300.stable.json": "{}", "webpack-mappings/100to300.json": "{}",
                                     "webpack-mappings/shared.json": "fixed"})
        self.watch()
        self.assertEqual(self.state["issues"], [])
        self.assertEqual(self.remote_baseline(), head)
        self.assertEqual(self.show("webpack-mappings/shared.json"), "fixed")
        self.assertEqual(self.show("webpack-mappings/100to200.json"), "reviewed")
        self.assertEqual(self.show("webpack/300.stable.json"), "{}")
        self.watch()
        self.assertEqual(self.state["issues"], [], "an adopted head needs no issue")

    def test_older_upstream_dump_is_reported(self):
        head = self.upstream_change({"webpack/150.stable.json": "{}"})
        self.watch()
        self.assert_reported(head, "`webpack/150.stable.json` is not newer than our `webpack/200.stable.json`.")

    def test_older_dump_is_reported_when_upstream_also_has_ours(self):
        head = self.upstream_change({"webpack/150.stable.json": "{}", "webpack/200.stable.json": "{}"})
        self.watch()
        self.assert_reported(head, "`webpack/150.stable.json` is not newer than our `webpack/200.stable.json`.")

    def test_conflict_is_reported(self):
        head = self.upstream_change({"webpack-mappings/100to200.json": "theirs", "webpack/200.stable.json": "{}"})
        self.watch()
        self.assert_reported(head, "it conflicts with mapping-data in `webpack-mappings/100to200.json`.")

    def test_pipeline_failure_is_reported(self):
        head = self.upstream_change({"webpack/300.stable.json": "{}"})
        self.watch(PIPELINE_EXIT="1")
        self.assert_reported(head, "the mapping pipeline fails on the merged data")


class KeepaliveTest(WorkflowTest):
    def commit_log(self):
        return subprocess.run(["git", "log", "--format=%s", "main"], cwd=self.tmp / "remote.git",
                              check=True, capture_output=True, text=True).stdout.splitlines()

    def last_commit_days_ago(self, days):
        seed = self.tmp / "seed"
        seed.mkdir()
        (seed / "README.md").write_text("x")
        git("init", "-q", "-b", "main", cwd=seed)
        git("add", ".", cwd=seed)
        when = f"{int(datetime.now(timezone.utc).timestamp()) - days * 86400} +0000"
        subprocess.run(["git", "-c", "user.name=seed", "-c", "user.email=seed@test", "commit", "-qm", "seed"],
                       cwd=seed, check=True, env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})
        git("clone", "-q", "--bare", str(seed), str(self.tmp / "remote.git"), cwd=self.tmp)

    def keepalive(self):
        workspace = self.tmp / f"workspace{self.runners}"
        git("clone", "-q", "--depth", "1", f"file://{self.tmp / 'remote.git'}", str(workspace), cwd=self.tmp)
        result, _ = self.run_step("watchdog.yml", "Keep the schedules active", cwd=workspace)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_quiet_repository_gets_one_empty_commit(self):
        self.last_commit_days_ago(50)
        self.keepalive()
        log = self.commit_log()
        self.assertEqual(len(log), 2)
        self.assertTrue(log[0].startswith("chore: keep scheduled workflows active (50 days"), log[0])
        tree = lambda ref: subprocess.run(["git", "rev-parse", f"{ref}^{{tree}}"], cwd=self.tmp / "remote.git",
                                          check=True, capture_output=True, text=True).stdout
        self.assertEqual(tree("main"), tree("main~1"), "the keepalive commit must not change files")
        self.keepalive()
        self.assertEqual(len(self.commit_log()), 2, "a fresh commit needs no second keepalive")

    def test_recent_commit_needs_no_keepalive(self):
        self.last_commit_days_ago(44)
        self.keepalive()
        self.assertEqual(self.commit_log(), ["seed"])


if __name__ == "__main__":
    unittest.main()

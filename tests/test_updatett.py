"""Exercise the updater using isolated fake executables, never installed tools."""

import json
import os
import pty
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "updatett"
TOOLS = {
    "uv": "uv",
    "ruff": "Ruff",
    "ty": "ty",
    "claude": "Claude CLI",
    "codex": "OpenAI Codex",
    "nvm": "nvm",
    "node": "Node.js (LTS)",
    "npm": "npm",
    "wrangler": "Wrangler",
    "op": "1Password CLI",
}
MOCK = r"""
import json, os, subprocess, sys, time
from pathlib import Path
name = Path(sys.argv[0]).name
root = Path(os.environ['TEST_ROOT'])
args = sys.argv[1:]
target = args[2] if name == 'uv' and args[:2] == ['tool', 'upgrade'] else name
if name == 'npm':
    target = 'npm' if 'npm@latest' in args else 'wrangler'
if args == ['--version']:
    if name == os.environ.get('TEST_HOLD_VERSION'):
        while not (root / 'release').exists():
            time.sleep(0.01)
    if name == 'wrangler' and os.environ.get('WRANGLER_WRITE_LOGS') != '0':
        sys.exit(23)
    if name == os.environ.get('TEST_UNKNOWN'):
        print('unrecognized version')
    elif name == 'op':
        print(os.environ.get('TEST_NEXT_OP_VERSION', '2.40.0') if globals().get('installed') else os.environ.get('TEST_OP_VERSION', '2.39.0'))
    elif name == 'node':
        print(Path(sys.argv[0]).parent.parent.name)
    elif name == 'nvm':
        state = root / 'version-nvm'
        print(state.read_text() if state.exists() else '0.40.3')
    else:
        state = root / ('version-' + name)
        print(state.read_text() if state.exists() else '1.0.0')
    sys.exit(0)
with (root / 'calls').open('a') as f:
    f.write(json.dumps([name] + args) + '\n')
if name == 'pgrep':
    if len(args) >= 4 and args[:1] == ['-u']:
        if args[-2:] == ['-x', 'op'] and os.environ.get('TEST_OP_IN_USE') == '1':
            print('999999')
            sys.exit(0)
        if args[-2] == '-f' and '/versions/node/' in args[-1] and os.environ.get('TEST_NODE_IN_USE') == '1':
            print('999999')
            sys.exit(0)
        sys.exit(1)
    os.execv('/usr/bin/pgrep', ['/usr/bin/pgrep'] + args)
if name == 'git':
    if os.environ.get('TEST_NVM_UPDATE_FAIL') == '1':
        sys.exit(18)
    if 'status' in args:
        print(os.environ.get('TEST_GIT_STATUS', ''))
    if 'tag' in args:
        print('v0.41.0-beta.1\nv0.40.8\nv0.40.3')
    if 'checkout' in args:
        (root / 'version-nvm').write_text(args[-1].removeprefix('v'))
    sys.exit(0)
if name == 'nvm':
    import shutil
    nvm = root / 'nvm'
    alias = nvm / 'alias/default'
    if args[:1] == ['version']:
        print(alias.read_text().strip() if args[1] == 'default' else args[1])
    elif args[:1] == ['version-remote']:
        if os.environ.get('TEST_BLOCK'):
            (root / 'lts-checked').write_text('true')
        print(os.environ.get('TEST_NEXT_NODE', 'v24.21.0'))
    elif args[:1] == ['install']:
        dest = nvm / 'versions/node' / args[3] / 'bin'
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / 'bin/node', dest / 'node')
    elif args[:1] == ['reinstall-packages']:
        if os.environ.get('TEST_MIGRATION_FAIL') != '1':
            dest = nvm / 'versions/node' / os.environ['TEST_ACTIVE_NODE']
            shutil.copy2(root / 'bin/wrangler', dest / 'bin/wrangler')
            package = dest / 'lib/node_modules/wrangler'
            package.mkdir(parents=True, exist_ok=True)
            (package / 'package.json').write_text('{}')
    elif args[:2] == ['alias', 'default']:
        alias.write_text(args[2] + '\n')
    elif args[:1] == ['uninstall']:
        shutil.rmtree(nvm / 'versions/node' / args[1])
    elif args[:1] == ['install-latest-npm']:
        sys.exit(subprocess.run([str(root / 'bin/npm'), 'install', '-g', 'npm@latest'], check=False).returncode)
    elif args[:2] == ['cache', 'clear']:
        shutil.rmtree(nvm / '.cache', ignore_errors=True)
    sys.exit(0)
if name == 'pkgutil':
    if os.environ.get('TEST_BAD_PACKAGE') == '1':
        sys.exit(19)
    if args[0] == '--expand-full':
        candidate = Path(args[2]) / 'op.pkg/Payload/op'
        candidate.parent.mkdir(parents=True)
        candidate.write_text((root / 'bin/op').read_text().replace('name = Path', 'installed = True\nname = Path', 1))
        candidate.chmod(0o755)
    sys.exit(0)
if name == 'codesign':
    if os.environ.get('TEST_BAD_SIGNATURE') == '1':
        sys.exit(20)
    if args[-1] == str(root / 'bin/op'):
        if os.environ.get('TEST_FAIL_INSTALLED_VERIFY') == '1':
            sys.exit(21)
        if os.environ.get('TEST_BLOCK_INSTALLED_VERIFY') == '1':
            child = subprocess.Popen(['/bin/sleep', '30'])
            (root / 'worker').write_text(json.dumps([os.getpid(), child.pid]))
            time.sleep(30)
    sys.exit(0)
if target in os.environ.get('TEST_BLOCK', '').split(','):
    child = subprocess.Popen(['/bin/sleep', '30'])
    (root / ('worker-' + target)).write_text(json.dumps([os.getpid(), child.pid]))
    time.sleep(30)
if target == os.environ.get('TEST_FAIL'):
    print('simulated failure', file=sys.stderr)
    sys.exit(17)
if name == 'op':
    if os.environ.get('TEST_OP_DOWNLOAD') == '1':
        dest = Path(args[args.index('--directory') + 1])
        (dest / 'op.pkg').write_text('fake package')
elif os.environ.get('TEST_UNCHANGED') != '1':
    (root / ('version-' + target)).write_text('1.1.0')
"""

NVM = r"""
nvm() {
    if [[ "$1" == use ]]; then
        [[ "${TEST_NVM_USE_FAIL:-0}" != 1 ]] || return 3
        local selected
        selected=$("$TEST_ROOT/bin/nvm" version "$2") || return 1
        export PATH="$NVM_DIR/versions/node/$selected/bin:$TEST_ROOT/bin:/usr/bin:/bin"
        export TEST_ACTIVE_NODE="$selected"
    elif [[ "$1" == install ]]; then
        "$TEST_ROOT/bin/nvm" "$@" || return 1
        nvm use "$4"
    else
        "$TEST_ROOT/bin/nvm" "$@"
    fi
}
"""


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="updatett-test-")
        self.root = Path(self.directory.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in (*TOOLS, "pkgutil", "codesign", "pgrep", "git"):
            executable = self.bin / name
            executable.write_text("#!" + sys.executable + "\n" + MOCK)
            executable.chmod(0o755)
        nvm = self.root / "nvm"
        (nvm / "alias").mkdir(parents=True)
        (nvm / "alias/default").write_text("v24.21.0\n")
        (nvm / "nvm.sh").write_text(NVM)
        node = nvm / "versions/node/v24.21.0"
        (node / "bin").mkdir(parents=True)
        for name in ("node", "wrangler"):
            shutil.copy2(self.bin / name, node / "bin" / name)
        (node / "lib/node_modules/wrangler").mkdir(parents=True)
        (node / "lib/node_modules/wrangler/package.json").write_text("{}")
        (nvm / ".cache").mkdir()
        (nvm / ".cache/installer.tar.xz").write_text("fake cached installer")
        self.env = dict(
            os.environ,
            HOME=str(self.root),
            PATH=str(self.bin) + ":/usr/bin:/bin",
            TMPDIR=str(self.root),
            NVM_DIR=str(self.root / "nvm"),
            TEST_ROOT=str(self.root),
        )
        self.process = None

    def tearDown(self):
        if self.process:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            self.process.wait()
        self.directory.cleanup()

    def run_updater(self, expected=0, **settings):
        result = subprocess.run(
            [str(SOURCE)],
            check=False,
            env=dict(self.env, **settings),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def calls(self):
        return [
            json.loads(line) for line in (self.root / "calls").read_text().splitlines()
        ]

    def start(self, stdout=subprocess.DEVNULL, **settings):
        self.process = subprocess.Popen(
            [str(SOURCE)],
            env=dict(self.env, **settings),
            stdout=stdout,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return self.process

    def wait_for(self, name):
        marker = self.root / name
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if marker.exists() and (content := marker.read_text()):
                return content
            time.sleep(0.02)
        self.fail(f"Timed out waiting for {name}")

    def test_updates_and_no_logs_or_duplicate_rows(self):
        result = self.run_updater()
        self.assertEqual(result.stdout.count("OpenAI Codex"), 1)
        self.assertNotIn("\x1b", result.stdout)
        self.assertIn("1.0.0 → 1.1.0", result.stdout)
        rows = [
            line.split("  ")[0] for line in result.stdout.splitlines() if "✓" in line
        ]
        self.assertEqual(rows, list(TOOLS.values()))
        calls = self.calls()
        self.assertIn(["codex", "update"], calls)
        self.assertIn(["uv", "tool", "upgrade", "ruff"], calls)
        npm = next(call for call in calls if "wrangler@latest" in call)
        self.assertIn("--logs-max=0", npm)
        self.assertIn("--allow-scripts=esbuild,workerd,fsevents", npm)
        self.assertIn("--strict-allow-scripts", npm)
        self.assertFalse(list(self.root.glob("*.log")))
        self.assertFalse(list(self.root.glob("updatett-op.*")))
        self.assertFalse((self.root / "nvm/.cache").exists())

    def test_failure_continues_and_returns_nonzero(self):
        result = self.run_updater(expected=1, TEST_FAIL="ruff")
        self.assertIn("exit 17", result.stdout)
        self.assertIn(["codex", "update"], self.calls())

    def test_missing_and_unreadable_versions_fail(self):
        (self.bin / "ruff").unlink()
        result = self.run_updater(expected=1, TEST_UNKNOWN="ty")
        self.assertIn("missing (ruff)", result.stdout)
        self.assertIn("version check failed", result.stdout)

    def test_unchanged_is_not_claimed_latest(self):
        result = self.run_updater(TEST_UNCHANGED="1")
        self.assertIn("(unchanged)", result.stdout)
        self.assertNotIn("already latest", result.stdout)

    def test_beta_download_is_verified_installed_and_removed(self):
        result = self.run_updater(
            TEST_OP_VERSION="2.42.0-beta.01",
            TEST_NEXT_OP_VERSION="2.42.0-beta.02",
            TEST_OP_DOWNLOAD="1",
        )
        self.assertIn("2.42.0-beta.01 → 2.42.0-beta.02", result.stdout)
        op = next(call for call in self.calls() if call[0] == "op")
        self.assertEqual(op[1:4], ["update", "--channel", "beta"])
        verification = [call for call in self.calls() if call[0] == "codesign"]
        self.assertEqual(len(verification), 2)
        self.assertTrue(all("2BUA8C4S2C" in call[3] for call in verification))
        self.assertFalse(list(self.root.glob("updatett-op.*")))

    def test_rejected_packages_and_busy_binary_are_not_installed(self):
        original = (self.bin / "op").read_bytes()
        for setting in ["TEST_BAD_PACKAGE", "TEST_BAD_SIGNATURE", "TEST_OP_IN_USE"]:
            with self.subTest(setting=setting):
                self.run_updater(expected=1, **{setting: "1", "TEST_OP_DOWNLOAD": "1"})
                self.assertEqual((self.bin / "op").read_bytes(), original)
                self.assertFalse(list(self.root.glob("updatett-op.*")))

    def test_failed_installed_verification_restores_previous_binary(self):
        original = (self.bin / "op").read_bytes()
        self.run_updater(
            expected=1, TEST_OP_DOWNLOAD="1", TEST_FAIL_INSTALLED_VERIFY="1"
        )
        self.assertEqual((self.bin / "op").read_bytes(), original)
        self.assertFalse(list(self.root.glob("updatett-op.*")))

    def test_cancelled_install_restores_previous_binary_and_cleans_download(self):
        original = (self.bin / "op").read_bytes()
        process = self.start(TEST_OP_DOWNLOAD="1", TEST_BLOCK_INSTALLED_VERIFY="1")
        self.wait_for("worker")
        self.assertNotEqual((self.bin / "op").read_bytes(), original)
        process.terminate()
        self.assertEqual(process.wait(timeout=5), 143)
        self.assertEqual((self.bin / "op").read_bytes(), original)
        self.assertFalse(list(self.root.glob("updatett-op.*")))

    def test_default_nvm_failure_does_not_use_inherited_npm(self):
        result = self.run_updater(expected=1, TEST_NVM_USE_FAIL="1")
        self.assertIn("default Node unavailable", result.stdout)
        self.assertFalse(any(call[0] == "npm" for call in self.calls()))

    def test_tracked_nvm_edits_block_checkout(self):
        for git_status in (" M nvm.sh", "M  nvm.sh"):
            with self.subTest(git_status=git_status):
                self.run_updater(expected=1, TEST_GIT_STATUS=git_status)
                self.assertFalse(
                    any("checkout" in call or "fetch" in call for call in self.calls())
                )

    def test_node_migration_validates_switches_and_removes_old_default(self):
        result = self.run_updater(TEST_NEXT_NODE="v24.22.0")
        self.assertIn("24.21.0 → 24.22.0", result.stdout)
        self.assertIn("0.40.3 → 0.40.8", result.stdout)
        nvm = self.root / "nvm"
        self.assertEqual((nvm / "alias/default").read_text().strip(), "v24.22.0")
        self.assertFalse((nvm / "versions/node/v24.21.0").exists())
        self.assertTrue((nvm / "versions/node/v24.22.0/bin/wrangler").exists())
        self.assertIn(["nvm", "reinstall-packages", "v24.21.0"], self.calls())
        self.assertIn(["nvm", "install-latest-npm"], self.calls())

    def test_failed_migration_preserves_default_and_retries_existing_target(self):
        self.run_updater(expected=1, TEST_NEXT_NODE="v24.22.0", TEST_MIGRATION_FAIL="1")
        nvm = self.root / "nvm"
        self.assertEqual((nvm / "alias/default").read_text().strip(), "v24.21.0")
        self.assertTrue((nvm / "versions/node/v24.21.0/bin/node").exists())
        self.assertFalse(any(call[0] == "npm" for call in self.calls()))
        self.run_updater(TEST_NEXT_NODE="v24.22.0")
        self.assertFalse((nvm / "versions/node/v24.21.0").exists())

    def test_running_node_defers_migration_and_preserves_other_versions(self):
        nvm = self.root / "nvm"
        other = nvm / "versions/node/v22.23.3"
        other.mkdir()
        result = self.run_updater(
            expected=1, TEST_NEXT_NODE="v24.22.0", TEST_NODE_IN_USE="1"
        )
        self.assertIn("Node environment in use", result.stdout)
        self.assertTrue((nvm / "versions/node/v24.21.0/bin/node").exists())
        self.assertFalse((nvm / "versions/node/v24.22.0").exists())
        self.run_updater(TEST_NEXT_NODE="v24.22.0")
        self.assertTrue(other.exists())

    def test_npm_failure_is_reported_and_other_tools_continue(self):
        result = self.run_updater(expected=1, TEST_FAIL="npm")
        self.assertIn("exit 17", result.stdout)
        self.assertTrue(any(call[0] == "op" for call in self.calls()))

    def test_lock_excludes_concurrent_run_and_recovers_after_crash(self):
        process = self.start(TEST_BLOCK="uv")
        self.wait_for("worker-uv")
        result = self.run_updater(expected=1)
        self.assertIn("Another updatett", result.stderr)
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        self.run_updater()

    def test_signals_cancel_worker_and_descendant(self):
        for sig in [signal.SIGTERM, signal.SIGINT]:
            with self.subTest(signal=sig):
                workers = ("worker-uv", "worker-claude")
                for worker in workers:
                    (self.root / worker).unlink(missing_ok=True)
                (self.root / "lts-checked").unlink(missing_ok=True)
                process = self.start(TEST_BLOCK="uv,claude", TEST_NEXT_NODE="v24.22.0")
                pids = [
                    pid
                    for worker in workers
                    for pid in json.loads(self.wait_for(worker))
                ]
                self.wait_for("lts-checked")
                self.assertFalse(
                    any(call[:2] == ["nvm", "install"] for call in self.calls())
                )
                process.send_signal(sig)
                self.assertEqual(process.wait(timeout=5), 128 + sig)
                self.assertEqual(
                    (self.root / "nvm/alias/default").read_text().strip(), "v24.21.0"
                )
                for pid in pids:
                    status = subprocess.run(
                        ["/bin/ps", "-o", "stat=", "-p", str(pid)],
                        check=False,
                        capture_output=True,
                        text=True,
                    ).stdout.strip()
                    self.assertTrue(not status or status.startswith("Z"), (pid, status))
                self.run_updater()

    def test_terminal_animates_while_version_probe_is_blocked(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        process = self.start(stdout=slave, TEST_HOLD_VERSION="uv", NO_COLOR="1")
        output = b""
        deadline = time.monotonic() + 5
        while "⠹".encode() not in output:
            self.assertTrue(
                select.select([master], [], [], max(0, deadline - time.monotonic()))[0]
            )
            output += os.read(master, 8192)
        self.assertIn(b"uv", output)
        self.assertIsNone(process.poll())
        (self.root / "release").touch()
        self.assertEqual(process.wait(timeout=5), 0)
        while select.select([master], [], [], 0)[0]:
            output += os.read(master, 8192)
        self.assertEqual(output.count("✓".encode()), 10)
        self.assertNotIn(b"\x1b[32m", output)


if __name__ == "__main__":
    unittest.main(verbosity=2)

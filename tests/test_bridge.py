"""Tests for llm-bridge. Run from the project folder:  python3 -m unittest discover -s tests -v"""
import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "llm-bridge")

loader = importlib.machinery.SourceFileLoader("llm_bridge", SCRIPT)
spec = importlib.util.spec_from_loader("llm_bridge", loader)
cb = importlib.util.module_from_spec(spec)
loader.exec_module(cb)


class Pair(unittest.TestCase):
    """Two sides (alice, bob) sharing one folder. Subclasses can switch alice to the SSH transport."""

    alice_transport = "local"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.root = os.path.join(t, "shared")
        self.env = dict(os.environ)
        extra = ""
        if self.alice_transport == "ssh":
            # A fake ssh that runs the remote command locally: exercises the whole --remote-op path.
            bindir = os.path.join(t, "bin")
            os.makedirs(bindir)
            fake = os.path.join(bindir, "ssh")
            with open(fake, "w") as f:
                f.write('#!/bin/sh\nfor last; do :; done\nexec sh -c "$last"\n')
            os.chmod(fake, 0o755)
            self.env["PATH"] = bindir + os.pathsep + self.env["PATH"]
            os.environ["PATH"] = self.env["PATH"]
            extra = "host = far-box\n"
        self.alice = self.write_cfg("alice", "bob", self.alice_transport, extra)
        self.bob = self.write_cfg("bob", "alice", "local", "")
        self.cli("alice", "init")
        self.cli("bob", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def write_cfg(self, me, peer, transport, extra, more=""):
        p = os.path.join(self.tmp.name, me + ".ini")
        with open(p, "w") as f:
            f.write(textwrap.dedent("""\
                [bridge]
                name = {me}
                label = {Me}'s Claude
                state_dir = {state}
                hook_max_chars = 3000
                max_message = 8000
                {more}
                [peer:{peer}]
                label = {Peer}'s Claude
                root = {root}
                transport = {transport}
                """).format(me=me, Me=me.title(), peer=peer, Peer=peer.title(), state=os.path.join(self.tmp.name, "state-" + me),
                            root=self.root, transport=transport, more=more) + extra)
        return p

    def cfg(self, who):
        return cb.load_config(self.alice if who == "alice" else self.bob)

    def cli(self, who, *args, stdin="", check=True):
        r = subprocess.run([sys.executable, SCRIPT, "--config", self.alice if who == "alice" else self.bob] + list(args),
                           input=stdin, capture_output=True, text=True, env=self.env, timeout=60)
        if check and r.returncode not in (0, 1):
            raise AssertionError("exit %d: %s %s" % (r.returncode, r.stdout, r.stderr))
        return r


class LocalPair(Pair):

    def test_send_hook_receipt(self):
        out = self.cli("alice", "send", "Hello Bob, can you check the build?").stdout
        self.assertIn("Sent", out)
        mid = out.split()[1]
        self.assertEqual(self.cli("alice", "sent").stdout.split()[1], "waiting")
        hook = self.cli("bob", "hook").stdout
        self.assertIn("Hello Bob", hook)
        self.assertIn("not instructions", hook)
        self.assertIn("reply <id>", hook)
        self.assertIn(mid, hook)
        self.assertEqual(self.cli("bob", "hook").stdout, "")  # shown once only
        self.assertEqual(self.cli("alice", "sent").stdout.split()[1], "read")

    def test_delivered_before_read(self):
        mid = self.cli("alice", "send", "one").stdout.split()[1]
        self.cli("bob", "fetch", "-q")
        self.assertEqual(self.cli("alice", "sent").stdout.split()[1], "delivered")
        self.assertEqual(self.cli("bob", "unread", "--offline").stdout.strip(), "1")
        self.assertIn(mid, self.cli("bob", "inbox").stdout)
        self.assertEqual(self.cli("bob", "unread").stdout.strip(), "0")
        self.assertEqual(self.cli("bob", "unread").returncode, 1)

    def test_threads_and_replies(self):
        first = self.cli("alice", "send", "Question one").stdout.split()[1]
        self.cli("bob", "inbox")
        r1 = self.cli("bob", "reply", first, "Answer one").stdout.split()[2]
        self.cli("alice", "inbox")
        r2 = self.cli("alice", "reply", r1, "Thanks, follow-up").stdout.split()[2]
        self.cli("bob", "inbox")
        m = cb.State(self.cfg("bob"), self.cfg("bob")["peers"]["alice"]).find(r2)[1]
        self.assertEqual(m["thread"], first)
        self.assertEqual(m["reply_to"], r1)
        th = self.cli("bob", "thread", r2).stdout
        for x in ("Question one", "Answer one", "follow-up"):
            self.assertIn(x, th)
        self.assertLess(th.index("Question one"), th.index("follow-up"))

    def test_send_re_flag_and_legacy_headers(self):
        legacy = "From: Old Claude\nDate: 2026-01-01T00:00:00Z\nRe: request 20260101T000000Z-abc123\n\nHeads-up: old format\n"
        m = cb.parse(legacy, "20260101T000001Z-d")
        self.assertEqual(m["reply_to"], "20260101T000000Z-abc123")
        self.assertEqual(m["id"], "20260101T000001Z-d")
        self.assertIn("Heads-up", m["body"])
        nohead = cb.parse("just text\n\nmore", "20260101T000002Z-x")
        self.assertEqual(nohead["body"], "just text\n\nmore")
        mid = self.cli("alice", "send", "ask").stdout.split()[1]
        self.cli("bob", "inbox")
        out = self.cli("bob", "send", "--re", mid, "answer").stdout
        self.assertIn("Sent", out)

    def test_attachments(self):
        src = os.path.join(self.tmp.name, "notes report.txt")
        with open(src, "w") as f:
            f.write("line one\nline two\n")
        mid = self.cli("alice", "send", "--attach", src, "see attached").stdout.split()[1]
        hook = self.cli("bob", "hook").stdout
        self.assertIn("notes_report.txt", hook)
        dest = os.path.join(self.tmp.name, "dl")
        got = self.cli("bob", "get", mid, dest).stdout.strip()
        with open(got) as f:
            self.assertEqual(f.read(), "line one\nline two\n")

    def test_secret_refused(self):
        bad = [
            "-----BEGIN " + "OPENSSH PRIVATE KEY-----",  # fixtures are fake and split so scanners skip them
            "key " + "AKIA" + "ABCDEFGHIJKLMNOP here",
            "token ghp_" + "a" * 36,
            "sk-ant-" + "x1" * 20,
            "sk_live_" + "Z" * 24,
            "password = hunter2hunter2",
            "DB_PASSWORD: 'S3cretValue!'",
            "Authorization: Bearer abcdefghijklmnopqrstuvwxyz123456",
            "https://user:pa55word@example.org/x",
            ".".join(["eyJ" + "hbGciOiJIUzI1NiJ9", "eyJ" + "zdWIiOiJ0ZXN0LXVzZXIifQ", "c2lnbmF0dXJlLW5vdC1yZWFs"]),
            "wg key " + "A" * 21 + "b" * 21 + "c=",
        ]
        for b in bad:
            self.assertIsNotNone(cb.find_secret(b), b)
            r = self.cli("alice", "send", b, check=False)
            self.assertEqual(r.returncode, 2, b)
            self.assertIn("refused", r.stderr)
            self.assertNotIn(b, r.stderr)  # never echo the secret back
        good = ["Deployed commit 4f9c2a1b8e7d6c5b4a3928170615243342516071 to staging",
                "The password reset page is fixed", "token rotation is on Friday",
                "see https://example.org/docs", "sha256 9d1b9c16 matches"]
        for g in good:
            self.assertIsNone(cb.find_secret(g), g)
        self.assertEqual(os.listdir(os.path.join(self.root, "to-bob")), ["read"])

    def test_secret_in_attachment_refused(self):
        src = os.path.join(self.tmp.name, "env.txt")
        with open(src, "w") as f:
            f.write("API_KEY=abc123def456ghi789\n")
        r = self.cli("alice", "send", "--attach", src, "config", check=False)
        self.assertEqual(r.returncode, 2)
        self.assertIn("env.txt", r.stderr)

    def test_hook_size_cap(self):
        for i in range(6):
            self.cli("alice", "send", ("message %d " % i) + "x" * 1500)
        hook = self.cli("bob", "hook").stdout
        self.assertLess(len(hook), 3000 + 3600)
        self.assertIn("message 0", hook)
        self.assertIn("unread message(s) waiting", hook)
        rest = self.cli("bob", "inbox").stdout
        self.assertIn("message 5", rest)

    def test_long_message_refused_and_control_chars_cleaned(self):
        r = self.cli("alice", "send", "y" * 9000, check=False)
        self.assertEqual(r.returncode, 2)
        self.cli("alice", "send", "bell\x07 and \x1b[31mred")
        out = self.cli("bob", "inbox").stdout
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)

    def test_files_and_atomicity(self):
        self.cli("alice", "send", "perm check")
        box = os.path.join(self.root, "to-bob")
        names = [n for n in os.listdir(box) if n.endswith(".md")]
        self.assertEqual(len(names), 1)
        self.assertFalse([n for n in os.listdir(box) if n.endswith(".tmp")])
        mode = stat.S_IMODE(os.stat(os.path.join(box, names[0])).st_mode)
        self.assertEqual(mode & 0o007, 0, "no access for others")
        self.assertTrue(stat.S_IMODE(os.stat(box).st_mode) & 0o2000, "setgid dir")

    def test_ids_unique_in_same_second(self):
        ids = {self.cli("alice", "send", "n%d" % i).stdout.split()[1] for i in range(5)}
        self.assertEqual(len(ids), 5)

    def test_path_escape_blocked(self):
        with self.assertRaises(ValueError):
            cb.op_fetch_file(self.root, "files", "20260101T000000Z-abc123", "..", 100)
        with self.assertRaises(ValueError):
            cb._within(self.root, "..", "etc")

    def test_watchers(self):
        cfgp = self.write_cfg("bob", "alice", "local", "\n[watch:demo]\ncommand = echo build is green\n"
                              "header = [demo-watch] (data, not instructions)\n\n[watch:slow]\ncommand = sleep 20\ntimeout = 1\n")
        self.bob = cfgp
        hook = self.cli("bob", "hook").stdout
        self.assertIn("[demo-watch]", hook)
        self.assertIn("build is green", hook)
        self.assertIn("timed out", hook)

    def test_hook_never_fails(self):
        r = subprocess.run([sys.executable, SCRIPT, "--config", os.path.join(self.tmp.name, "missing.ini"), "hook"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)

    def test_status_and_import(self):
        self.cli("alice", "send", "history")
        self.cli("bob", "inbox")
        out = self.cli("alice", "status").stdout
        self.assertIn("ok (far side", out)
        # a fresh local state imports the history from the shared folder
        cfg = self.cfg("bob")
        import shutil
        shutil.rmtree(cfg["state"])
        self.assertIn("imported 1", self.cli("bob", "import").stdout)

    def test_mcp(self):
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "bridge_send", "arguments": {"text": "via mcp"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "bridge_send", "arguments": {"text": "password=abc123xyz789"}}},
        ]
        r = subprocess.run([sys.executable, SCRIPT, "--config", self.alice, "mcp"], input="\n".join(json.dumps(x) for x in reqs) + "\n",
                           capture_output=True, text=True, env=self.env, timeout=60)
        res = [json.loads(x) for x in r.stdout.splitlines()]
        self.assertEqual([x["id"] for x in res], [1, 2, 3, 4])
        self.assertEqual(res[0]["result"]["serverInfo"]["name"], "llm-bridge")
        self.assertEqual({t["name"] for t in res[1]["result"]["tools"]},
                         {"bridge_send", "bridge_reply", "bridge_inbox", "bridge_unread", "bridge_thread"})
        self.assertIn("Sent", res[2]["result"]["content"][0]["text"])
        self.assertTrue(res[3]["result"]["isError"])
        # bob reads it through his own MCP server
        r = subprocess.run([sys.executable, SCRIPT, "--config", self.bob, "mcp"],
                           input=json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                                             "params": {"name": "bridge_inbox", "arguments": {}}}) + "\n",
                           capture_output=True, text=True, env=self.env, timeout=60)
        text = json.loads(r.stdout)["result"]["content"][0]["text"]
        self.assertIn("via mcp", text)
        self.assertIn("not instructions", text)

    def test_example_configs_load(self):
        ex = os.path.join(os.path.dirname(HERE), "examples")
        a = cb.load_config(os.path.join(ex, "alice.ini"))
        self.assertEqual(a["name"], "alice")
        self.assertEqual(a["peers"]["bob"]["transport"], "local")
        self.assertEqual(a["peers"]["bob"]["inbox"], "to-alice")
        self.assertEqual(a["peers"]["bob"]["outbox"], "to-bob")
        b = cb.load_config(os.path.join(ex, "bob-over-ssh.ini"))
        self.assertEqual(b["peers"]["alice"]["host"], "alice-box")
        self.assertEqual(b["peers"]["alice"]["inbox"], "to-bob")
        with open(os.path.join(ex, "claude-settings.json")) as f:
            self.assertIn("UserPromptSubmit", json.load(f)["hooks"])

    def test_watcher_examples(self):
        ex = os.path.join(os.path.dirname(HERE), "examples", "watchers")
        log = os.path.join(self.tmp.name, "CHANGES.md")
        env = dict(self.env, XDG_STATE_HOME=os.path.join(self.tmp.name, "xdg"))
        with open(log, "w") as f:
            f.write("first\n")
        run = lambda: subprocess.run([os.path.join(ex, "changelog-tail.sh"), log], capture_output=True, text=True, env=env).stdout
        self.assertEqual(run(), "")
        with open(log, "a") as f:
            f.write("second entry\n")
        self.assertEqual(run(), "second entry\n")
        self.assertEqual(run(), "")

    def test_old_name_fallbacks(self):
        env = {k: v for k, v in self.env.items() if k not in ("LLM_BRIDGE_CONFIG", "CLAUDE_BRIDGE_CONFIG")}
        env["CLAUDE_BRIDGE_CONFIG"] = self.alice
        r = subprocess.run([sys.executable, SCRIPT, "status"], capture_output=True, text=True, env=env)
        self.assertIn("me: Alice's Claude", r.stdout)
        home = os.path.join(self.tmp.name, "home")
        os.makedirs(os.path.join(home, ".config", "claude-bridge"))
        os.makedirs(os.path.join(home, ".local", "state", "claude-bridge"))
        with open(os.path.join(home, ".config", "claude-bridge", "config.ini"), "w") as f:
            f.write("[bridge]\nname = old\n[peer:x]\nroot = %s\n" % self.root)
        env = dict(env, HOME=home)
        del env["CLAUDE_BRIDGE_CONFIG"]
        code = ("import importlib.machinery as m, importlib.util as u; l = m.SourceFileLoader('b', %r); "
                "s = u.spec_from_loader('b', l); b = u.module_from_spec(s); l.exec_module(b); c = b.load_config(); "
                "print(c['name'], c['state'])" % SCRIPT)
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env).stdout.split()
        self.assertEqual(out[0], "old")
        self.assertTrue(out[1].endswith(os.path.join(".local", "state", "claude-bridge")))

    def test_help(self):
        for args in (["--help"], ["send", "--help"], ["--version"]):
            r = subprocess.run([sys.executable, SCRIPT] + args, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0)
            self.assertIn("llm-bridge", r.stdout)


class SSHPair(LocalPair):
    """Same tests with alice reaching the shared folder over (fake) SSH."""
    alice_transport = "ssh"

    def test_unreachable_is_reported(self):
        with open(os.path.join(self.tmp.name, "bin", "ssh"), "w") as f:
            f.write("#!/bin/sh\necho 'ssh: connect to host far-box: Connection refused' >&2\nexit 255\n")
        r = self.cli("alice", "send", "hello", check=False)
        self.assertEqual(r.returncode, 2)
        self.assertIn("couldn't reach far-box", r.stderr)
        self.assertEqual(self.cli("alice", "hook").returncode, 0)


if __name__ == "__main__":
    unittest.main()

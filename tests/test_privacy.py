import base64
import json
import tempfile
import unittest
from pathlib import Path

import privacy


class CredentialTests(unittest.TestCase):
    def test_known_secret_shapes(self):
        cases = {
            "key: sk-abcdefghijklmnop1234": "key: <已脱敏>",
            "export GITHUB_TOKEN=ghp_" + "a" * 36: "export GITHUB_TOKEN=<已脱敏>",
            "用 ghp_" + "b" * 36 + " 推送": "用 <已脱敏> 推送",
            "AKIA" + "ABCDEFGHIJKLMNOP": "<已脱敏>",
            "hf_" + "c" * 34: "<已脱敏>",
            "curl -H 'X: Bearer abcdefghijklmnopqrstuvwxyz'": "curl -H 'X: <已脱敏>'",
            "密码是 hunter2": "密码=<已脱敏>",
            "sshpass -p hunter2 ssh a@b": "sshpass -p <已脱敏> ssh a@b",
        }
        for text, expected in cases.items():
            self.assertEqual(privacy.scrub_credentials(text), expected, text)

    def test_links_keep_host_but_lose_password(self):
        self.assertEqual(privacy.scrub_credentials("mysql://root:pa55@db.example.org/x"),
                         "mysql://root:<已脱敏>@db.example.org/x")
        self.assertEqual(privacy.scrub_credentials("订阅 vless://0f4e-uuid@example.org:443?security=reality#hk 用这个"),
                         "订阅 <已脱敏> 用这个")

    def test_private_key_block_and_jwt(self):
        # 测试样例在运行时拼出来，免得仓库里出现完整的凭据形状，被密钥扫描当成泄露
        label = "OPENSSH " + "PRIVATE KEY"
        key = f"-----BEGIN {label}-----\nAAAA\nBBBB\n-----END {label}-----"
        self.assertEqual(privacy.scrub_credentials(f"前\n{key}\n后"), "前\n<已脱敏>\n后")
        part = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")
        jwt = ".".join([part({"alg": "HS256"}), part({"sub": "example"}), part("signature-value")])
        self.assertEqual(privacy.scrub_credentials(f"token {jwt}"), "token <已脱敏>")

    def test_idempotent_and_leaves_study_text_alone(self):
        for text in ("同一个 token：π_infer = 0.62", "某个 token 是低概率的长尾", "密码是由用户设置的", "token: 4096",
                     "按评审人姓名分组统计"):
            self.assertEqual(privacy.redact(text)[0], text, text)
        text = "SELECT * FROM sc WHERE grade>=60; 主键 key 不能为空，max_tokens 设为 100"
        self.assertEqual(privacy.scrub_credentials(text), text)
        once = privacy.scrub_credentials("token=abc123456 and sk-abcdefghijklmnop")
        self.assertEqual(privacy.scrub_credentials(once), once)


class PersonalTests(unittest.TestCase):
    def kinds(self, text):
        return [label for _, _, label in privacy.personal_spans(text)]

    def test_paths_ips_and_ids(self):
        self.assertEqual(privacy.redact("/home/alice01/code 和 C:\\Users\\Bob\\Desktop")[0],
                         "/home/〔用户名已隐去〕/code 和 C:\\Users\\〔用户名已隐去〕\\Desktop")
        self.assertEqual(privacy.redact("/tmp/claude-1000/-home-alice01-proj/x")[0], "/tmp/claude-1000/-home-〔用户名已隐去〕-proj/x")
        self.assertEqual(self.kinds("连 8.8.4.4 和 2606:4700:4700::1111"), ["IP 地址", "IP 地址"])
        self.assertEqual(self.kinds("wxid_abc123def 和 微信号：study_buddy9 还有 QQ: 123456789"), ["微信号", "微信号", "QQ 号"])

    def test_things_that_are_not_personal(self):
        for text in ("127.0.0.1:8765", "192.168.1.10", "版本 1.2.3", "/home/user/x", "C:\\Users\\Public",
                     "B+ 树高度 3，扇出 100", "时间 12:30:45", "SELECT a::int"):
            self.assertEqual(self.kinds(text), [], text)

    def test_local_terms(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "terms"
            path.write_text("# 注释\n某某大学\n某某\n", encoding="utf-8")
            terms = privacy.load_local_terms(path)
            self.assertEqual(terms, ["某某大学", "某某"])
            text, labels = privacy.redact("我在某某大学，某某老师说", terms)
            self.assertEqual(text, "我在〔身份信息已隐去〕，〔身份信息已隐去〕老师说")
            self.assertEqual(labels, ["身份信息"])


class ImportCleaningTests(unittest.TestCase):
    def test_editor_context_keeps_selection_without_path(self):
        import app
        raw = ("<ide_opened_file>The user opened the file /home/alice/x/02_autograd.py in the IDE.</ide_opened_file>"
               "<ide_selection>The user selected the lines 59 to 59 from /home/alice/x/02_autograd.py:\ntorch.no_grad():\n"
               "This may or may not be related to the current task.</ide_selection> 这是什么语法"
               "<system-reminder>internal</system-reminder>")
        self.assertEqual(app.clean_import_text(raw), "> 选中 02_autograd.py 第 59 行：torch.no_grad():\n 这是什么语法")
        self.assertTrue(app.RUNTIME_NOISE.search("[Request interrupted by user for tool use]"))


class CheckToolTests(unittest.TestCase):
    def test_check_reports_lines_without_values(self):
        import io
        import contextlib
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import redact_corpus
        with tempfile.TemporaryDirectory() as tmp:
            dirty = Path(tmp) / "a.md"
            dirty.write_text("干净\n密码: hunter2\n", encoding="utf-8")
            clean = Path(tmp) / "b.md"
            clean.write_text("干净\n", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(redact_corpus.main(["--terms", str(Path(tmp) / "none"), "check", str(dirty)]), 1)
                self.assertEqual(redact_corpus.main(["--terms", str(Path(tmp) / "none"), "check", str(clean)]), 0)
            self.assertIn("a.md:2\t凭据", out.getvalue())
            self.assertNotIn("hunter2", out.getvalue())


if __name__ == "__main__":
    unittest.main()

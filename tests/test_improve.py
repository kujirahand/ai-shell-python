import re
from pathlib import Path

import pytest

import improver
import kai_shell
from completer import complete
from helpers import Confirm, FakeModel
from improver import ImproveError, PluginFolder, check, extract_code, find_risks
from kai_shell import Shell

HELLO = '''def cmd_hello(args: list[str]) -> str:
    """hello [名前] : あいさつする"""
    return "こんにちは " + " ".join(args)'''


def make(code, confirm="y"):
    return Shell(confirm=Confirm(confirm), model=FakeModel(f"```python\n{code}\n```"))


def named(name, body="return ''"):
    return f"def cmd_{name}(args):\n    {body}"


def backups(path):
    folder = path.parent / "backup"
    return sorted(folder.iterdir()) if folder.exists() else []


def files(path):
    return sorted(p.name for p in path.iterdir())


# ---- 見本 ----


def test_now(shell, capsys):
    assert shell.run_line("now") == 0
    out = capsys.readouterr().out.strip()
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", out)
    assert shell.run_line("now > t.txt") == 0


def test_real_now_plugin_can_be_loaded():
    path = Path(kai_shell.__file__).parents[1] / "plugins"
    assert PluginFolder(str(path)).load("now")([])  # 読むだけで、書き換えない


# ---- 追加 ----


def test_improve_adds_command_without_restart(home, plugins_path, capfd):
    shell = make(HELLO)
    assert shell.run_line("improve What's *new* | あいさつ") == 0
    out = capfd.readouterr().out
    assert HELLO in out and "追加しました: hello" in out
    assert "What's *new* | あいさつ" in shell.model.prompts[0]

    assert shell.run_line("hello 'a b' c") == 0
    assert capfd.readouterr().out == "こんにちは a b c\n"
    shell.run_line("help")
    assert "hello [名前] : あいさつする" in capfd.readouterr().out
    assert "hello " in complete("hel", shell.command_names())[1]
    assert shell.run_line("now") == 0

    assert HELLO in (plugins_path / "hello.py").read_text("utf-8")
    assert "hello" in Shell().command_names()  # 次に起動したときも使える


def test_only_plugins_folder_is_changed(home, plugins_path):
    others = plugins_path.parent / "kai_shell.py"
    others.write_text("x = 1\n")
    now = (plugins_path / "now.py").read_bytes()
    make(HELLO).run_line("improve x")
    assert files(plugins_path.parent) == ["kai_shell.py", "plugins"]
    assert files(plugins_path) == ["hello.py", "now.py"]
    assert others.read_text() == "x = 1\n" and (plugins_path / "now.py").read_bytes() == now
    assert list(home.iterdir()) == []


def test_plugins_are_found_while_running(home, plugins_path, capsys):
    shell = Shell()
    file = plugins_path / "later.py"
    for word in ("one", "two"):  # 追加も修正も、すぐに反映される
        file.write_text(named("later", f"return '{word}'"), encoding="utf-8")
        assert shell.run_line("later") == 0
        assert capsys.readouterr().out == f"{word}\n"
    file.unlink()
    assert "later" not in shell.command_names()


def test_plugins_are_not_run_until_used(home, plugins_path, capsys):
    (plugins_path / "boom.py").write_text("raise SystemExit(3)\n")
    shell = Shell()
    assert shell.run_line("help") == 0
    assert "boom" in capsys.readouterr().out
    assert shell.run_line("boom") == 1
    assert "boom.py" in capsys.readouterr().err and shell.running


def test_plugin_with_bom(home, plugins_path, capsys):
    (plugins_path / "bom.py").write_text(HELLO.replace("hello", "bom"), "utf-8-sig")
    shell = Shell()
    assert shell.run_line("bom x") == 0
    assert capsys.readouterr().out == "こんにちは x\n"
    assert shell.plugins.describe("bom") == "bom [名前] : あいさつする"


def test_help_hides_plugins_that_cannot_run(home, plugins_path):
    (plugins_path / "ls.py").write_text(named("ls"))
    [added] = [s for s in Shell()._help_sections() if s.title == "追加したコマンド"]
    assert [name for name, _ in added.rows] == ["now"]


def test_missing_plugins_folder(home, plugins_path):
    (plugins_path / "now.py").unlink()
    plugins_path.rmdir()
    shell = make(HELLO)
    assert shell.run_line("help") == 0 and shell.run_line("undo") == 1
    assert shell.run_line("improve x") == 0 and shell.run_line("hello") == 0


@pytest.mark.parametrize("answer", ["n", "", "はい"])
def test_improve_needs_confirmation(home, plugins_path, answer, capsys):
    shell = make(HELLO, confirm=answer)
    assert shell.run_line("improve x") == 1
    assert HELLO in capsys.readouterr().out
    assert files(plugins_path) == ["now.py"]


@pytest.mark.parametrize("name", ["ls", "cd", "improve", "now", "myalias", "pytool"])
def test_existing_name_is_refused(home, plugins_path, monkeypatch, name):
    before = files(plugins_path)
    which = lambda n, *a: "/bin/pytool" if n == "pytool" else None  # noqa: E731
    monkeypatch.setattr(kai_shell.shutil, "which", which)
    shell = make(named(name))
    shell.run_line("alias myalias=ls")
    assert shell.run_line("improve x") == 1
    assert shell.confirm.messages == []
    assert files(plugins_path) == before


# ---- 検査 ----


def test_check_returns_name():
    assert check(HELLO) == "hello"
    inner = "def helper(x):\n        return x\n    import json\n    return helper('')"
    assert check(named("a_1", inner)) == "a_1"


@pytest.mark.parametrize(
    "code",
    [
        "x = 1",
        "def hello(args):\n    return ''",
        named("a") + "\n\n" + named("b"),
        named("a", "def cmd_b(args):\n        pass\n    return ''"),
        "def outer(args):\n    def cmd_a(args):\n        pass",
        "import os\n" + named("a"),
        named("a") + "\nprint('動いてしまう')",
        "class X:\n    def cmd_a(self):\n        pass",
        "async " + named("a"),
        "@print\n" + named("a"),
        "def cmd_a():\n    pass",
        "def cmd_a(args, other):\n    pass",
        "def cmd_a(*args):\n    pass",
        "def cmd_a(args=print('動いてしまう')):\n    pass",
        "def cmd_a(args, *, x=1):\n    pass",
        named("Big"),
        named("日本"),
        named(""),
        named("a", "import requests"),
        named("a", "from numpy.linalg import norm"),
        named("a", "from . import kai_shell"),
        named("a", "return ("),
    ],
)
def test_check_refuses(home, plugins_path, code):
    with pytest.raises(ImproveError):
        check(code)
    before = files(plugins_path)
    shell = make(code)
    assert shell.run_line("improve x") == 1
    assert shell.confirm.messages == [] and files(plugins_path) == before


def test_extract_code():
    assert extract_code(HELLO) == HELLO
    assert extract_code(f"作りました。\n\n```python\n{HELLO}\n```\n説明") == HELLO
    for answer in ("", f"```\n{HELLO}\n```\n```\nx\n```", HELLO + "\x1b[2J"):
        with pytest.raises(improver.AIError):
            extract_code(answer)


@pytest.mark.parametrize(
    "body, risky",
    [
        ("import json; return json.dumps(args)", False),
        ("return open(args[0]).read().replace('a', 'b')", False),
        ("return open(args[0], 'rb').read()", False),
        ("import urllib.request", True),
        ("import subprocess", True),
        ("import os; os.remove(args[0])", True),
        ("from os import remove", True),
        ("open(args[0], 'w')", True),
        ("open(args[0], mode='r+')", True),
        ("from pathlib import Path; Path('x').open('a')", True),
        ("eval(args[0])", True),
    ],
)
def test_risks(body, risky):
    assert bool(find_risks(named("a", body))) == risky


def test_risk_is_shown_before_confirmation(home, capsys):
    shell = make(named("fetch_x", "import socket"), confirm="n")
    shell.run_line("improve x")
    assert "注意" in capsys.readouterr().out


# ---- 問題があれば元に戻す ----


def test_removes_file_when_it_cannot_be_loaded(
    home, plugins_path, monkeypatch, capsys
):
    monkeypatch.setattr(improver, "check", lambda code: "bad")
    monkeypatch.setattr(improver, "find_risks", lambda code: [])
    shell = make("def cmd_bad(args:\n    pass")
    assert shell.run_line("improve x") == 1
    assert "SyntaxError" in capsys.readouterr().err
    assert files(plugins_path) == ["now.py"]
    assert shell.run_line("now") == 0


def test_removes_file_when_interrupted(plugins_path, monkeypatch):
    folder = PluginFolder(str(plugins_path))

    def interrupted(name):
        raise KeyboardInterrupt

    monkeypatch.setattr(folder, "load", interrupted)
    with pytest.raises(KeyboardInterrupt):
        folder.add(HELLO)
    assert files(plugins_path) == ["now.py"]


@pytest.mark.parametrize("body", ["raise ValueError('だめ')", "import sys; sys.exit(0)"])
def test_failing_feature_does_not_stop_shell(home, body):
    shell = make(named("fail_x", body))
    shell.run_line("improve x")
    assert shell.run_line("fail_x") == 1
    assert shell.running and shell.last_failure.line == "fail_x"


# ---- undo ----


def test_undo_removes_in_reverse_order(home, plugins_path, capsys):
    make(named("zzz")).run_line("improve x")
    make(named("aaa")).run_line("improve x")
    shell = Shell(confirm=Confirm("y"))
    capsys.readouterr()
    assert shell.run_line("undo") == 0
    assert "取り消しました: aaa" in capsys.readouterr().out
    assert files(plugins_path) == ["now.py", "zzz.py"]
    assert shell.run_line("undo") == 0
    assert files(plugins_path) == ["now.py"]
    assert len(backups(plugins_path)) == 2
    assert shell.run_line("undo") == 1  # 見本のnowは取り消さない


def test_backup_names_do_not_collide(plugins_path, monkeypatch):
    class Frozen(improver.datetime):
        @classmethod
        def now(cls):
            return cls(2026, 1, 1)

    monkeypatch.setattr(improver, "datetime", Frozen)
    folder = PluginFolder(str(plugins_path))
    for _ in range(3):
        folder.add(HELLO)
        folder.remove("hello")
    assert len(backups(plugins_path)) == 3


def test_undo_needs_confirmation(home, plugins_path):
    make(HELLO).run_line("improve x")
    shell = Shell(confirm=Confirm("n"))
    assert shell.run_line("undo") == 1
    assert "hello" in shell.confirm.messages[0]
    assert files(plugins_path) == ["hello.py", "now.py"]


def test_undo_keeps_files_written_by_hand(home, plugins_path):
    make(HELLO).run_line("improve x")
    (plugins_path / "mine.py").write_text(named("mine") + "\n")
    shell = Shell(confirm=Confirm("y"))
    assert shell.run_line("undo") == 0
    assert files(plugins_path) == ["mine.py", "now.py"]


@pytest.mark.parametrize("line", ["improve", "undo x", "undo | sort", "ls | improve x"])
def test_usage(home, line):
    shell = make(HELLO)
    assert shell.run_line(line) == 2
    assert shell.model.prompts == []


# ---- aiの提案から追加 ----


class Answers(FakeModel):
    """聞かれるたびに、次の答えを返すモデル。"""

    def ask(self, prompt, *, system):
        self.prompts.append(prompt)
        return self.answer.pop(0)


def test_ai_can_propose_improve(home, plugins_path):
    model = Answers(["improve あいさつする「hello」 | コマンド", HELLO])
    shell = Shell(confirm=Confirm("y"), model=model)
    assert shell.run_line("ai あいさつしたい") == 0
    assert "あいさつする「hello」 | コマンド" in model.prompts[1]  # 記号も文章のまま
    assert len(shell.confirm.messages) == 2  # 実行の確認と、コードの確認
    assert files(plugins_path) == ["hello.py", "now.py"]


def test_ai_improve_can_be_cancelled(home, plugins_path):
    shell = Shell(confirm=Confirm("n"), model=Answers(["improve x"]))
    assert shell.run_line("ai x") == 1
    assert len(shell.model.prompts) == 1 and files(plugins_path) == ["now.py"]

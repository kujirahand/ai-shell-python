import sys
from pathlib import Path

import pytest

import kai_shell
from helpers import Confirm, FakeModel, feed
from kai_shell import Shell


@pytest.fixture
def files(home):
    return home / "config.toml", home / "task.toml"


@pytest.fixture
def shell(files):
    return Shell(task_paths=[str(f) for f in files])


def write(path, text):
    path.write_text(text, encoding="utf-8")


def test_runs_task_from_both_files(shell, files, home, capsys):
    write(files[0], "[task]\na = 'mkdir from-config'\nsame = 'mkdir first'\n")
    write(files[1], "[task]\nb = 'mkdir from-task'\nsame = 'mkdir second'\n")
    for name in ("a", "b", "same"):
        assert shell.run_line(f"task {name}") == 0
    assert "$ mkdir from-config" in capsys.readouterr().out
    assert (home / "from-config").is_dir() and (home / "from-task").is_dir()
    assert (home / "first").is_dir() and not (home / "second").exists()


@pytest.mark.parametrize("line", ["task", "task list"])
def test_list(shell, files, capsys, line):
    assert shell.run_line(line) == 0
    assert "タスクはありません" in capsys.readouterr().out
    write(files[0], "[task]\nb = 'pwd'\n")
    write(files[1], "[task]\na = ['ls', 'pwd']\n")
    assert shell.run_line(line) == 0
    assert capsys.readouterr().out == "タスク:\n  a : ls && pwd\n  b : pwd\n"


def test_stops_at_failure(shell, files, home):
    write(files[1], "[task]\na = ['mkdir x', 'no-such-command-xyz', 'mkdir y']\n")
    assert shell.run_line("task a") == 127
    assert (home / "x").is_dir() and not (home / "y").exists()
    assert shell.last_status == 127
    assert shell.last_failure.line == "no-such-command-xyz"  # whyで調べる対象


def test_exit_in_task_stops_rest(shell, files, home):
    write(files[1], "[task]\na = ['exit 3', 'mkdir y']\n")
    assert shell.run_line("task a") == 3
    assert not shell.running and not (home / "y").exists()


def test_nested_and_circular_tasks(shell, files, home, capsys):
    write(files[1], "[task]\na = 'task b'\nb = 'mkdir x'\nc = 'task d'\nd = 'task c'\n")
    assert shell.run_line("task a") == 0
    assert (home / "x").is_dir()
    assert shell.run_line("task c") == 1
    assert "循環" in capsys.readouterr().err
    (home / "x").rmdir()
    assert shell.run_line("task a") == 0  # 循環の後も実行できる


@pytest.mark.parametrize(
    "line, status, message",
    [
        ("task missing", 1, "タスクがありません"),
        ("task a b", 2, "使い方"),
        ("task a | sort", 2, "一緒に使えません"),
    ],
)
def test_errors(shell, files, capsys, line, status, message):
    write(files[1], "[task]\na = 'pwd'\n")
    assert shell.run_line(line) == status
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(
    "text",
    [
        "[task",
        "[task]\na = 1",
        "[task]\na = []",
        "[task]\na = ''",
        "[task]\na = ['ls', 1]",
        "[task.a]\nrun = 'ls'",
        "[task]\nlist = 'ls'",
    ],
)
def test_bad_file_is_reported(shell, files, capsys, text):
    write(files[1], text)
    assert shell.run_line("task list") == 1
    assert "task.toml" in capsys.readouterr().err


def test_config_task_must_be_table(shell, files, capsys):
    write(files[0], "task = 'ls'")
    assert shell.run_line("task list") == 1
    assert "config.toml" in capsys.readouterr().err


def test_task_file_can_omit_heading(shell, files, capsys):
    write(files[0], "startup = ['ls']\n")  # 設定ファイルの見出しの外は、タスクではない
    write(files[1], "a = 'pwd'\n[task]\nb = 'ls'\n")
    assert shell.run_line("task list") == 0
    assert capsys.readouterr().out == "タスク:\n  a : pwd\n  b : ls\n"


def test_ai_shows_task_contents_before_confirming(files, home, capsys):
    write(files[1], "[task]\nclean = 'rm -rf build'\n")
    (home / "build").mkdir()
    shell = Shell(
        confirm=Confirm("n"),
        model=FakeModel("task clean"),
        task_paths=[str(f) for f in files],
    )
    assert shell.run_line("ai 掃除") == 1
    assert "rm -rf build" in capsys.readouterr().out
    assert (home / "build").is_dir()


def test_main_reads_both_files(home, monkeypatch, capsys):
    if not hasattr(sys.stdout, "reconfigure"):
        pytest.skip("標準出力を設定できない環境")
    folder = home / ".config" / "kai"
    folder.mkdir(parents=True)
    write(folder / "config.toml", "[task]\na = 'pwd'\n")
    write(home / "task.toml", "[task]\nb = 'ls'\n")
    assert Path(kai_shell.TASK_PATH) == Path(kai_shell.__file__).parents[1] / "task.toml"
    monkeypatch.setattr(kai_shell, "TASK_PATH", str(home / "task.toml"))
    feed(monkeypatch, "task list", "exit 0")
    assert kai_shell.main() == 0
    assert "  a : pwd\n  b : ls\n" in capsys.readouterr().out

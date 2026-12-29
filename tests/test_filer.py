import os

import pytest

import filer
from kai_shell import Shell


class Answer:
    """確認に決まった答えを返し、質問文を記録する。"""

    def __init__(self, answer="y"):
        self.answer = answer
        self.messages = []

    def __call__(self, message):
        self.messages.append(message)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def run(name, *args, confirm=None):
    def unexpected(message):
        raise AssertionError(f"確認は不要なはず: {message}")

    return filer.COMMANDS[name].run(list(args), confirm or unexpected)


@pytest.fixture
def work(home):
    """作業フォルダ(一時フォルダ)に、テスト用のファイルを用意する。"""
    (home / "a.txt").write_text("alpha", encoding="utf-8")
    (home / "b.txt").write_text("beta", encoding="utf-8")
    (home / "zdir" / "sub" / "deep").mkdir(parents=True)
    (home / "zdir" / "inner.txt").write_text("inner", encoding="utf-8")
    return home


def link(path, target):
    try:
        path.symlink_to(target, target_is_directory=os.path.isdir(target))
    except OSError:
        pytest.skip("この環境ではシンボリックリンクを作れない")


# ---- ls / tree / view ----


def test_ls_shows_folders_first_with_size_and_date(work):
    os.utime(work / "a.txt", (0, 1_700_000_000))
    (work / "b.txt").write_text("x" * 1234)
    lines = run("ls").splitlines()
    assert [line.split()[-1] for line in lines] == ["zdir" + os.sep, "a.txt", "b.txt"]
    assert lines[1].split()[:2] == ["5", "2023-11-14"] or "2023-11-15" in lines[1]
    assert "1,234" in lines[2]


def test_ls_file_empty_folder_and_missing(work):
    assert run("ls", "a.txt").endswith("a.txt")
    assert run("ls", os.path.join("zdir", "sub", "deep")) == ""
    with pytest.raises(OSError):
        run("ls", "missing")


def test_ls_shows_broken_link(work):
    link(work / "broken", work / "nowhere")
    assert "broken -> " in run("ls")


def names(*args):
    return run("ls", "-1", *args).splitlines()


def test_ls_hidden_files(work):
    (work / ".hidden").write_text("")
    folder = "zdir" + os.sep
    assert names() == [folder, "a.txt", "b.txt"]
    assert names("-A") == [folder, ".hidden", "a.txt", "b.txt"]
    every = ["." + os.sep, ".." + os.sep, folder, ".hidden", "a.txt", "b.txt"]
    assert names("-a") == names("-aA") == names("-Aa") == every
    assert names(".hidden") == [".hidden"]  # 名前で指定したものは隠さない


def test_ls_sort(work):
    for i, name in enumerate(["b.txt", "zdir", "a.txt"]):
        os.utime(work / name, (0, 1_700_000_000 + i))
    folder = "zdir" + os.sep
    assert names("-t") == ["a.txt", folder, "b.txt"]
    assert names("-tr") == ["b.txt", folder, "a.txt"]
    assert names("-r") == ["b.txt", "a.txt", folder]
    (work / "b.txt").write_text("x" * 100_000)
    assert names("-S")[0] == names("-tS")[0] == "b.txt"
    assert names("-St")[0] == "b.txt"  # 書き換えたので、最も新しい
    os.utime(work / "b.txt", (0, 0))
    assert names("-St")[0] == "a.txt"


def test_ls_long_and_readable_size(work):
    (work / "b.txt").write_text("x" * 5300)
    [line] = run("ls", "-l", "b.txt").splitlines()
    assert line.startswith("-rw") and "5,300" in line and line.endswith("b.txt")
    assert len(line.split()) == 8
    assert "5.2 KB" in run("ls", "b.txt", "-lh")


def test_ll_is_ls_long(work):
    (work / ".hidden").write_text("")
    assert run("ll") == run("ls", "-l") != run("ls")
    assert run("ll", "-A", "zdir", ".hidden") == run("ls", "-lA", "zdir", ".hidden")
    assert ".hidden" not in run("ll") and ".hidden" in run("ll", "-A")
    with pytest.raises(filer.UsageError):
        run("ll", "-x")


def test_alias_can_replace_ll(work, capsys):
    shell = Shell()
    assert shell.run_line('alias ll="ls -1A"') == 0
    capsys.readouterr()
    assert shell.run_line("ll") == 0
    assert capsys.readouterr().out == run("ls", "-1A") + "\n"


def test_ls_folder_itself_and_double_dash(work):
    assert names("-d") == ["." + os.sep]
    assert names("-d", "zdir") == ["zdir" + os.sep]
    (work / "-l").write_text("")
    assert names("--", "-l") == ["-l"]


def test_ls_recursive(work):
    (work / "zdir" / ".git").mkdir()
    link(work / "zdir" / "loop", work / "zdir")
    text = run("ls", "-1R", "zdir")
    sub = os.path.join("zdir", "sub")
    deep = os.path.join(sub, "deep")
    assert [s.splitlines()[0] for s in text.split("\n\n")] == [
        "zdir:",
        f"{sub}:",
        f"{deep}:",
    ]
    assert os.path.join("zdir", ".git") + ":" in run("ls", "-aR", "zdir")
    assert run("ls", "-1R", "a.txt", deep) == f"a.txt\n\n{deep}:"
    with pytest.raises(OSError):
        run("ls", "-R", "missing")


def test_ls_recursive_continues_after_unreadable_folder(work, monkeypatch):
    scandir = os.scandir

    def fake(path):
        if os.path.basename(path) == "sub":
            raise PermissionError(13, "Permission denied", path)
        return scandir(path)

    monkeypatch.setattr(os, "scandir", fake)
    (work / "zdir" / "z").mkdir()
    text = run("ls", "-R", "zdir")
    assert "[読めません: Permission denied]" in text
    assert os.path.join("zdir", "z") + ":" in text


def test_tree_depth(work):
    one = run("tree", "-L", "1")
    assert "zdir" in one and "inner.txt" not in one
    two = run("tree", "-L", "2", "zdir")
    assert "inner.txt" in two and "deep" in two
    assert run("tree", "-L", "1", "zdir").splitlines() == [
        "zdir",
        f"├── sub{os.sep}",
        "└── inner.txt",
    ]


def test_tree_does_not_follow_links(work):
    link(work / "zdir" / "loop", work / "zdir")
    assert run("tree", "-L", "9", "zdir").count("inner.txt") == 1


def test_view_numbers_lines_and_limits(work):
    (work / "long.txt").write_text("".join(f"行{i}\n" for i in range(1, 31)), "utf-8")
    lines = run("view", "long.txt").splitlines()
    assert lines[0] == "    1  行1"
    assert len(lines) == 21 and "続き" in lines[-1]
    assert len(run("view", "-n", "30", "long.txt").splitlines()) == 30


def test_view_refuses_folder_and_binary(work):
    (work / "data.bin").write_bytes(b"\x00\x01")
    for path in ("zdir", "data.bin", "missing"):
        with pytest.raises(filer.FilerError):
            run("view", path)


# ---- cp / mv / mkdir ----


def test_cp_file_and_folder(work):
    run("cp", "a.txt", "c.txt")
    assert (work / "c.txt").read_text() == (work / "a.txt").read_text() == "alpha"
    run("cp", "a.txt", "zdir")
    assert (work / "zdir" / "a.txt").exists()
    run("cp", "zdir", "copy")
    assert (work / "copy" / "inner.txt").read_text() == "inner"
    assert (work / "zdir").exists()


def test_mv_file_and_folder(work):
    run("mv", "a.txt", "zdir" + os.sep)
    assert not (work / "a.txt").exists()
    assert (work / "zdir" / "a.txt").read_text() == "alpha"
    run("mv", "zdir", "moved")
    assert not (work / "zdir").exists() and (work / "moved" / "inner.txt").exists()


@pytest.mark.parametrize("name", ["cp", "mv"])
def test_cp_and_mv_never_overwrite(work, name):
    (work / "zdir" / "a.txt").write_text("keep")
    (work / "box" / "zdir").mkdir(parents=True)
    for source, target in [("a.txt", "b.txt"), ("a.txt", "zdir"), ("zdir", "box")]:
        with pytest.raises(filer.FilerError, match="すでにあります"):
            run(name, source, target)
    assert (work / "a.txt").read_text() == "alpha"
    assert (work / "b.txt").read_text() == "beta"
    assert (work / "zdir" / "a.txt").read_text() == "keep"
    assert list((work / "box" / "zdir").iterdir()) == []


@pytest.mark.parametrize("name", ["cp", "mv"])
def test_cp_and_mv_do_not_write_through_broken_link(work, name):
    link(work / "broken", work / "nowhere")
    with pytest.raises(filer.FilerError, match="すでにあります"):
        run(name, "a.txt", "broken")
    assert not (work / "nowhere").exists()


@pytest.mark.parametrize("name", ["cp", "mv"])
@pytest.mark.parametrize(
    "source, target",
    [
        ("zdir", "zdir"),
        ("zdir", os.path.join("zdir", "sub", "new")),
        ("a.txt", "missing" + os.sep),
        ("zdir", os.path.join("missing", "new")),
        ("missing", "new"),
    ],
)
def test_cp_and_mv_refuse_bad_targets(work, name, source, target):
    before = run("tree", "-L", "9")
    with pytest.raises(filer.FilerError):
        run(name, source, target)
    assert run("tree", "-L", "9") == before


def test_mkdir(work):
    run("mkdir", "new folder")
    assert (work / "new folder").is_dir()
    with pytest.raises(filer.FilerError):
        run("mkdir", "new folder")


# ---- rm ----


@pytest.mark.parametrize("answer", ["y", "yes", "Y", " yes "])
def test_rm_deletes_only_when_confirmed(work, answer):
    confirm = Answer(answer)
    run("rm", "a.txt", confirm=confirm)
    assert not (work / "a.txt").exists()
    assert "a.txt" in confirm.messages[0]


@pytest.mark.parametrize("answer", ["", "n", "no", "はい", "yy", EOFError()])
def test_rm_keeps_file_otherwise(work, answer):
    with pytest.raises(filer.FilerError, match="中止"):
        run("rm", "a.txt", confirm=Answer(answer))
    assert (work / "a.txt").exists()


def test_rm_folder_warns_about_contents(work):
    confirm = Answer()
    run("rm", "zdir", confirm=confirm)
    assert not (work / "zdir").exists()
    assert "中身もすべて" in confirm.messages[0]


@pytest.mark.parametrize("suffix", ["", os.sep])
def test_rm_link_keeps_target(work, suffix):
    link(work / "link", work / "zdir")
    confirm = Answer()
    run("rm", "link" + suffix, confirm=confirm)
    assert not os.path.lexists(work / "link")
    assert (work / "zdir" / "inner.txt").read_text() == "inner"
    assert "リンク" in confirm.messages[0]


def test_rm_broken_link(work):
    link(work / "broken", work / "nowhere")
    run("rm", "broken", confirm=Answer())
    assert not os.path.lexists(work / "broken")


def test_rm_force_does_not_confirm(work):
    run("rm", "-f", "a.txt", "missing")
    assert not (work / "a.txt").exists()
    assert run("rm", "-f", "missing") == ""
    with pytest.raises(filer.FilerError, match="-rf"):
        run("rm", "-f", "b.txt", "zdir")
    assert (work / "b.txt").exists() and (work / "zdir").exists()
    run("rm", "-rf", "zdir", "b.txt")
    assert not (work / "zdir").exists() and not (work / "b.txt").exists()


def test_rm_recursive_alone_still_confirms(work):
    confirm = Answer("n")
    with pytest.raises(filer.FilerError, match="中止"):
        run("rm", "-r", "zdir", confirm=confirm)
    assert (work / "zdir").exists() and len(confirm.messages) == 1


def test_rm_force_still_refuses_current_folder(work, monkeypatch):
    monkeypatch.chdir(work / "zdir" / "sub")
    for path in (".", "..", str(work / "zdir")):
        with pytest.raises(filer.FilerError):
            run("rm", "-rf", path)
    assert (work / "zdir" / "inner.txt").exists()


def test_rm_refuses_current_folder_and_parents(work, monkeypatch):
    monkeypatch.chdir(work / "zdir" / "sub")
    for path in (".", "..", str(work / "zdir"), str(work / "zdir" / "sub")):
        with pytest.raises(filer.FilerError):
            run("rm", path)  # 確認の前に断る
    assert (work / "zdir" / "inner.txt").exists()


# ---- 引数の誤り ----


@pytest.mark.parametrize(
    "args",
    [
        ["ls", "-lx"],
        ["ls", "--all"],
        ["ls", ""],
        ["tree", "-L", "0"],
        ["tree", "-L"],
        ["view"],
        ["view", "-n", "x", "a.txt"],
        ["cp", "a.txt"],
        ["rm"],
        ["rm", ""],
        ["rm", "-x", "zdir"],
        ["rm", "-f"],
        ["view", "a.txt", "b.txt"],
        ["mkdir"],
    ],
)
def test_usage_errors(work, args):
    with pytest.raises(filer.UsageError):
        run(*args)


# ---- シェルからの呼び出し ----


def test_shell_runs_file_commands(work, capsys):
    confirm = Answer("n")
    shell = Shell(confirm=confirm)
    assert shell.run_line("ls") == 0
    assert "a.txt" in capsys.readouterr().out
    assert shell.run_line("rm a.txt") == 1
    assert len(confirm.messages) == 1 and (work / "a.txt").exists()
    assert shell.run_line("rm -x zdir") == 2
    assert "使い方: rm" in capsys.readouterr().err
    assert shell.run_line("ls missing") == 1
    assert "missing" in shell.last_failure.stderr


def test_lookup_order(work, monkeypatch, capsys):
    shell = Shell()
    called = []
    monkeypatch.setattr(shell, "_find_external", lambda n: called.append(n) or (None, 9))
    shell.run_line("ls")
    assert called == []  # 外部コマンドより先
    assert shell.run_line("other") == 9 and called == ["other"]
    shell.builtins["ls"] = (lambda args: 42, "ls", "")
    assert shell.run_line("ls") == 42  # 組み込みコマンドが最優先


def test_help_lists_file_commands(shell, capsys):
    shell.run_line("help")
    out = capsys.readouterr().out
    assert all(command.usage in out for command in filer.COMMANDS.values())

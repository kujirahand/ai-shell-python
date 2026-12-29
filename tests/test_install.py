"""kaiコマンドのインストールのテスト。"""

import os
import subprocess

import pytest

import install_shell


@pytest.fixture
def folder(home):
    return home / ".local" / "bin"


def test_installed_command_starts_shell(home, folder):
    target = install_shell.install(folder)
    work = home / "my work"
    work.mkdir()
    result = subprocess.run(
        [str(target)], input=b"pwd\nexit 3\n", capture_output=True, cwd=work, timeout=60
    )
    assert result.returncode == 3, result.stderr
    assert b"my work" in result.stdout
    assert b"kai:" in result.stdout


def test_reinstall_replaces_own_file(folder):
    target = install_shell.install(folder)
    content = target.read_bytes()
    target.write_bytes(content + b"\n# old\n")
    assert install_shell.install(folder) == target
    assert target.read_bytes() == content


@pytest.mark.parametrize(
    "content", ["other", "#!/bin/sh\n# not the kai shell launcher\n# kai shell launcher\necho\n"]
)
def test_other_command_is_kept(home, folder, capsys, content):
    folder.mkdir(parents=True)
    target = folder / ("kai.cmd" if os.name == "nt" else "kai")
    target.write_text(content)
    assert install_shell.main() == 1
    assert target.read_text() == content
    assert "中止しました" in capsys.readouterr().err


def test_launcher_quotes_paths():
    text = install_shell.launcher("/a b/python", "/it's/$x.py", windows=False)
    assert """exec '/a b/python' '/it'"'"'s/$x.py' "$@"\n""" in text
    text = install_shell.launcher(r"C:\a b\python.exe", r"C:\100%\x.py", windows=True)
    assert '"C:\\a b\\python.exe" "C:\\100%%\\x.py" %*\r\n' in text


def test_path_advice(home, folder, monkeypatch):
    target = install_shell.install(folder)
    monkeypatch.setenv("PATH", str(home))
    assert str(folder) in install_shell.path_advice(target)
    monkeypatch.setenv("PATH", str(folder))
    assert install_shell.path_advice(target) is None
    # Windowsでは作業フォルダが先に検索されるので、別のフォルダに置く
    other = home / "other" / target.name
    other.parent.mkdir()
    other.write_bytes(target.read_bytes())
    other.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(other.parent), str(folder)]))
    # Windowsでは、拡張子が大文字で返ることがある
    assert str(other).lower() in install_shell.path_advice(target).lower()

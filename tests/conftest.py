import pytest

from my_shell import Shell


@pytest.fixture
def home(tmp_path, monkeypatch):
    """作業フォルダとホームを一時フォルダに差し替える。"""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def shell(home):
    return Shell()

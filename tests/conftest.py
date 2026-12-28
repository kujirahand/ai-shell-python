import pytest

import ai_helper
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


@pytest.fixture(autouse=True)
def no_real_ai(monkeypatch):
    """テストから実際のAPIを呼ばないようにする。"""

    def refuse():
        raise AssertionError("テストで実際のモデルを作ろうとした")

    monkeypatch.setattr(ai_helper, "create_model", refuse)

"""サブスクの範囲でAIを使うコマンド(claude、codex、agy)の呼び出しのテスト。"""

import json
import os
import subprocess
from pathlib import Path

import pytest

import ai_helper
import cli_model
from ai_helper import create_model
from kai_shell import Shell

CLAUDE_LOGIN = json.dumps({"loggedIn": True, "authMethod": "claude.ai"})
FEATURES = "apps  stable  true\nshell_tool  stable  true\nnew_one  stable  true\n"


def agy_output(**result):
    lines = [{"event": "init", "init": {}}, {"event": "result", "result": result}]
    return "".join(json.dumps(line) + "\n" for line in lines)


ANSWERS = {
    "claude-code": {"auth": (0, CLAUDE_LOGIN, ""), "-p": (0, "ls\n", "")},
    "codex": {
        "login": (0, "", "Logged in using ChatGPT\n"),
        "features": (0, FEATURES, ""),
        "exec": (0, "ls\n", "tokens used\n"),
    },
    "agy": {"--sandbox": (0, agy_output(status="SUCCESS", response="ls\n"), "")},
}


class FakeCLI:
    """subprocess.runの代わりに、最初の引数に応じた結果を返し、呼び出しを記録する。"""

    def __init__(self, answers):
        self.answers = dict(answers)
        self.calls = []

    def __call__(self, args, *, input, cwd, env, timeout, capture_output):
        files = {p.name: p.read_text(encoding="utf-8") for p in Path(cwd).iterdir()}
        self.calls.append((args, input.decode("utf-8"), cwd, env, files))
        answer = self.answers[args[1]]
        if isinstance(answer, BaseException):
            raise answer
        status, out, err = answer
        return subprocess.CompletedProcess(args, status, out.encode(), err.encode())


@pytest.fixture
def start(monkeypatch):
    """偽のコマンドを用意し、モデルと一緒に返す。"""

    def start(provider, model="", **changes):
        fake = FakeCLI(ANSWERS[provider] | changes.pop("answers", {}))
        monkeypatch.setattr(cli_model.subprocess, "run", fake)
        monkeypatch.setattr(cli_model.shutil, "which", lambda name: f"/bin/{name}")
        return cli_model.PROVIDERS[provider](model), fake

    return start


@pytest.mark.parametrize("provider", ANSWERS)
def test_ask(start, monkeypatch, provider):
    for name in cli_model.API_VARIABLES:
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("OTHER", "kept")
    model, fake = start(provider, "some-model")
    assert model.ask("一覧を\n表示", system="決まり") == "ls"
    args, text, cwd, _, files = fake.calls[-1]
    assert "--model=some-model" in args
    # 入力した文章は、引数ではなく標準入力で渡す
    assert not any("表示" in arg or "決まり" in arg for arg in args)
    if provider == "agy":
        text = json.loads(text)["message"]["content"]
        assert "決まり" in text
    else:
        assert "決まり" in files["system.txt"]
    assert text.endswith("一覧を\n表示")
    assert cwd != os.getcwd() and not os.path.exists(cwd)
    for _, _, _, env, _ in fake.calls:  # APIの料金がかかる設定は渡さない
        assert "secret" not in env.values() and env["OTHER"] == "kept"


@pytest.mark.parametrize("provider", ANSWERS)
def test_default_model(start, provider):
    model, fake = start(provider)
    model.ask("a", system="s")
    assert not any(a.startswith("--model") for call in fake.calls for a in call[0])


@pytest.mark.parametrize(
    "provider, command, api_login",
    [
        ("claude-code", "auth", '{"loggedIn": true, "authMethod": "api_key"}'),
        ("codex", "login", "API key configured - ***\n"),
    ],
)
def test_login_is_checked_every_time(start, provider, command, api_login):
    model, fake = start(provider)
    model.ask("a", system="s")
    fake.answers[command] = (0, api_login, "")  # 別の端末でログインし直した
    fake.calls.clear()
    with pytest.raises(cli_model.CLIError, match="サブスク"):
        model.ask("b", system="s")
    assert [call[0][1] for call in fake.calls] == [command]


def test_command_in_relative_path(start, home, monkeypatch):
    model, fake = start("agy")
    monkeypatch.setattr(cli_model.shutil, "which", lambda name: os.path.join("bin", name))
    model.ask("a", system="s")
    assert fake.calls[-1][0][0] == os.path.join(os.getcwd(), "bin", "agy")


def test_tools_are_disabled(start):
    model, fake = start("claude-code")
    model.ask("a", system="s")
    args = fake.calls[-1][0]
    assert args[args.index("--tools") + 1] == ""

    model, fake = start("codex")
    model.ask("a", system="s")
    args = fake.calls[-1][0]
    assert "--sandbox=read-only" in args and "--ignore-user-config" in args
    # このバージョンにない機能は指定しない
    assert [a for a in args if "disable=" in a] == ["--disable=apps", "--disable=shell_tool"]

    model, fake = start("agy")
    model.ask("a", system="s")
    deny = json.loads(fake.calls[-1][4]["settings.json"])["permissions"]["deny"]
    assert {"command(*)", "write_file(*)", "read_file(*)"} <= set(deny)


@pytest.mark.parametrize(
    "provider, answers, message",
    [
        ("claude-code", {"auth": (0, '{"loggedIn": true, "authMethod": "api_key"}', "")}, "サブスク"),
        ("claude-code", {"auth": (1, '{"loggedIn": false, "authMethod": "none"}', "")}, "ログイン"),
        ("claude-code", {"auth": (0, "?", "")}, "確認できません"),
        ("claude-code", {"-p": (1, "bad model\n", "noise\n")}, "bad model"),
        ("codex", {"login": (0, "API key configured - ***\n", "")}, "サブスク"),
        ("codex", {"login": (1, "", "Not logged in\n")}, "ログイン"),
        ("codex", {"features": (0, "", "")}, "確認できません"),
        ("codex", {"exec": (1, "", "log\nERROR: bad model\n")}, "ERROR: bad model"),
        ("codex", {"exec": subprocess.TimeoutExpired("codex", 1)}, "終わりません"),
        ("agy", {"--sandbox": (1, agy_output(status="ERROR", error="bad\nmore"), "")}, "agy: bad"),
        ("agy", {"--sandbox": (0, "not json\n", "")}, "agy: "),
    ],
)
def test_errors(start, provider, answers, message):
    model, fake = start(provider, answers=answers)
    with pytest.raises(cli_model.CLIError, match=message):
        model.ask("a", system="s")
    if "サブスク" in message:  # 料金がかかる問い合わせはしない
        assert len(fake.calls) == 1


def test_missing_command(home, monkeypatch, capsys):
    monkeypatch.setattr(cli_model.shutil, "which", lambda name: None)
    shell = Shell(model=cli_model.Codex())
    assert shell.run_line("ai 一覧") == 1
    assert "codex コマンドが見つかりません" in capsys.readouterr().err


@pytest.mark.parametrize("model", ["", "some-model"])
@pytest.mark.parametrize("provider", ANSWERS)
def test_config(home, monkeypatch, provider, model):
    monkeypatch.setattr(ai_helper, "create_model", create_model)
    config = home / "config.toml"
    line = f"model = '{model}'\n" if model else ""
    config.write_text(f"[ai]\nprovider = '{provider}'\n{line}", encoding="utf-8")
    created = create_model(str(config))
    assert type(created) is cli_model.PROVIDERS[provider]
    assert created.model_args == ([f"--model={model}"] if model else [])

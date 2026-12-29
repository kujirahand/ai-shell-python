"""設定ファイル(TOML形式)を読み込む。設定と履歴のファイルの場所も決める。"""

from __future__ import annotations

import os
import sys

import cli_model

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

DISPLAY_PATH = "~/.config/kai/config.toml"
TASK_LIST = "list"  # 「task list」で一覧を表示するので、タスクの名前には使えない
OLD_NAMES = (".myshellrc", ".myshell-ai.ini")


class ConfigError(Exception):
    """設定ファイルを使えない。"""


def default_path() -> str:
    return os.path.join(_folder(), "config.toml")


def history_path() -> str:
    return os.path.join(_folder(), "history.txt")


def _folder() -> str:
    return os.path.join(os.path.expanduser("~"), ".config", "kai")


def load(path: str) -> dict:
    """設定を返す。ファイルがなければ空の設定を返す。"""
    try:
        with open(path, encoding="utf-8-sig") as f:
            return tomllib.loads(f.read())
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise ConfigError(f"設定ファイルを読めません: {path}: {e.strerror}") from e
    except ValueError as e:  # TOMLの誤りと、UTF-8ではない文字
        raise ConfigError(f"設定ファイルの書き方に誤りがあります: {path}: {e}") from e


def startup_commands(settings: dict) -> list[str]:
    """起動時に実行するコマンドを返す。"""
    commands = settings.get("startup", [])
    if not isinstance(commands, list) or not all(isinstance(c, str) for c in commands):
        raise ConfigError("設定ファイルの startup には、文字列の配列を指定してください")
    return commands


def tasks(settings: dict, path: str) -> dict[str, list[str]]:
    """[task]に書かれたタスクの、名前と実行するコマンドを返す。"""
    items = settings.get("task", {})
    if not isinstance(items, dict):
        raise ConfigError(f"[task] に「名前 = コマンド」の形で指定してください: {path}")
    result = {}
    for name, value in items.items():
        if name == TASK_LIST:
            raise ConfigError(f"「{name}」は、タスクの名前には使えません: {path}")
        commands = [value] if isinstance(value, str) else value
        if (
            not isinstance(commands, list)
            or not commands
            or not all(isinstance(c, str) and c.strip() for c in commands)
        ):
            raise ConfigError(
                f"タスク「{name}」には、コマンドの文字列か、その配列を指定してください: {path}"
            )
        result[name] = commands
    return result


def load_tasks(
    config_path: str | None = None, task_path: str | None = None
) -> dict[str, list[str]]:
    """設定ファイルとtask.tomlのタスクを合わせて返す。同じ名前なら設定ファイルを優先する。"""
    result: dict[str, list[str]] = {}
    if task_path is not None:
        settings = load(task_path)
        # タスク専用のファイルなので、[task]の見出しは省略できる
        if isinstance(settings.get("task"), dict):
            settings |= settings.pop("task")
        result = tasks({"task": settings}, task_path)
    if config_path is not None:
        result |= tasks(load(config_path), config_path)
    return result


def ai_model(settings: dict) -> tuple[str, str] | None:
    """プロバイダーとモデルを返す。[ai]がなければNone。

    サブスクで使うプロバイダーだけは、モデルを省略でき、そのときは空文字列を返す。
    """
    if "ai" not in settings:
        return None
    ai = settings["ai"]
    if isinstance(ai, dict):
        provider, model = ai.get("provider"), ai.get("model")
        if model is None and provider in list(cli_model.PROVIDERS):
            return provider, ""
        if all(isinstance(v, str) and v.strip() and v.isprintable() for v in (provider, model)):
            if ":" not in provider:
                return provider.strip(), model.strip()
    raise ConfigError("設定ファイルの [ai] に provider と model を文字列で指定してください")


def unused_old_files(path: str) -> list[str]:
    """pathに設定ファイルがないときに、残っている古い設定ファイルを返す。"""
    if os.path.exists(path):
        return []
    home = os.path.expanduser("~")
    return [f"~/{n}" for n in OLD_NAMES if os.path.exists(os.path.join(home, n))]

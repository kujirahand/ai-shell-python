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

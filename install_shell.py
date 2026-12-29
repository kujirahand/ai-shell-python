"""どこからでもシェルを起動できるように、kaiコマンドをインストールする。

使い方: uv run ./install_shell.py
"""

from __future__ import annotations

import importlib.util
import os
import shlex
import shutil
import sys
from pathlib import Path

COMMAND = "kai"
# 作るファイルの先頭。このプログラムが作ったものかどうかも、これで見分ける
UNIX_HEADER = "#!/bin/sh\n# kai shell launcher\nexec "
WINDOWS_HEADER = "@echo off\r\nrem kai shell launcher\r\n"
SHELL_PATH = Path(__file__).resolve().with_name("my_shell.py")


class InstallError(Exception):
    """インストールできない。"""


def launcher(python: str, script: str, windows: bool) -> str:
    """シェルを起動するスクリプトの内容を返す。

    「uv run」を使うと、シェルから動かすコマンドのPATHまで変わってしまうので、
    仮想環境のPythonを直接呼び出す。
    """
    if windows:
        python, script = (s.replace("%", "%%") for s in (python, script))
        return f'{WINDOWS_HEADER}"{python}" "{script}" %*\r\n'
    command = f"{shlex.quote(python)} {shlex.quote(script)}"
    return f'{UNIX_HEADER}{command} "$@"\n'


def install(folder: Path, windows: bool = os.name == "nt") -> Path:
    """folderにkaiコマンドを作り、そのパスを返す。"""
    target = folder / (f"{COMMAND}.cmd" if windows else COMMAND)
    if os.path.lexists(target) and not _is_ours(target, windows):
        raise InstallError(f"別のファイルがあるので中止しました: {target}")
    text = launcher(sys.executable, str(SHELL_PATH), windows)
    # cmd.exeは、バッチファイルをOEMの文字コードで読む
    data = text.encode("oem") if os.name == "nt" else os.fsencode(text)
    folder.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    target.chmod(0o755)
    return target


def _is_ours(path: Path, windows: bool) -> bool:
    header = WINDOWS_HEADER if windows else UNIX_HEADER
    try:
        return path.read_bytes().startswith(header.encode())
    except OSError:  # フォルダや、リンク先のないリンクなど
        return False


def path_advice(target: Path) -> str | None:
    """「kai」と入力してもtargetが起動しないなら、その案内を返す。"""
    found = shutil.which(COMMAND)
    if found is None:
        return f"{target.parent} を環境変数PATHに追加してください。"
    if not os.path.samefile(found, target):
        return f"PATHの前の方に、同じ名前の別のコマンドがあります: {found}"
    return None


def main() -> int:
    if importlib.util.find_spec("rich") is None:
        print("「uv run ./install_shell.py」で実行してください。", file=sys.stderr)
        return 1
    try:
        target = install(Path.home() / ".local" / "bin")
    except (InstallError, OSError, UnicodeError) as e:
        print(f"インストールできませんでした: {e}", file=sys.stderr)
        return 1
    print(f"インストールしました: {target}")
    if advice := path_advice(target):
        print(advice)
    else:
        print(f"「{COMMAND}」と入力すると、kai shell(Kujira AI Shell)が起動します。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""AIが書いたコマンドを検査し、pluginsフォルダに保存して、実行時に読み込む。

1つのコマンドを「コマンド名.py」の1つのファイルにする。
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from ai_helper import AIError, Model

PREFIX = "cmd_"
NAME = re.compile(r"[a-z][a-z0-9_]*")
Feature = Callable[[list[str]], object]


class ImproveError(Exception):
    """コマンドを追加できない、または取り消せない。"""


# ---- AIへの依頼 ----

SYSTEM = f"""\
あなたは、Pythonで作ったシェルに新しいコマンドを追加する助手です。
利用者の欲しい機能を実現する関数を1つだけ書き、Pythonのコードだけを答えてください。

守ること:
- 関数名は「{PREFIX}コマンド名」とする。コマンド名は英小文字、数字、「_」だけを使う
- 引数は args: list[str] の1つだけとし、コマンドに続けて入力された単語を受け取る
- 結果は、表示する文字列として返す。printやinputは使わない
- 引数の誤りなどは、わかりやすい文章のValueErrorを送出する
- docstringの1行目に、使い方と説明を日本語で短く書く
- 標準ライブラリだけを使う
- importは、必ず関数の中に書く
- 関数の外には何も書かない。補助の関数が必要なら、関数の中に書く
- デコレーターは使わない
- ファイルやフォルダの削除、書き換え、作成をしない
- ネットワーク通信をしない。外部のプログラムを起動しない

見本:
def cmd_now(args: list[str]) -> str:
    \"\"\"現在の日時を表示する\"\"\"
    from datetime import datetime

    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
"""


def write_feature(model: Model, request: str, existing: list[str]) -> str:
    """新しいコマンドのコードを返す。"""
    prompt = (
        f"欲しい機能: {request}\n\n"
        f"すでにあるので使えないコマンド名: {', '.join(sorted(existing))}"
    )
    return extract_code(model.ask(prompt, system=SYSTEM))


def extract_code(answer: str) -> str:
    """返答から、コードブロックの中身だけを取り出す。"""
    blocks = re.findall(r"^```[^\n`]*\n(.*?)^```", answer, re.DOTALL | re.MULTILINE)
    if len(blocks) > 1:
        raise AIError("AIがコードを複数答えました")
    code = (blocks[0] if blocks else answer).strip("\r\n").rstrip()
    if not code.strip():
        raise AIError("AIの返答にコードがありません")
    # 画面の表示と実際の内容が違って見える文字を通さない
    if not all(c.isprintable() or c in "\n\t" for c in code):
        raise AIError("AIの返答に使えない文字が含まれています")
    return code


# ---- 検査 ----


def check(code: str) -> str:
    """受け付けられるコードかを調べ、コマンド名を返す。コードは実行しない。"""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError) as e:
        raise ImproveError(f"コードの構文に誤りがあります: {e}") from e

    names = [
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith(PREFIX)
    ]
    if len(names) != 1:
        raise ImproveError(
            f"「{PREFIX}」で始まる関数は1つだけにしてください({len(names)}個ありました)"
        )
    # 関数の外にあるコードは、読み込んだだけで動いてしまう
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        raise ImproveError("関数の外にコードがあります")
    function = tree.body[0]
    if function.name != names[0]:
        raise ImproveError(f"「{PREFIX}」で始まる関数が、別の関数の中にあります")
    if function.decorator_list:
        raise ImproveError("デコレーターは使えません")
    a = function.args
    if len(a.posonlyargs + a.args) != 1 or (
        a.vararg or a.kwarg or a.kwonlyargs or a.defaults
    ):
        raise ImproveError("関数の引数は、文字列のリスト1つだけにしてください")
    name = function.name.removeprefix(PREFIX)
    if not NAME.fullmatch(name):
        raise ImproveError(f"コマンド名に使えない文字があります: {name}")
    for module in _imported_modules(tree):
        if module not in sys.stdlib_module_names:
            raise ImproveError(f"標準ライブラリではないモジュールを使っています: {module}")
    return name


RISKY_MODULES = {
    "asyncio", "ctypes", "ftplib", "http", "imaplib", "importlib", "multiprocessing",
    "poplib", "runpy", "shutil", "smtplib", "socket", "socketserver", "ssl",
    "subprocess", "tempfile", "urllib", "webbrowser", "xmlrpc",
}  # fmt: skip
RISKY_NAMES = {
    "__import__", "compile", "eval", "exec", "execv", "execve", "fork", "kill",
    "mkdir", "makedirs", "popen", "remove", "removedirs", "rename", "rmdir", "rmtree",
    "spawnv", "startfile", "symlink_to", "system", "touch", "truncate", "unlink",
    "write_bytes", "write_text",
}  # fmt: skip


def find_risks(code: str) -> list[str]:
    """ファイルの変更や通信などをしそうな箇所を返す。すべては見つけられない。"""
    tree = ast.parse(code)
    risks = {f"import {m}" for m in _imported_modules(tree) if m in RISKY_MODULES}
    for node in ast.walk(tree):
        name = getattr(node, "id", None) or getattr(node, "attr", None)
        if name in RISKY_NAMES:
            risks.add(name)
        if isinstance(node, ast.ImportFrom):
            risks |= {alias.name for alias in node.names if alias.name in RISKY_NAMES}
        if isinstance(node, ast.Call) and _opens_for_writing(node):
            risks.add("open(書き込み)")
    return sorted(risks)


def _opens_for_writing(call: ast.Call) -> bool:
    name = getattr(call.func, "id", None) or getattr(call.func, "attr", None)
    if name != "open":
        return False
    values = [*call.args, *(k.value for k in call.keywords if k.arg == "mode")]
    modes = [v.value for v in values if isinstance(v, ast.Constant)]
    return any(isinstance(m, str) and re.fullmatch(r"[rbt]*[wax+][rwbt+]*", m) for m in modes)


def _imported_modules(tree: ast.AST) -> set[str]:
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            modules.add("." if node.level else node.module.split(".")[0])
    return modules


# ---- pluginsフォルダの読み書き ----

# improveで追加したファイルの1行目。数字は追加した順で、undoが使う
HEADER = re.compile(r"# improve: (\d+) [^\n]*\n")


class Added(NamedTuple):
    name: str
    code: str
    number: int


class PluginFolder:
    """pathのフォルダにあるコマンド。取り消したものは、隣のbackupフォルダに残す。

    ファイルは使うたびに調べて読むので、起動中に追加や修正をしても反映される。
    """

    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.backup_folder = self.path.parent / "backup"

    def names(self) -> list[str]:
        """コマンド名の一覧。コードは読み込まない。"""
        return sorted(
            file.stem
            for file in self.path.glob("*.py")
            if NAME.fullmatch(file.stem) and file.is_file()
        )

    def load(self, name: str) -> Feature:
        """コマンドの関数を返す。読み込めなければImproveError。"""
        file = self._file(name)
        try:
            scope: dict[str, object] = {"__name__": f"plugins.{name}"}
            exec(compile(self._read(name), str(file), "exec"), scope)
        except (Exception, SystemExit) as e:
            message = f"{file.name}を読み込めません: {type(e).__name__}: {e}"
            raise ImproveError(message) from e
        function = scope.get(PREFIX + name)
        if not callable(function):
            raise ImproveError(f"{file.name}に関数 {PREFIX}{name} がありません")
        return function

    def describe(self, name: str) -> str:
        """関数のdocstringの1行目。helpを表示するだけでコードが動かないようにする。"""
        try:
            tree = ast.parse(self._read(name))
        except (OSError, SyntaxError, ValueError):
            return "(読み込めません)"
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == PREFIX + name:
                lines = (ast.get_docstring(node) or "").strip().splitlines()
                return lines[0] if lines else "(説明なし)"
        return "(読み込めません)"

    def add(self, code: str) -> str:
        """新しいファイルに保存し、コマンド名を返す。読み込めなければ残さない。"""
        name = check(code)
        last = self.last_added()
        number = last.number + 1 if last else 1
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.path.mkdir(exist_ok=True)
        file = self._file(name)
        output = open(file, "x", encoding="utf-8")  # すでにあるものは上書きしない
        try:
            with output:
                output.write(f"# improve: {number} {now}\n{code}\n")
            self.load(name)
        except BaseException:  # Ctrl+Cで中断したときも、途中の状態を残さない
            file.unlink()
            raise
        return name

    def last_added(self) -> Added | None:
        """最後にimproveで追加したもの。手で書いたファイルは含まない。"""
        added = []
        for name in self.names():
            source = self._file(name).read_text(encoding="utf-8", errors="replace")
            if header := HEADER.match(source):
                added.append(Added(name, source[header.end() :], int(header[1])))
        return max(added, key=lambda item: item.number, default=None)

    def remove(self, name: str) -> None:
        """backupフォルダに複製してから削除する。"""
        file = self._file(name)
        self._backup(name, file.read_bytes())
        file.unlink()

    def _file(self, name: str) -> Path:
        return self.path / f"{name}.py"

    def _read(self, name: str) -> str:
        # エディターによっては先頭にBOMが付き、そのままでは構文の誤りになる
        return self._file(name).read_text(encoding="utf-8-sig")

    def _backup(self, name: str, data: bytes) -> None:
        self.backup_folder.mkdir(exist_ok=True)
        now = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        number = 0
        while True:  # 時刻が同じになる環境があるので、重なったら番号を付ける
            suffix = f"_{number}" if number else ""
            try:
                with open(self.backup_folder / f"{name}_{now}{suffix}.py", "xb") as f:
                    f.write(data)
                return
            except FileExistsError:
                number += 1

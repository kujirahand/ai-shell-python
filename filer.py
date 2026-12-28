"""OSの種類に関係なく使えるファイル操作のコマンド。

どの関数も、引数のリストと確認用の関数を受け取り、結果を文字列で返す。
失敗したときは、FilerErrorかOSErrorを送出する。
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import NamedTuple

DEFAULT_TREE_DEPTH = 3
DEFAULT_VIEW_LINES = 20

Confirm = Callable[[str], str]


class FilerError(Exception):
    """ファイル操作の失敗。"""


class UsageError(FilerError):
    """引数の誤り。"""


# ---- 表示するコマンド ----


def ls(args: list[str], confirm: Confirm) -> str:
    [path] = _paths(args, 0, 1) or ["."]
    if os.path.isdir(path):
        with os.scandir(path) as entries:
            items = [(entry.name, entry.path) for entry in entries]
    else:
        items = [(path, path)]
    rows = []
    for name, full in _folders_first(items):
        info = os.lstat(full)
        size = f"{info.st_size:,}" if stat.S_ISREG(info.st_mode) else "-"
        updated = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M")
        rows.append((size, updated, _label(name, full)))
    width = max((len(size) for size, _, _ in rows), default=0)
    return "\n".join(f"{size:>{width}}  {date}  {name}" for size, date, name in rows)


def tree(args: list[str], confirm: Confirm) -> str:
    depth, args = _number_option(args, "-L", DEFAULT_TREE_DEPTH)
    [root] = _paths(args, 0, 1) or ["."]
    lines = [root]

    def walk(folder: str, indent: str, rest: int) -> None:
        with os.scandir(folder) as entries:
            items = _folders_first([(entry.name, entry.path) for entry in entries])
        for i, (name, full) in enumerate(items):
            last = i == len(items) - 1
            lines.append(f"{indent}{'└── ' if last else '├── '}{_label(name, full)}")
            # リンクをたどると循環することがあるので、中には入らない
            if rest > 1 and os.path.isdir(full) and not os.path.islink(full):
                below = indent + ("    " if last else "│   ")
                try:
                    walk(full, below, rest - 1)
                except OSError as e:
                    lines.append(f"{below}[読めません: {e.strerror}]")

    walk(root, "", depth)
    return "\n".join(lines)


def view(args: list[str], confirm: Confirm) -> str:
    count, args = _number_option(args, "-n", DEFAULT_VIEW_LINES)
    [path] = _paths(args, 1, 1)
    _require_exists(path)
    if not os.path.isfile(path):
        raise FilerError(f"{path}: ファイルではありません")
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        lines = list(islice(f, count + 1))
    if any("\0" in line for line in lines):
        raise FilerError(f"{path}: テキストファイルではありません")
    lines = [line.removesuffix("\n") for line in lines]
    shown = [f"{i:5}  {line}" for i, line in enumerate(lines[:count], 1)]
    if len(lines) > count:
        shown.append(f"... 続きがあります(行数の指定: view -n 行数 {path})")
    return "\n".join(shown)


# ---- 変更するコマンド ----


def cp(args: list[str], confirm: Confirm) -> str:
    source, target = _source_and_target(args)
    if os.path.isdir(source):
        _refuse_inside_itself(source, target)
        shutil.copytree(source, target, symlinks=True)
    else:
        shutil.copy2(source, target)
    return f"コピーしました: {source} -> {target}"


def mv(args: list[str], confirm: Confirm) -> str:
    source, target = _source_and_target(args)
    if os.path.isdir(source) and not os.path.islink(source):
        _refuse_inside_itself(source, target)
    shutil.move(source, target)
    return f"移動しました: {source} -> {target}"


def rm(args: list[str], confirm: Confirm) -> str:
    [path] = _paths(args, 1, 1)
    if os.path.basename(path) in (".", ".."):
        raise FilerError(f"{path}: 「.」や「..」で終わる指定では削除できません")
    _require_exists(path)

    is_folder = os.path.isdir(path) and not os.path.islink(path)
    if is_folder and _is_same_or_parent(path, os.getcwd()):
        raise FilerError(f"{path}: 作業フォルダを含むフォルダは削除できません")

    if os.path.islink(path):
        message = f"リンク {path} を削除します(リンク先は残ります)。"
    elif is_folder:
        message = f"フォルダ {path} を削除します。中身もすべて消えます。"
    else:
        message = f"ファイル {path} を削除します。"
    if not _confirmed(confirm, message):
        raise FilerError("削除を中止しました")

    if is_folder:
        shutil.rmtree(path)
    else:
        os.unlink(path)
    return f"削除しました: {path}"


def mkdir(args: list[str], confirm: Confirm) -> str:
    [path] = _paths(args, 1, 1)
    if os.path.lexists(path):
        raise FilerError(f"{path}: 同じ名前がすでにあります")
    os.mkdir(path)
    return f"フォルダを作りました: {path}"


class Command(NamedTuple):
    run: Callable[[list[str], Confirm], str]
    usage: str
    description: str


COMMANDS: dict[str, Command] = {
    "ls": Command(ls, "ls [パス]", "一覧を、サイズと更新日時を付けて表示する"),
    "tree": Command(
        tree,
        "tree [-L 階層数] [フォルダ]",
        f"フォルダの階層を表示する(省略時は{DEFAULT_TREE_DEPTH}階層)",
    ),
    "view": Command(
        view,
        "view [-n 行数] ファイル",
        f"テキストの先頭を行番号付きで表示する(省略時は{DEFAULT_VIEW_LINES}行)",
    ),
    "cp": Command(cp, "cp 元 先", "ファイルやフォルダをコピーする(上書きしない)"),
    "mv": Command(mv, "mv 元 先", "ファイルやフォルダを移動する(上書きしない)"),
    "rm": Command(rm, "rm パス", "確認してから、ファイルやフォルダを削除する"),
    "mkdir": Command(mkdir, "mkdir フォルダ", "フォルダを作る"),
}


# ---- 補助の関数 ----


def _paths(args: list[str], least: int, most: int) -> list[str]:
    """引数の数を調べ、パスとして整えて返す。"""
    for arg in args:
        if arg.startswith("-"):
            raise UsageError(f"{arg}: 使えないオプションです")
    if not least <= len(args) <= most:
        raise UsageError("引数の数が違います")
    return [_clean(arg) for arg in args]


def _clean(path: str) -> str:
    """~を展開し、末尾の区切り文字を取り除く。

    「link/」のままだと、リンクではなくリンク先を指してしまう。
    """
    if not path:
        raise UsageError("パスが空です")
    path = os.path.expanduser(path)
    separators = os.sep + (os.altsep or "")
    drive, rest = os.path.splitdrive(path)
    return drive + (rest.rstrip(separators) or rest[:1])


def _number_option(args: list[str], name: str, default: int) -> tuple[int, list[str]]:
    """「-n 10」のような数の指定を取り出し、残りの引数と一緒に返す。"""
    if name not in args:
        return default, args
    i = args.index(name)
    value = args[i + 1] if i + 1 < len(args) else ""
    if not value.isdecimal() or int(value) < 1:
        raise UsageError(f"{name} には1以上の整数を指定してください")
    return int(value), args[:i] + args[i + 2 :]


def _source_and_target(args: list[str]) -> tuple[str, str]:
    """cpとmvの引数を調べる。行き先がフォルダなら、その中を行き先にする。"""
    source, target = _paths(args, 2, 2)
    _require_exists(source)
    if os.path.isdir(target):
        target = os.path.join(target, os.path.basename(os.path.abspath(source)))
    elif args[1].endswith((os.sep, os.altsep or os.sep)):
        raise FilerError(f"{args[1]}: フォルダがありません")
    # existsでは、リンク先のないリンクを見落とす
    if os.path.lexists(target):
        raise FilerError(f"{target}: 同じ名前がすでにあります")
    parent = os.path.dirname(target)
    if parent and not os.path.isdir(parent):
        raise FilerError(f"{parent}: フォルダがありません")
    return source, target


def _require_exists(path: str) -> None:
    if not os.path.lexists(path):
        raise FilerError(f"{path}: 見つかりません")


def _refuse_inside_itself(source: str, target: str) -> None:
    if _is_same_or_parent(source, os.path.dirname(target) or "."):
        raise FilerError(f"{source}: 自分自身の中には入れられません")


def _is_same_or_parent(folder: str, path: str) -> bool:
    """folderが、pathと同じか、その上位のフォルダならTrue。"""
    # 大文字と小文字を区別しない環境もあるので、文字列では比べない
    real = Path(os.path.realpath(path))
    return any(os.path.samefile(folder, p) for p in (real, *real.parents))


def _folders_first(items: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return sorted(items, key=lambda x: (not os.path.isdir(x[1]), x[0].lower(), x[0]))


def _label(name: str, path: str) -> str:
    if os.path.islink(path):
        return f"{name} -> {os.readlink(path)}"
    return name + os.sep if os.path.isdir(path) else name


def _confirmed(confirm: Confirm, message: str) -> bool:
    try:
        answer = confirm(f"{message}よろしいですか? [y/N] ")
    except EOFError:  # Ctrl+D
        return False
    return answer.strip().lower() in ("y", "yes")

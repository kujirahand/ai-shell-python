"""OSの種類に関係なく使えるファイル操作のコマンド。

どの関数も、引数のリストと確認用の関数を受け取り、結果を文字列で返す。
失敗したときは、FilerErrorかOSErrorを送出する。
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
from collections.abc import Callable
from datetime import datetime
from functools import partial
from itertools import islice
from pathlib import Path
from typing import NamedTuple

import prompt
import ui
from ui import DELETE, Question, Segment, Styled

DEFAULT_TREE_DEPTH = 3
DEFAULT_VIEW_LINES = 20
MAX_HIGHLIGHT_CHARS = 100_000

Confirm = Callable[[str], str]


class FilerError(Exception):
    """ファイル操作の失敗。"""


class UsageError(FilerError):
    """引数の誤り。"""


# ---- 表示するコマンド ----


LS_OPTIONS = "aAl1hdrRtS"


class Entry(NamedTuple):
    """lsで並べる1件。"""

    name: str
    path: str
    info: os.stat_result


def ls(args: list[str], confirm: Confirm) -> str:
    options, paths = _flags(args, LS_OPTIONS)
    paths = paths or ["."]
    if "d" in options:
        sections = [("", _ls_entries([(path, path) for path in paths], options))]
    elif "R" in options:
        sections = _ls_recursive(paths, options)
    elif len(paths) == 1 and os.path.isdir(paths[0]):
        sections = [("", _ls_folder(paths[0], options))]
    else:  # 複数のときは、フォルダの中身ではなく、指定されたもの自身を並べる
        sections = [("", _ls_entries([(path, path) for path in paths], options))]

    texts = []
    shows: list[Callable[[], None]] = []
    for title, content in sections:
        if isinstance(content, str):  # 読めなかったフォルダ
            text, show = content, partial(ui.show_lines, [[(content, prompt.RED)]])
        else:
            text, show = _ls_format(content, options)
        if title:
            text = f"{title}:\n{text}" if text else f"{title}:"
        texts.append(text)
        shows.append(show)

    def show_all() -> None:
        for i, ((title, _), show) in enumerate(zip(sections, shows)):
            if i:
                print()
            if title:
                ui.show_lines([[(f"{title}:", prompt.BOLD_BLUE)]])
            show()

    return Styled("\n\n".join(texts), show_all)


def ll(args: list[str], confirm: Confirm) -> str:
    return ls(["-l", *args], confirm)


def _ls_folder(folder: str, options: str) -> list[Entry]:
    with os.scandir(folder) as entries:
        items = [(entry.name, entry.path) for entry in entries]
    if "a" not in options and "A" not in options:
        items = [item for item in items if not item[0].startswith(".")]
    if "a" in options:
        items += [(name, os.path.join(folder, name)) for name in (".", "..")]
    return _ls_entries(items, options)


def _ls_entries(items: list[tuple[str, str]], options: str) -> list[Entry]:
    """名前とパスの組を、指定された順に並べて返す。"""
    entries = [Entry(name, path, os.lstat(path)) for name, path in _folders_first(items)]
    order = [option for option in options if option in "tS"]
    if order and order[-1] == "t":  # 両方あるときは、後の指定に従う
        entries.sort(key=lambda entry: -entry.info.st_mtime_ns)
    elif order:
        entries.sort(key=lambda entry: -entry.info.st_size)
    return entries[::-1] if "r" in options else entries


def _ls_recursive(
    paths: list[str], options: str
) -> list[tuple[str, list[Entry] | str]]:
    """下の階層も含めた、見出しと一覧の組を返す。"""
    sections: list[tuple[str, list[Entry] | str]] = []
    files = [(path, path) for path in paths if not os.path.isdir(path)]
    if files:
        sections.append(("", _ls_entries(files, options)))
    folders = [(path, path) for path in paths if os.path.isdir(path)]
    rest = [entry.path for entry in _ls_entries(folders, options)][::-1]
    top = set(rest)
    while rest:
        folder = rest.pop()
        try:
            entries = _ls_folder(folder, options)
        except OSError as e:
            if folder in top:
                raise
            sections.append((folder, f"[読めません: {e.strerror}]"))
            continue
        sections.append((folder, entries))
        # リンクをたどると循環することがあるので、中には入らない
        below = [e.path for e in entries if e.name not in (".", "..")]
        rest += [path for path in reversed(below) if _is_real_folder(path)]
    return sections


def _ls_format(entries: list[Entry], options: str) -> tuple[str, Callable[[], None]]:
    """一覧の文字列と、画面に表示する関数を返す。"""
    labels = [_label(entry.name, entry.path) for entry in entries]
    if "1" in options:
        return "\n".join(map(_text, labels)), partial(ui.show_lines, labels)

    columns = [
        ui.Column("サイズ", prompt.YELLOW, right=True),
        ui.Column("更新日時", prompt.DIM),
    ]
    details: list[list[str]] = [[] for _ in entries]
    if "l" in options:
        columns = [
            ui.Column("権限", prompt.GREEN),
            ui.Column("リンク数", prompt.DIM, right=True),
            ui.Column("所有者", prompt.CYAN),
            ui.Column("グループ", prompt.CYAN),
            *columns,
        ]
        details = [
            [stat.filemode(e.info.st_mode), str(e.info.st_nlink), *_owner(e.info)]
            for e in entries
        ]

    rows = []
    screen_rows = []
    for entry, detail in zip(entries, details):
        size = screen_size = "-"
        if stat.S_ISREG(entry.info.st_mode):
            screen_size = _readable_size(entry.info.st_size)
            size = screen_size if "h" in options else f"{entry.info.st_size:,}"
        updated = datetime.fromtimestamp(entry.info.st_mtime).strftime("%Y-%m-%d %H:%M")
        rows.append([*detail, size, updated])
        screen_rows.append([*detail, screen_size, updated])
    text = "\n".join(
        "  ".join([*cells, _text(label)])
        for cells, label in zip(ui.align(columns, rows), labels)
    )
    return text, partial(ui.show_table, columns, screen_rows, labels)


def _owner(info: os.stat_result) -> tuple[str, str]:
    """所有者とグループの名前。名前がなければ番号、Windowsでは「-」。"""
    try:
        import grp
        import pwd
    except ImportError:
        return "-", "-"
    try:
        user = pwd.getpwuid(info.st_uid).pw_name
    except KeyError:
        user = str(info.st_uid)
    try:
        group = grp.getgrgid(info.st_gid).gr_name
    except KeyError:
        group = str(info.st_gid)
    return user, group


def tree(args: list[str], confirm: Confirm) -> str:
    depth, args = _number_option(args, "-L", DEFAULT_TREE_DEPTH)
    [root] = _paths(args, 0, 1) or ["."]
    lines: list[list[Segment]] = [[(root, prompt.BOLD_BLUE)]]

    def walk(folder: str, indent: str, rest: int) -> None:
        with os.scandir(folder) as entries:
            items = _folders_first([(entry.name, entry.path) for entry in entries])
        for i, (name, full) in enumerate(items):
            last = i == len(items) - 1
            branch = indent + ("└── " if last else "├── ")
            lines.append([(branch, prompt.DIM), *_label(name, full)])
            # リンクをたどると循環することがあるので、中には入らない
            if rest > 1 and os.path.isdir(full) and not os.path.islink(full):
                below = indent + ("    " if last else "│   ")
                try:
                    walk(full, below, rest - 1)
                except OSError as e:
                    message = f"[読めません: {e.strerror}]"
                    lines.append([(below, prompt.DIM), (message, prompt.RED)])

    walk(root, "", depth)
    text = "\n".join(_text(line) for line in lines)
    return Styled(text, lambda: ui.show_lines(lines))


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
    note = ""
    if len(lines) > count:
        note = f"... 続きがあります(行数の指定: view -n 行数 {path})"
        shown.append(note)
    text = "\n".join(shown)
    code = "\n".join(lines[:count])  # 末尾に改行を付けると、行番号が1つ多くなる
    if not lines or len(code) > MAX_HIGHLIGHT_CHARS:  # 大きいと色分けに時間がかかる
        return text
    return Styled(text, lambda: ui.show_source(code, path, note))


# ---- 変更するコマンド ----


def cp(args: list[str], confirm: Confirm) -> str:
    pairs = _sources_and_targets(args)
    for source, target in pairs:
        if os.path.isdir(source):
            _refuse_inside_itself(source, target)
    messages = []
    for source, target in pairs:
        with _report_done(messages):
            if os.path.isdir(source):
                shutil.copytree(source, target, symlinks=True)
            else:
                shutil.copy2(source, target)
        messages.append(f"コピーしました: {source} -> {target}")
    return "\n".join(messages)


def mv(args: list[str], confirm: Confirm) -> str:
    pairs = _sources_and_targets(args)
    for source, target in pairs:
        if _is_real_folder(source):
            _refuse_inside_itself(source, target)
    messages = []
    for source, target in pairs:
        with _report_done(messages):
            shutil.move(source, target)
        messages.append(f"移動しました: {source} -> {target}")
    return "\n".join(messages)


def rm(args: list[str], confirm: Confirm) -> str:
    options, paths = _flags(args, "frR")
    if not paths:
        raise UsageError("引数の数が違います")
    force = "f" in options
    paths = list(dict.fromkeys(paths))  # 重複を除く
    if force:  # ないものは、エラーにせず無視する
        paths = [path for path in paths if os.path.lexists(path)]
    for path in paths:
        if os.path.basename(path) in (".", ".."):
            raise FilerError(f"{path}: 「.」や「..」で終わる指定では削除できません")
        _require_exists(path)
        if _is_real_folder(path) and _is_same_or_parent(path, os.getcwd()):
            raise FilerError(f"{path}: 作業フォルダを含むフォルダは削除できません")
        # 確認しないので、フォルダは -r で明示されたときだけ削除する
        if force and _is_real_folder(path) and not set(options) & set("rR"):
            raise FilerError(f"{path}: フォルダを確認せずに削除するには -rf を指定します")

    if not force:
        _confirm_removal(paths, confirm)

    messages = []
    removed = []  # 画面に表示する、種類とパスの組
    for path in paths:
        if not os.path.lexists(path):
            continue  # 先に削除したフォルダの中にあった
        kind = _kind(path)  # 削除すると調べられなくなる
        with _report_done(messages):
            if _is_real_folder(path):
                shutil.rmtree(path)
            else:
                os.unlink(path)
        messages.append(f"削除しました: {path}")
        removed.append((kind, path))
    return Styled("\n".join(messages), partial(ui.show_removed, removed))


def _kind(path: str) -> str:
    if os.path.islink(path):
        return "リンク"
    return "フォルダ" if os.path.isdir(path) else "ファイル"


def _confirm_removal(paths: list[str], confirm: Confirm) -> None:
    targets = [_describe_target(path) for path in paths]
    if len(targets) == 1:
        message = f"{targets[0]}を削除します。"
    else:
        listing = "".join(f"  {target}\n" for target in targets)
        message = f"{listing}以上の{len(targets)}件を削除します。"
    if not confirmed(confirm, message, DELETE):
        raise FilerError("削除を中止しました")


def _describe_target(path: str) -> str:
    if os.path.islink(path):
        return f"リンク {path} (リンク先は残ります)"
    if os.path.isdir(path):
        return f"フォルダ {path} (中身もすべて消えます)"
    return f"ファイル {path} "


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
    "ls": Command(
        ls,
        f"ls [-{LS_OPTIONS}] [パス...]",
        "一覧を、サイズと更新日時を付けて表示する"
        "(-A: 隠しファイルも、-a: さらに . と .. も、-l: 権限と所有者も、-1: 名前だけ、"
        "-h: 読みやすい単位、-d: フォルダ自身、-R: 下の階層も、"
        "-t: 新しい順、-S: 大きい順、-r: 逆順)",
    ),
    "ll": Command(
        ll,
        f"ll [-{LS_OPTIONS}] [パス...]",
        "一覧を、権限と所有者も付けて表示する(ls -l と同じ)",
    ),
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
    "cp": Command(cp, "cp 元... 先", "ファイルやフォルダをコピーする(上書きしない)"),
    "mv": Command(mv, "mv 元... 先", "ファイルやフォルダを移動する(上書きしない)"),
    "rm": Command(
        rm,
        "rm [-frR] パス...",
        "確認してから、ファイルやフォルダを削除する"
        "(-f: 確認せず、ないものは無視する。フォルダには -rf)",
    ),
    "mkdir": Command(mkdir, "mkdir フォルダ", "フォルダを作る"),
}


# ---- 補助の関数 ----


def _paths(args: list[str], least: int, most: int | None = None) -> list[str]:
    """引数の数を調べ、パスとして整えて返す。"""
    for arg in args:
        if arg.startswith("-"):
            raise UsageError(f"{arg}: 使えないオプションです")
    if len(args) < least or (most is not None and len(args) > most):
        raise UsageError("引数の数が違います")
    return [_clean(arg) for arg in args]


def _flags(args: list[str], allowed: str) -> tuple[str, list[str]]:
    """「-lA」のような1文字のオプションを取り出し、パスと一緒に返す。

    「--」より後は、「-」で始まっていてもパスとして扱う。
    """
    options = ""
    paths = []
    for i, arg in enumerate(args):
        if arg == "--":
            paths += args[i + 1 :]
            break
        if arg.startswith("-") and arg != "-":
            for option in arg[1:]:
                if option not in allowed:
                    raise UsageError(f"{arg}: 使えないオプションです")
            options += arg[1:]
        else:
            paths.append(arg)
    return options, [_clean(path) for path in paths]


def _clean(path: str) -> str:
    """末尾の区切り文字を取り除く。

    「link/」のままだと、リンクではなくリンク先を指してしまう。
    """
    if not path:
        raise UsageError("パスが空です")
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


def _sources_and_targets(args: list[str]) -> list[tuple[str, str]]:
    """cpとmvの引数を調べ、元と行き先の組を返す。何も変更しないうちに誤りを見つける。

    行き先がフォルダなら、その中を行き先にする。
    """
    *sources, folder = _paths(args, 2)
    is_folder = os.path.isdir(folder)
    if not is_folder:
        if len(sources) > 1:
            raise FilerError(f"{folder}: 複数を指定するときの行き先はフォルダだけです")
        if args[-1].endswith((os.sep, os.altsep or os.sep)):
            raise FilerError(f"{args[-1]}: フォルダがありません")
        parent = os.path.dirname(folder)
        if parent and not os.path.isdir(parent):
            raise FilerError(f"{parent}: フォルダがありません")

    pairs = []
    used = set()
    for source in sources:
        _require_exists(source)
        target = folder
        if is_folder:
            name = os.path.basename(os.path.abspath(source))
            target = os.path.join(folder, name)
        # existsでは、リンク先のないリンクを見落とす
        if os.path.lexists(target) or target in used:
            raise FilerError(f"{target}: 同じ名前がすでにあります")
        used.add(target)
        pairs.append((source, target))
    return pairs


@contextlib.contextmanager
def _report_done(messages: list[str]):
    """途中で失敗したときに、そこまでに終わった分をエラーに含める。"""
    try:
        yield
    except OSError as e:
        if not messages:
            raise
        done = "".join(f"\n  {message}" for message in messages)
        raise FilerError(f"{describe(e)}\nここまでの結果:{done}") from e


def describe(error: OSError) -> str:
    where = f"{error.filename}: " if error.filename else ""
    return f"{where}{error.strerror or error}"


def _is_real_folder(path: str) -> bool:
    return os.path.isdir(path) and not os.path.islink(path)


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


def _label(name: str, path: str) -> list[Segment]:
    """名前を、種類に応じた色を付けて返す。"""
    if os.path.islink(path):
        color = prompt.CYAN if os.path.exists(path) else prompt.RED
        return [(name, color), (f" -> {os.readlink(path)}", prompt.DIM)]
    if os.path.isdir(path):
        return [(name + os.sep, prompt.BOLD_BLUE)]
    # Windowsでは、すべてのファイルが実行できると判定される
    if os.name != "nt" and os.path.isfile(path) and os.access(path, os.X_OK):
        return [(name, prompt.GREEN)]
    return [(name, "")]


def _text(segments: list[Segment]) -> str:
    return "".join(text for text, _ in segments)


def _readable_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024
        if value < 1023.95 or unit == "TB":  # 「1024.0 KB」にならないようにする
            break
    return f"{value:.1f} {unit}"


def confirmed(confirm: Confirm, message: str, kind: str | None = None) -> bool:
    """yかyesと答えたときだけTrueを返す。"""
    try:
        answer = confirm(Question(message, kind))
    except EOFError:  # Ctrl+D
        return False
    return answer.strip().lower() in ("y", "yes")

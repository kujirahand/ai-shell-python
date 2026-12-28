"""自分専用のシェル。入力を読み、解釈し、実行する流れを繰り返す。"""

from __future__ import annotations

import locale
import os
import shlex
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass

import completer
import filer
import line_editor
import prompt
from history import History

EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_CANNOT_EXECUTE = 126
EXIT_NOT_FOUND = 127
EXIT_INTERRUPTED = 130

# 記録するエラー出力の上限。大量に出力するコマンドでメモリを使い切らないため
MAX_STDERR_BYTES = 64 * 1024


@dataclass(frozen=True)
class Failure:
    """最後に失敗したコマンドの情報。"""

    line: str
    status: int
    stderr: str


def split_line(line: str) -> list[str]:
    """1行を引数のリストに分ける。引用符が閉じていなければValueError。"""
    lexer = shlex.shlex(line, posix=True, punctuation_chars=False)
    lexer.whitespace_split = True
    lexer.commenters = ""
    if os.name == "nt":
        lexer.escape = ""  # C:\work のようなパスをそのまま入力できるようにする
    return list(lexer)


class Shell:
    """シェルの本体。

    confirm は確認の入力に使う関数で、質問文を受け取り、答えの文字列を返す。
    history_path は履歴を保存するファイルで、Noneなら保存しない。
    """

    def __init__(
        self,
        confirm: Callable[[str], str] = input,
        history_path: str | None = None,
    ) -> None:
        self.confirm = confirm
        self.running = True
        self.last_status = 0
        self.last_failure: Failure | None = None
        self.history = History(history_path)
        self.aliases: dict[str, str] = {}
        self._paint = prompt.plain
        self._two_line_prompt = False
        self._stderr = bytearray()  # 実行中のコマンドのエラー出力
        # コマンド名: (関数, 使い方, 説明)
        self.builtins: dict[str, tuple[Callable[[list[str]], int], str, str]] = {
            "cd": (self._cd, "cd [フォルダ]", "作業フォルダを移動する(省略時はホーム)"),
            "pwd": (self._pwd, "pwd", "作業フォルダを表示する"),
            "history": (self._history, "history", "入力の履歴を表示する"),
            "alias": (self._alias, 'alias [名前="コマンド"]', "コマンドに別名を付ける"),
            "help": (self._help, "help", "コマンドの一覧を表示する"),
            "exit": (self._exit, "exit [終了コード]", "シェルを終了する"),
        }

    # ---- 入力のループ ----

    def prompt(self) -> str:
        try:
            branch = prompt.git_branch(os.getcwd())
        except OSError:
            branch = None
        return prompt.build(
            self._display_cwd(), branch, self.last_status, self._paint
        )

    def run_config(self, path: str) -> None:
        """設定ファイルのコマンドを順に実行する。誤りがあっても続ける。"""
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            return
        except OSError as e:
            self.error(f"設定ファイルを読めません: {path}: {e.strerror}")
            return
        for number, line in enumerate(lines, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            self.last_status = 0
            if self.run_line(line) != 0 and self.running:
                self.error(f"設定ファイルの{number}行目が失敗しました: {line}")
            if not self.running:  # exitが書かれていた
                return
        self.last_status = 0

    def command_names(self) -> list[str]:
        """シェル自身が持つコマンドの名前。"""
        return [*self.builtins, *filer.COMMANDS, *self.aliases]

    def _setup_input(self) -> None:
        try:
            self.history.load()
        except OSError as e:
            self.error(f"履歴を読めません: {e.strerror}")
        has_readline = line_editor.install(
            lambda line: completer.complete(line, self.command_names()),
            self.history.lines,
        )
        if prompt.use_color():
            # libeditは色付きのプロンプトを正しく扱えない(色が消えるか、表示が
            # 崩れる)ので、色付きの部分は入力とは別の行に自分で表示する
            self._two_line_prompt = has_readline and line_editor.IS_LIBEDIT
            if has_readline and not self._two_line_prompt:
                self._paint = prompt.colored_for_readline
            else:
                self._paint = prompt.colored

    def _read_line(self) -> str:
        text = self.prompt()
        if self._two_line_prompt:
            print(text.removesuffix(prompt.MARK))
            text = prompt.MARK
        return input(text)

    def _add_history(self, line: str) -> None:
        if not self.history.add(line):
            return
        line_editor.add_history(line)
        try:
            self.history.save(line)
        except OSError as e:
            self.error(f"履歴を保存できません: {e.strerror}")
            self.history.path = None  # 入力のたびに同じエラーを出さない

    def loop(self) -> int:
        """終了するまで入力と実行を繰り返し、シェルの終了コードを返す。"""
        self._setup_input()
        while self.running:
            try:
                line = self._read_line()
            except EOFError:  # Ctrl+D
                print()
                break
            except KeyboardInterrupt:  # Ctrl+C
                print()
                continue
            self._add_history(line)
            self.run_line(line)
        return self.last_status

    # ---- 1行の実行 ----

    def run_line(self, line: str) -> int:
        """1行を実行して終了コードを返す。例外が起きても外には出さない。"""
        self._stderr.clear()
        try:
            args = split_line(line)
            if not args:
                return self.last_status
            status = self._execute(args)
        except KeyboardInterrupt:
            print()
            status = EXIT_INTERRUPTED
        except ValueError as e:
            self.error(f"入力を解釈できません: {e}")
            status = EXIT_USAGE
        except Exception as e:
            self.error(f"{type(e).__name__}: {e}")
            status = EXIT_ERROR
        self.last_status = status
        if status != 0:
            stderr = self._stderr.decode(_encoding(), errors="replace")
            self.last_failure = Failure(line, status, stderr)
        return status

    def error(self, message: str) -> None:
        """シェル自身のエラーを表示し、失敗の情報としても記録する。"""
        text = f"myshell: {message}\n"
        print(text, end="", file=sys.stderr, flush=True)
        self._record_stderr(text.encode(_encoding(), errors="replace"))

    def _expand_alias(self, args: list[str]) -> list[str]:
        """先頭の単語を別名から元に戻す。同じ別名は一度だけ使い、循環を防ぐ。"""
        used = set()
        while args[0] in self.aliases and args[0] not in used:
            used.add(args[0])
            args = split_line(self.aliases[args[0]]) + args[1:]
        return args

    def _execute(self, args: list[str]) -> int:
        args = self._expand_alias(args)
        builtin = self.builtins.get(args[0])
        if builtin:
            return builtin[0](args[1:])
        if args[0] in filer.COMMANDS:
            return self._run_filer(args)
        return self._run_external(args)

    def _run_filer(self, args: list[str]) -> int:
        name = args[0]
        command = filer.COMMANDS[name]
        try:
            result = command.run(args[1:], self.confirm)
        except filer.UsageError as e:
            self.error(f"{name}: {e}(使い方: {command.usage})")
            return EXIT_USAGE
        except filer.FilerError as e:
            self.error(f"{name}: {e}")
            return EXIT_ERROR
        except OSError as e:
            where = f"{e.filename}: " if e.filename else ""
            self.error(f"{name}: {where}{e.strerror or e}")
            return EXIT_ERROR
        if result:
            print(result)
        return 0

    def _run_external(self, args: list[str]) -> int:
        # Windowsの.cmdなども見つけられるように、実体のパスを調べてから起動する
        path = shutil.which(args[0])
        if path is None:
            if os.path.dirname(args[0]) and os.path.exists(args[0]):
                self.error(f"{args[0]}: 実行できません")
                return EXIT_CANNOT_EXECUTE
            self.error(f"{args[0]}: コマンドが見つかりません")
            return EXIT_NOT_FOUND

        sys.stdout.flush()
        try:
            process = subprocess.Popen([path, *args[1:]], stderr=subprocess.PIPE)
        except OSError as e:
            self.error(f"{args[0]}: 実行できません: {e}")
            return EXIT_CANNOT_EXECUTE

        reader = threading.Thread(
            target=self._tee_stderr, args=(process.stderr,), daemon=True
        )
        reader.start()
        while True:
            try:
                status = process.wait()
                break
            except KeyboardInterrupt:
                # Ctrl+Cは子プロセスにも届く。どう終わるかは子に任せて待つ
                print()
        # 裏で動き続ける孫プロセスが出力先を握っていても、待ち続けない
        reader.join(timeout=1)
        return 128 - status if status < 0 else status  # 負の値はシグナルでの終了

    def _tee_stderr(self, stream) -> None:
        """外部コマンドのエラー出力を、届いた順に画面へ流しながら記録する。"""
        with stream:
            while data := os.read(stream.fileno(), 4096):
                self._record_stderr(data)
                sys.stderr.buffer.write(data)
                sys.stderr.buffer.flush()

    def _record_stderr(self, data: bytes) -> None:
        self._stderr += data
        del self._stderr[:-MAX_STDERR_BYTES]

    # ---- 組み込みコマンド ----

    def _cd(self, args: list[str]) -> int:
        if len(args) > 1:
            return self._usage("cd")
        target = os.path.expanduser(args[0] if args else "~")
        try:
            os.chdir(target)
        except OSError as e:
            self.error(f"cd: {target}: {e.strerror}")
            return EXIT_ERROR
        return 0

    def _pwd(self, args: list[str]) -> int:
        if args:
            return self._usage("pwd")
        print(os.getcwd())
        return 0

    def _history(self, args: list[str]) -> int:
        if args:
            return self._usage("history")
        for number, line in enumerate(self.history.lines, 1):
            print(f"{number:5}  {line}")
        return 0

    def _alias(self, args: list[str]) -> int:
        status = 0
        for arg in args or sorted(self.aliases):
            name, equal, value = arg.partition("=")
            if equal:
                if not name or not split_line(value) or any(c.isspace() for c in name):
                    return self._usage("alias")
                self.aliases[name] = value
            elif name in self.aliases:
                print(f"alias {name}={shlex.quote(self.aliases[name])}")
            else:
                self.error(f"alias: {name}: 別名がありません")
                status = EXIT_ERROR
        return status

    def _help(self, args: list[str]) -> int:
        if args:
            return self._usage("help")
        print("組み込みコマンド:")
        for _, usage, description in self.builtins.values():
            print(f"  {usage} : {description}")
        print("ファイル操作:")
        for command in filer.COMMANDS.values():
            print(f"  {command.usage} : {command.description}")
        print("それ以外の入力は、外部コマンドとして実行します。")
        return 0

    def _exit(self, args: list[str]) -> int:
        status = self.last_status
        if args:
            if len(args) > 1 or not args[0].isdecimal() or int(args[0]) > 255:
                return self._usage("exit")
            status = int(args[0])
        self.running = False
        return status

    def _usage(self, name: str) -> int:
        self.error(f"使い方: {self.builtins[name][1]}")
        return EXIT_USAGE

    @staticmethod
    def _display_cwd() -> str:
        try:
            cwd = os.getcwd()
        except OSError:  # 作業フォルダが削除された場合など
            return "?"
        home = os.path.realpath(os.path.expanduser("~"))
        if cwd == home:
            return "~"
        prefix = home.rstrip(os.sep) + os.sep
        return f"~{os.sep}{cwd[len(prefix):]}" if cwd.startswith(prefix) else cwd


def _encoding() -> str:
    return locale.getpreferredencoding(False)


def main() -> int:
    # 画面の文字コードで表せないファイル名があっても、表示を失敗させない
    sys.stdout.reconfigure(errors="backslashreplace")
    home = os.path.expanduser("~")
    shell = Shell(history_path=os.path.join(home, ".myshell_history"))
    shell.run_config(os.path.join(home, ".myshellrc"))
    return shell.loop()


if __name__ == "__main__":
    sys.exit(main())

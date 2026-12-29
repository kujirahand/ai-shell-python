"""kai shell - 入力を読み解釈し実行する流れを繰り返す。"""

from __future__ import annotations

import codecs
import contextlib
import io
import locale
import os
import shlex
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import IO

import ai_helper
import completer
import config
import filer
import improver
import line_editor
import parser
import prompt
import ui
from history import History

EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_CANNOT_EXECUTE = 126
EXIT_NOT_FOUND = 127
EXIT_INTERRUPTED = 130

# 記録するエラー出力の上限。大量に出力するコマンドでメモリを使い切らないため
MAX_STDERR_CHARS = 64 * 1024

# 利用者が変更するファイルは、プログラムのあるsrcフォルダの外に置く
ROOT_FOLDER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGINS_PATH = os.path.join(ROOT_FOLDER, "plugins")
TASK_PATH = os.path.join(ROOT_FOLDER, "task.toml")


@dataclass(frozen=True)
class Failure:
    """最後に失敗したコマンドの情報。"""

    line: str
    status: int
    stderr: str


class Shell:
    """シェルの本体。

    confirm は確認の入力に使う関数で、質問文を受け取り、答えの文字列を返す。
    history_path は履歴を保存するファイルで、Noneなら保存しない。
    model はAIのモデルで、Noneなら最初に使うときに作る。
    ai_config_path はAIの設定を書いた設定ファイルで、Noneなら既定のモデルを使う。
    old_history_path は以前の履歴のファイルで、history_pathがまだなければ引き継ぐ。
    task_paths はタスクを書いたファイルで、設定ファイル、task.tomlの順に指定する。
    """

    def __init__(
        self,
        confirm: Callable[[str], str] = ui.ask,
        history_path: str | None = None,
        model: ai_helper.Model | None = None,
        ai_config_path: str | None = None,
        old_history_path: str | None = None,
        task_paths: Sequence[str] = (),
    ) -> None:
        self.confirm = confirm
        self.model = model
        self.ai_config_path = ai_config_path
        self.task_paths = task_paths
        self._running_tasks: list[str] = []  # タスクの中でタスクを呼ぶと増える
        self.running = True
        self.last_status = 0
        self.last_failure: Failure | None = None
        self.history = History(history_path, old_history_path)
        self.aliases: dict[str, str] = {}
        self._paint = prompt.plain
        self._two_line_prompt = False
        self._stderr = ""  # 実行中のコマンドのエラー出力
        self._stderr_lock = threading.Lock()  # 「|」では複数のコマンドが同時に書く
        # コマンド名: (関数, 使い方, 説明)
        self.builtins: dict[str, tuple[Callable[[list[str]], int], str, str]] = {
            "cd": (self._cd, "cd [フォルダ]", "作業フォルダを移動する(省略時はホーム)"),
            "pwd": (self._pwd, "pwd", "作業フォルダを表示する"),
            "history": (self._history, "history", "入力の履歴を表示する"),
            "alias": (self._alias, 'alias [名前="コマンド"]', "コマンドに別名を付ける"),
            "task": (self._task, "task [名前]", "タスクを実行する(task listで一覧)"),
            "help": (self._help, "help", "コマンドの一覧を表示する"),
            "ai": (self._ai, "ai やりたいこと", "AIがコマンドを1つ提案する"),
            "why": (self._why, "why", "最後に失敗したコマンドの原因をAIが説明する"),
            "improve": (self._improve, "improve 欲しい機能", "AIが新しいコマンドを作る"),
            "undo": (self._undo, "undo", "最後にimproveで追加したコマンドを取り消す"),
            "exit": (partial(self._exit, "exit"), "exit [終了コード]", "シェルを終了する"),
            "quit": (partial(self._exit, "quit"), "quit [終了コード]", "シェルを終了する"),
        }

        # 「|」や「>」とは組み合わせられないコマンド
        self.standalone = {"cd", "task", "exit", "quit", "ai", "why", "improve", "undo"}
        # 後ろに文章を書くコマンド。記号を解釈せず、入力をそのまま渡す
        self.takes_text = {"ai", "improve"}
        # AIに関わるコマンド。自身の失敗はwhyで調べる対象にしない。
        # aiの提案では、improveだけを使える
        self.ai_commands = {"ai", "why", "improve", "undo"}

        self.plugins = improver.PluginFolder(PLUGINS_PATH)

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
        """設定ファイルのstartupのコマンドを順に実行する。誤りがあっても続ける。"""
        try:
            commands = config.startup_commands(config.load(path))
        except config.ConfigError as e:
            self.error(str(e))
            return
        for line in commands:
            self.last_status = 0
            if self.run_line(line) != 0 and self.running:
                self.error(f"設定ファイルのstartupのコマンドが失敗しました: {line}")
            if not self.running:  # 終了コマンドが書かれていた
                return
        self.last_status = 0

    def command_names(self) -> list[str]:
        """シェル自身が持つコマンドの名前。"""
        return [*self.builtins, *filer.COMMANDS, *self.plugins.names(), *self.aliases]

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
        self._stderr = ""
        name, *text = line.split(maxsplit=1) or [""]
        previous_failure = self.last_failure
        try:
            if name in self.takes_text and name not in self.aliases:
                status = self.builtins[name][0]([t.strip() for t in text])
            else:
                pipelines = self._parse(line)
                if not pipelines:
                    return self.last_status
                for pipeline in pipelines:
                    status = self._run_pipeline(pipeline)
                    if status != 0 or not self.running:
                        break
        except KeyboardInterrupt:
            print()
            status = EXIT_INTERRUPTED
        except parser.ParseError as e:
            self.error(f"入力の誤り: {e}")
            status = EXIT_USAGE
        except Exception as e:
            self.error(f"{type(e).__name__}: {e}")
            status = EXIT_ERROR
        self.last_status = status
        # aiが実行したコマンドの失敗は、その実行の中で記録されている
        is_recorded = self.last_failure is not previous_failure
        if status != 0 and not is_recorded and name not in self.ai_commands:
            self.last_failure = Failure(line, status, self._stderr)
        return status

    def error(self, message: str) -> None:
        """シェル自身のエラーを表示し、失敗の情報としても記録する。"""
        ui.show_error(message)
        self._record_stderr(f"kai: {message}\n")

    # ---- 「|」と「>」でつないだコマンドの実行 ----

    def _is_internal(self, name: str) -> bool:
        return any(
            name in commands
            for commands in (self.builtins, filer.COMMANDS, self.plugins.names())
        )

    def _parse(self, line: str) -> list[parser.Pipeline]:
        pipelines = parser.parse(line, os.environ, self.aliases)
        self._check(pipelines)
        return pipelines

    def _check(self, pipelines: list[parser.Pipeline]) -> None:
        """実行を始める前に、組み合わせられないコマンドがないかを調べる。"""
        for pipeline in pipelines:
            if len(pipeline.commands) == 1 and pipeline.output is None:
                continue
            for command in pipeline.commands:
                name = parser.expand_word(command[0])[0]
                if name in self.standalone:
                    raise parser.ParseError(f"{name} は「|」や「>」と一緒に使えません")

    def _run_pipeline(self, pipeline: parser.Pipeline) -> int:
        commands = [
            [arg for word in command for arg in parser.expand_word(word)]
            for command in pipeline.commands
        ]
        # 1つでも見つからなければ、どれも起動せず、ファイルにも書き込まない
        paths: list[str | None] = []  # Noneはシェル自身のコマンド
        for args in commands:
            path = None
            if not self._is_internal(args[0]):
                path, status = self._find_external(args[0])
                if path is None:
                    return status
            paths.append(path)

        if pipeline.output is None:
            if paths == [None]:
                return self._run_internal(commands[0])
            return self._run_stages(commands, paths, None)

        [target] = parser.expand_word(pipeline.output)
        overwrite = not pipeline.append and _is_existing_file(target)
        if overwrite and not filer.confirmed(
            self.confirm, f"ファイル {target} を上書きします。", ui.OVERWRITE
        ):
            self.error("上書きを中止しました")
            return EXIT_ERROR
        try:
            output = open(target, "ab")
        except OSError as e:
            self.error(f"{target}: 書き込めません: {e.strerror}")
            return EXIT_ERROR
        with output:
            # シェル自身のコマンドのときは、成功するまで元の内容を残す
            is_external = paths[-1] is not None
            if overwrite and is_external:
                output.truncate(0)
            return self._run_stages(
                commands, paths, output, clear_output=overwrite and not is_external
            )

    def _run_stages(
        self,
        commands: list[list[str]],
        paths: list[str | None],
        output: IO[bytes] | None,
        clear_output: bool = False,
    ) -> int:
        """コマンドを順につないで起動し、最後のコマンドの終了コードを返す。"""
        sys.stdout.flush()
        processes: list[subprocess.Popen] = []
        threads: list[threading.Thread] = []
        source: IO[bytes] | str | None = None  # 次のコマンドに渡すもの
        status = 0
        try:
            for i, (args, path) in enumerate(zip(commands, paths)):
                is_last = i == len(commands) - 1
                if path is None:
                    status, source = self._capture(args)
                    if is_last and (status == 0 or source):
                        if clear_output:
                            output.truncate(0)
                        self._write_result(source, output)
                    continue

                if is_last:
                    stdout = output
                elif paths[i + 1] is None:
                    stdout = subprocess.DEVNULL  # シェル自身のコマンドは入力を読まない
                else:
                    stdout = subprocess.PIPE
                has_data = isinstance(source, str)
                try:
                    process = subprocess.Popen(
                        [path, *args[1:]],
                        stdin=subprocess.PIPE if has_data else source,
                        stdout=stdout,
                        stderr=subprocess.PIPE,
                    )
                except OSError as e:
                    self.error(f"{args[0]}: 実行できません: {e}")
                    _terminate(processes)
                    return EXIT_CANNOT_EXECUTE
                finally:
                    # 開いたままだと、後のコマンドが先に終わっても前が終わらない
                    if source is not None and not has_data:
                        source.close()
                processes.append(process)
                threads.append(_start_thread(self._tee_stderr, process.stderr))
                if has_data:
                    _start_thread(_feed, process.stdin, source)
                source = process.stdout
        except BaseException:
            _terminate(processes)
            raise

        codes = [self._wait(process) for process in processes]
        for thread in threads:
            # 裏で動き続ける孫プロセスが出力先を握っていても、待ち続けない
            thread.join(timeout=1)
        return status if paths[-1] is None else codes[-1]

    def _wait(self, process: subprocess.Popen) -> int:
        while True:
            try:
                status = process.wait()
                break
            except KeyboardInterrupt:
                # Ctrl+Cは子プロセスにも届く。どう終わるかは子に任せて待つ
                print()
        return 128 - status if status < 0 else status  # 負の値はシグナルでの終了

    # ---- シェル自身のコマンドの実行 ----

    def _run_internal(self, args: list[str]) -> int:
        """結果を画面に表示する。"""
        if args[0] in self.builtins:
            return self.builtins[args[0]][0](args[1:])
        status, text = self._run_function(args)
        ui.show_result(text)
        return status

    def _run_function(self, args: list[str]) -> tuple[int, str]:
        """結果を文字列で返すコマンドを実行する。"""
        if args[0] in filer.COMMANDS:
            return self._run_filer(args)
        return self._run_feature(args)

    def _capture(self, args: list[str]) -> tuple[int, str]:
        """結果を画面に出さず、次のコマンドやファイルに渡すために受け取る。"""
        if args[0] in self.builtins:
            with contextlib.redirect_stdout(io.StringIO()) as captured:
                status = self.builtins[args[0]][0](args[1:])
            text = captured.getvalue()
        else:
            status, text = self._run_function(args)
            if text and not text.endswith("\n"):
                text += "\n"
        return status, text

    @staticmethod
    def _write_result(text: str, output: IO[bytes] | None) -> None:
        if output is not None:
            # OSの種類に関係なくUTF-8で書く。viewで読むときの文字コードと同じ
            output.write(text.encode("utf-8", errors="surrogateescape"))
        else:
            print(text, end="")

    def _run_filer(self, args: list[str]) -> tuple[int, str]:
        name = args[0]
        command = filer.COMMANDS[name]
        try:
            result = command.run(args[1:], self.confirm)
        except filer.UsageError as e:
            self.error(f"{name}: {e}(使い方: {command.usage})")
            return EXIT_USAGE, ""
        except filer.FilerError as e:
            self.error(f"{name}: {e}")
            return EXIT_ERROR, ""
        except OSError as e:
            self.error(f"{name}: {filer.describe(e)}")
            return EXIT_ERROR, ""
        return 0, result

    def _run_feature(self, args: list[str]) -> tuple[int, str]:
        name = args[0]
        try:
            result = self.plugins.load(name)(args[1:])
        except improver.ImproveError as e:
            self.error(f"{name}: {e}")
            return EXIT_ERROR, ""
        except (Exception, SystemExit) as e:  # sys.exitでシェルごと終わらせない
            self.error(f"{name}: {type(e).__name__}: {e}")
            return EXIT_ERROR, ""
        return 0, "" if result is None else str(result)

    # ---- 外部コマンド ----

    def _find_external(self, name: str) -> tuple[str | None, int]:
        """実体のパスを探す。見つからなければ、Noneと終了コードを返す。"""
        # Windowsの.cmdなども見つけられるように、実体のパスを調べてから起動する
        path = shutil.which(name)
        if path is not None:
            return path, 0
        if os.path.dirname(name) and os.path.exists(name):
            self.error(f"{name}: 実行できません")
            return None, EXIT_CANNOT_EXECUTE
        self.error(f"{name}: コマンドが見つかりません")
        return None, EXIT_NOT_FOUND

    def _tee_stderr(self, stream) -> None:
        """外部コマンドのエラー出力を、届いた順に画面へ流しながら記録する。"""
        # 文字の途中で区切られたデータが届いても、正しく文字に戻す
        decoder = codecs.getincrementaldecoder(_encoding())(errors="replace")
        with stream:
            while data := os.read(stream.fileno(), 4096):
                self._record_stderr(decoder.decode(data))
                sys.stderr.buffer.write(data)
                sys.stderr.buffer.flush()

    def _record_stderr(self, text: str) -> None:
        with self._stderr_lock:
            self._stderr = (self._stderr + text)[-MAX_STDERR_CHARS:]

    # ---- 組み込みコマンド ----

    def _cd(self, args: list[str]) -> int:
        if len(args) > 1:
            return self._usage("cd")
        target = args[0] if args else os.path.expanduser("~")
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
                valid_name = name and not any(c.isspace() for c in name)
                if not valid_name or not parser.tokenize(value):
                    return self._usage("alias")
                self.aliases[name] = value
            elif name in self.aliases:
                print(f"alias {name}={shlex.quote(self.aliases[name])}")
            else:
                self.error(f"alias: {name}: 別名がありません")
                status = EXIT_ERROR
        return status

    def _task(self, args: list[str]) -> int:
        if len(args) > 1:
            return self._usage("task")
        try:
            # 書き換えがすぐに反映されるように、毎回読む
            tasks = config.load_tasks(*self.task_paths)
        except config.ConfigError as e:
            self.error(f"task: {e}")
            return EXIT_ERROR
        name = args[0] if args else config.TASK_LIST
        if name == config.TASK_LIST:
            if tasks:
                rows = [(n, " && ".join(tasks[n])) for n in sorted(tasks)]
                ui.show_help([ui.Section("タスク", rows)])
            else:
                print("タスクはありません。")
            return 0
        if name not in tasks:
            self.error(f"task: {name}: タスクがありません(task list で一覧を表示)")
            return EXIT_ERROR
        if name in self._running_tasks:
            self.error(f"task: {name}: タスクの呼び出しが循環しています")
            return EXIT_ERROR
        self._running_tasks.append(name)
        try:
            for line in tasks[name]:
                print(f"$ {line}", flush=True)
                status = self.run_line(line)
                if status != 0 or not self.running:
                    break
        finally:
            self._running_tasks.pop()
        return status

    def _show_task_contents(self, pipelines: list[parser.Pipeline]) -> None:
        """AIが提案したタスクの中身を、実行を確認する前に知らせる。"""
        for pipeline in pipelines:
            command = [parser.expand_word(word)[0] for word in pipeline.commands[0]]
            if command[0] != "task" or len(command) != 2:
                continue
            with contextlib.suppress(config.ConfigError):  # 誤りは実行時に表示する
                if lines := config.load_tasks(*self.task_paths).get(command[1]):
                    ui.show_warning(f"タスク {command[1]} の内容: {' && '.join(lines)}")

    def _ai(self, args: list[str]) -> int:
        if not args:
            return self._usage("ai")
        command = self._ask_ai(ai_helper.suggest, " ".join(args), self._help_text())
        if command is None:
            return EXIT_ERROR
        ui.show_proposal(command)
        name = command.split()[0]
        # improveは、コードを表示して確認してから追加するので、提案を実行できる
        if name != "improve" or name in self.aliases:
            if name in self.ai_commands:
                self.error("ai: AIに関わるコマンドは実行できません")
                return EXIT_ERROR
            try:
                pipelines = self._parse(command)
            except parser.ParseError as e:
                self.error(f"ai: 提案されたコマンドは、このシェルでは使えません: {e}")
                return EXIT_ERROR
            for warning in ai_helper.find_warnings(pipelines):
                ui.show_warning(warning)
            self._show_task_contents(pipelines)
        if not filer.confirmed(self.confirm, "このコマンドを実行します。"):
            self.error("実行を中止しました")
            return EXIT_ERROR
        self._add_history(command)
        return self.run_line(command)

    def _why(self, args: list[str]) -> int:
        if args:
            return self._usage("why")
        failure = self.last_failure
        if failure is None:
            print("失敗したコマンドはありません。")
            return 0
        ui.show_failure(failure.line, failure.status)
        text = self._ask_ai(
            ai_helper.explain,
            failure.line,
            failure.status,
            failure.stderr,
            self._help_text(),
        )
        if text is None:
            return EXIT_ERROR
        ui.show_explanation(text)
        return 0

    def _improve(self, args: list[str]) -> int:
        if not args:
            return self._usage("improve")
        code = self._ask_ai(
            improver.write_feature, " ".join(args), self.command_names()
        )
        if code is None:
            return EXIT_ERROR
        ui.show_code(code)
        try:
            name = improver.check(code)
            # OSにあるコマンドも、同じ名前を追加すると使えなくなる
            if name in self.command_names() or shutil.which(name):
                raise improver.ImproveError(f"{name} というコマンドはすでにあります")
            for risk in improver.find_risks(code):
                ui.show_warning(f"ファイルの変更や通信などをする可能性があります: {risk}")
            message = f"コマンド {name} を追加します。"
            if not filer.confirmed(self.confirm, message):
                raise improver.ImproveError("追加を中止しました")
            self.plugins.add(code)
        except (improver.ImproveError, OSError) as e:
            self.error(f"improve: {e}")
            return EXIT_ERROR
        ui.show_success(f"追加しました: {name}")
        return 0

    def _undo(self, args: list[str]) -> int:
        if args:
            return self._usage("undo")
        try:
            added = self.plugins.last_added()
            if added is None:
                raise improver.ImproveError("取り消せるコマンドはありません")
            ui.show_code(added.code)
            message = f"コマンド {added.name} を取り消します。"
            if not filer.confirmed(self.confirm, message):
                raise improver.ImproveError("取り消しを中止しました")
            self.plugins.remove(added.name)
        except (improver.ImproveError, OSError) as e:
            self.error(f"undo: {e}")
            return EXIT_ERROR
        ui.show_success(f"取り消しました: {added.name}")
        return 0

    def _ask_ai(self, function: Callable[..., str], *args) -> str | None:
        """AIに問い合わせる。失敗したらエラーを表示してNoneを返す。"""
        try:
            with ui.waiting("AIに問い合わせています"):
                if self.model is None:
                    self.model = ai_helper.create_model(self.ai_config_path)
                return function(self.model, *args)
        except Exception as e:  # 通信、認証、返答の形など、どの失敗でも止まらない
            self.error(f"AIを利用できませんでした: {e}")
            return None

    def _help_text(self) -> str:
        with contextlib.redirect_stdout(io.StringIO()) as captured:
            self._help([])
        return captured.getvalue()

    def _help(self, args: list[str]) -> int:
        if args:
            return self._usage("help")
        ui.show_help(self._help_sections())
        return 0

    def _help_sections(self) -> list[ui.Section]:
        shell_rows, ai_rows = [], []
        for name, (_, usage, description) in self.builtins.items():
            rows = ai_rows if name in self.ai_commands else shell_rows
            rows.append((usage, description))
        sections = [
            ui.Section("組み込みコマンド", shell_rows),
            ui.Section("AIを使うコマンド", ai_rows),
            ui.Section(
                "ファイル操作",
                [(c.usage, c.description) for c in filer.COMMANDS.values()],
            ),
        ]
        # 同じ名前なら、組み込みコマンドとファイル操作が優先される
        hidden = {*self.builtins, *filer.COMMANDS}
        if names := [n for n in self.plugins.names() if n not in hidden]:
            rows = [(name, self.plugins.describe(name)) for name in names]
            sections.append(ui.Section("追加したコマンド", rows))
        sections.append(
            ui.Section(
                "コマンドの組み合わせ",
                [
                    ("A | B", "Aの結果をBに渡す"),
                    ("A > ファイル", "結果を書き込む(上書きの前に確認する)"),
                    ("A >> ファイル", "結果を末尾に追記する"),
                    ("A && B", "Aが成功したときだけBを実行する"),
                    ("* と ?", "条件に合うファイルを指定する(例: ls *.txt)"),
                    ("$名前", "環境変数の値に置き換える(例: ls $HOME)"),
                ],
                "引用符で囲んだ記号は、ただの文字として扱います。\n"
                "上のコマンドにない入力は、外部コマンドとして実行します。",
            )
        )
        return sections

    def _exit(self, name: str, args: list[str]) -> int:
        status = self.last_status
        if args:
            if len(args) > 1 or not args[0].isdecimal() or int(args[0]) > 255:
                return self._usage(name)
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


def _is_existing_file(path: str) -> bool:
    """上書きすると内容が失われるファイルならTrue。/dev/nullなどは含まない。"""
    return os.path.isfile(path) or (os.path.islink(path) and not os.path.exists(path))


def _start_thread(target: Callable, *args) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()
    return thread


def _feed(stream: IO[bytes], text: str) -> None:
    """コマンドの標準入力に渡す。途中で読むのをやめられても、エラーにしない。"""
    try:
        data = text.encode(_encoding(), errors="surrogateescape")
    except UnicodeEncodeError:  # 文字コードで表せない文字がある
        data = text.encode(_encoding(), errors="backslashreplace")
    # 必ず閉じる。開いたままだと、受け取る側のコマンドが終わらない
    with contextlib.suppress(OSError):
        stream.write(data)
    with contextlib.suppress(OSError):
        stream.close()


def _terminate(processes: list[subprocess.Popen]) -> None:
    for process in processes:
        if process.stdout is not None:
            process.stdout.close()
        process.terminate()
        process.wait()


def _encoding() -> str:
    return locale.getpreferredencoding(False)


def main() -> int:
    # 画面の文字コードで表せないファイル名があっても、表示を失敗させない
    sys.stdout.reconfigure(errors="backslashreplace")
    path = config.default_path()
    shell = Shell(
        history_path=config.history_path(),
        ai_config_path=path,
        old_history_path=os.path.join(os.path.expanduser("~"), ".myshell_history"),
        task_paths=(path, TASK_PATH),
    )
    for old in config.unused_old_files(path):
        ui.show_warning(f"{old} は使われません。{config.DISPLAY_PATH} に書き直してください")
    shell.run_config(path)
    return shell.loop()


if __name__ == "__main__":
    sys.exit(main())

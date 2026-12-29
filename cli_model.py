"""claude、codex、agyのコマンドを呼び出し、APIではなくサブスクの範囲でAIを使う。

どれも本来は、ファイルの操作やコマンドの実行までするエージェントである。
ここでは文章の答えだけが欲しいので、空の一時フォルダで動かし、ツールを使わせない。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from typing import NamedTuple

TIMEOUT_SECONDS = 180  # APIより起動や返答に時間がかかる
STATUS_TIMEOUT_SECONDS = 30
NO_TOOLS = "\nツールは使わず、文章だけで答えてください。\n"

# 渡すと、サブスクではなくAPIの料金がかかることがある環境変数
API_VARIABLES = {
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_VERTEX",
    "CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL",
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_GENAI_USE_VERTEXAI",
}  # fmt: skip

# codexで無効にする機能。残すと、メールなどの連携サービスまで使えてしまう
CODEX_FEATURES = {
    "apps", "browser_use", "code_mode_host", "computer_use", "goals", "hooks",
    "image_generation", "memories", "multi_agent", "plugins", "shell_tool",
    "tool_suggest", "unified_exec", "view_image",
}  # fmt: skip

# agyにはツールを外す方法がないので、使おうとしても拒否させる。
# この設定がないと、確認なしでファイルの作成や読み取りをする
AGY_SETTINGS = {
    "permissions": {
        "allow": [],
        "ask": [],
        "deny": [
            f"{action}(*)"
            for action in (
                "command", "execute_url", "mcp", "read_file", "read_url", "write_file"
            )
        ],
    }
}  # fmt: skip


class CLIError(Exception):
    """コマンドを使えない、または答えを得られない。"""


class Result(NamedTuple):
    status: int
    stdout: str
    stderr: str


class CLIModel:
    """コマンドを1回ずつ起動して問い合わせる。modelが空なら、既定のモデルを使う。"""

    command = ""
    login = ""  # ログインの方法

    def __init__(self, model: str = "") -> None:
        self.model_args = [f"--model={model}"] if model else []
        self.path: str | None = None

    def ask(self, prompt: str, *, system: str) -> str:
        with tempfile.TemporaryDirectory(prefix="kai-") as folder:
            if self.path is None:
                path = shutil.which(self.command)
                if path is None:
                    raise CLIError(f"{self.command} コマンドが見つかりません")
                self.check_login(path, folder)
                self.path = path  # ログインの確認は、最初の1回だけにする
            return self.query(self.path, folder, prompt, system).strip()

    def check_login(self, path: str, folder: str) -> None:
        """サブスクのアカウントでログインしていなければ、CLIErrorを送出する。"""

    def query(self, path: str, folder: str, prompt: str, system: str) -> str:
        raise NotImplementedError

    def run(
        self, args: list[str], folder: str, text: str = "", timeout: int = TIMEOUT_SECONDS
    ) -> Result:
        env = {k: v for k, v in os.environ.items() if k.upper() not in API_VARIABLES}
        try:
            done = subprocess.run(
                args,
                input=text.encode("utf-8", errors="replace"),
                capture_output=True,
                cwd=folder,
                env=env,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as e:
            raise CLIError(f"{self.command} が{timeout}秒以内に終わりませんでした") from e
        out, err = (s.decode("utf-8", errors="replace") for s in (done.stdout, done.stderr))
        return Result(done.returncode, out, err)

    def failed(self, message: str) -> CLIError:
        lines = [line.strip() for line in message.splitlines() if line.strip()]
        return CLIError(f"{self.command}: {lines[-1] if lines else '原因不明のエラー'}")

    def not_logged_in(self) -> CLIError:
        return CLIError(f"{self.command} にログインしていません。{self.login}")

    def not_subscription(self) -> CLIError:
        return CLIError(
            f"{self.command} がサブスクのアカウントでログインしていないため、"
            f"中止しました。{self.login}"
        )


class ClaudeCode(CLIModel):
    command = "claude"
    login = "「claude auth login」でログインしてください"

    def check_login(self, path: str, folder: str) -> None:
        result = self.run(
            [path, "auth", "status"], folder, timeout=STATUS_TIMEOUT_SECONDS
        )
        try:
            status = json.loads(result.stdout)
            logged_in, method = status["loggedIn"], status["authMethod"]
        except (ValueError, KeyError, TypeError) as e:
            raise CLIError("claude のログイン状態を確認できませんでした") from e
        if not logged_in:
            raise self.not_logged_in()
        # oauth_tokenは「claude setup-token」で作る、サブスク用のトークン
        if method not in ("claude.ai", "oauth_token"):
            raise self.not_subscription()

    def query(self, path: str, folder: str, prompt: str, system: str) -> str:
        system_path = _write(folder, "system.txt", system)
        result = self.run(
            [
                path, "-p", "--safe-mode", "--tools", "", "--strict-mcp-config",
                "--setting-sources", "", "--disable-slash-commands",
                "--no-session-persistence", "--output-format=text",
                "--system-prompt-file", system_path, *self.model_args,
            ],
            folder,
            prompt,
        )  # fmt: skip
        if result.status != 0:
            raise self.failed(result.stdout.strip() or result.stderr)
        return result.stdout


class Codex(CLIModel):
    command = "codex"
    login = "「codex login」を実行し、ChatGPTのアカウントでログインしてください"

    def check_login(self, path: str, folder: str) -> None:
        result = self.run(
            [path, "login", "status"], folder, timeout=STATUS_TIMEOUT_SECONDS
        )
        if result.status != 0:
            raise self.not_logged_in()
        if "ChatGPT" not in result.stdout + result.stderr:
            raise self.not_subscription()

    def query(self, path: str, folder: str, prompt: str, system: str) -> str:
        system_path = _write(folder, "system.txt", system + NO_TOOLS)
        result = self.run(
            [
                path, "exec", "--sandbox=read-only", "--skip-git-repo-check",
                "--ephemeral", "--ignore-user-config", "--ignore-rules",
                "--color=never", "--web-search=disabled", "--no-subagents",
                *self._disabled_features(path, folder),
                "-c", "approval_policy=never",
                "-c", "project_doc_max_bytes=0",  # AGENTS.mdを読まない
                "-c", f"model_instructions_file={system_path}",
                *self.model_args, "-",
            ],
            folder,
            prompt,
        )  # fmt: skip
        if result.status != 0:
            raise self.failed(result.stderr)
        return result.stdout

    def _disabled_features(self, path: str, folder: str) -> list[str]:
        """知らない機能を指定するとエラーになるので、あるものだけを無効にする。"""
        result = self.run(
            [path, "features", "list"], folder, timeout=STATUS_TIMEOUT_SECONDS
        )
        names = {line.split()[0] for line in result.stdout.splitlines() if line.strip()}
        if result.status != 0 or not names & CODEX_FEATURES:
            raise CLIError("codex の機能の一覧を確認できませんでした")
        return [f"--disable={name}" for name in sorted(names & CODEX_FEATURES)]


class Agy(CLIModel):
    command = "agy"
    login = "「agy login」でログインしてください"

    def query(self, path: str, folder: str, prompt: str, system: str) -> str:
        settings_path = _write(folder, "settings.json", json.dumps(AGY_SETTINGS))
        content = f"{system}{NO_TOOLS}\n{prompt}"  # 指示だけを渡す方法がない
        message = {"event": "user", "message": {"role": "user", "content": content}}
        result = self.run(
            [
                path, "--sandbox", "--disable-slash-commands",
                "--settings", settings_path,
                "--input-format=stream-json", "--output-format=stream-json",
                *self.model_args, "-p", "",
            ],
            folder,
            json.dumps(message) + "\n",
        )  # fmt: skip
        answer = _agy_result(result.stdout)
        if result.status != 0 or answer.get("status") != "SUCCESS":
            error = str(answer.get("error") or "").strip()
            raise self.failed(error.splitlines()[0] if error else result.stderr)
        return str(answer.get("response") or "")


PROVIDERS: dict[str, type[CLIModel]] = {
    "claude-code": ClaudeCode,
    "codex": Codex,
    "agy": Agy,
}


def _agy_result(output: str) -> dict:
    """1行に1つずつ書かれたJSONから、最後の結果を取り出す。"""
    for line in reversed(output.splitlines()):
        try:
            result = json.loads(line)["result"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(result, dict):
            return result
    return {}


def _write(folder: str, name: str, text: str) -> str:
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path

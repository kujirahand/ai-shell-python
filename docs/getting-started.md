# インストール・起動・設定

[READMEへ戻る](../README.md)

## インストール

[uv](https://docs.astral.sh/uv/)を用意し、リポジトリのフォルダで次のコマンドを実行します。このプロジェクトの既定のPythonは3.13です。

```sh
uv run src/install_shell.py
```

`~/.local/bin` に、このフォルダのシェルを起動する `kai` コマンド（Windowsでは `kai.cmd`）を作ります。`PATH` に含まれていない場合は案内が表示されるので、シェルの設定ファイルなどで `PATH` に追加してください。同じ名前の別のコマンドがすでにある場合は、上書きせずに中止します。

- `kai` は、このフォルダのプログラムと `.venv` を使います。フォルダを移動したときや、`git pull` などで更新したときは、もう一度インストールしてください。
- アンインストールするには、`~/.local/bin/kai`（Windowsでは `kai.cmd`）を削除します。

## 起動と終了

どのフォルダからでも起動できます。

```sh
kai
```

インストールせずに試すには、リポジトリのフォルダで `uv run src/kai_shell.py` を実行します。

起動したら、プロンプトに `help`、`pwd`、`ls` などを入力します。Gitで管理しているフォルダでは、プロンプトにブランチ名が表示されます。コマンドが失敗すると、次のプロンプトに終了コードが表示されます。次は、存在しないコマンドを実行した例です。

```text
kai:~/work$ no-such-command
kai: no-such-command: コマンドが見つかりません
kai:~/work [127]$
```

Ctrl+Cで入力や実行中のコマンドを中断します。終了するには `exit` または `quit` を入力するか、Ctrl+Dを押します。

## 入力補助と表示

- Tabキーで、コマンド名やパスを補完します。WindowsなどPythonの `readline` がない環境では、Tab補完を利用できません。
- 上下キーで過去の入力を呼び出せます。履歴は `~/.config/kai/history.txt` に最新の1000件まで保存します。空白で始まる入力は記録しません。
- 一部のmacOS環境など、`readline` にlibeditを使う環境では、色付きのプロンプトの次の行に `$ ` が表示されます。
- `help` やAIの提案は、端末上では色や枠線付きで表示されます。環境変数 `NO_COLOR` を設定するか、出力をファイルに書き出すと、出力に色や枠線が付きません。

## 設定ファイル

設定は `~/.config/kai/config.toml` に、TOML形式で書きます。Windowsでも、ホームフォルダの下の同じ場所です。ファイルは自動では作られないので、必要なときにフォルダごと作成してください。

```toml
# 起動時に、上から順に実行するコマンド
startup = [
    'alias ll="ls"',
    'alias gs="git status"',
]

# AIのプロバイダーとモデル
[ai]
provider = "anthropic"
model = "YOUR_MODEL_ID"

# 「task 名前」で実行するコマンド
[task]
hello = "echo hello"
```

- どの項目も省略できます。`startup` は、`[ai]` や `[task]` より前に書いてください。
- `startup` のコマンドは、`'` で囲むと中の `"` をそのまま書けます。失敗したコマンドがあっても、残りを続けて実行します。
- `[task]` の書き方は [タスク](commands.md#タスク) を参照してください。
- `[ai]` の値、APIキーの環境変数、Claude CodeやCodexなどをサブスクの範囲で使う設定は [AI機能の使い方](ai.md) を参照してください。

以前の `~/.myshellrc` と `~/.myshell-ai.ini` は使われません。残っている場合は、内容を `config.toml` に書き直してください。履歴の `~/.myshell_history` は、最初の起動時に `history.txt` へ内容がコピーされます。元のファイルは残るので、不要なら削除してください。

[コマンド一覧](commands.md) · [AI機能の使い方](ai.md)

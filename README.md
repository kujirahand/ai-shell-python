# kai shell

> 書籍に掲載しているバージョンは、[こちら](https://github.com/kujirahand/ai-shell-python/tree/0.0.1)にあります。現在のバージョンとは名前も使い方も異なりますので注意してください。

![AIに memo.txt の作成と削除を頼み、提案されたコマンドを確認して実行する画面](docs/images/ai-shell-demo.png)

日本語でやりたいことを入力すると、AIが実行するコマンドを提案する、Python製のシェルです。普段のファイル操作や外部コマンドの実行にも使えます。

## インストールと起動について

[uv](https://docs.astral.sh/uv/)を用意し、このリポジトリのフォルダで次のコマンドを実行すると、`kai` コマンドがインストールされます。

```sh
uv run src/install_shell.py
```

以後は、どのフォルダからでも `kai` と入力すれば起動します。

```sh
kai
```

`kai` は `~/.local/bin` に作られます。`PATH` に含まれていない場合は、インストール時に案内が表示されます。`kai` はこのフォルダのプログラムを呼び出すので、フォルダは削除せずに残してください。移動したときは、もう一度インストールします。

インストールせずに試すには、このフォルダで `uv run src/kai_shell.py` を実行します。

## 使い方

起動したら `help` でコマンドを確認できます。`ai`、`why`、`improve` をクラウドのAIで使うには、起動前に `OPENAI_API_KEY` または利用するプロバイダーのAPIキーを環境変数に設定してください。プロバイダーとモデル、起動時に実行するコマンドは、設定ファイル `~/.config/kai/config.toml` で指定できます。APIキーの代わりに、[Claude Code・Codex・Antigravityをサブスクの範囲で使う](docs/ai.md#サブスクの範囲で使うclaude-codecodexantigravity)こともできます。

```sh
# 利用例
ai "lsの結果をサイズの大きい順に見せて"
ai "ファイルの一覧をクリップボードにコピーしたい"
ai "このプロジェクトのライセンスを教えて"
```

- [インストール・起動・設定](docs/getting-started.md)
- [コマンド一覧・ファイル操作・パイプ](docs/commands.md)
- [AIでコマンドを提案・調査・追加する](docs/ai.md)

## テスト

```sh
uv run pytest
```

## どうして kai shell ?

Kujirahand-AI-Shell なので、頭文字をとって `kai` シェルです。




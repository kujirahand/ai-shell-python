# ai-shell-python

![AIに memo.txt の作成と削除を頼み、提案されたコマンドを確認して実行する画面](docs/images/ai-shell-demo.png)

日本語でやりたいことを入力すると、AIが実行するコマンドを提案する、Python製のシェルです。普段のファイル操作や外部コマンドの実行にも使えます。

## 使い方

[uv](https://docs.astral.sh/uv/)をインストールし、このリポジトリのフォルダで起動します。

```sh
uv run my_shell.py
```

起動したら `help` でコマンドを確認できます。AIを使うときは、起動前に環境変数 `OPENAI_API_KEY` を設定します。

- [起動・入力補助・設定](docs/getting-started.md)
- [コマンド一覧・ファイル操作・パイプ](docs/commands.md)
- [AIでコマンドを提案・調査・追加する](docs/ai.md)

## テスト

```sh
uv run pytest
```

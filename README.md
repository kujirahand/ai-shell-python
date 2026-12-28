# ai-shell-python

AIの利用を前提にした、自分専用のシェルです。Pythonで作り、少しずつ機能を足していきます。

## 使い方

[uv](https://docs.astral.sh/uv/)が必要です。

```sh
uv run my_shell.py
```

```text
myshell:~/work$ no-such-command
myshell: no-such-command: コマンドが見つかりません
myshell:~/work [127]$
```

直前のコマンドが失敗すると、プロンプトに終了コードを表示します。
Ctrl+Cで入力や実行中のコマンドを中断し、Ctrl+Dで終了します。

## 組み込みコマンド

| コマンド | 説明 |
|---|---|
| `cd [フォルダ]` | 作業フォルダを移動する(省略時はホーム) |
| `pwd` | 作業フォルダを表示する |
| `history` | 入力の履歴を表示する |
| `help` | コマンドの一覧を表示する |
| `exit [終了コード]` | シェルを終了する |

それ以外の入力は、外部コマンドとして実行します。
空白を含む引数は引用符で囲みます。`\`は、Windowsでは普通の文字、それ以外ではエスケープとして扱います。

## テスト

```sh
uv run pytest
```

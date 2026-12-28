"""複数のテストで使う関数。"""


def feed(monkeypatch, *items):
    """inputを差し替える。例外を渡すと送出し、使い切るとCtrl+Dになる。"""
    prompts = []
    queue = list(items)

    def fake_input(prompt=""):
        prompts.append(prompt)
        item = queue.pop(0) if queue else EOFError()
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr("builtins.input", fake_input)
    return prompts

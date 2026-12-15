"""xdist 事实：worker 标识与 worker 数——**只读环境与 config，不做任何别的事**。

拆出成独立子模块的理由：这两个小函数是插件里唯二认识「并行」的地方，
产物路径分片（``gw0`` / ``gw1`` 各写各的目录）与单 worker 档位校验都要用它们；
混在夹具模块里时，「哪些行为跟并行有关」只能靠读者记住。
"""

from __future__ import annotations

import os
from typing import Any

__all__ = ["_worker_id", "worker_count"]


def _worker_id() -> str:
    """xdist worker 标识（``gw0`` / ``gw1`` …；非并行时是空串）。

    它进产物路径，于是 ``-n 4`` 下四个 worker 各写各的目录，绝无互相覆盖。
    """
    return os.environ.get("PYTEST_XDIST_WORKER", "")


def worker_count(config: Any) -> int:
    """本次会话的 worker 数（没装 xdist 或没开 ``-n`` 时为 ``1``）。

    单独抽成函数是为了让它**可断言**：``attached`` 档位的单 worker 校验
    （07 §5.4）与将来的 ``docker`` 端口分配都要用它，而这类判定散在
    ``config.option`` 的取值细节里很容易写错（``-n auto`` / ``-n 0`` / ``-n 4``
    三种写法、以及 xdist 缺席时的 ``None``）。
    """
    raw = getattr(getattr(config, "option", None), "numprocesses", None)
    if raw is None or raw is False:
        return 1
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in ("", "no", "0"):
            return 1
        if text == "auto":
            return max(1, os.cpu_count() or 1)
        try:
            return max(1, int(text))
        except ValueError:
            return 1
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 1

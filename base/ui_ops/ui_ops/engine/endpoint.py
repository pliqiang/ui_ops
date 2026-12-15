"""per-worker 端点分配：把 xdist 的 worker 序号映射成浏览器调试端口。

设计依据：``doc/architecture/07-launch-profiles.md`` §5.5 与 §七 步骤 7。

**为什么需要它**：``docker`` 档位的 :class:`~ui_ops.engine.policy.IsolationPolicy`
声明 ``endpoint="per_worker"``（语义是「每个 worker 连自己的浏览器端点」），
但在本模块之前**没有任何代码消费这个声明**——``-n 4`` 下四个 worker 全都连
``--po-endpoint`` 给的那同一个端点，于是共享 namespace 里互相看到对方的页面。
这就是 ``REMAINING_WORK.md`` 记的 **G2**。

文档给出的规格是这三行：

.. code-block:: text

    gw0 → 9222 → Chrome 1
    gw1 → 9223 → Chrome 2
    gw2 → 9224 → Chrome 3

即「**基准端口 + worker 序号**」。

**为什么放在 engine/ 且是纯函数**：

* ``engine/`` 不得 import pytest（架构约束，由 ``test_architecture.py`` 守护），
  所以「worker 标识 → 端口」不能写在 pytest 插件里被引擎调用；
* 它必须是**纯函数**（无模块级可变状态、可重复求值），
  因为装配期可能多次求值，而 ``test_architecture.py`` 禁止模块级可变全局。

于是分工是：**pytest 层读 ``PYTEST_XDIST_WORKER`` 并调本模块**，
把结果经 ``EngineOptions.endpoint`` 传给引擎——引擎对 pytest 保持无知。
"""

from __future__ import annotations

import re
from typing import Optional, Union
from urllib.parse import urlsplit, urlunsplit

from ..errors import ConfigError

__all__ = ["DEFAULT_BASE_PORT", "endpoint_for_worker", "worker_index"]

#: 不带端口时的基准端口（Chromium 的默认调试端口，也是文档示例的起点）
DEFAULT_BASE_PORT = 9222

#: xdist worker 标识的形状：``gw`` + 十进制序号。
#: **刻意不预编译成模块级 `re.Pattern`**：`test_architecture.py::test_no_module_level_mutable_state`
#: 禁止模块级可变对象（`Pattern` 在它的判据里算可变），而本函数每个 worker 装配期只调一次，
#: 现编译的代价可以忽略。要预编译就得给守护开白名单——那会让「无模块级可变全局」这条
#: 硬约束出现第一个例外，不值得。
_WORKER_ID_PATTERN = r"^gw(\d+)$"


def worker_index(worker: Optional[str]) -> int:
    """把 xdist 的 worker 标识解析成序号。

    :param worker: ``PYTEST_XDIST_WORKER`` 的取值（``gw0`` / ``gw1`` …）；
        非并行时是空串或 ``None``
    :returns: 序号（从 0 开始）；空串 / ``None`` 视为 ``0``
    :raises ConfigError: 标识存在但**解析不出来**时。

    **为什么解析失败要报错而不是当 0**：静默当 0 会让四个 worker 全连第一个端口——
    那正是本模块要消灭的「四路串在一起」，而且它会伪装成「配置生效了」。
    """
    if worker is None or worker == "":
        return 0

    match = re.match(_WORKER_ID_PATTERN, str(worker).strip())
    if match is None:
        raise ConfigError(
            f"无法从 {worker!r} 解析 worker 序号；期望 xdist 的标识格式 'gw<N>'（如 gw0 / gw1）"
        )
    return int(match.group(1))


def endpoint_for_worker(
    base: Optional[str],
    worker: Optional[str],
    *,
    base_port: int = DEFAULT_BASE_PORT,
) -> str:
    """按 worker 序号把基准端点偏移到该 worker 自己的端口。

    :param base: 基准端点，如 ``http://127.0.0.1:9222``；
        可省略端口（用 ``base_port``），可带路径（``ws://…/devtools/browser/<id>``）
    :param worker: xdist worker 标识（见 :func:`worker_index`）
    :param base_port: 基准端点**没写端口**时使用的端口
    :returns: 该 worker 的端点（只改端口，scheme / host / 路径原样保留）
    :raises ConfigError: ``base`` 为空、worker 标识不可解析、或偏移后端口越界。

    **0 号 worker 原样返回**：单 worker 场景下这个函数是恒等变换，
    因此引入它不会改变任何现有行为（含带路径的 ws 端点）。
    """
    if not base:
        raise ConfigError(
            "per-worker 端点分配需要一个基准 endpoint（如 http://127.0.0.1:9222）；"
            "当前配置里没有——请检查 --po-endpoint 或 EngineOptions.endpoint"
        )

    index = worker_index(worker)
    parts = urlsplit(str(base))

    if not parts.hostname:
        raise ConfigError(f"endpoint {base!r} 里解析不出主机名，无法做 per-worker 偏移")

    try:
        port = parts.port if parts.port is not None else base_port
    except ValueError as exc:  # urlsplit 对非法端口抛 ValueError
        raise ConfigError(f"endpoint {base!r} 里的端口非法：{exc}") from exc

    shifted = port + index
    if not 1 <= shifted <= 65535:
        raise ConfigError(
            f"worker {worker!r} 的端口偏移越界：{port} + {index} = {shifted}，"
            f"必须在 1..65535 之间（基准端口 {port} 太靠上）"
        )

    # netloc 需要自己拼回（urlsplit 把 userinfo/host/port 拆开了）
    host = parts.hostname
    if parts.username:
        credentials = parts.username
        if parts.password:
            credentials += f":{parts.password}"
        host = f"{credentials}@{host}"

    return urlunsplit((parts.scheme, f"{host}:{shifted}", parts.path, parts.query, parts.fragment))

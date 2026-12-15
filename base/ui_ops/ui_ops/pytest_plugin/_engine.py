"""引擎的创建与释放（模块级函数 = **可被测试替换的接缝**）。

拆出成独立子模块的理由：这一块是插件与引擎层之间的全部接触面——
「通道怎么选、引擎怎么起、会话结束怎么放」。夹具模块依赖它，
但它**不认识** pytest 的夹具与钩子，因此可以单独被替换替身做端到端验证
（``tests/_plugin_support.py`` 的隔离会话打的就是 ``Engine.start`` / ``shutdown`` 的计数钩子）。
"""

from __future__ import annotations

import logging
from typing import Optional

from ..engine import probe as engine_probe
from ..engine.engine import Engine
from ..errors import ConfigError
from ._settings import _LOG, PluginOptions

__all__ = ["pick_channel", "create_engine", "stop_engine"]


def pick_channel(options: PluginOptions, *, timeout: float = 180.0) -> Optional[str]:
    """确定浏览器通道：显式配置优先，否则**在子进程里**探测候选表。

    :raises ConfigError: 候选表全部不可用（消息里列出每一条的原因——
        只报最后一条在排查时几乎没有用）
    """
    if options.channel:
        return options.channel
    if options.browser != "chromium":
        return None  # firefox / webkit 没有「系统通道」的概念
    failures: list = []
    for label, channel in engine_probe.CHROMIUM_CANDIDATES:
        result = engine_probe.probe_browser(
            browser=options.browser, channel=channel, label=label, timeout=timeout
        )
        if result.ok:
            return channel
        failures.append(result.describe())
    raise ConfigError("没有可用的浏览器（未下载浏览器二进制，且系统 Chrome/Edge 也不可用）：" + " | ".join(failures))


def create_engine(options: PluginOptions, *, timeout: float = 180.0) -> Engine:
    """探测通道 → 启动引擎。

    **绝不在本进程里做「试错式启动」**：一次失败的 ``sync_playwright().start()``
    会把事件循环状态留在进程里（见 :mod:`ui_ops.engine.probe` 的模块文档）。
    因此这里先探测、后启动，启动只有一次机会。
    """
    chosen = pick_channel(options, timeout=timeout)
    engine = Engine(options.engine_options().fork(channel=chosen))
    engine.start()
    return engine


def stop_engine(engine: Optional[Engine], options: PluginOptions) -> None:
    """释放会话引擎。

    ``--po-keep-browser`` 的语义（05 篇第四节）：**只关闭 context，不关闭 browser**。
    因此这里**刻意不调** ``Engine.shutdown()``——浏览器与控制台留给人工继续观察。
    代价也写清楚：视频产物与 trace 要等浏览器真正退出才写得完，
    而且这个进程里会一直留着一个驱动子进程（这是调试开关，不是 CI 开关）。
    """
    if engine is None:
        return
    if options.keep_browser:
        logging.getLogger(_LOG).warning(
            "--po-keep-browser 已开启：会话结束**不关闭浏览器**（调试用）。"
            "浏览器与 Playwright 驱动会留到本进程退出。"
        )
        return
    engine.shutdown()

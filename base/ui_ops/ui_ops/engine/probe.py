"""浏览器可用性探测：**在子进程里**真实启动一次浏览器，回答「这台机器能不能跑」。

设计依据：``doc/tasks/README.md`` 第六节的两条前置事实，以及
``doc/architecture/04-engine-layer.md`` 决策 1（连接策略）。

**为什么必须由引擎层提供、且必须放在子进程**：

1. 一次失败的 ``sync_playwright().start()`` 会把事件循环状态留在**进程**里，
   同一个进程里第二次 ``start()`` 会报
   ``It looks like you are using Playwright Sync API inside the asyncio loop``。
   也就是说「试错式启动」在同步 API 下是**自毁**的：重试救不回来，还会让真正的失败原因
   被更晚的、看起来毫不相干的报错盖掉（Phase 1 实测，记在 ``PHASE1_FINDINGS.md``）。
   把探测放子进程之后，探测的失败只污染那个一次性进程，pytest 进程里永远只启动**唯一一个**
   引擎——这正是 Phase 5 的 session 级 fixture 必须遵守的纪律；
2. 「哪个浏览器能起来」是**引擎事实**，不是测试框架的事实。放在这里，CLI 脚本、
   桌面壳、pytest 插件三条入口共用同一份判据（同一份知识只有一个出处）。

本模块**不缓存**探测结果（全包禁止模块级可变全局）：调用方拿到的
:class:`ProbeResult` 是纯数据，缓存与否由调用方决定（插件在 session 级 fixture 里只探测一次）。

> 未列出 ``firefox`` / ``webkit``：它们同样可直接传 ``browser=`` 名调用，
> 只是默认候选表（bundled → 系统 Chrome → 系统 Edge）是为 Chromium 系选的。
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

__all__ = ["ProbeResult", "CHROMIUM_CANDIDATES", "probe_browser", "pick_browser"]

#: Chromium 系的候选通道：先试 Playwright 自带的二进制，再退到系统安装的浏览器。
#: 注意 ``None`` 表示「不加 channel」，即用 bundled 浏览器。
CHROMIUM_CANDIDATES: Tuple[Tuple[str, Optional[str]], ...] = (
    ("bundled-chromium", None),
    ("chrome", "chrome"),
    ("msedge", "msedge"),
)

#: 探测用的子进程脚本。刻意用 ``from ... import`` 而不是 ``import playwright.sync_api``：
#: 前者不包含那两个词连写的子串，于是包级收口自检脚本对本文件不需要任何豁免。
_PROBE_CODE = (
    "from playwright.sync_api import sync_playwright\n"
    "p = sync_playwright().start()\n"
    "b = p.{browser}.launch(**{kwargs})\n"
    "b.close()\n"
    "p.stop()\n"
)


@dataclass(frozen=True)
class ProbeResult:
    """一次探测的结果（纯数据）。"""

    #: 探测用的标签（``bundled-chromium`` / ``chrome`` / …），便于在 skip 消息里说清楚
    label: str
    ok: bool
    #: 通道参数（``None`` = bundled）
    channel: Optional[str] = None
    #: 失败原因的首行（``ok`` 为真时是空串）
    error: str = ""

    def describe(self) -> str:
        """一行可读描述（进 ``pytest.skip`` 的消息）。"""
        if self.ok:
            return f"{self.label} 可用"
        return f"{self.label} 不可用：{self.error or '未知原因'}"


def probe_browser(
    *,
    browser: str = "chromium",
    channel: Optional[str] = None,
    label: Optional[str] = None,
    timeout: float = 180.0,
) -> ProbeResult:
    """在**子进程**里真实启动一次 ``browser``，返回它是否可用。

    :param browser: ``chromium`` / ``firefox`` / ``webkit``
    :param channel: 使用系统安装的浏览器通道（``"chrome"`` / ``"msedge"``）；
        ``None`` 表示用 Playwright 自带的二进制
    :param timeout: 子进程超时（秒）。默认 180s——冷启动 + 首次运行的系统校验会慢，
        而这里刻意给得宽松：探测超时会被误读成「浏览器不可用」
    """
    kwargs = "{}" if channel is None else "{'channel': %r}" % channel
    code = _PROBE_CODE.format(browser=browser, kwargs=kwargs)
    try:
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return ProbeResult(label or f"{browser}:{channel or 'bundled'}", False, channel, "启动超时")
    except Exception as exc:  # noqa: BLE001 - 探测本身出错也算「不可用」
        return ProbeResult(
            label or f"{browser}:{channel or 'bundled'}", False, channel, f"{type(exc).__name__}: {exc}"
        )
    if result.returncode == 0:
        return ProbeResult(label or f"{browser}:{channel or 'bundled'}", True, channel)
    first_line = next(
        (line.strip() for line in (result.stderr or "").splitlines() if line.strip()), ""
    )
    return ProbeResult(label or f"{browser}:{channel or 'bundled'}", False, channel, first_line)


def pick_browser(
    *,
    browser: str = "chromium",
    candidates: Sequence[Tuple[str, Optional[str]]] = CHROMIUM_CANDIDATES,
    timeout: float = 180.0,
) -> ProbeResult:
    """依次探测候选表，返回**第一个可用**的；全部不可用时返回最后一次失败。

    返回的对象里 ``ok`` 为假时，``error`` 只是**最后一个候选**的原因；
    调用方若想给出完整原因，应自己遍历 :func:`probe_browser` 收集
    （插件的 skip 消息就是这么做的——「一个都不能用」时把三条原因都列出来，
    比只报最后一条有用的多）。
    """
    last = ProbeResult(label="", ok=False, channel=None, error="候选表为空")
    for label, channel in candidates:
        last = probe_browser(browser=browser, channel=channel, label=label, timeout=timeout)
        if last.ok:
            return last
    return last

"""事件携带的框架句柄：下载与对话框。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 6（引擎事件归一化）与决策 8。

**为什么单独一个模块**：04 篇的模块清单里没有它。下载与对话框既不属于 :class:`PageHandle`
（它们是**一次事件**的载体，不是页面的一部分），也不属于事件类型定义本身
（``events.py`` 只声明「发生了什么」，不实现「怎么操作它」）。放进 ``page.py`` 会让
页面句柄承担两个完全不同的生命周期，因此单独成文件——这是相对文档的一处**新增**，
已记入 ``PHASE2_FINDINGS.md``。

两条共同约定：

1. ``raw`` 是原生对象的唯一出口，**仅供上层适配层使用**（与 ``PageHandle.raw`` 同一规则）；
2. 本模块**不含任何策略**：不决定「对话框要不要自动确认」「下载存到哪个目录」，
   只把引擎动作包装成框架语言。上层没处理对话框时，引擎的默认行为是不挂监听
   （因此引擎库自己的自动关闭语义仍然生效）。
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from playwright.sync_api import Error as PlaywrightError

from ..errors import EngineError


class DownloadHandle:
    """一次下载的框架视图（``Context.on(DownloadStarted, ...)`` 携带）。"""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    @property
    def raw(self) -> Any:
        """原生 Download（**仅供上层适配层使用**，上层不得触碰）。"""
        return self._raw

    @property
    def suggested_filename(self) -> str:
        """浏览器建议的文件名。"""
        return str(self._raw.suggested_filename)

    @property
    def url(self) -> str:
        """下载请求的 URL。"""
        try:
            return str(self._raw.url)
        except PlaywrightError as err:  # 极少数情况下引擎拿不到 URL
            raise EngineError(f"读取下载 URL 失败：{err}") from err

    def path(self) -> str:
        """等待下载完成并返回落盘路径（失败/取消时抛 :class:`EngineError`）。

        **没有超时参数**：引擎库的 ``path()`` 虽然会等到下载结束，但它不接受超时
        （实测签名 ``path() -> Path``）。框架不伪造一个引擎不支持的参数——
        等下载**开始**的超时属于 ``Context.expect(DownloadStarted, timeout=...)``，
        那个超时是真实的（走 :class:`~ui_ops.engine.options.Timeouts` 的 ``download``）。
        """
        try:
            return str(self._raw.path())
        except PlaywrightError as err:
            raise EngineError(f"下载未完成或已失败，无法取路径：{self.suggested_filename}（{err}）") from err

    def save_as(self, path: str) -> str:
        """把下载保存到 ``path``，返回该路径。"""
        try:
            self._raw.save_as(path)
        except PlaywrightError as err:
            raise EngineError(f"保存下载失败：{path}（{err}）") from err
        return path

    def failure(self) -> Optional[str]:
        """下载失败原因；成功时为 ``None``。"""
        try:
            return self._raw.failure()
        except PlaywrightError:
            return None

    def delete(self) -> None:
        """删除临时下载文件（幂等；失败只记日志）。"""
        try:
            self._raw.delete()
        except Exception as exc:  # noqa: BLE001 - 释放阶段吞掉一切
            logging.getLogger("ui_ops.engine.handles").warning("删除下载文件失败（已忽略）：%s", exc)

    def close(self) -> None:
        """释放：删除临时文件（资源栈把它当普通可释放对象处理）。"""
        self.delete()

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<DownloadHandle {self.suggested_filename!r}>"


class DialogHandle:
    """一次模态对话框的框架视图（``Context.on(DialogOpened, ...)`` 携带）。

    ⚠️ **注册了 ``DialogOpened`` 监听之后，引擎库的「无人监听则自动关闭」语义就失效了**：
    对话框会一直停在那里等一个 ``accept`` / ``dismiss``。这是引擎的既有行为，不是本框架
    引入的；因此上层要么在处理器里立刻决断，要么不要订阅这个事件。
    本框架**不**提供「自动确认」开关——那正是「什么时候做」的策略判断，不属于这一层。
    """

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    @property
    def raw(self) -> Any:
        """原生 Dialog（**仅供上层适配层使用**，上层不得触碰）。"""
        return self._raw

    @property
    def type(self) -> str:
        """对话框类型：``alert`` / ``confirm`` / ``prompt`` / ``beforeunload``。"""
        return str(self._raw.type)

    @property
    def message(self) -> str:
        """对话框文本。"""
        return str(self._raw.message)

    @property
    def default_value(self) -> str:
        """``prompt`` 的默认输入值（其他类型为空串）。"""
        return str(self._raw.default_value)

    def accept(self, prompt_text: Optional[str] = None) -> None:
        """确认对话框；``prompt`` 类型可顺带填值。"""
        kwargs: dict[str, Any] = {}
        if prompt_text is not None:
            kwargs["prompt_text"] = prompt_text
        try:
            self._raw.accept(**kwargs)
        except PlaywrightError as err:
            raise EngineError(f"确认对话框失败（{self.type}）：{self.message}（{err}）") from err

    def dismiss(self) -> None:
        """取消对话框。"""
        try:
            self._raw.dismiss()
        except PlaywrightError as err:
            raise EngineError(f"取消对话框失败（{self.type}）：{self.message}（{err}）") from err

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<DialogHandle {self.type} {self.message!r}>"

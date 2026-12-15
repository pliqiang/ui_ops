"""页面句柄：把 Playwright ``Page`` 包成框架类型。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 2（所有权）、决策 7（frame 是作用域链的一段）
与决策 8（截图原语）。

**注意 ``raw``**：它是 engine 与上层适配层之间的唯一毛细管——适配层必须拿到原生 Page
才能组合 iframe 链并构造 Locator（见 04 篇第二节「原生对象毛细管」）。
上层（``scope`` / ``ui`` / ``verify``）不得触碰它；
``_expect_target()`` 则是给 ``verify.check`` 用的鸭子协议（避免 verify 依赖 engine 类型）。

**关于「frame 作用域链」**：任务 2.7 要求 ``PageHandle`` 承担 frame 链，但决策 7 把链的
**组装**明确交给了上层适配层（``resolve(page, chain, selector)`` 逐段下钻）。两处并不矛盾，
只是分工：``PageHandle`` 是链的**起点**（:attr:`PageHandle.frame_chain` 是空链，
:attr:`PageHandle.raw` 是链的根），链的拼接与解析不在这层做——
否则 engine 就要认识 Locator，而 Locator 属于交互适配（04 篇第五节接口契约）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional, Union

from playwright.sync_api import Error as PlaywrightError

from ..errors import EngineError
from ..units import ms

if TYPE_CHECKING:  # 仅供静态分析：原生 Page 是引擎类型，运行时无需导入（Playwright 已随引擎加载）
    from playwright.sync_api import Page, Frame


@dataclass(frozen=True)
class ConsoleMessage:
    """一条控制台消息的**纯数据**副本（不含任何引擎对象）。

    与 ``NetworkRecord`` 同一条理由：原生 ``ConsoleMessage`` 带 ``JSHandle`` 参数，
    一旦所属页面关闭就不可读，因此这里在**读到的当场**把要用的字段抄成纯数据 ——
    可序列化、可跨进程、可在页面关闭之后继续看。

    :param type: ``"log"`` / ``"error"`` / ``"warning"`` / ``"debug"`` / ``"info"`` …
    :param text: 文本内容
    :param url: 来源 URL（取不到时为空串）
    :param line: 行号；未知为 ``None``
    :param column: 列号；未知为 ``None``
    """

    type: str = ""
    text: str = ""
    url: str = ""
    line: Optional[int] = None
    column: Optional[int] = None

    def describe(self) -> str:
        """一行可读描述。"""
        if self.line is not None:
            where = f"{self.url or '<未知来源>'}:{self.line}"
        else:
            where = self.url or "<未知来源>"
        return f"[{self.type}] {self.text}（{where}）"


@dataclass(frozen=True)
class PageError:
    """一个**未被捕获的 JS 异常**的纯数据副本。

    ⚠️ 与「控制台里的 error 消息」**不是一回事**：``ConsoleMessage(type="error")``
    包含被 ``console.error`` 主动打出来的东西（第三方库的告警也走这条），
    而这里只收**没人接住的异常**。做「页面无 JS 报错」的断言时前者噪声大得多，
    所以两者分开给、不合并。
    """

    name: str = ""
    message: str = ""
    stack: str = ""

    def describe(self) -> str:
        """一行可读描述。"""
        return f"{self.name}: {self.message}" if self.name else self.message


class PageHandle:
    """一个页面的句柄；只暴露框架语义（导航 / 激活 / 关闭 / 截图 / 取值）。"""

    def __init__(self, raw: Any, *, context: Any = None, stack: Any = None) -> None:
        self._raw = raw
        self._context = context
        self._stack = stack
        self._closed = False

    # ── 身份与观测 ──────────────────────────────────────────────────────────
    @property
    def raw(self) -> "Page":
        """原生 Page（**仅供上层适配层使用**，上层不得触碰）。"""
        return self._raw

    @property
    def context(self) -> Any:
        """所属的 :class:`~ui_ops.engine.context.Context`。"""
        return self._context

    @property
    def frame_chain(self) -> tuple[str, ...]:
        """本页面在 iframe 作用域链里的位置：页面是链的**起点**，因此是空链。

        链的拼接（``#ibm-iframe`` → ``iframe[src*='...']``）由上层适配层的 ``resolve()``
        完成（决策 7）：一条链、一个概念，``ui`` 层的 ``el.frame(sel)`` 只是往链上追加一段。
        """
        return ()

    def is_closed(self) -> bool:
        """页面是否已关闭（自己关的，或被浏览器关的）。"""
        if self._closed:
            return True
        try:
            return bool(self._raw.is_closed())
        except PlaywrightError:
            return True

    def url(self) -> str:
        """当前 URL。"""
        try:
            return str(self._raw.url)
        except PlaywrightError as err:
            raise EngineError(f"读取页面 URL 失败（页面可能已关闭）：{err}") from err

    def title(self) -> str:
        """当前标题。"""
        try:
            return str(self._raw.title())
        except PlaywrightError as err:
            raise EngineError(f"读取页面标题失败（页面可能已关闭）：{err}") from err

    # ── 机械动作 ────────────────────────────────────────────────────────────
    def goto(self, url: str, *, timeout: Optional[float] = None, wait_until: Optional[str] = None) -> "PageHandle":
        """导航到 ``url``（引擎自带加载等待）。

        :param timeout: 秒；``None`` 表示不传超时（用引擎默认），**不是** 0
        """
        kwargs: dict[str, Any] = {}
        converted = ms(timeout)
        if converted is not None:
            kwargs["timeout"] = converted
        if wait_until is not None:
            kwargs["wait_until"] = wait_until
        try:
            self._raw.goto(url, **kwargs)
        except PlaywrightError as err:
            raise EngineError(f"导航失败：{url}（{err}）", url=url) from err
        return self

    def bring_to_front(self) -> "PageHandle":
        """把页面带到前台（引擎级「激活」原语；「谁是当前页」是 scope 的语义）。"""
        try:
            self._raw.bring_to_front()
        except PlaywrightError as err:
            raise EngineError(f"激活页面失败：{err}") from err
        return self

    def reload(self, *, timeout: Optional[float] = None, wait_until: Optional[str] = None) -> "PageHandle":
        """刷新当前页面（引擎自带加载等待）。"""
        kwargs: dict[str, Any] = {}
        converted = ms(timeout)
        if converted is not None:
            kwargs["timeout"] = converted
        if wait_until is not None:
            kwargs["wait_until"] = wait_until
        try:
            self._raw.reload(**kwargs)
        except PlaywrightError as err:
            raise EngineError(f"刷新页面失败：{err}") from err
        return self

    def go_back(self, *, timeout: Optional[float] = None, wait_until: Optional[str] = None) -> "PageHandle":
        """浏览器后退。**无历史可退时引擎返回 ``None``**——那不是失败，因此不抛异常。"""
        return self._history("go_back", "后退", timeout=timeout, wait_until=wait_until)

    def go_forward(self, *, timeout: Optional[float] = None, wait_until: Optional[str] = None) -> "PageHandle":
        """浏览器前进（语义与 :meth:`go_back` 对称）。"""
        return self._history("go_forward", "前进", timeout=timeout, wait_until=wait_until)

    def _history(
        self,
        name: str,
        label: str,
        *,
        timeout: Optional[float] = None,
        wait_until: Optional[str] = None,
    ) -> "PageHandle":
        kwargs: dict[str, Any] = {}
        converted = ms(timeout)
        if converted is not None:
            kwargs["timeout"] = converted
        if wait_until is not None:
            kwargs["wait_until"] = wait_until
        try:
            getattr(self._raw, name)(**kwargs)
        except PlaywrightError as err:
            raise EngineError(f"浏览器{label}失败：{err}") from err
        return self

    # ── 浏览器存储（localStorage / sessionStorage） ───────────────────────────
    #: 允许的存储种类；闭集，避免这里长成一个「执行任意 JS」的通用口子
    STORAGE_KINDS: tuple[str, ...] = ("local", "session")

    def storage(self, kind: str, key: Optional[str] = None, value: Optional[str] = None) -> Any:
        """读写浏览器存储（``local`` / ``session``）。

        **为什么要有它**：旧包有 ``ops.set_local_storage`` / ``get_local_storage``，
        业务层用它预置前端状态（实测调用点 ``login_page.py:336``）。新框架若不给原语，
        业务代码只能碰 ``page.raw.evaluate(...)``——而 ``raw`` 是文档写明「仅供适配层」的
        毛细管，碰它会破坏分层。因此这里开一个**语义明确**的口子：抽象的是「浏览器存储」，
        不是「执行任意代码」（见 ``business/.../login_view.py`` 的缺口记录）。

        :param kind: ``"local"`` 或 ``"session"``
        :param key: ``None`` 表示清空该存储的全部键
        :param value: ``None`` 表示读，有值表示写
        :returns: ``key`` 与 ``value`` 都为 ``None`` 时返回整个存储的字典；
            给 ``key`` 不给 ``value`` 时返回值（不存在则 ``None``）；
            写入时返回 ``None``
        :raises EngineError: ``kind`` 非法，或页面没有可用的存储
            （典型是尚未导航，``about:blank`` 没有 storage）
        """
        if kind not in self.STORAGE_KINDS:
            raise EngineError(
                f"未知的存储种类 {kind!r}；只支持 {list(self.STORAGE_KINDS)}"
            )
        store = "localStorage" if kind == "local" else "sessionStorage"
        if key is None:
            script = f"() => Object.fromEntries(Object.entries({store}))"
            return self._evaluate(script)
        if value is None:
            script = f"(k) => {store}.getItem(k)"
            return self._evaluate(script, key)
        script = f"(kv) => {store}.setItem(kv[0], kv[1])"
        self._evaluate(script, [key, value])
        return None

    def clear_storage(self, kind: str) -> "PageHandle":
        """清空 ``kind`` 存储的全部键（等于 ``storage(kind)`` 且 ``key=None``）。"""
        if kind not in self.STORAGE_KINDS:
            raise EngineError(
                f"未知的存储种类 {kind!r}；只支持 {list(self.STORAGE_KINDS)}"
            )
        store = "localStorage" if kind == "local" else "sessionStorage"
        self._evaluate(f"() => {store}.clear()")
        return self

    def _evaluate(self, script: str, arg: Any = None) -> Any:
        """在页面里求值（**私有**：只服务于上面的存储原语，不是通用透传口）。"""
        try:
            if arg is None:
                return self._raw.evaluate(script)
            return self._raw.evaluate(script, arg)
        except PlaywrightError as err:
            raise EngineError(f"访问浏览器存储失败：{err}") from err

    # ── 全局键盘（发给页面，不针对元素） ────────────────────────────────────
    # 三个原语都走引擎的 ``page.keyboard``；``scope/keyboard.py`` 的 mixin 是它们的
    # 使用者。放在 engine 层是因为只有 ``engine/`` 与 ``adapter/`` 能碰引擎
    # （架构约束 1，由 test_architecture.py 守护）。
    def keyboard_press(self, key: str, **kwargs: Any) -> "PageHandle":
        """按一次键（页面级；组合键用 ``+`` 连接，如 ``"Control+s"``）。"""
        try:
            self._raw.keyboard.press(key, **kwargs)
        except PlaywrightError as err:
            raise EngineError(f"页面级按键失败（key={key!r}）：{err}") from err
        return self

    def keyboard_down(self, key: str) -> "PageHandle":
        """按住某个键（**必须**与 :meth:`keyboard_up` 配对，否则后续操作都带着它）。"""
        try:
            self._raw.keyboard.down(key)
        except PlaywrightError as err:
            raise EngineError(f"按住键失败（key={key!r}）：{err}") from err
        return self

    def keyboard_up(self, key: str) -> "PageHandle":
        """松开 :meth:`keyboard_down` 按住的键。"""
        try:
            self._raw.keyboard.up(key)
        except PlaywrightError as err:
            raise EngineError(f"松开键失败（key={key!r}）：{err}") from err
        return self

    def content(self) -> str:
        """页面 HTML（证据采集用）。"""
        try:
            return str(self._raw.content())
        except PlaywrightError as err:
            raise EngineError(f"读取页面内容失败：{err}") from err

    # ── 页面日志（**读取式**：不需要订阅，因此不需要管生命周期） ──────────────
    def console_messages(self) -> "tuple[ConsoleMessage, ...]":
        """自导航以来浏览器记录的**全部**控制台消息（``playwright >= 1.56``）。

        **为什么这是「闭合验收缺口」的那一件**：在此之前要断言「页面没有 JS 报错」
        只能靠 ``Scope.on(...)`` 自己订阅 + 自己维护生命周期（漏摘监听器就是泄漏，
        而且订阅只覆盖**订阅之后**发生的事）。这个 API 是**读取式**的 ——
        用例结束前一次性读整场，无需任何装配，也拿得到动作之前发生的事。
        """
        try:
            items = self._raw.console_messages()
        except AttributeError as err:  # 引擎版本过旧
            raise EngineError(
                f"当前 Playwright 没有 page.console_messages()（需 >=1.56，"
                f"本项目钉住 {_required_version()}）：{err}"
            ) from err
        except PlaywrightError as err:
            raise EngineError(f"读取控制台消息失败：{err}") from err
        return tuple(_console_message(item) for item in items)

    def page_errors(self) -> "tuple[PageError, ...]":
        """自导航以来**未被捕获的 JS 异常**（``playwright >= 1.56``）。

        只收「没人接住的异常」（``pageerror`` 事件的那一类），**不含**
        ``console.error`` 主动打出来的消息 —— 后者噪声大得多，见 :class:`PageError`。
        """
        try:
            items = self._raw.page_errors()
        except AttributeError as err:
            raise EngineError(
                f"当前 Playwright 没有 page.page_errors()（需 >=1.56，"
                f"本项目钉住 {_required_version()}）：{err}"
            ) from err
        except PlaywrightError as err:
            raise EngineError(f"读取页面异常失败：{err}") from err
        return tuple(_page_error(item) for item in items)

    def screenshot(
        self,
        path: Optional[str] = None,
        *,
        full_page: bool = True,
        clip: Optional[dict[str, float]] = None,
    ) -> Union[str, bytes]:
        """截图原语（**只截图，不决定何时截**——何时截是证据层的策略）。

        :param path: 落盘路径；``None`` 时返回图片字节（供上层内嵌到报告里）
        :param full_page: 是否整页截图
        :param clip: 裁剪区域（``{"x","y","width","height"}``）
        :return: 给了 ``path`` 就返回 ``path``，否则返回图片字节
        """
        kwargs: dict[str, Any] = {"full_page": full_page}
        if clip is not None:
            kwargs["clip"] = clip
        try:
            if path is None:
                return bytes(self._raw.screenshot(**kwargs))
            self._raw.screenshot(path=path, **kwargs)
        except PlaywrightError as err:
            target = path if path is not None else "<内存>"
            raise EngineError(f"截图失败：{target}（{err}）") from err
        return path

    def pause(self, *, reason: str = "") -> None:
        """暂停引擎执行并进入 Inspector（**机械原语，不决定何时调**）。

        只服务于「失败时停下来人工看一眼」这一类调试场景：
        ``--po-pause-on-failure`` 的组合矩阵（05 篇第四节）要求「有头 + 保留浏览器 +
        失败暂停」三个开关同时成立才调它——所以「要不要暂停」是**策略**（属于插件），
        而「怎么暂停」是**机械动作**（属于这里）。

        两条引擎事实写在 docstring 里，避免使用方以为它总能工作：

        * 无头模式下引擎把它当作空操作，因此**无头时调用等于什么都没做**——
          这正是矩阵要求 ``headed`` 的原因（框架不替你把它变成一次长时间 sleep）；
        * 进入 Inspector 后用例会**一直阻塞**到人工继续，所以绝不能在 CI 里打开；
          插件为此提供了 :data:`ui_ops.pytest_plugin` 的 ``--po-no-pause`` 硬开关。
        """
        if reason:
            logging.getLogger("ui_ops.engine.page").info("进入 Inspector：%s", reason)
        try:
            # 引擎的 ``Page.pause()`` 返回 ``None``（进入 Inspector 阻塞到人工继续）；
            # 旧注解 ``Union[str, bytes]`` 是从 screenshot 复制来的错误契约。
            self._raw.pause()
        except PlaywrightError as err:
            raise EngineError(f"暂停页面失败：{err}") from err

    def close(self) -> None:
        """关闭页面（幂等；异常隔离，绝不打断调用方的释放链）。

        关闭后把自己从资源栈里摘掉：页面可能被 ``close_current()`` 单独关掉，
        而它登记在作用域层，不摘掉就会在栈里留一个「已经关掉的页面」。
        """
        if self._closed:
            return
        self._closed = True
        try:
            self._raw.close()
        except Exception as exc:  # noqa: BLE001 - 释放阶段吞掉一切
            logging.getLogger("ui_ops.engine.page").warning("关闭页面失败（已忽略）：%s", exc)
        finally:
            if self._stack is not None:
                self._stack.release(self)

    # ── verify 的鸭子协议 ───────────────────────────────────────────────────
    def _expect_target(self) -> tuple[str, Any, dict[str, Any]]:
        """返回 ``("page", 原生 Page, 元数据)``，供 ``check(page).to_have_url(...)`` 使用。

        元数据里的 ``page`` 是**句柄自己**：``check`` 失败时的取证要「失败发生的那一页」，
        而不是「取证那一刻的当前活动页」（多标签下这两者不一定是同一个）。

        ``title`` 也在这里取：软断言把「失败发生在哪一页」记进账本时要带上它，
        而翻页之后这个信息再也取不回来。代价是**一次额外协议往返**——
        但本方法只在断言**失败**时被走到（见 ``check._assert`` 的调用点），
        正常路径不受影响。
        """
        try:
            url: Optional[str] = self._raw.url
        except Exception:  # noqa: BLE001 - 诊断增强
            url = None
        title = ""
        try:
            title = str(self._raw.title())
        except Exception:  # noqa: BLE001 - 标题只是诊断增强，取不到不该影响断言
            title = ""
        return ("page", self._raw, {"url": url, "title": title, "page": self})

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        try:
            current = self._raw.url
        except Exception:  # noqa: BLE001
            current = "<已关闭>"
        state = "已关闭" if self._closed else "存活"
        return f"<PageHandle {state} url={current}>"


# ── 原生对象 → 纯数据（读到的当场抄下来，见两个 dataclass 的文档） ────────────
def _required_version() -> str:
    """本项目钉住的引擎版本（只在报错消息里用，因此局部导入避免模块级牵连）。"""
    from . import compat

    return compat.REQUIRED_VERSION


def _console_message(item: Any) -> ConsoleMessage:
    """把原生 ``ConsoleMessage`` 抄成 :class:`ConsoleMessage`。

    ``location`` 在不同版本里可能给字典也可能给对象，两种都认 ——
    这两条 API 是 1.56 才有的，形状还在动，读日志这件事不该因为取不到行列号就整个失败。
    """
    location = getattr(item, "location", None) or {}

    def part(name: str) -> Any:
        if isinstance(location, dict):
            return location.get(name)
        return getattr(location, name, None)

    line = part("lineNumber")
    column = part("columnNumber")
    return ConsoleMessage(
        type=str(getattr(item, "type", "") or ""),
        text=str(getattr(item, "text", "") or ""),
        url=str(part("url") or ""),
        line=None if line is None else int(line),
        column=None if column is None else int(column),
    )


def _page_error(item: Any) -> PageError:
    """把原生页面异常（Playwright ``Error``）抄成 :class:`PageError`。"""
    return PageError(
        name=str(getattr(item, "name", "") or ""),
        message=str(getattr(item, "message", "") or ""),
        stack=str(getattr(item, "stack", "") or ""),
    )

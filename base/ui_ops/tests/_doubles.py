"""测试替身：不依赖真实浏览器的 FakeBrowser / FakeContext / FakePage / FakeLocator。

按 Phase 0 任务 0.4 的目标设计——**不是只满足当前测试**，而是能驱动三类代码：

* ``engine``：:class:`FakePlaywright` 让 ``Engine.start/shutdown`` 可以在没有浏览器时跑通，
  从而验证装配、资源释放顺序、异常路径回滚；
* ``scope``：:class:`FakeContext` 支持多页、已关闭页、新标签与新响应；
* ``ui`` / ``adapter``：:class:`FakeLocator` 复刻真实引擎的**可观测行为**：

  - ``matches == 0`` → 动作抛 ``TimeoutError``（框架翻译成 ``TargetNotMatched``）
  - ``matches > 1`` → 动作抛 "strict mode violation"（框架翻译成 ``TargetAmbiguous``，带 matches）
  - ``count()`` / ``is_visible()`` **不抛错**，与真实 Playwright 一致
    （真实引擎的行为已用探针实测确认）

这些行为之所以在替身里如实复刻，是因为**异常翻译与严格模式正是最需要单测的两处**，
而它们在真实浏览器上很难稳定构造。

两个能力是给 ``retry`` 测试用的：

* ``raise_on={"click": [第一个异常, 第二个异常]}`` —— 传**列表**时每抛一次 ``pop(0)``，
  于是可以构造「第一次失败、第二次成功」；列表由调用方持有，因此跨多次解析仍然有效。
* ``effects={"click": fn}`` —— 动作成功后触发副作用，模拟「点了之后页面状态变了」。
"""

from __future__ import annotations

import fnmatch
from typing import Any, Callable, Optional, Sequence

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError


class CallLog:
    """调用序列记录器。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, tuple, dict]] = []

    def record(self, target: str, method: str, args: tuple = (), kwargs: Optional[dict] = None) -> None:
        """记录一次调用。"""
        self.calls.append((target, method, tuple(args), dict(kwargs or {})))

    def count(self, method: Optional[str] = None, target: Optional[str] = None) -> int:
        """按方法名（可选再按目标）统计调用次数。"""
        return sum(
            1
            for call_target, call_method, _, _ in self.calls
            if (method is None or call_method == method) and (target is None or call_target == target)
        )

    def names(self) -> list[str]:
        """调用序列的方法名列表。"""
        return [method for _, method, _, _ in self.calls]

    def last(self) -> Optional[tuple[str, str, tuple, dict]]:
        """最后一次调用。"""
        return self.calls[-1] if self.calls else None

    def reset(self) -> None:
        """清空记录。"""
        self.calls.clear()

    def __len__(self) -> int:
        return len(self.calls)

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<CallLog {self.names()!r}>"


class FakeLocator:
    """引擎 Locator 的替身（行为见模块 docstring）。"""

    def __init__(
        self,
        page: Any = None,
        selector: str = "",
        *,
        matches: int = 1,
        text: str = "",
        texts: Optional[Sequence[str]] = None,
        value: str = "",
        attributes: Optional[dict] = None,
        visible: bool = True,
        enabled: bool = True,
        checked: bool = False,
        log: Optional[CallLog] = None,
        raise_on: Optional[dict] = None,
        effects: Optional[dict] = None,
        index: Optional[int] = None,
        target: str = "locator",
    ) -> None:
        self._page = page
        self._selector = selector
        self._matches = matches
        self._text = text
        self._texts = list(texts) if texts is not None else ([text] * matches if text else ["文本"] * matches)
        self._value = value
        self._attributes = dict(attributes or {})
        self._visible = visible
        self._enabled = enabled
        self._checked = checked
        self._log = log if log is not None else CallLog()
        self._raise_on = dict(raise_on or {})
        self._effects = dict(effects or {})
        self._index = index
        self._target = target

    # ── 内部 ────────────────────────────────────────────────────────────────
    def _derive(self, **overrides: Any) -> "FakeLocator":
        """派生一个同行为的替身（``nth`` / ``filter`` / ``locator`` 用）。"""
        params = dict(
            matches=self._matches,
            text=self._text,
            texts=self._texts,
            value=self._value,
            attributes=self._attributes,
            visible=self._visible,
            enabled=self._enabled,
            checked=self._checked,
            log=self._log,
            raise_on=self._raise_on,
            effects=self._effects,
            target=self._target,
        )
        params.update(overrides)
        return FakeLocator(self._page, self._selector, **params)

    def _record(self, method: str, args: tuple = (), kwargs: Optional[dict] = None) -> None:
        self._log.record(self._target, method, args, kwargs)

    def _maybe_raise(self, method: str) -> None:
        """注入异常优先于一切——它模拟的是引擎层的意外失败。"""
        injected = self._raise_on.get(method)
        if injected is None:
            return
        if isinstance(injected, list):
            if not injected:
                return
            raise injected.pop(0)
        if isinstance(injected, BaseException):
            raise injected
        raise injected(f"注入的异常：{method}")

    def _apply_effect(self, method: str) -> None:
        """动作成功后触发副作用（模拟「点了之后页面状态变了」）。"""
        effect = self._effects.get(method)
        if effect is not None:
            effect(self)

    def _assert_actionable(self, method: str) -> None:
        """复刻真实引擎在动作前/读取前的行为。"""
        self._maybe_raise(method)
        if self._matches == 0:
            raise PlaywrightTimeoutError(
                f"Timeout 30000ms exceeded.\n"
                f'Call log:\n  - waiting for locator("{self._selector}")\n'
            )
        if self._matches > 1:
            raise PlaywrightError(
                f'locator("{self._selector}"): Error: strict mode violation: '
                f'locator("{self._selector}") resolved to {self._matches} elements'
            )

    # ── 动作 ────────────────────────────────────────────────────────────────
    def _action(self, method: str, *args: Any, **kwargs: Any) -> None:
        self._assert_actionable(method)
        self._record(method, args, kwargs)
        self._apply_effect(method)

    def click(self, **kwargs: Any) -> None:
        """点击。"""
        self._action("click", **kwargs)

    def dblclick(self, **kwargs: Any) -> None:
        """双击。"""
        self._action("dblclick", **kwargs)

    def hover(self, **kwargs: Any) -> None:
        """悬停。"""
        self._action("hover", **kwargs)

    def fill(self, value: str, **kwargs: Any) -> None:
        """填值。"""
        self._value = value
        self._action("fill", value, **kwargs)

    def clear(self, **kwargs: Any) -> None:
        """清空。"""
        self._value = ""
        self._action("clear", **kwargs)

    def press(self, key: str, **kwargs: Any) -> None:
        """按键。"""
        self._action("press", key, **kwargs)

    def press_sequentially(self, text: str, **kwargs: Any) -> None:
        """逐字输入（Phase 3 新增原语）。"""
        self._value = text
        self._action("press_sequentially", text, **kwargs)

    def drag_to(self, target: Any, **kwargs: Any) -> None:
        """拖拽到目标 Locator（Phase 3 新增原语）。"""
        self._action("drag_to", target, **kwargs)

    def check(self, **kwargs: Any) -> None:
        """勾选。"""
        self._checked = True
        self._action("check", **kwargs)

    def uncheck(self, **kwargs: Any) -> None:
        """取消勾选。"""
        self._checked = False
        self._action("uncheck", **kwargs)

    def select_option(self, value: Any, **kwargs: Any) -> None:
        """选择。"""
        self._value = value if isinstance(value, str) else str(value)
        self._action("select_option", value, **kwargs)

    def focus(self, **kwargs: Any) -> None:
        """聚焦。"""
        self._action("focus", **kwargs)

    def blur(self, **kwargs: Any) -> None:
        """失焦。"""
        self._action("blur", **kwargs)

    def scroll_into_view_if_needed(self, **kwargs: Any) -> None:
        """滚动到可视区。"""
        self._action("scroll_into_view_if_needed", **kwargs)

    def set_input_files(self, files: Any, **kwargs: Any) -> None:
        """上传文件。"""
        self._action("set_input_files", files, **kwargs)

    def wait_for(self, *, state: str = "visible", timeout: Any = None) -> None:
        """等待（不满足条件时抛超时，模拟元素一直不满足）。"""
        self._maybe_raise("wait_for")
        if state == "visible" and (not self._visible or self._matches == 0):
            raise PlaywrightTimeoutError(f'Timeout {timeout}ms exceeded.\n  - waiting for locator("{self._selector}")')
        if state == "hidden" and self._visible and self._matches > 0:
            raise PlaywrightTimeoutError(f'Timeout {timeout}ms exceeded.\n  - waiting for locator("{self._selector}")')
        if state == "attached" and self._matches == 0:
            raise PlaywrightTimeoutError(f"Timeout {timeout}ms exceeded.")
        if state == "detached" and self._matches > 0:
            raise PlaywrightTimeoutError(f"Timeout {timeout}ms exceeded.")
        self._record("wait_for", (state,), {"timeout": timeout})

    # ── 读取 ────────────────────────────────────────────────────────────────
    def inner_text(self, **kwargs: Any) -> str:
        """文本。"""
        self._assert_actionable("inner_text")
        self._record("inner_text", kwargs=kwargs)
        return self._text

    def input_value(self, **kwargs: Any) -> str:
        """值。"""
        self._assert_actionable("input_value")
        self._record("input_value", kwargs=kwargs)
        return self._value

    def inner_html(self, **kwargs: Any) -> str:
        """内部 HTML。"""
        self._assert_actionable("inner_html")
        self._record("inner_html", kwargs=kwargs)
        return f"<span>{self._text}</span>"

    def get_attribute(self, name: str, **kwargs: Any) -> Optional[str]:
        """属性。"""
        self._assert_actionable("get_attribute")
        self._record("get_attribute", (name,), kwargs)
        return self._attributes.get(name)

    def evaluate(self, script: str, **kwargs: Any) -> Any:
        """求值（这里只用于取属性表）。"""
        self._assert_actionable("evaluate")
        self._record("evaluate", (script,), kwargs)
        return dict(self._attributes)

    def bounding_box(self, **kwargs: Any) -> dict:
        """包围盒。"""
        self._assert_actionable("bounding_box")
        self._record("bounding_box", kwargs=kwargs)
        return {"x": 0.0, "y": 0.0, "width": 10.0, "height": 10.0}

    def all_inner_texts(self, **kwargs: Any) -> list[str]:
        """批量文本（集合语义：不做严格检查）。"""
        self._maybe_raise("all_inner_texts")
        self._record("all_inner_texts", kwargs=kwargs)
        return list(self._texts)

    def all_input_values(self, **kwargs: Any) -> list[str]:
        """批量值（集合语义）。"""
        self._maybe_raise("all_input_values")
        self._record("all_input_values", kwargs=kwargs)
        return [self._value] * self._matches

    def count(self) -> int:
        """匹配数（不做严格检查，与真实引擎一致）。"""
        self._maybe_raise("count")
        self._record("count")
        return self._matches

    # ── 判定 ────────────────────────────────────────────────────────────────
    def is_visible(self) -> bool:
        """是否可见（元素不存在时返回 False，与真实引擎一致）。"""
        self._maybe_raise("is_visible")
        self._record("is_visible")
        return self._visible if self._matches else False

    def is_hidden(self) -> bool:
        """是否隐藏（元素不存在时返回 True，与真实引擎一致）。"""
        self._maybe_raise("is_hidden")
        self._record("is_hidden")
        return not self._visible if self._matches else True

    def is_enabled(self) -> bool:
        """是否可用。"""
        self._maybe_raise("is_enabled")
        self._record("is_enabled")
        return self._enabled if self._matches else False

    def is_checked(self) -> bool:
        """是否勾选。"""
        self._maybe_raise("is_checked")
        self._record("is_checked")
        return self._checked if self._matches else False

    # ── 收窄与组合 ──────────────────────────────────────────────────────────
    def nth(self, index: int) -> "FakeLocator":
        """取第 index 个（不再受严格检查）。

        ★ **保真修正（Phase 4）**：真引擎里 ``locator.nth(i).inner_text()`` 返回的是
        **第 i 个元素**的文本，而早期替身无论 ``index`` 是几都返回同一个 ``_text``——
        于是「实现把 index 丢掉了」这类缺陷在替身上看不出来（与 Phase 3 第零节同源的
        「替身保真度决定单测能不能发现缺陷」）。这里按 ``_texts[index]`` 取值，
        下标越界（或没有文本样本）时才退回 ``_text``。
        """
        self._record("nth", (index,))
        texts = list(self._texts)
        chosen = texts[index] if -len(texts) <= index < len(texts) else self._text
        return self._derive(matches=1, index=index, text=chosen)

    @property
    def first(self) -> "FakeLocator":
        """第一个。"""
        return self.nth(0)

    @property
    def last(self) -> "FakeLocator":
        """最后一个。"""
        return self.nth(-1)

    def filter(self, **kwargs: Any) -> "FakeLocator":
        """收窄（按文本过滤）。"""
        self._record("filter", kwargs=kwargs)
        needle = kwargs.get("has_text")
        texts = [item for item in self._texts if needle is None or needle in item]
        return self._derive(matches=len(texts), texts=texts, text=texts[0] if texts else "")

    def locator(self, selector: str, **kwargs: Any) -> "FakeLocator":
        """下钻（返回同行为的替身，目标名拼上子选择器，便于断言链条）。"""
        self._record("locator", (selector,), kwargs)
        return self._derive(target=f"{self._target}>>{selector}")

    def get_by_text(self, value: str, **kwargs: Any) -> "FakeLocator":
        """按文本定位。"""
        return self.locator(f"text={value}", **kwargs)

    def get_by_role(self, role: str, name: Optional[str] = None, **kwargs: Any) -> "FakeLocator":
        """按角色定位。"""
        return self.locator(f"role={role}[name={name}]", **kwargs)

    def get_by_placeholder(self, value: str, **kwargs: Any) -> "FakeLocator":
        """按占位符定位。"""
        return self.locator(f"placeholder={value}", **kwargs)

    def get_by_label(self, value: str, **kwargs: Any) -> "FakeLocator":
        """按标签定位。"""
        return self.locator(f"label={value}", **kwargs)

    def get_by_test_id(self, value: str, **kwargs: Any) -> "FakeLocator":
        """按 testid 定位。"""
        return self.locator(f"testid={value}", **kwargs)

    def frame_locator(self, selector: str) -> "FakeLocator":
        """iframe 下钻。"""
        self._record("frame_locator", (selector,))
        return self._derive(target=f"frame{selector}")

    def all(self) -> list["FakeLocator"]:
        """全部元素（集合语义）。"""
        return [self.nth(index) for index in range(self._matches)]

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<FakeLocator {self._selector!r} matches={self._matches}>"


class FakePage:
    """Playwright ``Page`` 的替身。

    Phase 3 加了一条**关键的保真**：构造时记住自己的 ``context``，
    ``is_closed()`` 会顺带触发一次 context 的「泵」（``pump``）。
    这复刻的是同步 API 的真实行为——**事件派发与客户端缓存刷新只发生在引擎调用期间**：
    浏览器自己开的页面先进入 ``_pending``（引擎知道，客户端缓存不知道），
    必须发生一次协议往返（这里就是 ``is_closed()``）才会进入 ``context.pages``。
    没有这条，``Scope._pump`` 的回归测试就只是装饰。
    """

    def __init__(
        self,
        *,
        name: str = "page",
        url: str = "about:blank",
        closed: bool = False,
        log: Optional[CallLog] = None,
        behaviors: Optional[dict] = None,
        context: Any = None,
    ) -> None:
        self._name = name
        self._url = url
        self._closed = closed
        self._log = log if log is not None else CallLog()
        self._behaviors = dict(behaviors or {})
        self._context = context
        #: Phase 2：事件监听与待取事件（``on`` / ``emit`` / ``expect_event``）
        self._listeners: dict[str, list] = {}
        self._events: dict[str, list] = {}
        #: Phase 2：视频产物（``record_video_dir`` 打开时才有；``None`` = 没开录制）
        self.video: Optional[FakeVideo] = None
        #: 历史栈（供 ``go_back`` / ``go_forward``）：真实浏览器里由引擎维护，
        #: 替身只保留「够用来断言前进后退语义」的最小一份。
        self._back_stack: list[str] = []
        self._forward_stack: list[str] = []
        #: 浏览器存储（``FakePage.evaluate`` 真实维护，见那个方法的说明）
        self._local_storage: dict[str, str] = {}
        self._session_storage: dict[str, str] = {}

    # ── 事件（Phase 2） ─────────────────────────────────────────────────────
    def on(self, event: str, handler: Any) -> None:
        """注册事件处理器（真实引擎的同名 API）。"""
        self._listeners.setdefault(event, []).append(handler)
        self._log.record(self._name, "on", (event,))

    def remove_listener(self, event: str, handler: Any) -> None:
        """摘掉事件处理器（真实引擎的同名 API；Phase 3 的监听器泄漏回归用）。"""
        handlers = self._listeners.get(event, [])
        if handler in handlers:
            handlers.remove(handler)
        self._log.record(self._name, "remove_listener", (event,))

    def emit(self, event: str, value: Any = None) -> int:
        """触发事件并返回被调用的处理器数量（**替身专用**，真实引擎由浏览器触发）。"""
        handlers = list(self._listeners.get(event, []))
        self._log.record(self._name, f"emit:{event}")
        for handler in handlers:
            handler(value)
        return len(handlers)

    def queue_event(self, event: str, value: Any) -> None:
        """排队一个待 ``expect_event`` 取走的事件（替身专用）。"""
        self._events.setdefault(event, []).append(value)

    def expect_event(self, event: str, predicate: Any = None, *, timeout: Any = None) -> "_FakeEventExpect":
        """等待一个事件（真实引擎的同名 API：``predicate`` 是**位置参数**）。"""
        return _FakeEventExpect(self, event, timeout=timeout, predicate=predicate)

    def take_event(self, event: str, predicate: Any = None) -> Any:
        """取出一个已排队的事件；没有则返回 ``None``。"""
        queue = self._events.get(event, [])
        for index, value in enumerate(queue):
            if predicate is None or predicate(value):
                return queue.pop(index)
        return None

    # ── 配置 ────────────────────────────────────────────────────────────────
    def setup_locator(self, selector: str, **behavior: Any) -> None:
        """声明某个选择器的行为（``matches`` / ``text`` / ``visible`` / ``raise_on`` …）。"""
        self._behaviors[selector] = behavior

    # ── 观测 ────────────────────────────────────────────────────────────────
    @property
    def url(self) -> str:
        """当前 URL。"""
        return self._url

    @property
    def name(self) -> str:
        """替身名字（断言「动作落在哪一页」时用）。"""
        return self._name

    def is_closed(self) -> bool:
        """是否已关闭。

        ⚠️ **这里刻意不触发「泵」**：真实引擎里 ``page.is_closed()`` 是**本地属性读**
        （Phase 3 实测，见 ``PHASE3_FINDINGS.md`` 第 1 条），不是协议往返，
        因此它不会派发积压事件。Phase 3 早期版本把这个替身写成「is_closed 会泵」，
        结果 ``Scope._pump`` 在真实浏览器上完全失效而单测全绿——
        替身的保真度直接决定了单测能不能发现它。要触发泵请调 :meth:`title`
        （或 framework ``Context.pump()``）。
        """
        return self._closed

    def close(self) -> None:
        """关闭。"""
        if self._closed:
            return
        self._log.record(self._name, "close")
        self._closed = True

    def bring_to_front(self) -> None:
        """带到前台。"""
        self._log.record(self._name, "bring_to_front")

    def pause(self) -> None:
        """进入 Inspector（真实引擎的同名 API）。

        ★ **Phase 5 的保真补充**：``PageHandle.pause()`` 是
        ``--po-pause-on-failure`` 组合矩阵的落点。替身里没有它，
        「矩阵说该暂停时到底暂停了没有」就只能靠人眼看报告，
        而组合矩阵恰恰是最容易写错、也最值得用断言钉住的东西。
        这里只记一次调用（真实引擎会一直阻塞到人工继续，替身显然不能真阻塞）。
        """
        self._log.record(self._name, "pause")

    def title(self) -> str:
        """页面标题。

        ★ **这是一次真实的「泵」**：真实引擎里 ``page.title()`` 是协议调用，会驱动事件派发
        （Phase 3 实测：``is_closed()`` / ``url`` 都是本地属性读，拿它们轮询看不到新标签；
        ``title()`` / ``evaluate()`` / ``wait_for_timeout()`` 才行）。
        框架的 ``Context.pump()`` 就是靠它把「浏览器已开新页、客户端缓存还旧」刷新出来。
        """
        self._log.record(self._name, "title")
        if self._context is not None:
            self._context.pump()
        if self._closed:
            raise PlaywrightError("Target page, context or browser has been closed")
        return f"标题-{self._name}"

    def goto(self, url: str, **kwargs: Any) -> None:
        """导航（并压入历史栈，供 :meth:`go_back` 使用）。"""
        if self._closed:
            raise PlaywrightError("Target page, context or browser has been closed")
        self._log.record(self._name, "goto", (url,), kwargs)
        if url != self._url:
            self._back_stack.append(self._url)
            # 真实浏览器里「导航到新地址」会作废前进栈——替身照做，
            # 否则 ``go_back`` → ``goto`` → ``go_forward`` 会走出一条真实引擎不会走的路径。
            self._forward_stack.clear()
        self._url = url

    def reload(self, **kwargs: Any) -> None:
        """刷新（真实引擎的同名 API）。

        记一次调用并**保留 URL**——刷新不改变地址，这正是「刷新后仍应停在同一页」
        这类断言的落点。
        """
        if self._closed:
            raise PlaywrightError("Target page, context or browser has been closed")
        self._log.record(self._name, "reload", (), kwargs)

    def go_back(self, **kwargs: Any) -> None:
        """后退：从历史栈弹出上一项（替身维护一个简历史，见 :meth:`goto`）。"""
        self._travel("go_back", kwargs)

    def go_forward(self, **kwargs: Any) -> None:
        """前进：与 :meth:`go_back` 对称。"""
        self._travel("go_forward", kwargs)

    def _travel(self, method: str, kwargs: dict) -> None:
        """前进 / 后退共用的历史栈移动。

        ★ **保真要点**：真实引擎在**没有可去的目标时返回 ``None`` 且不抛异常**
        （无历史可退不是失败）。替身必须复刻这一点，否则「无历史可退不该抛异常」
        这条契约在单测里根本立不起来。
        """
        if self._closed:
            raise PlaywrightError("Target page, context or browser has been closed")
        if method == "go_back":
            if not self._back_stack:
                self._log.record(self._name, method, (), kwargs)
                return
            self._forward_stack.append(self._url)
            self._url = self._back_stack.pop()
        else:
            if not self._forward_stack:
                self._log.record(self._name, method, (), kwargs)
                return
            self._back_stack.append(self._url)
            self._url = self._forward_stack.pop()
        self._log.record(self._name, method, (), kwargs)

    def wait_for_url(self, url: Any, **kwargs: Any) -> None:
        """等待 URL 匹配（Phase 3：``Scope.login`` / 页面级等待原语用）。

        匹配规则与真实引擎的三种入参一致：可调用谓词 / 带通配符的字符串 / 正则。
        不匹配时抛 ``TimeoutError``（上层翻译成 ``TimeoutExceeded``）。
        """
        self._log.record(self._name, "wait_for_url", (url,), kwargs)
        if callable(url):
            matched = bool(url(self._url))
        elif isinstance(url, str):
            pattern = url.replace("**", "*")
            matched = (
                fnmatch.fnmatch(self._url, pattern) if "*" in pattern else pattern in self._url
            )
        else:
            matched = bool(url.search(self._url))  # 已编译的正则
        if not matched:
            raise PlaywrightTimeoutError(
                f"Timeout {kwargs.get('timeout')}ms exceeded. waiting for url {url!r}"
            )

    def wait_for_load_state(self, state: Optional[str] = None, **kwargs: Any) -> None:
        """等待加载态（Phase 3：``Scope.idle()`` 用）。替身里总是立刻满足。"""
        self._log.record(self._name, "wait_for_load_state", (state,), kwargs)

    def content(self) -> str:
        """页面 HTML。"""
        return f"<html><body>{self._name}</body></html>"

    def screenshot(self, path: str = "", full_page: bool = True) -> bytes:
        """截图（不落盘）。

        ★ **Phase 5 的保真补充**：返回值里带上**页面名**（``b"<png:page2>"``）。
        真实引擎返回的是一张真图，而「这张图是哪一页的」在 Phase 5 恰恰是要断言的语义
        （``--po-screenshot`` 必须截**失败那一页**）。早期替身一律返回 ``b""``，
        于是「截错页」这类缺陷在替身上完全看不见——这正是 Phase 3/4 反复总结的那条教训：
        **替身里少一个真实行为，就少发现一类缺陷**。
        用假图字节而不是真 PNG 是有意的：测试关心的是「哪一页」，不是图像内容。
        """
        self._log.record(self._name, "screenshot", (path,), {"full_page": full_page})
        return f"<png:{self._name}>".encode("utf-8")

    def set_content(self, html: str, **kwargs: Any) -> None:
        """设置内容（替身里只记录）。"""
        self._log.record(self._name, "set_content", (html,), kwargs)

    def evaluate(self, script: str, arg: Any = None) -> Any:
        """在页面里求值——**只为存储原语实现，而且是真的实现**。

        ★ **为什么不做成「一律返回 None」的空壳**：``PageHandle.storage()`` 的三条语义
        （整体读 / 单键读 / 写）全靠 ``script`` 的形状区分，而这三条正是业务层
        （``login_page.py:336`` 的 ``floatingBallState``）真正依赖的东西。
        空壳替身会让「读到的其实是写进去的」这类断言永远成立——那等于没有测试。

        因此这里维护一份**真实的** localStorage / sessionStorage 字典，
        并按脚本里的存储名与 ``getItem`` / ``setItem`` / ``clear`` 分派。
        这复刻的是引擎的真实行为（真引擎在真页面里执行同一段 JS），
        又不是精确解析 JS——只覆盖框架自己会生成的那几种脚本形状。
        """
        self._log.record(self._name, "evaluate", (script,), {"arg": arg})
        if self._closed:
            raise PlaywrightError("Target page, context or browser has been closed")

        store_name = None
        for candidate in ("localStorage", "sessionStorage"):
            if candidate in script:
                store_name = candidate
                break
        if store_name is None:
            # 框架只会为存储生成脚本；其余脚本返回 arg 原样（够用的默认）
            return arg

        store = self._local_storage if store_name == "localStorage" else self._session_storage
        if "Object.fromEntries" in script:
            return dict(store)
        if ".getItem" in script:
            return store.get(arg)
        if ".setItem" in script:
            key, value = arg
            store[str(key)] = str(value)
            return None
        if ".clear" in script:
            store.clear()
            return None
        return None

    # ── 定位 ────────────────────────────────────────────────────────────────
    def locator(self, selector: str, **kwargs: Any) -> FakeLocator:
        """构造替身 Locator（行为由 :meth:`setup_locator` 声明）。"""
        behavior = self._behaviors.get(selector, {})
        return FakeLocator(self, selector, log=self._log, target=f"{self._name}:{selector}", **behavior)

    def get_by_text(self, value: str, **kwargs: Any) -> FakeLocator:
        """按文本定位。"""
        return self.locator(f"text={value}", **kwargs)

    def get_by_role(self, role: str, name: Optional[str] = None, **kwargs: Any) -> FakeLocator:
        """按角色定位。"""
        return self.locator(f"role={role}[name={name}]", **kwargs)

    def get_by_placeholder(self, value: str, **kwargs: Any) -> FakeLocator:
        """按占位符定位。"""
        return self.locator(f"placeholder={value}", **kwargs)

    def get_by_label(self, value: str, **kwargs: Any) -> FakeLocator:
        """按标签定位。"""
        return self.locator(f"label={value}", **kwargs)

    def get_by_test_id(self, value: str, **kwargs: Any) -> FakeLocator:
        """按 testid 定位。"""
        return self.locator(f"testid={value}", **kwargs)

    def frame_locator(self, selector: str) -> FakeLocator:
        """iframe 定位（Phase 3：补上调用记录，否则 frame 链的顺序无法断言）。"""
        self._log.record(self._name, "frame_locator", (selector,))
        return FakeLocator(self, selector, log=self._log, target=f"{self._name}:frame{selector}")

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        state = "已关闭" if self._closed else "存活"
        return f"<FakePage {self._name} {state} url={self._url}>"


class FakeResponse:
    """Playwright ``Response`` 的替身。"""

    def __init__(
        self,
        url: str = "http://127.0.0.1/api/ping",
        status: int = 200,
        body: Any = None,
        method: str = "POST",
    ) -> None:
        self.url = url
        self.status = status
        self.ok = 200 <= status < 400
        self._body = {"code": 0} if body is None else body
        self.request = type("FakeRequest", (), {"method": method})()

    def json(self) -> Any:
        """响应体。"""
        return self._body

    def text(self) -> str:
        """响应文本。"""
        return str(self._body)

    def header_value(self, name: str) -> Optional[str]:
        """响应头。"""
        return "application/json" if name.lower() == "content-type" else None


class FakeVideo:
    """Playwright ``Video`` 的替身（Phase 2 视频产物用）。"""

    def __init__(self, path: str, *, log: Optional[CallLog] = None) -> None:
        self._path = path
        self._log = log if log is not None else CallLog()
        self.path_error: Optional[BaseException] = None

    def path(self) -> str:
        """视频文件路径（真实引擎保证在 context 关闭时写完）。"""
        self._log.record("video", "path")
        if self.path_error is not None:
            raise self.path_error
        return self._path

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<FakeVideo {self._path!r}>"


class FakeTracing:
    """Playwright ``Tracing`` 的替身（Phase 2 能力包装用）。

    **Phase 5 的保真补充**：``start`` / ``stop`` 在所属 context 已关闭时会抛异常。
    真实 Playwright 就是这样（``Target page, context or browser has been closed``），
    少了这一条，替身就**看不出**「trace 收尾被放到 context 关闭之后」这个缺陷——
    Phase 5 第一版真的这么写了，而这个替身当时一声不吭地让它过了；
    真浏览器演示才把 warning 报出来。教训与 ``FakePage.screenshot`` 那条同源：
    **替身里少一个真实行为，就少发现一类缺陷。**
    """

    def __init__(self, *, log: Optional[CallLog] = None, context: Any = None) -> None:
        self._log = log if log is not None else CallLog()
        self._context = context
        self.started_with: list[dict] = []
        self.stopped_with: list[dict] = []
        self.active = False

    def _require_open(self, action: str) -> None:
        """context 关了就不许再动 tracing（复刻真实引擎的行为）。

        替身里 ``FakeContext.is_closed`` 是 **property**（与 ``FakePage.is_closed()`` 的方法
        写法不同——这是照着真实 Playwright 的两种风格抄的），所以这里两种都容得下。
        """
        context = self._context
        if context is None:
            return
        closed = context.is_closed
        if callable(closed):
            closed = closed()
        if closed:
            raise PlaywrightError(f"Target page, context or browser has been closed: Tracing.{action}")

    def start(self, **kwargs: Any) -> None:
        """开始录制。"""
        self._require_open("start")
        self.started_with.append(dict(kwargs))
        self.active = True
        self._log.record("tracing", "start", kwargs=kwargs)

    def stop(self, **kwargs: Any) -> None:
        """结束录制。"""
        self._require_open("stop")
        self.stopped_with.append(dict(kwargs))
        self.active = False
        self._log.record("tracing", "stop", kwargs=kwargs)


class FakeCdpSession:
    """Playwright ``CDPSession`` 的替身（Phase 2 CDP 包装用）。"""

    def __init__(self, *, session_id: str = "cdp-1", log: Optional[CallLog] = None) -> None:
        self.session_id = session_id
        self._log = log if log is not None else CallLog()
        self.sent: list[tuple[str, Any]] = []
        self.detached = False

    def send(self, method: str, **kwargs: Any) -> Any:
        """发送命令（``params`` 为关键字参数）。"""
        self.sent.append((method, kwargs.get("params")))
        self._log.record("cdp", "send", (method,), kwargs)
        return {"method": method}

    def detach(self) -> None:
        """关闭会话。"""
        self.detached = True
        self._log.record("cdp", "detach")


class FakeDownload:
    """Playwright ``Download`` 的替身（Phase 2 下载事件用）。"""

    def __init__(
        self,
        *,
        suggested_filename: str = "报表.xlsx",
        url: str = "http://127.0.0.1/export.xlsx",
        path: str = "C:/tmp/下载临时文件",
        failure: Optional[str] = None,
        log: Optional[CallLog] = None,
    ) -> None:
        self.suggested_filename = suggested_filename
        self.url = url
        self._path = path
        self._failure = failure
        self._log = log if log is not None else CallLog()
        self.saved_as: list[str] = []
        self.deleted = False
        #: ``path()`` 抛错时用的异常（模拟下载失败）
        self.path_error: Optional[BaseException] = None

    def path(self) -> str:
        """落盘路径。"""
        self._log.record("download", "path")
        if self.path_error is not None:
            raise self.path_error
        return self._path

    def save_as(self, path: str) -> None:
        """另存为。"""
        self.saved_as.append(path)
        self._log.record("download", "save_as", (path,))

    def failure(self) -> Optional[str]:
        """失败原因。"""
        return self._failure

    def delete(self) -> None:
        """删除临时文件。"""
        self.deleted = True
        self._log.record("download", "delete")

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<FakeDownload {self.suggested_filename!r}>"


class FakeDialog:
    """Playwright ``Dialog`` 的替身（Phase 2 对话框事件用）。"""

    def __init__(
        self,
        *,
        type: str = "confirm",  # noqa: A002 - 与真实引擎的属性名保持一致
        message: str = "确定要删除吗？",
        default_value: str = "",
        log: Optional[CallLog] = None,
    ) -> None:
        self.type = type
        self.message = message
        self.default_value = default_value
        self._log = log if log is not None else CallLog()
        self.accepted: list[Optional[str]] = []
        self.dismissed = False

    def accept(self, prompt_text: Optional[str] = None) -> None:
        """确认。"""
        self.accepted.append(prompt_text)
        self._log.record("dialog", "accept", (prompt_text,))

    def dismiss(self) -> None:
        """取消。"""
        self.dismissed = True
        self._log.record("dialog", "dismiss")

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<FakeDialog {self.type} {self.message!r}>"


class _FakeEventExpect:
    """``page.expect_event(...)`` 的上下文管理器替身。"""

    def __init__(self, page: "FakePage", event: str, *, timeout: Any = None, predicate: Any = None) -> None:
        self._page = page
        self._event = event
        self._timeout = timeout
        self._predicate = predicate
        self._value: Any = None

    def __enter__(self) -> "_FakeEventExpect":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc_type is not None:
            return False
        found = self._page.take_event(self._event, self._predicate)
        if found is None:
            raise PlaywrightTimeoutError(
                f"Timeout {self._timeout}ms exceeded. waiting for event {self._event!r}"
            )
        self._value = found
        return False

    @property
    def value(self) -> Any:
        """等待到的值。"""
        return self._value


class _FakeContextEventExpect:
    """``context.expect_event(...)`` 的上下文管理器替身。"""

    def __init__(self, context: "FakeContext", event: str, *, timeout: Any = None, predicate: Any = None) -> None:
        self._context = context
        self._event = event
        self._timeout = timeout
        self._predicate = predicate
        self._value: Any = None

    def __enter__(self) -> "_FakeContextEventExpect":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc_type is not None:
            return False
        found = self._context.take_event(self._event, self._predicate)
        if found is None:
            raise PlaywrightTimeoutError(
                f"Timeout {self._timeout}ms exceeded. waiting for event {self._event!r}"
            )
        self._value = found
        return False

    @property
    def value(self) -> Any:
        """等待到的值。"""
        return self._value


class _FakeExpect:
    """``expect_page`` / ``expect_response`` 的上下文管理器替身。"""

    def __init__(self, context: "FakeContext", kind: str, *, timeout: Any = None, predicate: Any = None) -> None:
        self._context = context
        self._kind = kind
        self._timeout = timeout
        self._predicate = predicate
        self._value: Any = None
        self._before_pages = 0

    def __enter__(self) -> "_FakeExpect":
        self._before_pages = len(self._context.pages)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc_type is not None:
            return False
        if self._kind == "page":
            opened = self._context.pages[self._before_pages:]
            if not opened:
                raise PlaywrightTimeoutError(f"Timeout {self._timeout}ms exceeded. waiting for new page")
            self._value = opened[-1]
            return False
        queued = self._context.take_response(self._predicate)
        if queued is None:
            raise PlaywrightTimeoutError(f"Timeout {self._timeout}ms exceeded. waiting for response")
        self._value = queued
        return False

    @property
    def value(self) -> Any:
        """等待到的值。"""
        return self._value


class FakeClock:
    """Playwright ``Clock`` 的替身（1.45+ 的时间控制）。

    **为什么需要它**：``Context.clock`` 的守卫要在**装配期**判定拒不拒
    （阶段4.4 起判定来自 ``ProfilePolicy.clock_allowed``）；若替身没有这个属性，
    测出来的会是「本 context 不支持 clock」——
    与「反检测档位拒绝 clock」是两回事，那样这条守卫就**没被测到**。
    """

    def __init__(self, *, log: Optional[CallLog] = None) -> None:
        self._log = log if log is not None else CallLog()
        self.calls: list[tuple[str, Any]] = []
        self.installed = False

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args or kwargs))
        self._log.record("clock", name, args, kwargs)

    def set_fixed_time(self, time: Any) -> None:
        """见名。"""
        self._record("set_fixed_time", time)

    def install(self, **kwargs: Any) -> None:
        """见名。"""
        self.installed = True
        self._record("install", **kwargs)

    def fast_forward(self, ticks: Any) -> None:
        """见名。"""
        self._record("fast_forward", ticks)

    def resume(self) -> None:
        """见名。"""
        self.installed = False
        self._record("resume")


class FakeContext:
    """Playwright ``BrowserContext`` 的替身。

    Phase 3 新增两件与「派发窗口」有关的保真：

    * ``defer_page()`` —— 浏览器**真的**开了新页，但事件还没派发，因此 ``pages`` 里看不到它
      （真实情形：点击 ``target=_blank`` 之后立刻读 ``context.pages``，长度不变）；
    * ``pump()`` —— 一次「引擎往返」，把待派发的页面并入 ``pages``。
      ``FakePage.is_closed()`` 会触发它，于是 ``Scope._pump`` 的效果可断言。
    """

    def __init__(
        self,
        *,
        log: Optional[CallLog] = None,
        pages: Optional[Sequence[FakePage]] = None,
        name: str = "context",
    ) -> None:
        self._log = log if log is not None else CallLog()
        self._name = name
        self._pages: list[FakePage] = list(pages or [])
        self._pending: list[FakePage] = []
        self._pumps = 0
        self._closed = False
        self._queued_responses: list[FakeResponse] = []
        self._page_seq = len(self._pages)
        #: Phase 2：事件监听与待取事件
        self._listeners: dict[str, list] = {}
        self._events: dict[str, list] = {}
        #: Phase 2：能力挂载点（证据层用）
        self.tracing = FakeTracing(log=self._log, context=self)
        self.cdp_sessions: list[FakeCdpSession] = []
        #: Clock 能力（1.45+）。替身只需**非 None**：真守卫在 ``Clock.__init__`` 里，
        #: 它据 ``backend`` 决定拒不拒 —— 若这里不给，测出来的会是
        #: 「本 context 不支持 clock」而不是「反检测档位拒绝 clock」，那是两回事。
        self.clock = FakeClock(log=self._log)

    # ── 派发窗口（Phase 3） ─────────────────────────────────────────────────
    def defer_page(self, url: str = "about:blank", name: Optional[str] = None) -> FakePage:
        """浏览器开了一个新页，但事件**还没派发**：``pages`` 里暂时看不到它（替身专用）。"""
        self._page_seq += 1
        page = FakePage(
            name=name or f"page{self._page_seq}", url=url, log=self._log, context=self
        )
        self._pending.append(page)
        self._log.record(self._name, "defer_page")
        return page

    def pump(self) -> int:
        """一次「引擎往返」：把待派发的页面并进 ``pages``，返回本次并入的数量。"""
        self._pumps += 1
        moved = len(self._pending)
        self._pages.extend(self._pending)
        self._pending.clear()
        return moved

    def cookies(self) -> list:
        """context 级协议调用（真实引擎的同名 API）：框架的 ``Context.pump()`` 用它兜底。"""
        self.pump()
        return []

    @property
    def pumps(self) -> int:
        """本 context 上发生过多少次「引擎往返」（替身专用）。"""
        return self._pumps

    # ── 事件（Phase 2） ─────────────────────────────────────────────────────
    def on(self, event: str, handler: Any) -> None:
        """注册事件处理器（真实引擎的同名 API）。"""
        self._listeners.setdefault(event, []).append(handler)
        self._log.record(self._name, "on", (event,))

    def remove_listener(self, event: str, handler: Any) -> None:
        """摘掉事件处理器（真实引擎的同名 API；Phase 3 的监听器泄漏回归用）。"""
        handlers = self._listeners.get(event, [])
        if handler in handlers:
            handlers.remove(handler)
        self._log.record(self._name, "remove_listener", (event,))

    def emit(self, event: str, value: Any = None) -> int:
        """触发事件并返回被调用的处理器数量（**替身专用**）。"""
        handlers = list(self._listeners.get(event, []))
        self._log.record(self._name, f"emit:{event}")
        for handler in handlers:
            handler(value)
        return len(handlers)

    def queue_event(self, event: str, value: Any) -> None:
        """排队一个待 ``expect_event`` 取走的事件（替身专用）。"""
        self._events.setdefault(event, []).append(value)

    def expect_event(self, event: str, predicate: Any = None, *, timeout: Any = None) -> "_FakeContextEventExpect":
        """等待一个 context 级事件（真实引擎的同名 API：``predicate`` 是位置参数）。"""
        return _FakeContextEventExpect(self, event, timeout=timeout, predicate=predicate)

    # ── 配置 ────────────────────────────────────────────────────────────────
    def queue_response(self, response: Optional[FakeResponse] = None) -> FakeResponse:
        """排队一个待捕获的响应（供 ``scope.track`` 使用）。"""
        item = response or FakeResponse()
        self._queued_responses.append(item)
        return item

    def take_response(self, predicate: Optional[Callable[[Any], bool]] = None) -> Optional[FakeResponse]:
        """取出第一个满足谓词的排队响应。"""
        for index, item in enumerate(self._queued_responses):
            if predicate is None or predicate(item):
                return self._queued_responses.pop(index)
        return None

    def take_event(self, event: str, predicate: Optional[Callable[[Any], bool]] = None) -> Any:
        """取出第一个满足谓词的排队事件（没有则返回 ``None``）。"""
        queue = self._events.get(event, [])
        for index, value in enumerate(queue):
            if predicate is None or predicate(value):
                return queue.pop(index)
        return None

    # ── 能力挂载点（Phase 2） ───────────────────────────────────────────────
    def new_cdp_session(self, page: Any) -> FakeCdpSession:
        """创建 CDP 会话替身。"""
        self._log.record(self._name, "new_cdp_session")
        session = FakeCdpSession(session_id=f"cdp-{len(self.cdp_sessions) + 1}", log=self._log)
        self.cdp_sessions.append(session)
        return session

    # ── 页面 ────────────────────────────────────────────────────────────────
    @property
    def pages(self) -> list[FakePage]:
        """全部页面（**只含已派发的**，含已关闭的，与真实引擎一致——过滤是上层的事）。

        待派发的页面（``defer_page``）在这里看不到，这正是「客户端缓存陈旧」的复刻。
        """
        return list(self._pages)

    def new_page(self) -> FakePage:
        """新建页面（真实引擎同样会触发 context 的 ``page`` 事件）。"""
        if self._closed:
            raise PlaywrightError("Context has been closed")
        self._page_seq += 1
        page = FakePage(name=f"page{self._page_seq}", log=self._log, context=self)
        self._pages.append(page)
        self._log.record(self._name, "new_page")
        self.emit("page", page)
        return page

    def open_page(self, url: str = "about:blank", name: Optional[str] = None) -> FakePage:
        """直接塞一个页面（模拟浏览器自己开的新标签），并触发 ``page`` 事件。"""
        self._page_seq += 1
        page = FakePage(name=name or f"page{self._page_seq}", url=url, log=self._log, context=self)
        self._pages.append(page)
        self.emit("page", page)
        return page

    # ── 事件 ────────────────────────────────────────────────────────────────
    def expect_page(self, *, timeout: Any = None) -> _FakeExpect:
        """等待新页面。"""
        return _FakeExpect(self, "page", timeout=timeout)

    def expect_response(self, predicate: Callable[[Any], bool], *, timeout: Any = None) -> _FakeExpect:
        """等待响应。"""
        return _FakeExpect(self, "response", timeout=timeout, predicate=predicate)

    def close(self) -> None:
        """关闭（连带关闭页面）。"""
        if self._closed:
            return
        self._log.record(self._name, "close")
        self._closed = True
        for page in self._pages:
            page.close()

    @property
    def is_closed(self) -> bool:
        """是否已关闭。"""
        return self._closed

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<FakeContext {self._name} pages={len(self._pages)}>"


class FakeBrowserType:
    """``BrowserType`` 的替身（``pw.chromium`` / ``pw.firefox`` / ``pw.webkit``）。

    Phase 2 补上了三种连接策略需要的入口：``connect`` / ``connect_over_cdp`` /
    ``launch_persistent_context``。它们把接收到的参数原样记进 ``*_kwargs``，
    于是「装配期到底传了什么」是可断言的——这正是「用替身验证参数装配」的含义。
    """

    def __init__(self, name: str, *, log: CallLog) -> None:
        self._name = name
        self._log = log
        self.launch_kwargs: list[dict] = []
        self.launch_error: Optional[BaseException] = None
        #: Phase 2：连接 / 持久化两种策略的参数记录
        self.connect_kwargs: list[dict] = []
        self.connect_endpoints: list[str] = []
        self.persistent_kwargs: list[dict] = []
        self.persistent_dirs: list[str] = []
        #: 最近一次产出的浏览器 / 上下文替身（测试里要断言「它有没有被关」）
        self.last_browser: Optional["FakeBrowser"] = None
        self.last_context: Optional["FakeContext"] = None

    def launch(self, **kwargs: Any) -> "FakeBrowser":
        """启动（``launch_error`` 非空时抛它，用于验证启动失败的资源回滚）。"""
        self.launch_kwargs.append(dict(kwargs))
        self._log.record(self._name, "launch", kwargs=kwargs)
        if self.launch_error is not None:
            raise self.launch_error
        self.last_browser = FakeBrowser(log=self._log, browser_type=self)
        return self.last_browser

    def connect(self, endpoint: str, **kwargs: Any) -> "FakeBrowser":
        """WebSocket 连接（端点走位置参数，与真实引擎一致）。"""
        self.connect_endpoints.append(endpoint)
        self.connect_kwargs.append(dict(kwargs))
        self._log.record(self._name, "connect", (endpoint,), kwargs)
        if self.launch_error is not None:
            raise self.launch_error
        self.last_browser = FakeBrowser(log=self._log, browser_type=self, connected=True)
        return self.last_browser

    def connect_over_cdp(self, endpoint_url: str, **kwargs: Any) -> "FakeBrowser":
        """CDP 连接（真实引擎的参数名是 ``endpoint_url``，但按位置传更稳）。"""
        self.connect_endpoints.append(endpoint_url)
        self.connect_kwargs.append(dict(kwargs))
        self._log.record(self._name, "connect_over_cdp", (endpoint_url,), kwargs)
        if self.launch_error is not None:
            raise self.launch_error
        self.last_browser = FakeBrowser(log=self._log, browser_type=self, connected=True)
        return self.last_browser

    def launch_persistent_context(self, user_data_dir: str, **kwargs: Any) -> "FakeContext":
        """持久化用户目录：直接返回 context（真实引擎拿不到独立 browser）。"""
        self.persistent_dirs.append(user_data_dir)
        self.persistent_kwargs.append(dict(kwargs))
        self._log.record(self._name, "launch_persistent_context", (user_data_dir,), kwargs)
        if self.launch_error is not None:
            raise self.launch_error
        self.last_context = FakeContext(log=self._log, name="persistent")
        return self.last_context

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<FakeBrowserType {self._name}>"


class FakeBrowser:
    """``Browser`` 的替身。"""

    def __init__(
        self,
        *,
        log: Optional[CallLog] = None,
        browser_type: Optional[FakeBrowserType] = None,
        connected: bool = False,
    ) -> None:
        self._log = log if log is not None else CallLog()
        self._browser_type = browser_type
        self.contexts: list[FakeContext] = []
        self._closed = False
        self.context_kwargs: list[dict] = []
        #: 是否是通过 connect / connect_over_cdp 连上来的（别人的浏览器）
        self.connected = connected

    def new_context(self, **kwargs: Any) -> FakeContext:
        """新建 context。"""
        if self._closed:
            raise PlaywrightError("Browser has been closed")
        self.context_kwargs.append(dict(kwargs))
        context = FakeContext(log=self._log, name=f"context{len(self.contexts) + 1}")
        self.contexts.append(context)
        self._log.record("browser", "new_context", kwargs=kwargs)
        return context

    def close(self) -> None:
        """关闭。"""
        if self._closed:
            return
        self._log.record("browser", "close")
        self._closed = True
        for context in self.contexts:
            context.close()

    @property
    def is_closed(self) -> bool:
        """是否已关闭。"""
        return self._closed

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<FakeBrowser contexts={len(self.contexts)}>"


class FakePlaywright:
    """``sync_playwright().start()`` 的替身。

    让 ``Engine.start/shutdown`` 可以在没有浏览器的环境下被完整单测：
    装配参数、资源释放顺序、启动失败的异常路径回滚。
    """

    def __init__(self, *, log: Optional[CallLog] = None) -> None:
        self._log = log if log is not None else CallLog()
        self.chromium = FakeBrowserType("chromium", log=self._log)
        self.firefox = FakeBrowserType("firefox", log=self._log)
        self.webkit = FakeBrowserType("webkit", log=self._log)
        self.stopped = False

    @property
    def log(self) -> CallLog:
        """调用记录。"""
        return self._log

    def start(self) -> "FakePlaywright":
        """模拟 ``sync_playwright().start()``。"""
        self._log.record("playwright", "start")
        return self

    def stop(self) -> None:
        """模拟 ``playwright.stop()``。"""
        self._log.record("playwright", "stop")
        self.stopped = True

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<FakePlaywright stopped={self.stopped}>"


def install_fake_playwright(monkeypatch: Any, fake: Optional[FakePlaywright] = None) -> FakePlaywright:
    """把 :class:`FakePlaywright` 装到 ``ui_ops.engine.engine.sync_playwright`` 上。

    只替换 ``engine`` 模块里那一个名字，不动真实的 playwright 包。
    """
    from ui_ops.engine import engine as engine_module

    instance = fake or FakePlaywright()
    monkeypatch.setattr(engine_module, "sync_playwright", lambda: instance)
    return instance

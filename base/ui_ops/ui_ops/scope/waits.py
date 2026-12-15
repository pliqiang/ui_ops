"""``Scope`` 的等待职责（mixin）：五个等待出口 + 事件订阅。

**为什么拆出来**：这是 ``Scope`` 里语义最重的一块。``settle`` 的 docstring 本身
就是一套决策表（「等待出口四问」+ ``retry`` 反例清单），把它和页面管理、报告、
存储混在同一个 912 行文件里，会让读者找不到「等待到底该用哪个」的权威说法。

**本模块集中回答一个问题：等什么、用哪个出口。**

============================ ==============================================
出口                          语义
============================ ==============================================
:meth:`track`                等一个具体业务请求回来（**首选**）
:meth:`settle`               等页面上某个状态收敛（唯一允许轮询的出口）
:meth:`retry`                动作没生效且**可安全重入**时重试
:meth:`pause`                前端确无状态可查，只能等固定时长（最后手段，``reason`` 必填）
:meth:`idle`                 只等导航/资源加载完（引擎的 load state）
:meth:`expect_view`          等**新页面出现**（阻塞式等事件，不是轮询）
============================ ==============================================

**本模块的契约**（mixin 之间靠它协作）：宿主类必须提供 :attr:`page`、
:attr:`timeouts`、:attr:`context`、:meth:`_pump`、:meth:`_registry`。
本模块**不定义** ``__init__``。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional, TypeVar, Union

from ..adapter import waits as adapter_waits
from ..adapter.translate import OpContext
from ..engine.context import ResponseWaiter
from ..errors import TimeoutExceeded
from ..polling import condition as _condition
from ..polling import poll_until
from . import retry as retry_lib
from .retry import RetryOutcome

if TYPE_CHECKING:  # 仅静态分析可见：这些名字只出现在标注与宿主契约里，运行期不需要
    from ..engine.capabilities import Clock
    from ..engine.context import Context
    from ..engine.handles import DialogHandle, DownloadHandle
    from ..engine.options import Timeouts
    from ..engine.page import PageHandle

#: 「返回 self」的写法（为什么不用 ``typing.Self`` / ``typing_extensions``：见 :mod:`ui_ops.scope.nav`）。
_M = TypeVar("_M", bound="WaitsMixin")

#: ``retry`` 把 ``action`` 的返回值原样带回（见 :mod:`ui_ops.scope.retry` 不变量 5），
#: 因此返回类型跟着 ``action`` 走；但「进入时条件已成立且 ``action`` 不是绑定方法」时
#: 返回的是 :data:`~ui_ops.scope.retry.SKIPPED` 哨兵，所以是联合而不是 ``_R`` 本身。
_R = TypeVar("_R")


@dataclass(frozen=True)
class PauseRecord:
    """一次显式固定延迟的审计记录（``scope.pause`` 要求 ``reason`` 是必填的）。

    定义在本模块而不是 ``scope.py``：:meth:`WaitsMixin.pause` 是它**唯一**的生产者，
    ``Scope.pauses`` 是唯一的消费者。放在生产者这里，读者找「这个字段哪来的」不用跳文件。
    """

    seconds: float
    reason: str
    location: str


class WaitsMixin:
    """等待能力：轮询收敛、固定延迟、重试、事件等待、加载态等待。"""

    if TYPE_CHECKING:
        # ── 宿主契约（由 :class:`~ui_ops.scope.scope.Scope` 提供；仅供静态分析） ──
        # 整块在 ``TYPE_CHECKING`` 下：运行期不产生任何属性或方法，纯声明。
        # 宿主侧是 ``property`` 的，这里**必须也声明成 property**（理由见 :mod:`ui_ops.scope.nav`）。
        @property
        def page(self) -> PageHandle: ...
        @property
        def timeouts(self) -> Timeouts: ...
        @property
        def context(self) -> "Context": ...

        #: 宿主提供的普通实例属性
        _listeners: list[Callable[[], None]]
        _retry_records: list[retry_lib.RetryTrace]
        _pause_records: list[PauseRecord]

        #: 一次真实引擎往返；返回「是否真的发起了往返」，返回值由 poll_until 丢弃
        def _pump(self) -> bool: ...

    # ── 事件订阅 ────────────────────────────────────────────────────────────
    def on(self, event_type: type, handler: Callable[[Any], None]) -> Callable[[], None]:
        """订阅一个框架事件（``PageOpened`` / ``DownloadStarted`` / ``DialogOpened`` / ``RequestFailed``）。

        返回取消订阅的可调用对象。**本作用域关闭时会自动退订全部监听器**：
        监听器泄漏是第一类「用例结束后还在回调」的事故来源（任务表风险表第 2 条）。
        """
        unsubscribe = self.context.on(event_type, handler)

        def cancel() -> None:
            unsubscribe()
            try:
                self._listeners.remove(cancel)
            except ValueError:
                pass

        self._listeners.append(cancel)
        return cancel

    def track(self, method: str, url_fragment: str, *, timeout: Optional[float] = None) -> ResponseWaiter:
        """捕获一次业务请求，替代旧包「先挂路由再 sleep」的写法::

            with scope.track("POST", "/api/files/upload") as resp:
                upload_btn.click()
            assert resp.json()["code"] == 0
        """
        expected = method.upper()

        def predicate(response: Any) -> bool:
            return str(response.request.method).upper() == expected and url_fragment in str(response.url)

        return self.context.response_waiter(
            predicate, timeout=timeout, desc=f"{expected} {url_fragment}"
        )

    # ── 轮询收敛 ────────────────────────────────────────────────────────────
    def settle(
        self,
        predicate: Callable[[], Any],
        *,
        desc: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> None:
        """流程收敛：轮询直到条件成立。**这是全框架唯一允许轮询的出口**，``desc`` 必填。

        三条与「派发窗口」有关的纪律（Phase 2 实测，见 ``PHASE2_FINDINGS.md`` 第零节）：

        1. **每次谓词求值前，本方法自己先做一次廉价引擎往返**（对已知页面各调一次
           ``is_closed()``）。因为同步 API 的事件派发与本地状态刷新**只发生在引擎调用期间**，
           纯 ``time.sleep`` 轮询看到的是一个冻结的世界。有了这一次泵，
           即使谓词只读本地缓存（例如 ``lambda: len(scope.alive_pages) == 2``）也**不会**永远看到旧值；
           但**推荐**谓词本身包含引擎往返（``lambda: rows.count == 3``），那是最直接的写法。
        2. **泵不到的情形**：本作用域一个已知页面都没有时，没有任何对象可以发起往返，
           此时谓词只读本地缓存仍然是陈旧的。这种场景用 ``expect_view``。
        3. **反例提示**：「等一个新页面出现」的正确原语是 ``expect_view`` /
           ``Context.expect_page``——它们是阻塞式等待事件（Phase 2 实测 0.06 秒拿到新页），
           而不是轮询。

        **多个条件同时等**：用 :class:`~ui_ops.polling.Predicate` 组合，``desc`` 会自动拼出来::

            rows_loaded = Predicate(lambda: rows.count == 3, "文件行数到 3")
            dialog_gone = Predicate(lambda: dialog.is_hidden(), "弹窗已关闭")
            scope.settle(rows_loaded & dialog_gone)   # 不用手写 desc

        裸 lambda 仍然要求显式 ``desc``（说不出在等什么的条件不该被默默接受）；
        传 ``Predicate`` 时 ``desc`` 可省略——它自带描述，显式传入则覆盖之。

        轮询实现走全包唯一的 :func:`ui_ops.polling.poll_until`（与 ``Check.eventually`` 同一份循环）。
        """
        condition = _condition(predicate, desc, where="settle")
        poll_until(
            condition,
            desc=condition.desc,
            timeout=float(self.timeouts.expectation if timeout is None else timeout),
            interval=self.timeouts.poll,
            pump=self._pump,
            raise_timeout=lambda waited: TimeoutExceeded(
                f"settle 超时 {waited}s：{condition.desc}",
                url=_safe_url(self),
                desc=condition.desc,
            ),
        )

    # ── 加载态 ──────────────────────────────────────────────────────────────
    def idle(self: _M, timeout: Optional[float] = None) -> _M:
        """等当前页到达 **``networkidle`` 加载态**（引擎判定）。

        替代旧包 52 处 ``wait.network_idle()``。用 ``load_state`` 而不是自己数请求：
        引擎的判定包含长连接与请求计数，框架自己数会对不上。

        **它到底等什么（与旧包同名方法的真实差别，迁移前必须知道）**：
        引擎的 ``networkidle`` 是「**至少 500ms 内没有网络连接**」这一瞬时快照判定，
        它是**导航加载态**，不是「业务已经稳定」：

        * 页面早已 idle（比如 SPA 里点了个按钮）→ 它**立刻返回**，等于什么都没等；
        * 页面在放长轮询 / WebSocket → 它可能**一直等到超时**。

        因此它的正当用途只有一条：**刚导航完，确认资源加载告一段落**。
        「等业务状态」用 :meth:`settle`，「等接口回来」用 :meth:`track`。

        **等待出口四问**（旧包 348 处 ``wait.timeout`` 的逐处决策，按顺序问）::

            1. 在等一个具体的业务请求回来？        → track(method, url_fragment)   ★首选
            2. 在等页面上的某个状态收敛？          → settle(predicate, desc=...)
            3. 「点了但没生效」，且动作可安全重入？ → retry(action, until=...)      ★见下方反例
            4. 前端确无状态可查，只能等固定时长？  → pause(seconds, reason=...)    ★最后手段
            5. 只是想等导航/资源加载完？           → idle()

        **``retry`` 的反例（用错会闯祸，不是风格问题）**：任何**非幂等**动作都禁止放进
        ``retry``——重试 = 重复执行。典型禁止项：

        * 登录、注册、提交表单/工单（重复提交可能触发风控或锁定账号）；
        * 支付、审批、删除类不可撤销操作。

        实测依据：``web_ops/login_view.py:132-134`` 明确记着「重试登录 = 重复提交，
        可能触发风控或锁定账号」。这类动作应当写成「**点一次 + 等结果**」：
        ``track(...)`` 等接口，``settle(...)`` 等 UI 收敛，**绝不**包进 ``retry``。
        反过来，弹窗开关、标签切换这类「没生效就说明这次点击丢了」的 UI 状态切换，
        才是 ``retry`` 的正当用法。
        """
        effective = self.timeouts.navigation if timeout is None else timeout
        ctx = OpContext(
            action="idle",
            selector="",
            url=_safe_url(self) or "",
            timeout=effective,
        )
        adapter_waits.wait_for_load_state(self.page, ctx, "networkidle")
        return self

    # ── 固定延迟（最后手段） ────────────────────────────────────────────────
    def pause(self: _M, seconds: float, *, reason: str) -> _M:
        """**显式固定延迟**：全框架唯一允许 sleep 的出口，``reason`` 必填。

        只服务于「前端确无状态可查」的场景（等动画、等第三方异步）。
        实测旧包 348 处 ``wait.timeout`` 中约 40% 的下一行就是另一个交互动作——
        那部分的正确解法是 :meth:`retry` 或 ``check``，不是 ``pause``。
        """
        if not reason or not reason.strip():
            raise ValueError("pause 必须说明 reason（为什么非睡不可）")
        self._pause_records.append(
            PauseRecord(seconds=seconds, reason=reason, location=retry_lib.caller_location(2))
        )
        time.sleep(seconds)
        return self

    # ── 时间控制（比 pause 更好的那个答案，但只在能用的时候） ────────────────
    @property
    def clock(self) -> "Clock":
        """页面**时间控制**：把「等固定时长」换成**确定性推进**（``playwright >= 1.45``）。

        :meth:`pause` 是纪律上的**最后手段**（等固定时长既不快也不稳）。
        倒计时 / 令牌过期 / 定时刷新这类**依赖页面时钟**的行为应当用它::

            scope.clock.install(time=datetime(2026, 1, 1, 10, 0))
            scope.clock.fast_forward("30:00")      # 而不是 pause(1800, reason="等令牌过期")

        完整方法见 :class:`~ui_ops.engine.capabilities.Clock`。

        ⚠️ **反检测档位（``stealth``）下抛 ``ConfigError``**。这不是保守，是实测结论
        （``base/ui_ops/probes/_probe_clock_stealth.py``）：

        * Clock 会让 ``Date`` / ``setTimeout`` / ``setInterval`` /
          ``requestAnimationFrame`` / ``performance.now`` 等**六个**时间 API
          不再是原生实现（``Function.prototype.toString`` 不再含 ``native code``），
          而那正是反爬指纹的经典检查项；
        * 反检测收益是这个档位存在的**全部理由**，因此宁可硬失败也不静默削弱它。

        **需要时间控制与需要反检测，是两件不该在同一档位里同时要的事** ——
        真需要就换 ``playwright`` 档位跑那条用例。
        """
        return self.context.clock

    # ── 重试 ────────────────────────────────────────────────────────────────
    def retry(
        self,
        action: Callable[[], _R],
        *,
        until: Callable[[], Any],
        attempts: int = 3,
        interval: float = 0.5,
        desc: Optional[str] = None,
        on_error: Optional[Callable[[BaseException], Any]] = None,
    ) -> "Union[_R, RetryOutcome]":
        """**先判后做**的重试：条件已成立则动作执行 **0 次**（这一点与「先做后判」相反）。

        ``until`` 成立即返回（返回动作的结果）；``attempts`` 次都不成立则抛
        :class:`~ui_ops.errors.RetryExhausted`（附带全部尝试轨迹）。

        **何时用**：UI 状态切换「没生效」时重发一次是安全的（弹窗开关、标签切换）。
        **何时禁用**：非幂等动作（登录 / 提交 / 支付 / 删除）——见 :meth:`idle` 的反例一节。

        .. note::
           返回类型是 ``action`` 的返回类型 **或** :data:`~ui_ops.scope.retry.SKIPPED` 哨兵。
           后者只出现在一种情形：进入时条件已成立、动作一次都没执行，且 ``action``
           **不是绑定方法**（拿不到接收者）。推荐直接传绑定方法（``el.click``）——
           那时返回的接收者恰好就是 ``action`` 的返回值（框架的动作方法都 ``return self``），
           链式写法不受影响。
        """
        return retry_lib.run(
            action,
            until=until,
            attempts=attempts,
            interval=interval,
            desc=desc,
            on_error=on_error,
            on_trace=self._retry_records.append,
        )

    # ── 下载 ────────────────────────────────────────────────────────────────
    def expect_download(
        self, *, action: Callable[[], Any], timeout: Optional[float] = None
    ) -> "DownloadHandle":
        """执行 ``action`` 并等待下载**开始**，返回 :class:`~ui_ops.engine.handles.DownloadHandle`。

        ``timeout`` 等的是「下载开始」那一步（走 ``Timeouts.download``）；
        等文件落盘用 ``handle.path()``（引擎自己会等，它不接受超时——
        框架不伪造引擎不支持的参数，见 ``PHASE2_FINDINGS.md`` 第 11 条）。
        """
        from ..engine.events import DownloadStarted

        event = self.context.expect(
            DownloadStarted, action=action, page=self.page, timeout=timeout
        )
        return event.download

    def expect_dialog(
        self, *, action: Callable[[], Any], timeout: Optional[float] = None
    ) -> "DialogHandle":
        """执行 ``action`` 并接住它触发的**模态对话框**，返回 :class:`~ui_ops.engine.handles.DialogHandle`。

        **调用方必须** ``accept()`` / ``dismiss()``——原因见 ``DialogHandle`` 的文档：
        一旦有监听者，引擎库「无人监听则自动关闭对话框」的语义就失效了。

        **为什么对话框要有作用域级包装，而 ``RequestFailed`` 不需要**（这不是为了对称）：

        * 对话框会**阻塞页面**——不处理它，后续每个动作都会挂住，所以「做动作」与
          「接住对话框」必须成对出现，和 ``expect_download`` 同型；
        * 请求失败只是**观察**：用 :meth:`on` 订阅之后照常继续即可，包一层不增加任何正确性。

        另有一个附带好处：本方法走 :meth:`Context.expect` 的**一次性**等待
        （``expect_event``），监听随动作结束而消失；而常驻的 ``on(DialogOpened, ...)``
        会**永久**关掉引擎的自动关闭语义（``engine/context.py`` 有同样的告警）。
        """
        from ..engine.events import DialogOpened

        event = self.context.expect(
            DialogOpened, action=action, page=self.page, timeout=timeout
        )
        return event.dialog


def _safe_url(scope: Any) -> Optional[str]:
    """取当前页 URL（诊断增强；页面不可用时返回 ``None``）。"""
    try:
        return scope.page.url()
    except Exception:  # noqa: BLE001 - 诊断信息不该让主流程失败
        return None

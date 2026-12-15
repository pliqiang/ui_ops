"""引擎能力包装：tracing 与 CDP 会话的**薄**包装。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 8（录制三件套的归属）与任务 2.9。

**这一层只有一个判据**：把每一行代码问一遍「这是机械动作，还是策略判断？」

* 机械动作 → 属于这里：``start()`` 转发参数、``stop(path)`` 转发路径、
  ``send(method, params)`` 转发 CDP 命令、``detach()`` 关会话；
* 策略判断 → 不属于这里，属于 ``evidence``：何时开始录、录失败了要不要保留、
  失败时截哪一页、附件怎么命名。

旧包的 ``RecordingManager``（698 行）正是把这两类混在一起的反面教材：目录管理、
文件锁等待、线程池重命名、Base64 内嵌 HTML 全在里面，于是「录制」变成了一个
没人敢改的几百行黑箱。这里刻意走到另一个极端——**包装里没有一处 if 是在做决策**。

本模块的两条实现约定：

1. **``None`` = 不设置**：所有可选参数默认 ``None``，为 ``None`` 时该键**不下传**，
   由引擎决定默认值。框架不替引擎猜默认值（那恰好是把策略偷偷引进来最常见的方式）；
2. **不持有策略状态**：``Tracing.active`` 只是「本包装是否调用过 ``start``」的记账，
   不参与任何判断；能力对象由调用方自行释放（04 篇决策 2 的 owner 表：
   capability 层归各自的 ``with`` 块管）。
"""

from __future__ import annotations

import logging
from typing import Any, Mapping, Optional

from ..errors import ConfigError, EngineError


class Tracing:
    """``context.tracing`` 的包装：开始 / 结束 / 导出。

    用法（何时调用由 ``evidence`` 决定）::

        context.tracing.start(screenshots=True, snapshots=True)
        ...
        context.tracing.stop(path="traces/失败用例.zip")
    """

    def __init__(self, raw: Any, *, owner: str = "") -> None:
        self._raw = raw
        self._owner = owner
        self._active = False

    @property
    def raw(self) -> Any:
        """原生 Tracing（**仅供上层适配层使用**，上层不得触碰）。"""
        return self._raw

    @property
    def active(self) -> bool:
        """本包装是否处于「已 start、未 stop」状态（纯记账，不含决策）。"""
        return self._active

    def start(
        self,
        *,
        screenshots: Optional[bool] = None,
        snapshots: Optional[bool] = None,
        sources: Optional[bool] = None,
        title: Optional[str] = None,
        name: Optional[str] = None,
    ) -> "Tracing":
        """开始录制；参数为 ``None`` 的项**不下传**（由引擎取默认值）。"""
        kwargs: dict[str, Any] = {}
        for key, value in (
            ("screenshots", screenshots),
            ("snapshots", snapshots),
            ("sources", sources),
            ("title", title),
            ("name", name),
        ):
            if value is not None:
                kwargs[key] = value
        try:
            self._raw.start(**kwargs)
        except Exception as err:  # noqa: BLE001 - 统一翻译
            raise EngineError(f"启动 tracing 失败（{self._owner or 'context'}）：{err}") from err
        self._active = True
        return self

    def stop(self, path: Optional[str] = None) -> Optional[str]:
        """结束录制；给了 ``path`` 就导出到该文件，返回路径（否则返回 ``None``）。"""
        kwargs: dict[str, Any] = {}
        if path is not None:
            kwargs["path"] = path
        try:
            self._raw.stop(**kwargs)
        except Exception as err:  # noqa: BLE001 - 统一翻译
            raise EngineError(f"结束 tracing 失败（{self._owner or 'context'}）：{err}") from err
        self._active = False
        return path

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        state = "录制中" if self._active else "空闲"
        return f"<Tracing {state} owner={self._owner or '-'}>"


class CdpSession:
    """CDP 会话的包装：把中文语义留给上层，把命令原样转发给引擎。

    用法（会话是临时诊断对象，用完即关）::

        with context.cdp_session() as cdp:
            cdp.send("Network.enable")
            cdp.send("Network.emulateNetworkConditions", {"offline": True})

    生命周期：**由调用方负责关闭**（04 篇决策 2 的 owner 表把 capability 层划给
    「各自的 ``with`` 块」）。:meth:`Context.close` 会兜底 detach 遗留的会话并告警——
    兜底不等于代管，正常情况下不该用到它。
    """

    def __init__(self, raw: Any, *, page: Any = None, owner: str = "") -> None:
        self._raw = raw
        self._page = page
        self._owner = owner
        self._detached = False

    @property
    def raw(self) -> Any:
        """原生 CDPSession（**仅供上层适配层使用**，上层不得触碰）。"""
        return self._raw

    @property
    def session_id(self) -> Optional[str]:
        """会话 id（引擎给不出时返回 ``None``）。"""
        try:
            return str(self._raw.session_id)
        except Exception:  # noqa: BLE001 - 诊断字段
            return None

    @property
    def detached(self) -> bool:
        """会话是否已关闭。"""
        return self._detached

    def send(self, method: str, params: Optional[Mapping[str, Any]] = None) -> Any:
        """发送一条 CDP 命令；``params`` 为 ``None`` 时不下传。"""
        if self._detached:
            raise EngineError(f"CDP 会话已关闭，无法发送 {method}")
        kwargs: dict[str, Any] = {}
        if params is not None:
            kwargs["params"] = params
        try:
            return self._raw.send(method, **kwargs)
        except Exception as err:  # noqa: BLE001 - 统一翻译
            raise EngineError(f"CDP 命令失败：{method}（{err}）") from err

    def detach(self) -> None:
        """关闭会话（幂等；释放阶段吞掉一切，绝不打断调用方的释放链）。"""
        if self._detached:
            return
        self._detached = True
        try:
            self._raw.detach()
        except Exception as exc:  # noqa: BLE001 - 释放阶段吞掉一切
            logging.getLogger("ui_ops.engine.capabilities").warning(
                "关闭 CDP 会话失败（已忽略）：%s", exc
            )

    def close(self) -> None:
        """``detach`` 的别名（资源栈按 ``close()`` 释放对象）。"""
        self.detach()

    def __enter__(self) -> "CdpSession":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.detach()
        return False

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        state = "已关闭" if self._detached else "存活"
        return f"<CdpSession {state} id={self.session_id}>"


class Clock:
    """页面**时间控制**（``playwright >= 1.45`` 的 ``Clock``）：把「等固定时长」换成**确定性推进**。

    用法::

        context.clock.set_fixed_time(datetime(2026, 1, 1, 10, 0))   # 推荐
        context.clock.install(time=datetime(2026, 1, 1, 10, 0))     # 需要暂停/快进时才用
        context.clock.fast_forward("30:00")                         # 令牌过期 / 超时登出

    **为什么它值得存在**：``settle`` / ``track`` 覆盖不了的场景里，框架原来只有
    ``pause(reason=...)``（纪律上写明是「最后手段：等固定时长」）。倒计时、令牌过期、
    定时刷新这类**依赖页面时钟**的行为，``fast_forward`` 是确定性的 ——
    比睡 1800 秒既快又不会 flaky。

    ⚠️⚠️ **反检测档位下会被拒绝**（``ConfigError``，判定来自
    ``ProfilePolicy.clock_allowed``——阶段4.4 起由 Policy 持有，不再按后端名字判断）。
    这不是推测，是实测结论
    （``probes/_probe_clock_stealth.py``，同一个 cloak 二进制、唯一变量是装不装 Clock）：

    ==============  ==========  ==============  ==========
    信号             不装         set_fixed_time  install
    ==============  ==========  ==============  ==========
    时间 API 原生性  ✅ 原生      ❌ 全丢          ❌ 全丢
    ``Date``−``perf`` Δ=0        **持续漂移**     Δ=0
    ==============  ==========  ==============  ==========

    也就是说 ``Clock`` 会让 ``Date`` / ``setTimeout`` / ``setInterval`` /
    ``requestAnimationFrame`` / ``performance.now`` 等**六个**时间 API 不再是原生实现
    （``Function.prototype.toString`` 不再含 ``native code``）——**那正是反爬指纹的经典检查项**。
    而反检测收益是这个档位存在的**全部理由**，所以这里宁可硬失败也不静默削弱它。

    ⚠️ 另一条实测教训：官方**推荐**的 ``set_fixed_time`` 对反检测反而是最差的
    （原生性丢了，且 ``Date`` 冻结而 ``performance`` 继续走 → 差值每个采样周期都在漂）。
    """

    def __init__(self, raw: Any, *, owner: str = "", allow_clock: bool = True) -> None:
        if not allow_clock:
            raise ConfigError(
                f"{owner or 'context'} 的反检测档位禁用了 clock：\n"
                f"  实测（probes/_probe_clock_stealth.py）Clock 会让 Date / setTimeout / "
                f"setInterval / requestAnimationFrame / performance.now 等六个时间 API "
                f"不再是原生实现（Function.prototype.toString 不含 native code），"
                f"而这正是反爬指纹的经典检查项。\n"
                f"  反检测收益是 stealth 档位存在的全部理由，因此这里硬失败而不是静默削弱它。\n"
                f"  若你确实需要控制时间：改用 playwright 档位跑这条用例 —— "
                f"需要时间控制与需要反检测，是两件不该在同一档位里同时要的事"
            )
        self._raw = raw
        self._owner = owner
        self._installed = False

    @property
    def raw(self) -> Any:
        """原生 Clock（**仅供上层适配层使用**，上层不得触碰）。"""
        return self._raw

    @property
    def installed(self) -> bool:
        """是否已经 ``install()`` 过（``set_fixed_time`` 不算，它不动计时器）。"""
        return self._installed

    def _call(self, method: str, *args: Any, **kwargs: Any) -> "Clock":
        fn = getattr(self._raw, method, None)
        if fn is None:
            raise EngineError(
                f"当前 Playwright 的 Clock 没有 {method}()；"
                f"该 API 自 1.45 起提供，请核对 compat.REQUIRED_VERSION"
            )
        kwargs = {key: value for key, value in kwargs.items() if value is not None}
        try:
            fn(*args, **kwargs)
        except Exception as err:  # noqa: BLE001 - 统一翻译
            raise EngineError(f"clock.{method}() 失败：{err}") from err
        return self

    def set_fixed_time(self, time: Any) -> "Clock":
        """把 ``Date.now()`` / ``new Date()`` 固定为 ``time``（**计时器照常跑**）。

        官方推荐用法，也是三种模式里最轻的；但对反检测最不友好（见类文档的实测表）。
        """
        return self._call("set_fixed_time", time)

    def set_system_time(self, time: Any) -> "Clock":
        """设置系统时间（含时区偏移语义）。官方说只建议高级场景使用。"""
        return self._call("set_system_time", time)

    def install(self, *, time: Any = None) -> "Clock":
        """完整接管页面时钟（暂停 / 快进 / 逐步推进都要先它）。

        ⚠️ 官方明确要求：``install`` 必须在**任何其它时钟相关调用之前**发生
        （它会覆盖本地定义，顺序错了行为未定义）。本方法不做顺序魔法，
        只把它记进 ``installed``，好让 ``fast_forward`` 之类能给出人话报错。
        """
        self._call("install", time=time)
        self._installed = True
        return self

    def pause_at(self, time: Any) -> "Clock":
        """推进到 ``time`` 并**暂停时间**（计时器停住，之后由 ``run_for`` 手动驱动）。"""
        return self._call("pause_at", time)

    def fast_forward(self, ticks: Any) -> "Clock":
        """快进 ``ticks``（``"30:00"`` 或毫秒数）——**中间到期的计时器会补跑一次**。

        这是替代 ``pause(1800, reason=...)`` 的那一个：令牌过期、超时登出、
        定时刷新，用它既快又确定。
        """
        self._require_install("fast_forward")
        return self._call("fast_forward", ticks)

    def run_for(self, ticks: Any) -> "Clock":
        """手动推进 ``ticks``，**逐帧触发**所有计时器与动画帧（细粒度控制）。"""
        self._require_install("run_for")
        return self._call("run_for", ticks)

    def resume(self) -> "Clock":
        """恢复真实时间流动。"""
        self._installed = False
        return self._call("resume")

    def _require_install(self, method: str) -> None:
        if not self._installed:
            raise EngineError(
                f"clock.{method}() 需要先 install()：未安装时钟时页面用的是真实时间，"
                f"没有「快进」可言。请先 context.clock.install(time=...)"
            )

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        state = "已接管" if self._installed else "未接管"
        return f"<Clock {state} owner={self._owner or '-'}>"


__all__ = ["CdpSession", "Clock", "Tracing"]

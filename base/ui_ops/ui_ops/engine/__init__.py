"""引擎层：Playwright 与浏览器 / 上下文 / 页面的生命周期。

这一层只做「与引擎对话」的机械动作：起停、装配、所有权、事件归一化、能力包装。
任何「什么时候做、等多久、重试几次、谁是当前页」的判断都不在这里（那属于上层策略）。

四类内容：

* **配置**：:class:`EngineOptions` / :class:`ContextOptions` / :class:`Timeouts`（全 frozen，单位秒）；
* **生命周期**：:class:`Engine`（策略选择 + 所有权 + 重试）、:class:`Context`、:class:`PageHandle`、
  :class:`ResourceStack`（登记即拥有）、:class:`OpenResult`（+ 四种连接策略）；
* **事件**：:class:`PageOpened` / :class:`DownloadStarted` / :class:`DialogOpened` /
  :class:`RequestFailed`（frozen，字段不含引擎类型）；
* **能力**：:class:`Tracing` / :class:`CdpSession`（薄包装，不含「何时用」的策略）。

另有第五类：**启动档位**（:class:`Profile` / :class:`Profiles`、:class:`ProfilePolicy`、
:class:`BrowserBackend`）—— 把「浏览器从哪来、是谁的、怎么连、谁销毁、worker 之间怎么隔离」
这五个在开源里没人解决的问题变成一张可断言的表。
设计依据：``doc/architecture/07-launch-profiles.md``。

第六类：**屏幕适应**（:class:`Screens` / :class:`ScreenPreset`）—— 把
「自动全屏 / 固定大小」这两个**必须成对选择**的参数组合（窗口在 launch 级、
视口在 context 级）变成一次选择，并在装配期拒绝自相矛盾的组合。
设计依据：同 ``07`` §十五（决策 **C12**）。

设计依据：``doc/architecture/04-engine-layer.md``。
它是**唯一允许接触引擎库的两个目录之一**（另一个是上层适配层 ``ui_ops`` 子包），
这条收口规则由 ``base/ui_ops/tests/test_architecture.py`` 守护。

> 本目录的源码里刻意不出现适配层子包的**字面名字**：收口自检脚本对整个
> ``base/ui_ops/ui_ops/engine`` 做子串扫描，散文里写出来会把自己判成「engine 依赖适配层」。
> 规则本身由架构测试用 AST 精确守护。
"""

from .assembly import Assembly
from .backend import Backends, BrowserBackend, CloakBrowserBackend, PlaywrightBackend
from .capabilities import CdpSession, Clock, Tracing
from .compat import MIN_VERSION, REQUIRED_VERSION, TESTED_VERSION
from .context import Context, NetworkRecord, ResponseHandle, ResponseWaiter
from .engine import SUPPORTED_STRATEGIES, Engine
from .events import DialogOpened, DownloadStarted, PageOpened, RequestFailed
from .handles import DialogHandle, DownloadHandle
from .options import ContextOptions, EngineOptions, Timeouts
from .page import ConsoleMessage, PageError, PageHandle
from .policy import IsolationPolicy, LifecyclePolicy, Mutability, Ownership, ProfilePolicy
from .profile import Profile, Profiles
from .screen import ScreenPreset, Screens
from .stack import ResourceStack
from .strategies import (
    CdpConnect,
    LaunchStrategy,
    LocalLaunch,
    OpenResult,
    PersistentLaunch,
    Strategies,
    WsConnect,
)

__all__ = [
    # 配置
    "Engine",
    "EngineOptions",
    "ContextOptions",
    "Timeouts",
    # 启动档位（浏览器从哪来 / 是谁的 / 怎么连 / 谁销毁 / 怎么隔离）
    "Profile",
    "Profiles",
    "ProfilePolicy",
    "Ownership",
    "Mutability",
    "IsolationPolicy",
    "LifecyclePolicy",
    "BrowserBackend",
    "Backends",
    "PlaywrightBackend",
    "CloakBrowserBackend",
    # 屏幕适应（全屏 / 固定大小的一次成对选择）
    "Screens",
    "ScreenPreset",
    # 句柄与资源所有权
    "Context",
    "PageHandle",
    "ResourceStack",
    "OpenResult",
    # 连接策略
    "Strategies",
    "LaunchStrategy",
    "LocalLaunch",
    "CdpConnect",
    "WsConnect",
    "PersistentLaunch",
    "SUPPORTED_STRATEGIES",
    # 事件与事件携带的句柄
    "PageOpened",
    "DownloadStarted",
    "DialogOpened",
    "RequestFailed",
    "DownloadHandle",
    "DialogHandle",
    # 网络记录（证据的「最近请求尾部」来源）
    "NetworkRecord",
    # 页面日志（读取式；playwright>=1.56）
    "ConsoleMessage",
    "PageError",
    # 引擎能力
    "Tracing",
    "CdpSession",
    "Clock",
    # 版本垫片
    "MIN_VERSION",
    "TESTED_VERSION",
    "REQUIRED_VERSION",
]

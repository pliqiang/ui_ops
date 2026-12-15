"""档位的**运行语义**：把「谁拥有 / 能动多狠 / 隔离到什么粒度 / 谁负责清理」建模成数据。

设计依据：``doc/architecture/07-launch-profiles.md`` §2.3（含 §2.3.1–§2.3.4）。

**为什么要有这个模块**：初版把 ``attached`` 的三条硬语义写在散文里，没有说清
「它们以什么形式存在」。后果可以预见：实现时会散落成
``if profile.name == "attached": ...``，然后扩散到各处。

提升为数据的直接收益是**判据可枚举、可测试、可断言**：

.. code-block:: python

    # ❌ 错：按档位名分支 —— 加一个档位就要改一遍所有分支
    if profile.name == "attached":
        skip_cleanup()

    # ✅ 对：读语义字段 —— 新档位只要声明自己的 Policy，分支一行都不用改
    if policy.lifecycle.cleanup_context:
        cleanup()

这与本包既有纪律同源（``strategies.py`` 模块文档原话）：
**「判据从代码里消失，而不是埋在一处容易被改坏的条件里」**。

**两个维度不能合并**（§2.3.1）。``docker`` 与 ``attached`` 都是「不是我们起的浏览器」，
很容易被合并成一个值，但它们不是一回事：

===========  ==============  ============================
档位          是「谁的」       我们能做多狠
===========  ==============  ============================
``docker``    不是我们的      可以关、可以清**我们建的** context
``attached``  不是我们的      **只读** —— 绝不关、绝不清
===========  ==============  ============================

反例同样合理，而任一单维度都表达不出来：

* ``OURS + READ_ONLY`` —— 我们自己的浏览器，但这次不清理它（调试时保留现场）；
* ``EXTERNAL + FULL`` —— 不是我们起的，但可以关（一次性托管容器）。

**三个问题各有其主**（不要混）：

======================  ==========================================
问题                     由谁回答
======================  ==========================================
谁负责调 ``close()``？    ``owns_browser``（**派生自** ``Ownership``）
关闭时清哪些 context？    ``Mutability``
允许多少 worker？         ``IsolationPolicy``
======================  ==========================================

本模块是**纯数据**：不 import playwright，不做 I/O，不读环境变量。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Literal

from ..errors import ConfigError

#: 隔离单位的三个层级各自允许的取值（写成常量便于报错信息与测试引用，避免散落字面量）
BROWSER_SCOPES: tuple[str, ...] = ("per_worker", "shared")
CONTEXT_SCOPES: tuple[str, ...] = ("per_worker", "existing", "forbidden")
ENDPOINT_SCOPES: tuple[str, ...] = ("per_worker", "shared", "none")


class Ownership(Enum):
    """谁拥有这个浏览器资源？→ 决定谁负责调 ``close()``。"""

    #: ``playwright`` / ``system`` / ``stealth`` —— 我们起的，我们关
    OURS = "ours"
    #: ``docker`` / ``grid`` / ``browserless`` / ``attached`` —— 别人的，我们只连
    EXTERNAL = "external"


class Mutability(Enum):
    """我们对它可以做多狠？→ 决定清理边界。"""

    #: 随便关、随便清
    FULL = "full"
    #: 只能动**我们自己建的** context（绝不碰 default context）
    CONTEXT_ONLY = "context_only"
    #: 只读，绝不改
    READ_ONLY = "read_only"


@dataclass(frozen=True)
class IsolationPolicy:
    """隔离到什么粒度：浏览器 / 上下文 / 端点**三层是独立的问题**。

    ``context`` 为什么是**三值**而不是二值（§2.3.3）：

    * ``per_worker`` = **我们必须新建** —— 绝不用 default context；
    * ``existing`` = **我们必须复用已有的那个** —— ``attached`` 要的就是用户正开着的浏览器；
    * ``forbidden`` = **一个都不许建** —— 将来给「只观察、不干预」的档位留位。

    ``docker`` 与 ``attached`` 在这里正好是**相反**的：
    ``docker`` 是 ``per_worker``（它必须自己建，避免共享 namespace 的竞态），
    ``attached`` 是 ``existing``（复用是它的全部意义）。
    """

    browser: Literal["per_worker", "shared"]
    context: Literal["per_worker", "existing", "forbidden"]
    endpoint: Literal["per_worker", "shared", "none"]

    def __post_init__(self) -> None:
        """取值必须是声明过的三种之一：拼错时给出「应该是哪些」，而不是留到运行时。"""
        for name, value, allowed in (
            ("browser", self.browser, BROWSER_SCOPES),
            ("context", self.context, CONTEXT_SCOPES),
            ("endpoint", self.endpoint, ENDPOINT_SCOPES),
        ):
            if value not in allowed:
                raise ConfigError(
                    f"IsolationPolicy.{name} 的取值 {value!r} 非法；应为 {list(allowed)} 之一"
                )


@dataclass(frozen=True)
class LifecyclePolicy:
    """谁负责清理。

    :param close_browser: 释放时是否调 ``browser.close()``
    :param cleanup_context: 是否清理**我们建的** context
    :param single_worker: 是否强制单 worker（``attached`` 专用：用户的浏览器只有一个）

    **``cleanup_context`` 与 ``Mutability`` 的关系**：``Mutability.READ_ONLY``
    **蕴含** ``cleanup_context=False``。不要两处都写 —— 由
    :meth:`ProfilePolicy.__post_init__` 校验一致性，让 ``Mutability`` 作源。
    """

    close_browser: bool
    cleanup_context: bool
    single_worker: bool


@dataclass(frozen=True)
class ProfilePolicy:
    """档位的运行语义。与 ``defaults``（配置值）**严格分开**。

    ``defaults`` 是「使用者可以覆盖的默认值」；本对象是「档位这个词的含义」——
    因此它**不参与 merge**，也不由使用者字段覆盖（§2.6.2）。
    若把 Policy 做成可覆盖字段，``attached`` 就可以被配成「可写」，
    那它就不再是 ``attached`` 了。
    """

    ownership: Ownership
    mutability: Mutability
    isolation: IsolationPolicy
    lifecycle: LifecyclePolicy
    #: 反检测档位是否允许**页面时间控制**（``Context.clock``）；``False`` 时
    #: ``Context.clock`` 直接 ``ConfigError``。
    #:
    #: 为什么放在 Policy 而不是按后端名字判断（阶段4.4）：守卫的依据是**实测**
    #: （``probes/_probe_clock_stealth.py``——Clock 会让六个时间 API 失去原生实现，
    #: 那是反爬指纹的经典检查项），而「要不要冒这个险」是**档位的语义决定**
    #: （stealth 禁用），不是某个二进制名字的属性。写死
    #: ``backend == "cloakbrowser"`` 既把语义埋进魔法字符串，
    #: 也让自定义反检测后端静默绕过守卫。
    clock_allowed: bool = True

    def __post_init__(self) -> None:
        """一致性校验（§2.3.4）：**让 ``Mutability`` 作源**，不要两处都写。

        不一致说明**档位注册表写错了**（是框架缺陷，不是使用者配错）——
        但仍然立刻抛错，因为一个内部不一致的 Policy 会让后面的
        「登记即拥有」做出错误判断：漏登记 → 进程泄漏；多登记 → 关掉用户的浏览器。
        """
        if self.mutability is Mutability.READ_ONLY and self.lifecycle.cleanup_context:
            raise ConfigError(
                "ProfilePolicy 自相矛盾：mutability=READ_ONLY 蕴含 cleanup_context=False，"
                "但 lifecycle.cleanup_context=True；"
                "请只保留 mutability（它是这条蕴含关系的源），不要两处都写"
            )

    @property
    def owns_browser(self) -> bool:
        """**派生**自 :attr:`ownership`，不重复存储（保持单一事实源）。

        ``ResourceStack`` 的「登记即拥有」依赖这个值：
        它为真时资源进栈、由栈负责关；为假时**绝不登记**，
        于是 ``shutdown()`` 在类型层面就不可能误关别人的浏览器
        （不依赖任何 ``if`` 判断）。
        """
        return self.ownership is Ownership.OURS


__all__ = [
    "BROWSER_SCOPES",
    "CONTEXT_SCOPES",
    "ENDPOINT_SCOPES",
    "IsolationPolicy",
    "LifecyclePolicy",
    "Mutability",
    "Ownership",
    "ProfilePolicy",
]

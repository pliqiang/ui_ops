"""浏览器后端：**启动输入提供者**，不是启动器。

设计依据：``doc/architecture/07-launch-profiles.md`` §3.1、§3.4、§12.4（决策 **C8**）。

**它不是启动器。** 它只回答三个问题，然后把启动权交回我们：

.. code-block:: python

    binary_path()           # 用哪个可执行文件（None = 用 Playwright 自带的）
    default_args()          # 该带哪些启动参数
    ignore_default_args()   # 该忽略哪些 Playwright 默认参数

**为什么不是 ``launch()``**（这是本轮最硬的一条实测结论）：任何自己
``sync_playwright().start()`` 的后端都只能与 :class:`~ui_ops.engine.engine.Engine`
**争抢**进程里那唯一的一个 Playwright sync 驱动槽位。CloakBrowser 的封装
（``cloakbrowser.launch()``）内部就是这么做的，五场景实测全败：

========================================  ============================================
场景                                       结果
========================================  ============================================
我们的驱动先起 → ``cloakbrowser.launch()``  ``using Playwright Sync API inside the asyncio loop``
``cloakbrowser.launch()`` 先起 → 我们的驱动  同上
``launch()`` → ``close()`` → ``launch()``   可以（串行）
``launch()`` 存活时再 ``launch()``          同上（失败）
``cloakbrowser.launch()`` → 我们的 ``launch()``  同上（失败）
========================================  ============================================

把它做成**纯数据提供者**，这个冲突在**类型层面**就不可能发生 ——
而且实测证明收益一点不少：路由 A（我们的驱动 + 它的二进制）拿到了全部反检测收益
（``navigator.webdriver`` 由 ``True`` 变 ``False``、``window.chrome`` 由 ``undefined``
变 ``object``、``plugins`` 由 ``0`` 变 ``5``、GPU 由 SwiftShader 变真实显卡），
因为**收益 100% 来自那个打过源码补丁的二进制，0% 来自参数**
（四组对照：``ignore_default_args`` 与 ``--fingerprint`` 加在原始 Chromium 上
一个信号都改不了）。

**两条显式非目标**（是「违反即架构错误」，不是「默认 False 的开关」）：

1. **不得改写** ``Page`` / ``Locator`` / ``ElementHandle`` / ``Frame`` 的方法 ——
   CloakBrowser 的 ``humanize=True`` 就会改写 Playwright 的 ``Locator`` 类，
   实测让「多匹配必须报错」静默退化成「点第一个」、kwargs 透传丢失、异常脱离
   Playwright 体系（详见 §3.3 与 ``CLOAKBROWSER_API_REVIEW.md`` §十）；
2. **不得自己调用** ``sync_playwright().start()``。

两条都由 ``base/ui_ops/tests/test_architecture.py`` 用 AST 断言守护。

**关于 CloakBrowser 的资产探测**（§3.4）：探测**只用** ``binary_info()``，
它是一个纯文件系统读（实测 httpx 请求数为 **0**）。**绝不调用** ``ensure_binary()`` ——
后者会起两个 daemon 线程：查 PyPI（无限流，每进程必现，还会往 stderr 打
``Update available: ...``）并可能后台下载约 536MB 的新版本，同时改写版本标记文件。

**C10 修订（R8）：从「被动挨自动更新」改为「主动钉版本」。**

只读探测能**发现**漂移，但没有任何办法**修好**它。因此本模块现在把
「我们钉的是哪一版」当成一个受管事实：

1. **钉住**：从公开符号 ``CHROMIUM_VERSION`` 读期望版本（不硬编码字面量，
   否则升级包装器时两者会悄悄分叉）；
2. **体检**：``version_status()`` 对比「钉住的」与「实际会生效的」
   （``binary_info()['version']`` 可能已被自动更新的标记文件改写）—— 纯读、零副作用；
3. **修复**：``prepared_binary_path()``（**只在装配期调用**）在漂移或缺失时
   下载**对应版本**（不是最新版）。

⚠️ **第 3 步没有公开路径可走，这是本轮实测确认的**：

===========================================  ==========================================
入口                                          能不能钉版本
===========================================  ==========================================
``cloakbrowser install``（CLI）                ❌ **不接受任何参数**（``usage: … [-h]``）
``ensure_binary(license_key=None)``            ❌ 没有 ``version`` 参数
``download.get_binary_path(version=…)``        ⚠️ 私有
``download._download_and_extract(version=…)``  ⚠️ 私有（唯一能下载指定版本的入口）
===========================================  ==========================================

因此这条路径**依赖三个私有函数**（与 §3.1.3 的 ``_resolve_proxy_config`` 同一类），
并且由 ``getattr`` 逐级取、缺失时抛带修复命令的 ``ConfigError`` ——
对方改名时我们**报得清楚**而不是 ``AttributeError``。
**这是本模块唯一被允许的私有依赖，理由写在这里而不是散在代码里。**
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Optional, Protocol, runtime_checkable

from ..errors import ConfigError
from . import compat

_LOG = "ui_ops.engine.backend"

#: 二进制所在位置的环境变量（CloakBrowser 自己提供的公开开关）。
#: 本模块**自己读**而不是依赖它的内部优先级，理由见 :meth:`CloakBrowserBackend.binary_path`。
BINARY_PATH_ENV = "CLOAKBROWSER_BINARY_PATH"


@dataclass(frozen=True)
class VersionStatus:
    """二进制版本体检结果（决策 **C10 修订**）。

    :param pinned: 包装器**期望**的版本（公开符号 ``CHROMIUM_VERSION``）
    :param effective: 缓存里**实际会被用上**的版本（可能被自动更新改写）
    :param pinned_installed: 钉住的那个版本在缓存里是否真的存在

    **为什么要有这个对象**：``binary_info()['version']`` 与
    ``['bundled_version']`` 的差别不是「新旧」这么简单 ——
    ``get_effective_version()`` 会**优先采用自动更新写下的标记文件**，
    于是「实际会用哪个二进制」这件事会在我们不知情的情况下改变。
    我们全部实测结论都钉在某一个版本上（连
    ``_HTTP_PROXY_INLINE_AUTH_MIN_VERSION`` 都正好是它），
    所以这必须是一个**可检查、可报告、可修复**的事实，而不是一个假设。
    """

    pinned: Optional[str]
    effective: Optional[str]
    pinned_installed: bool

    @property
    def matches(self) -> bool:
        """钉住的版本就是会被用上的那一个。"""
        return bool(self.pinned) and self.pinned == self.effective

    @property
    def drifted(self) -> bool:
        """会被用上的版本**不是**我们钉的那个（被别的进程自动更新改写了）。"""
        return bool(self.pinned and self.effective) and self.pinned != self.effective

    def describe(self) -> str:
        return (
            f"钉住={self.pinned} 实际={self.effective} "
            f"钉住版本已安装={'是' if self.pinned_installed else '否'}"
            + ("（一致）" if self.matches else "（**不一致**）" if self.drifted else "")
        )



@runtime_checkable
class BrowserBackend(Protocol):
    """一个「启动输入提供者」的协议。

    刻意保持**极窄**：只有 `name` / `engines` / `launch_styles` 三个声明
    与三个方法。任何需要「自己 launch」「改写交互层」「管驱动」的能力
    **都不属于这个协议**（见模块文档的两条非目标）。
    """

    #: 后端的稳定名字（用于档位注册表引用与报错信息）
    name: str
    #: 它支持哪些引擎（``{"chromium"}`` / ``{"chromium", "firefox", "webkit"}``）
    engines: frozenset[str]
    #: 它支持哪些连接形态（``launch`` / ``persistent`` / ``cdp`` / ``ws`` 的子集）
    launch_styles: frozenset[str]

    def binary_path(self) -> Optional[str]:
        """返回要传给 ``executable_path`` 的路径；``None`` = 用 Playwright 自带的浏览器。

        **必须是纯读**（判断存在性可以，下载与网络活动不行）。

        :raises ConfigError: 该后端**需要**独立二进制但它不可用（含修复命令）
        """
        ...

    def prepared_binary_path(self) -> Optional[str]:
        """**启动前**的准备：检查版本，必要时把对应版本取到位，然后返回路径。

        与 :meth:`binary_path` 分开是刻意的：``binary_path`` 会被诊断与报告代码调用，
        而那些调用**不应该**触发一次 536MB 的下载。只有装配期才走本方法。

        :raises ConfigError: 准备失败（含手工修复命令）
        """
        ...

    def default_args(self) -> tuple[str, ...]:
        """该后端要求的启动参数（会与档位、使用者的 ``args`` 按三态规则合并）。"""
        ...

    def ignore_default_args(self) -> tuple[str, ...]:
        """该后端要求忽略的 Playwright 默认参数（会合入 ``launch_options``）。"""
        ...


class PlaywrightBackend:
    """Playwright 官方浏览器：**零额外输入**，因此三个方法都是平凡的。

    它的存在不是为了「做点什么」，而是为了让
    :class:`~ui_ops.engine.profile.Profile` 上的 ``backend`` 字段
    **永远有值**（而不是 ``None`` 到处判断）—— 五个档位里有三个用它。
    """

    name = "playwright"
    engines = frozenset({"chromium", "firefox", "webkit"})
    launch_styles = frozenset({"launch", "persistent", "cdp", "ws"})

    def binary_path(self) -> Optional[str]:
        """``None``：用 Playwright 自带的那份。"""
        return None

    def prepared_binary_path(self) -> Optional[str]:
        """``None``：官方浏览器由 Playwright 自己管，没有「准备」这一步。"""
        return None

    def default_args(self) -> tuple[str, ...]:
        """空元组：官方浏览器不需要我们补参数。"""
        return ()

    def ignore_default_args(self) -> tuple[str, ...]:
        """空元组：不去动 Playwright 的默认参数。"""
        return ()


class CloakBrowserBackend:
    """CloakBrowser 的**源码级补丁 Chromium**（反爬档位用）。

    只提供「二进制 + 参数 + 忽略清单」，**不 launch**（见模块文档）。
    ``cloakbrowser`` 是**可选依赖**：只有在用到本后端时才 import，
    未安装时报 :class:`~ui_ops.errors.ConfigError` 并给出修复命令。

    :param module_name: 允许测试注入一个假的模块名（默认 ``"cloakbrowser"``），
        这样「未安装」「已安装但二进制缺失」「一切正常」三条路径都能被测试覆盖，
        而不是只能测到开发机恰好装了的那一种。
    """

    name = "cloakbrowser"
    #: CloakBrowser 只有 Chromium 补丁版（与 patchright 同一条限制）
    engines = frozenset({"chromium"})
    launch_styles = frozenset({"launch", "persistent"})

    #: **不 import 它的私有常量**（``cloakbrowser.config.IGNORE_DEFAULT_ARGS``
    #: 不在它的 ``__all__`` 里，升级可能改名），我们写死并断言生效。
    #:
    #: 这两个值都不是可有可无的 —— 四组对照实测显示，
    #: 漏掉 ``--enable-unsafe-swiftshader`` 会让 WebGL renderer 退化成
    #: ``SwiftShader``（一个显著的自动化特征）。丢了它属于**静默失效**，
    #: 所以由 ``test_engine_backend.py`` 断言这两个值逐字存在。
    DEFAULT_IGNORE_ARGS: tuple[str, ...] = (
        "--enable-automation",
        "--enable-unsafe-swiftshader",
    )

    def __init__(self, module_name: str = "cloakbrowser") -> None:
        self._module_name = module_name

    # ── 公开面 ──────────────────────────────────────────────────────────────
    def binary_path(self) -> Optional[str]:
        """**纯读**：返回要传给 ``executable_path`` 的路径；**不产生任何网络活动、不下载**。

        优先级是写死的（§3.1.2），而不是碰巧：

        1. ``CLOAKBROWSER_BINARY_PATH`` —— 显式指定，CI / 离线环境用它跳过下载；
           设了但文件不存在时**报错**而不是回退（回退会让人以为设置生效了）；
        2. **钉住版本**的缓存路径（若它真的存在）——
           这是「不让自动更新改写前提」的落点：即使标记文件漂到了新版本，
           只要钉住的那份还在，我们就用那一份；
        3. ``binary_info()`` 报告的**实际生效**版本（漂移后就是这个）。

        ⚠️ 这里**自己读环境变量**而不是只信 ``binary_info()``：
        后者只看缓存目录，**不认这个公开开关**。只用它会导致
        「使用者设了 ``CLOAKBROWSER_BINARY_PATH``、我们却去用缓存里那份」——
        一个很难查的偏差。

        **检查版本、必要时下载** 是 :meth:`prepared_binary_path` 的职责，不是本方法的：
        「读」与「改变机器状态」必须分开，否则连一次 `--help` 都可能触发 536MB 下载。
        """
        override = os.environ.get(BINARY_PATH_ENV)
        if override:
            if not os.path.isfile(override):
                raise ConfigError(
                    f"{BINARY_PATH_ENV} 指向的文件不存在：{override}；"
                    f"请改成真实路径，或清空该环境变量以使用缓存里的二进制"
                )
            return override

        pinned_path = self._pinned_binary_path()
        if pinned_path is not None and pinned_path.exists():
            return str(pinned_path)

        info = self._binary_info()
        if not info.get("installed"):
            raise ConfigError(self._missing_hint(info))
        return str(info.get("binary_path") or "") or None

    def version_status(self) -> VersionStatus:
        """体检：钉住的版本 vs 实际会被用上的版本 vs 钉住的那份在不在。

        只用公开面（``CHROMIUM_VERSION`` + ``binary_info()``），**零副作用**。
        """
        pinned = self.pinned_version()
        info = self._binary_info()
        pinned_path = self._pinned_binary_path()
        return VersionStatus(
            pinned=pinned,
            effective=str(info.get("version") or "") or None,
            pinned_installed=bool(pinned_path is not None and pinned_path.exists()),
        )

    def prepared_binary_path(self) -> Optional[str]:
        """**启动前**的检查 + 修复：版本不一致或钉住的那份缺失时，下载对应版本。

        这是「启动前检查版本，不一致就下载对应版本」这句需求的落点。
        与 :meth:`binary_path` 的分工是刻意的：

        ==========================  ==========  ==================
        方法                        网络活动     用途
        ==========================  ==========  ==================
        ``binary_path()``           **无**      纯读，报告与诊断
        ``prepared_binary_path()``  可能下载     装配期（启动前）准备
        ==========================  ==========  ==================

        :raises ConfigError: 下载失败 —— 消息里给出手工修复的确切命令
        """
        override = os.environ.get(BINARY_PATH_ENV)
        if override:
            # 显式指定了就用它，连版本检查都不做：使用者已经自己钉住了
            return self.binary_path()

        status = self.version_status()
        if status.matches and status.pinned_installed:
            return self.binary_path()

        logger = logging.getLogger(_LOG)
        if status.drifted:
            # 这不是「升级了真好」——我们全部实测结论都钉在 pinned 上，
            # 漂移意味着**那些结论的前提没了**，所以必须出声。
            logger.warning(
                "CloakBrowser 二进制版本漂移：钉住 %s，实际生效 %s；"
                "正在取回钉住的版本（背景见 doc/architecture/07-launch-profiles.md 决策 C10）",
                status.pinned,
                status.effective,
            )
        elif status.pinned and not status.pinned_installed:
            logger.warning(
                "CloakBrowser 钉住的二进制版本 %s 不在缓存里（实际生效 %s），正在下载",
                status.pinned,
                status.effective,
            )

        # R8 反向铆钉：二进制版本与「实测组合」不一致时也要出声 ——
        # 反检测收益 100% 来自那个二进制，版本一变收益的前提就变了
        if note := self.pairing_note():
            logger.warning("实测组合已被打破：%s", note)

        # 走到这里：要么漂移、要么钉住的那份缺失 → 下载**对应版本**（不是最新版）
        self._download_pinned(status.pinned)
        return self.binary_path()

    def pinned_version(self) -> Optional[str]:
        """包装器期望的版本（公开符号 ``CHROMIUM_VERSION``）。

        **不硬编码成字面量**：升级包装器时版本会跟着变，
        而「我们钉的是哪一版」必须与包装器一致 —— 硬编码会让两者悄悄分叉。

        ⚠️ 但「跟着它变」也意味着**组合可能悄悄变成没验过的那一对**。
        因此这里只负责**解析路径**（我们要用它期望的那一版），
        「这个组合验过没有」由 :meth:`pairing_note` 单独回答（R8 反向铆钉）。

        ⚠️⚠️ **不能用公开常量 ``CHROMIUM_VERSION`` 代替这个方法** ——
        它的语义是「**跨平台的最新值，仅供展示/参考**」（这是它源码注释的原话），
        而**各平台的实际版本并不相同**：同一个发行版里，macOS 那一档、
        linux-arm64 那一档与 x64 那一档是三个不同的版本号。
        拿展示值当平台值会**两个方向同时错**：

        * 在 macOS 上会按 x64 的版本去算缓存路径 → 找不到 → 触发一次
          **该平台并不存在**的版本下载；
        * 同时把实际正常的平台版判成「漂移」，于是每次运行都报假警。

        正确入口是 ``config.get_chromium_version()``（按平台查表，
        缺表项时回落 ``CHROMIUM_VERSION``）。它**不在 ``__all__`` 里**，
        与本模块其它已知私有依赖同类，理由见模块文档。
        """
        module = self._load()
        getter = getattr(self._config_module(), "get_chromium_version", None)
        if getter is not None:
            try:
                value = getter()
            except Exception:  # noqa: BLE001 - 平台不受支持等情况下回落展示值
                value = None
            if value:
                return str(value)
        return str(getattr(module, "CHROMIUM_VERSION", "") or "") or None

    def pairing_note(self) -> Optional[str]:
        """核对**组合**（Playwright × Chromium）是否在实测表里；不在就返回说明。

        R8 落地时这里**改过一次判据**，值得写下来：第一版只比对 Chromium 一端，
        但实际上**不同的浏览器来源是在不同的 Playwright 上验过的**
        （自带浏览器在 1.48.0，独立二进制在 1.56.0 —— 因为 ``cloakbrowser``
        只装在另一个解释器里）。只比 Chromium 会把从未跑过的
        「Playwright 1.48.0 × Chromium 146」判成「已验证」。

        因此现在把**两端一起**交给 :func:`~ui_ops.engine.compat.pairing_gap`，
        并且两个来源都查，因为它们会**各自**漂移：

        * ``effective`` 被自动更新的标记文件改写 → 用上了别的 Chromium；
        * ``pinned``（``CHROMIUM_VERSION``）被**包装器升级**改掉 → 我们钉的目标换了
          （``effective`` 往往还停在旧值，所以只看它会漏掉这一种）。

        ⚠️ 两处实现细节都是踩过的坑：

        * 这里写 ``compat.installed_version()`` 而不是
          ``from .compat import installed_version`` —— 后者把函数对象**绑死**在导入时刻，
          测试与将来的替换都打不中它（第一版就是这么写的，测试直接失败了）；
        * 两个来源**都要报**，不能用 ``or`` 短路：``effective`` 有问题时
          ``pinned`` 的问题会被吞掉，而两者是不同的事实。
        """
        status = self.version_status()
        playwright = compat.installed_version()
        notes = [
            note
            for note in (
                compat.pairing_gap(playwright, status.effective),
                compat.pairing_gap(playwright, status.pinned),
            )
            if note
        ]
        # effective == pinned 时两条是同一句话，去重后再拼
        unique = list(dict.fromkeys(notes))
        return "\n".join(unique) if unique else None

    def default_args(self) -> tuple[str, ...]:
        """它每次调用都会生成一个**随机指纹 seed**（并做平台自适应）。

        实测：``Darwin`` 上返回 ``--fingerprint-platform=macos``（跳过 Windows 伪装，
        因为「在 Mac 上伪装 Windows 会产生可检测的不匹配」），其余平台返回 ``windows``。
        我们**只用它的输出**，不自己拼这两个参数 —— 平台自适应是它比我们更懂的部分。
        """
        module = self._load()
        getter = getattr(module, "get_default_stealth_args", None)
        if getter is None:
            raise ConfigError(
                f"{self._module_name} 的版本里没有 get_default_stealth_args()；"
                f"本框架依赖它来获得带随机 seed 的指纹参数，请升级该包"
            )
        return tuple(getter())

    def ignore_default_args(self) -> tuple[str, ...]:
        """见 :attr:`DEFAULT_IGNORE_ARGS`（写死，不读它的私有常量）。"""
        return self.DEFAULT_IGNORE_ARGS

    def binary_version(self) -> Optional[str]:
        """**当前会被用上**的版本号（= ``get_effective_version()``，记入证据包用）。

        ⚠️ **这是「报告器」不是「钉版器」** —— 它读的是 effective，
        而后者**优先采用自动更新写下的版本标记**：这个值可能在我们不知情的情况下
        变过。要判断「是否漂移」请用 :meth:`version_status`（它同时给出钉住的版本）。
        """
        return str(self._binary_info().get("version") or "") or None

    # ── 内部 ────────────────────────────────────────────────────────────────
    def _config_module(self) -> Any:
        """取它的 ``config`` 子模块（``get_chromium_version()`` 在这里）。

        与 :meth:`_download_module` 同属**已知的私有依赖**：
        ``get_chromium_version`` 不在 ``cloakbrowser.__all__`` 里，
        但它是**唯一**能拿到「当前平台实际版本」的入口 ——
        公开常量 ``CHROMIUM_VERSION`` 是跨平台展示值，不能当平台值用
        （见 :meth:`pinned_version`）。
        取不到时返回 ``None``，调用方回落展示值，而不是让 import 失败。
        """
        import importlib

        try:
            return importlib.import_module(f"{self._module_name}.config")
        except ImportError:  # pragma: no cover - 包在则子模块在
            return None

    def _download_module(self) -> Any:
        """取它的 ``download`` 子模块。

        ⚠️ **已知的私有依赖**（与 §3.1.3 的 ``_resolve_proxy_config`` 同一类）：
        钉版本的三个入口 ``get_binary_path(version=)`` /
        ``get_download_url(version=)`` / ``_download_and_extract(version=)``
        **都只存在于这个子模块里**，公开面（``ensure_binary`` / ``binary_info``）
        没有任何一个带 ``version`` 参数：

        * ``cloakbrowser install``（CLI）—— **不接受任何参数**（实测
          ``usage: cloakbrowser install [-h]``），只能装它内置的那一版；
        * ``ensure_binary(license_key=None)`` —— 没有 ``version`` 参数，
          且它固定下载 ``CHROMIUM_VERSION``。

        因此「下载**对应**版本」这件事**没有公开路径可走**。
        这里用 ``getattr`` 逐级取并在缺失时给出「请升级/手工安装」的
        ``ConfigError``，而不是让它变成 ``AttributeError``：
        对方改名时我们要**报得清楚**，而不是报得难懂。
        """
        import importlib

        try:
            return importlib.import_module(f"{self._module_name}.download")
        except ImportError as err:  # pragma: no cover - 包在则子模块在
            raise ConfigError(
                f"{self._module_name}.download 不可导入；本框架用它把二进制钉到指定版本，"
                f"请升级 {self._module_name}"
            ) from err

    def _pinned_binary_path(self) -> Optional[Path]:
        """钉住版本的**期望**路径（不判断是否存在、不下载）。"""
        version = self.pinned_version()
        if not version:
            return None
        getter = getattr(self._download_module(), "get_binary_path", None)
        if getter is None:
            return None
        try:
            return Path(getter(version=version))
        except Exception:  # noqa: BLE001 - 取不到路径就当「没有」，由调用方回落到别的来源
            return None

    def _download_pinned(self, version: Optional[str]) -> None:
        """下载**指定**版本（不是最新版）。

        :raises ConfigError: 拿不到版本、入口缺失、或下载本身失败 ——
            三种情况的修复动作不同，因此消息分别写清
        """
        logger = logging.getLogger(_LOG)
        if not version:
            raise ConfigError(
                f"拿不到 {self._module_name} 期望的二进制版本（公开符号 CHROMIUM_VERSION 为空），"
                f"无法下载对应版本；请升级该包，或设置 {BINARY_PATH_ENV} 直接指定二进制"
            )

        downloader = getattr(self._download_module(), "_download_and_extract", None)
        if downloader is None:
            raise ConfigError(
                f"{self._module_name}.download._download_and_extract(version=...) 不存在；"
                f"本框架用它把二进制钉到指定版本，而公开面没有等价入口。\n"
                f"请手工执行：\n"
                f"    {self._module_name} install\n"
                f"（注意：CLI 只能装它内置的那一版，这正是我们要的那一版）"
            )

        logger.info(
            "正在下载 CloakBrowser 二进制版本 %s（约 536MB，来源 %s；"
            "体积来自 HEAD get_download_url() 的 content-length，见 probes/_probe_asset_lifecycle.py）",
            version,
            getattr(self._download_module(), "DOWNLOAD_BASE_URL", "?"),
        )
        try:
            downloader(version=version)
        except Exception as err:  # noqa: BLE001 - 统一翻译成带修复动作的 ConfigError
            raise ConfigError(
                f"下载 CloakBrowser 二进制版本 {version} 失败：{type(err).__name__}: {err}\n"
                f"请检查网络后重试，或提前离线准备：\n"
                f"    pip install {self._module_name} && {self._module_name} install\n"
                f"并通过 {BINARY_PATH_ENV} 指向该二进制"
            ) from err

    def _load(self):
        """惰性 import 可选依赖；未安装时给出**可执行的**修复命令。"""
        import importlib

        try:
            return importlib.import_module(self._module_name)
        except ImportError as err:
            raise ConfigError(
                f"档位需要 {self._module_name}，但它没有安装；请执行：\n"
                f"    pip install {self._module_name}\n"
                f"    {self._module_name} install\n"
                f"（第二步会下载它自己的 Chromium；本框架不代管这一步）"
            ) from err

    def _binary_info(self) -> dict:
        """只读探测。**绝不用**会触发自动更新的那个入口（见模块文档）。"""
        module = self._load()
        getter = getattr(module, "binary_info", None)
        if getter is None:
            raise ConfigError(
                f"{self._module_name} 的版本里没有 binary_info()；"
                f"本框架用它做只读的二进制探测（避免触发自动下载），请升级该包"
            )
        return dict(getter())

    @staticmethod
    def _missing_hint(info: dict) -> str:
        """二进制缺失时的报错：给出**怎么装**，而不是只给一个路径。"""
        expected = info.get("binary_path") or "(未知位置)"
        return (
            f"未找到 CloakBrowser 的浏览器二进制（期望位置：{expected}）；请执行：\n"
            f"    pip install {CloakBrowserBackend.name}\n"
            f"    cloakbrowser install"
        )


class Backends:
    """后端注册表（声明式类属性表，与 :class:`~ui_ops.engine.strategies.Strategies` 同一约定）。

    ``TABLE`` 是**只读视图**（``MappingProxyType``）：后端表决定「二进制与默认参数从哪来」，
    属于装配期的全局事实，不允许外部代码顺手改写——扩展走 :meth:`register`
    （例如把自研的启动封装以新后端名接入，再配一个 :class:`~ui_ops.engine.profile.Profile`
    指向它）。
    """

    #: 真正的表（可变）。**只有** :meth:`register` 允许写；其余代码走 ``TABLE`` 视图。
    _TABLE: dict[str, BrowserBackend] = {
        PlaywrightBackend.name: PlaywrightBackend(),
        CloakBrowserBackend.name: CloakBrowserBackend(),
    }

    #: 公开面：``_TABLE`` 的只读视图（架构测试 ``_IMMUTABLE`` 白名单类型）。
    TABLE: MappingProxyType[str, BrowserBackend] = MappingProxyType(_TABLE)

    @classmethod
    def register(cls, item: BrowserBackend) -> BrowserBackend:
        """登记一个业务侧自定义后端（``TABLE`` 视图只读，这是唯一的扩展入口）。

        :param item: 实现了 ``BrowserBackend`` 协议的实例
            （``binary_path`` / ``prepared_binary_path`` / ``default_args`` /
            ``ignore_default_args``，``name`` 是注册键）
        :raises ConfigError: 后端名与既有后端重复（重名会让「这个档位用谁家二进制」
            变得两可，绝不静默覆盖）
        :returns: 传入的 ``item``
        """
        if not isinstance(item, BrowserBackend):
            raise ConfigError(
                f"Backends.register 需要一个 BrowserBackend 实例，收到 {type(item).__name__}"
            )
        if item.name in cls._TABLE:
            raise ConfigError(
                f"后端名 {item.name!r} 已被占用（现有实现：{type(cls._TABLE[item.name]).__name__}）；"
                f"重名登记会让档位的二进制来源变得两可，请换一个名字"
            )
        cls._TABLE[item.name] = item
        return item

    @classmethod
    def names(cls) -> tuple[str, ...]:
        """全部后端名（顺序固定，便于报错信息与测试断言）。"""
        return tuple(cls.TABLE)

    @classmethod
    def get(cls, name: str) -> BrowserBackend:
        """按名字取后端；未知名字抛 ``ConfigError``（装配期失败，不是运行时 ``KeyError``）。"""
        backend = cls.TABLE.get(name)
        if backend is None:
            raise ConfigError(f"未知的浏览器后端 {name!r}；应为 {list(cls.names())} 之一")
        return backend


__all__ = [
    "BINARY_PATH_ENV",
    "Backends",
    "BrowserBackend",
    "CloakBrowserBackend",
    "PlaywrightBackend",
    "VersionStatus",
]

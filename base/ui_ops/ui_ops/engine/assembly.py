"""配置 → 引擎参数的装配：显式映射 + 白名单校验 + 空值语义。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 3。

旧包 ``get_launch_args()`` 用 ``dataclasses.fields()`` 反射展开所有非空字段，两个后果：

* 加一个非 Playwright 字段会在**运行时**抛 ``TypeError``（排查成本高）；
* 空 list/dict 被静默丢弃（``viewport={}`` 会悄悄退回浏览器默认值，与配置里写的不符）。

新装配把三件事分开写清楚：

1. **显式映射**：配置字段名 ≠ 引擎参数名的地方必须写出来（表里一一对应），
   参数**永远**来自映射表，绝不来自对配置对象字段的反射展开；
2. **白名单校验**：用 ``inspect.signature`` 对目标引擎 API 校验，装配期就抛 ``ConfigError``；
3. **空值语义**：``None`` = 不设置（用引擎默认）；空容器 = 显式传空，**不丢弃**。

四张映射表覆盖四种连接策略（决策 1）：

============  ====================================================
策略           用到的映射
============  ====================================================
``launch``     ``LAUNCH_MAP``
``cdp``/``ws`` ``CONNECT_MAP``
``persistent`` ``LAUNCH_MAP``（浏览器级）+ ``CONTEXT_MAP``（上下文级）
============  ====================================================

``persistent`` 需要两张表是因为 ``launch_persistent_context`` 把浏览器级与上下文级参数
合并到了一个签名里（引擎的既定行为），因此它的字典由两张表分别装配、合并后再整体校验。
"""

from __future__ import annotations

import inspect
from typing import Any, Mapping, Optional

from playwright.sync_api import Browser, BrowserType

from ..errors import ConfigError
from ..units import ms
from .options import ContextOptions, EngineOptions


class Assembly:
    """显式映射表 + 校验器。

    映射表放在**类属性**里而不是模块级常量：全包不允许模块级可变全局
    （架构测试会守护这条规则），而类属性是定义在类命名空间里的声明式数据。

    表的方向是 ``配置字段名 → 引擎参数名``。映射表里写错字段名不会静默失效：
    :meth:`_validated` 会先确认配置对象**真的有这个字段**，再确认引擎 API 真的有那个参数。
    """

    #: ``BrowserType.launch`` 参数（``launch`` 与 ``persistent`` 两种策略共用）
    LAUNCH_MAP: Mapping[str, str] = {
        "headless": "headless",
        "channel": "channel",
        "executable_path": "executable_path",
        "slow_mo_ms": "slow_mo",
        "args": "args",
        "downloads_path": "downloads_path",
        "proxy": "proxy",
        "chromium_sandbox": "chromium_sandbox",
        "env": "env",
    }

    #: ``Browser.new_context`` 参数（``launch`` / ``cdp`` / ``ws`` 三种策略共用）
    CONTEXT_MAP: Mapping[str, str] = {
        "viewport": "viewport",
        "locale": "locale",
        "timezone_id": "timezone_id",
        "user_agent": "user_agent",
        "is_mobile": "is_mobile",
        "has_touch": "has_touch",
        "ignore_https_errors": "ignore_https_errors",
        "bypass_csp": "bypass_csp",
        "permissions": "permissions",
        "extra_http_headers": "extra_http_headers",
        "accept_downloads": "accept_downloads",
        "offline": "offline",
        "record_video_dir": "record_video_dir",
        "record_video_size": "record_video_size",
        "storage_state": "storage_state",
        "geolocation": "geolocation",
        "http_credentials": "http_credentials",
        "color_scheme": "color_scheme",
        "device_scale_factor": "device_scale_factor",
        "java_script_enabled": "java_script_enabled",
        "no_viewport": "no_viewport",
        "reduced_motion": "reduced_motion",
        "screen": "screen",
        "service_workers": "service_workers",
    }

    #: ``BrowserType.connect`` / ``connect_over_cdp`` 共有的参数。
    #: 端点本身是位置参数（两个 API 的参数名不同：``ws_endpoint`` vs ``endpoint_url``），
    #: 因此由策略显式传入，不进这张表——正好避开一次「参数名不一样」的事故。
    CONNECT_MAP: Mapping[str, str] = {
        "slow_mo_ms": "slow_mo",
    }

    # ── 装配 ────────────────────────────────────────────────────────────────
    @classmethod
    def launch(cls, options: EngineOptions, *, timeout: Optional[float] = None) -> dict[str, Any]:
        """``BrowserType.launch`` 的参数字典。"""
        api = BrowserType.launch
        name = "BrowserType.launch"
        kwargs = cls._validated(cls.LAUNCH_MAP, options, api, name=name)
        kwargs = cls._with_passthrough(
            kwargs, options.launch_options, api, name=name, source="EngineOptions.launch_options"
        )
        return cls._with_timeout(kwargs, timeout, api, name=name)

    @classmethod
    def context(
        cls,
        options: ContextOptions,
        *,
        passthrough: Optional[Mapping[str, Any]] = None,
        extra: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, Any]:
        """``Browser.new_context`` 的参数字典。

        :param passthrough: 用户的兜底字典（``EngineOptions.context_options``），
            过签名校验，**与具名字段冲突时报错**
        :param extra: 调用点临时补充的参数（例如测试要覆盖 ``viewport``），
            同样会过白名单校验，绝不静默丢弃未知键

        **优先级写死为**：具名字段 < ``passthrough``（冲突即报错）< ``extra``（调用点覆盖）。
        ``extra`` 不在冲突检查内，因为它是**框架内部**的调用点通道（测试与引擎自身），
        不是使用者的第二个配置入口；`passthrough` 才是。
        """
        api = Browser.new_context
        name = "Browser.new_context"
        kwargs = cls._validated(cls.CONTEXT_MAP, options, api, name=name)
        kwargs = cls._with_passthrough(
            kwargs, passthrough, api, name=name, source="EngineOptions.context_options"
        )
        if extra:
            kwargs.update(cls._validate_extra(extra, api, name=name))
        return kwargs

    @classmethod
    def connect(
        cls,
        options: EngineOptions,
        *,
        timeout: Optional[float] = None,
        over_cdp: bool = True,
    ) -> dict[str, Any]:
        """``BrowserType.connect`` / ``connect_over_cdp`` 的参数字典（端点走位置参数）。

        :param over_cdp: ``True`` 时按 ``connect_over_cdp`` 校验，``False`` 时按 ``connect``
        """
        api = BrowserType.connect_over_cdp if over_cdp else BrowserType.connect
        name = "BrowserType.connect_over_cdp" if over_cdp else "BrowserType.connect"
        kwargs = cls._validated(cls.CONNECT_MAP, options, api, name=name)
        return cls._with_timeout(kwargs, timeout, api, name=name)

    @classmethod
    def persistent_context(cls, options: EngineOptions, *, timeout: Optional[float] = None) -> dict[str, Any]:
        """``BrowserType.launch_persistent_context`` 的参数（不含位置参数 ``user_data_dir``）。

        这个 API 把浏览器级与上下文级参数合并成一个签名，因此这里用两张表分别装配：
        浏览器级字段来自 :class:`EngineOptions`，上下文级字段来自 ``EngineOptions.context``。
        两张表都用**同一个** API 做白名单校验——写错参数名会在装配期直接报错。

        两个兜底字典也都在这里生效（签名同样是这一个），并且**在合并后的字典上**做冲突检查：
        于是「``launch_options`` 与 ``context_options`` 设了同一个参数」也会被抓住，
        而不是后者静默盖掉前者。
        """
        api = BrowserType.launch_persistent_context
        name = "BrowserType.launch_persistent_context"
        kwargs = cls._validated(cls.LAUNCH_MAP, options, api, name=name)
        kwargs.update(cls._validated(cls.CONTEXT_MAP, options.context, api, name=name))
        kwargs = cls._with_passthrough(
            kwargs, options.launch_options, api, name=name, source="EngineOptions.launch_options"
        )
        kwargs = cls._with_passthrough(
            kwargs, options.context_options, api, name=name, source="EngineOptions.context_options"
        )
        return cls._with_timeout(kwargs, timeout, api, name=name)

    # ── 内部 ────────────────────────────────────────────────────────────────
    @classmethod
    def _with_passthrough(
        cls,
        kwargs: dict[str, Any],
        passthrough: Optional[Mapping[str, Any]],
        api: Any,
        *,
        name: str,
        source: str,
    ) -> dict[str, Any]:
        """把兜底字典校验后合入 ``kwargs``；**与已有键冲突时直接报错**。

        **为什么冲突要报错而不是让兜底字典覆盖**：同一个引擎参数有两个来源时，
        「实际生效的是哪一个」取决于两段代码的执行顺序 —— 那正是本包一贯拒绝的
        「埋在一处容易被改坏的条件里」。这里的选择是**让判据从代码里消失**：
        要么具名字段给（兜底字典不写），要么兜底字典给（具名字段留 ``None``）。

        ``None`` 值按既有纪律等于「不设置」（由 :meth:`_validate_extra` 剔除），
        因此 ``launch_options={"ignore_default_args": None}`` **不构成冲突**。
        """
        extra = cls._validate_extra(passthrough or {}, api, name=name)
        if conflict := sorted(set(extra) & set(kwargs)):
            raise ConfigError(
                f"{conflict} 同时被具名字段与 {source} 设置；"
                f"同一个引擎参数有两个来源会造出第二个事实源（谁生效取决于执行顺序），"
                f"请只保留一处：要么用 EngineOptions 的具名字段，要么在兜底字典里写"
            )
        kwargs.update(extra)
        return kwargs

    @staticmethod
    def _validate_extra(extra: Mapping[str, Any], api: Any, *, name: str) -> dict[str, Any]:
        """校验调用点临时补充的参数（``None`` 同样是「不设置」）。"""
        allowed = set(inspect.signature(api).parameters)
        if unknown := set(extra) - allowed:
            raise ConfigError(f"{sorted(unknown)} 不是 {name} 支持的参数")
        return {key: value for key, value in extra.items() if value is not None}

    @staticmethod
    def _with_timeout(kwargs: dict[str, Any], timeout: Optional[float], api: Any, *, name: str) -> dict[str, Any]:
        """把秒制超时换算成毫秒并合入参数（换算只在 :func:`ui_ops.units.ms` 发生一次）。"""
        if timeout is None:
            return kwargs
        converted = ms(timeout)
        allowed = set(inspect.signature(api).parameters)
        if "timeout" not in allowed:
            raise ConfigError(f"{name} 不支持 timeout 参数，而配置里要求超时 {timeout}s")
        kwargs["timeout"] = converted
        return kwargs

    @staticmethod
    def _validated(mapping: Mapping[str, str], source: Any, api: Any, *, name: str) -> dict[str, Any]:
        """按显式映射取值 + 双向白名单校验 + 空值语义。

        两个方向都校验，因为它们是两类不同的写错：

        * ``source`` 上没有映射表声明的字段 → 映射表写了配置里不存在的名字（笔误，
          旧包在这里会静默传 ``None``，等价于「配置没生效但没人知道」）；
        * 引擎 API 上没有映射表声明的参数 → 参数名写错或引擎升级后改名了。

        :return: 可直接展开成关键字参数的字典（``None`` 已被剔除，空容器保留）
        """
        allowed = set(inspect.signature(api).parameters)
        result: dict[str, Any] = {}
        for attr, param in mapping.items():
            if not hasattr(source, attr):
                raise ConfigError(
                    f"映射表声明的配置字段 {attr!r} 在 {type(source).__name__} 上不存在；"
                    f"请修正 Assembly 的显式映射表"
                )
            value = getattr(source, attr)
            if value is None:
                # None = 不设置（用引擎默认）
                continue
            # 空容器（[] / () / {}）= 显式传空，原样下传，绝不静默丢弃
            result[param] = value
        if unknown := set(result) - allowed:
            raise ConfigError(
                f"{sorted(unknown)} 不是 {name} 支持的参数；"
                f"请修改 Assembly 的显式映射表，而不是把字段硬塞进引擎"
            )
        return result

"""证据采集器：把一个**失败现场**采集成 :class:`~ui_ops.evidence.bundle.EvidenceBundle`。

设计依据：``doc/architecture/05-lifecycle-and-scope.md`` 第三节。

**职责边界（任务表明确要求的一条）**：本模块只回答「怎么采」。
「**何时**采」不在这一层——那是 ``scope`` / 生命周期层的策略
（``Scope.capture(reason=...)`` 是入口，pytest 钩子在 Phase 5 接上）。
因此这里没有任何计时器、没有 atexit、没有「失败自动触发」的暗门。

三条纪律：

1. **单项失败不中断**（任务 4.10 的硬要求）：截图失败、DOM 读不到、网络记录为空，
   都只是让对应字段为空并往 :attr:`EvidenceBundle.warnings` 里记一条。
   取证本身出错绝不允许掩盖原始断言失败——那正是最难排查的一类事故；
2. **不去猜哪一页**：调用方（``check`` 失败路径 / ``Scope.capture``）把**失败发生的那一页**
   显式传进来；没有显式指定时才退回 ``scope`` 的当前活动页，并把退回这件事记进 warnings；
3. **只经 adapter 原语接触引擎**：截图走 ``PageHandle.screenshot()``、DOM 走 ``PageHandle.content()``、
   网络走 ``Scope.network_log``、定位器采样走 ``adapter.locator.match_*``（原生对象由那一层拆封）。
   「完全不碰原生引擎对象」是过强的表述——``PageHandle`` 背后就是原生引擎；这里的
   准确边界是：**本模块源码不直接 import 任何引擎库，也不亲手拆封原生对象**，
   引擎接触全部经框架类型的原语与 adapter 层转手。
"""

from __future__ import annotations

import logging
from typing import Any, List, Optional, Sequence, Tuple

from .bundle import EngineInfo, EvidenceBundle, LocatorResolution, NetworkEntry, PageInfo
from ..adapter import locator as adapter_locator

_LOG = "ui_ops.evidence.collector"

#: 定位器解析结果里最多保留几个元素的文本片段（再多对排查没有增量价值）
MAX_SAMPLES = 5

__all__ = ["collect", "MAX_SAMPLES"]


def collect(
    scope: Any,
    *,
    reason: str,
    page: Any = None,
    target: Any = None,
    steps: Optional[Sequence[str]] = None,
    message: str = "",
    limit: int = MAX_SAMPLES,
    screenshot: bool = True,
) -> EvidenceBundle:
    """采集一次失败现场。

    :param scope: 作用域（提供身份、步骤栈、活动页兜底与网络记录）
    :param reason: 取证原因（必填；``"check 失败"`` / ``"manual"`` …）
    :param page: **失败发生的那一页**（``PageHandle``）；省略时退回当前活动页
    :param target: 失败涉及的定位目标（``Element`` / ``ElementList``，鸭子类型：有 ``spec``）
    :param steps: 步骤栈；省略时读 ``scope.step_stack``
    :param message: 失败消息（原样放进证据包，便于报告里一眼看到）
    :param limit: 定位器文本片段最多保留几条
    :param screenshot: 是否截取失败页（Phase 5 的 ``screenshot=off`` 策略用它省掉这次引擎往返；
        证据包其余部分照采——「不截图」与「不取证」是两件事）
    """
    warnings: List[str] = []

    active_page = page
    if active_page is None:
        active_page = _safe(lambda: scope.page, "读取当前活动页", warnings)
        if active_page is not None:
            warnings.append("调用方未指定失败页，证据取自当前活动页")

    page_info = _page_info(scope, active_page, warnings)
    shot = (
        _safe(lambda: _as_bytes(active_page.screenshot()), "截图", warnings)
        if (active_page is not None and screenshot)
        else None
    )
    dom = (
        _safe(lambda: str(active_page.content()), "读取 DOM", warnings)
        if active_page is not None
        else None
    )

    return EvidenceBundle(
        reason=reason,
        message=message,
        page=page_info,
        resolution=None if target is None else _resolution(target, limit, warnings, active_page),
        screenshot=shot,
        dom=dom,
        network_tail=_network_tail(scope, warnings),
        steps=_steps(scope, steps, warnings),
        identity=_safe(lambda: scope.identity, "读取身份", warnings),
        scope_owner=_safe(lambda: scope.owner, "读取作用域归属", warnings) or "",
        engine=_engine_info(scope, warnings),
        warnings=tuple(warnings),
    )


def _engine_info(scope: Any, warnings: List[str]) -> Optional[EngineInfo]:
    """版本事实：引擎 / 档位 / **实际启动的浏览器构建**（``CLOAKBROWSER_API_REVIEW.md`` P11-④）。

    **为什么取证要记它**：反检测收益 100% 来自那个独立二进制，而它**会自己后台升版本**
    —— 事后若不知道「当时跑的是哪个构建」，就无法判断当初的实测结论还成不成立。

    **鸭子类型**：本层不认识 ``engine`` 层（连一行引擎导入都不许有，见模块 docstring），
    只要求 ``scope.engine`` 提供 ``version_facts()``。取不到时返回 ``None``
    并记一条 warning —— 与其余各项同一条纪律：**取证绝不因它失败**。
    """
    engine = _safe(lambda: scope.engine, "读取引擎", warnings)
    if engine is None:
        return None
    facts = _safe(engine.version_facts, "读取版本事实", warnings)
    if not facts:
        return None
    return EngineInfo(
        playwright=str(facts.get("playwright") or ""),
        required=str(facts.get("required") or ""),
        browser=str(facts.get("browser") or ""),
        cloakbrowser=str(facts.get("cloakbrowser") or ""),
        profile=str(facts.get("profile") or ""),
        strategy=str(facts.get("strategy") or ""),
        pairing_gap=str(facts.get("pairing_gap") or ""),
    )


# ── 各项采集（每一项都只做一件事，失败只记 warning） ──────────────────────────
def _page_info(scope: Any, page: Any, warnings: List[str]) -> Optional[PageInfo]:
    """活动页信息：URL / 标题 / 全部标签的 URL 与活动下标。"""
    if page is None:
        return None
    url = _safe(lambda: str(page.url()), "读取页面 URL", warnings) or ""
    title = _safe(lambda: str(page.title()), "读取页面标题", warnings) or ""
    handles = _safe(lambda: list(scope.alive_pages), "读取标签列表", warnings) or []
    tabs = tuple(_safe(lambda h=h: str(h.url()), "读取标签 URL", warnings) or "" for h in handles)
    index = next((i for i, handle in enumerate(handles) if handle is page), None)
    return PageInfo(url=url, title=title, tabs=tabs, active_index=index)


def _resolution(
    target: Any, limit: int, warnings: List[str], page: Any
) -> Optional[LocatorResolution]:
    """定位器解析结果：**失败页**上当时匹配到几个元素、各自的文本片段。

    「匹配数」用的是**去掉末尾索引步骤**之后的集合语义——``view.rows.first`` 这种链
    如果只看末端，永远匹配 1 个，那对排查「定位器写松了没有」毫无帮助；
    真正有用的是「这条链的基集合当时有几个候选」。

    :param page: **失败发生的那一页**，由调用方（``collect``）把它已持有的
        ``active_page`` 原样传入。截图 / DOM / 页面信息用的都是它——
        定位器采样从此与它们**同源**。以前这里自己读 ``scope.page``（取证那一刻的
        当前活动页）：多标签场景下失败页是后台标签、或取证时活动页已漂移时，
        同一条选择器在两页上都长得出来，定位器采样就会张冠李戴——
        报告里「截的是 B 页，数的是 A 页」，比没有证据更误导。
    """
    spec = getattr(target, "spec", None)
    scope = getattr(target, "scope", None)
    if spec is None or scope is None:
        return None

    selector = _safe(lambda: str(spec.selector_text()), "读取定位表达式", warnings) or ""
    desc = _safe(lambda: str(spec.describe()), "读取定位描述", warnings) or ""
    # iframe 链：失败时「元素在第几层 iframe 里」与「匹配到几个」同等重要——
    # 同样的定位器在页面根与在 iframe 里是两个完全不同的问题。
    frame_chain = _safe(lambda: tuple(spec.frame_chain_text()), "读取 iframe 链", warnings) or ()
    base = spec.without_trailing_index().with_(many=True)

    # 匹配情况交给 adapter 的两个纯数据原语：本层不认识 ``ui`` 层，也不亲手拆封原生对象。
    # 两次调用各自独立包 ``_safe``——一次失败不该把另一次的结果也丢掉。
    matches = texts = None
    if page is not None:
        matches = _safe(lambda: adapter_locator.match_count(page, base), "统计匹配数", warnings)
        texts = _safe(lambda: adapter_locator.match_texts(page, base), "读取匹配文本", warnings)
    samples: Tuple[str, ...] = tuple(str(item)[:120] for item in (texts or ())[:limit])
    error = None if matches is not None else "无法统计匹配数"
    return LocatorResolution(
        selector=selector,
        desc=desc,
        matches=matches,
        samples=samples,
        frame_chain=frame_chain,
        error=error,
    )


def _network_tail(scope: Any, warnings: List[str]) -> Tuple[NetworkEntry, ...]:
    """最近网络请求尾部（引擎的记录，转成证据层的纯数据类型）。"""
    records = _safe(lambda: tuple(scope.network_log), "读取网络记录", warnings)
    if not records:
        return ()
    entries: List[NetworkEntry] = []
    for record in records:
        entries.append(
            NetworkEntry(
                method=str(getattr(record, "method", "")),
                url=str(getattr(record, "url", "")),
                status=getattr(record, "status", None),
                resource_type=str(getattr(record, "resource_type", "")),
                failure=str(getattr(record, "failure", "") or ""),
                page_url=str(getattr(record, "page_url", "") or ""),
            )
        )
    return tuple(entries)


def _steps(scope: Any, steps: Optional[Sequence[str]], warnings: List[str]) -> Tuple[str, ...]:
    """步骤栈：优先用调用方给的（失败当场的那一刻），否则读作用域。"""
    if steps is not None:
        return tuple(str(item) for item in steps)
    current = _safe(lambda: tuple(scope.step_stack), "读取步骤栈", warnings)
    return tuple(str(item) for item in (current or ()))


# ── 内部工具 ────────────────────────────────────────────────────────────────
def _safe(getter: Any, what: str, warnings: List[str]) -> Any:
    """执行一次采集动作；失败时记一条 warning 并返回 ``None``（**绝不向上抛**）。"""
    try:
        return getter()
    except Exception as exc:  # noqa: BLE001 - 取证是尽力而为的，见模块文档第 1 条
        warnings.append(f"{what}失败：{type(exc).__name__}: {exc}")
        logging.getLogger(_LOG).warning("取证时%s失败（已忽略）：%s", what, exc)
        return None


def _as_bytes(value: Any) -> Optional[bytes]:
    """把截图结果统一成字节（``b""`` 视为「没截到」，返回 ``None``）。"""
    if value is None:
        return None
    data = value if isinstance(value, bytes) else bytes(value)
    return data or None

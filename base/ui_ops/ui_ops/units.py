"""中立叶子模块：单位换算（全包唯一的秒→毫秒换算点）。

设计依据：``doc/architecture/04-engine-layer.md`` 第二节「Phase 1 实测后的两处调整」①。

**为什么单独一个模块而不是放在 ``adapter/translate.py``**：

``ms()`` 同时被 engine（``launch`` / ``connect`` / ``goto`` / ``context`` 的超时都要毫秒）
与 adapter（动作、等待、断言超时）需要。Phase 1 的做法是 engine 从 adapter 导入它——
能跑通，但依赖图里因此多了一条「engine → adapter」的边，而这两层在设计上是**并列的两个终端**，
04 篇的「谁依赖谁」表里也没有这条边。把换算点提到中立叶子后：

* 换算点仍然唯一（收口测试扫全包，只有本文件允许出现 ``* 1000``）；
* 依赖图仍然无环，且 engine 与 adapter 之间没有新增耦合；
* 本模块**不 import 任何 ui_ops 内部模块**，因此谁都可以依赖它而不会形成环。

单位约定（04 篇决策 4）：框架内**所有**超时一律以**秒**表达，毫秒只在本模块产出的
参数值里出现，绝不进入任何配置对象。旧包 ``PageIframe.wait_for_frame(timeout=30000)``
直接收毫秒，与其他四处「收秒」的 ``rtime`` 并存——调用方按秒传 15 会静默变成 15 毫秒，
这个陷阱由「单一换算点 + 统一秒制」两条一起封死。
"""

from __future__ import annotations

from typing import Optional

__all__ = ["ms"]


def ms(seconds: Optional[float]) -> Optional[int]:
    """秒 → 毫秒；``None`` 原样返回（语义是「不设置，用引擎默认超时」）。

    :param seconds: 以秒表达的超时；``None`` 表示交给引擎默认值
    :return: 毫秒整数，或 ``None``

    这是全包唯一的换算点：任何其他模块都不许自己乘 1000
    （``base/ui_ops/tests/test_skeleton.py`` 用 AST 扫描守护这一点）。
    """
    if seconds is None:
        return None
    return int(seconds * 1000)

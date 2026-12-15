"""使用方模型层：View 基类、Locator 描述符、Frame 区域、Element / ElementList。

这一层是**使用方唯一需要打交道的模型层**：定位器是声明式数据，意图方法写业务动作，
断言不在这里（断言属于用例层，用 ``verify.check``）。

``Frame`` 是**区域**而不是定位目标：它只声明「这些元素在哪个 iframe 里」，
把「同页面内 iframe 内外互相穿插」变成声明处一眼可见的信息。

设计依据：``doc/architecture/03-core-concepts.md`` 第三、四、五节。
"""

from .element import Element, ElementList
from .locator import L, Frame, Locator
from .view import View

__all__ = ["View", "Locator", "Frame", "Element", "ElementList"]

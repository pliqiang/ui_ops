"""作用域层：页面权威、身份、导航、等待出口。

``Scope`` 是「当前页是谁」的唯一权威；``PageRegistry`` 是这份权威的存放处；
``retry`` 是「点击已发出但没生效」这一失效模式的唯一动作原语；
``registry`` 还提供 ``scope_for`` / ``to_scope`` 两个**跨层查找**入口
（``ui`` / ``verify`` 需要从页面句柄或 View 反查作用域）。

设计依据：``doc/architecture/03-core-concepts.md`` 第二节、
``doc/architecture/05-lifecycle-and-scope.md``。
"""

from .registry import PageRegistry, ViewRegistry, scope_for, to_scope
from .retry import AttemptRecord, RetryOutcome, RetryTrace, SKIPPED
from .scope import PauseRecord, Scope

__all__ = ["Scope", "ViewRegistry"]

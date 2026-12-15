"""检查层：断言。

``check(el).to_be_visible()`` 的方法名与 Playwright ``expect`` 一一对应，
官方文档可直接迁移；失败抛 :class:`~ui_ops.errors.ExpectationError` 并携带定位上下文
（Phase 4 再挂上失败证据包）。

设计依据：``doc/architecture/03-core-concepts.md`` 第六节。
"""

from .check import Check, check, check_no_page_errors

__all__ = ["Check", "check", "check_no_page_errors"]

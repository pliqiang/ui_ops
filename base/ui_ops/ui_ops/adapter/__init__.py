"""适配层：交互原语（定位 / 操作 / 等待 / 断言）与异常翻译。

与 ``engine`` 分开的理由是**两种不同的变化原因**：``engine`` 因 Playwright 大版本与部署方式
而变，``adapter`` 因 locator / expect 这类高频小改动的 API 细节而变。升级时先看发动机能不能起来，
再看交互是否兼容，两面分开排查。

设计依据：``doc/architecture/04-engine-layer.md`` 第二节。

**本子包不声明框架公共面**：它是内部适配层，符号由上层按需显式导入
（``from ..adapter import actions``），不通过包根再导出一次——框架公共面由 ``ui_ops`` 根定义，
保持它小且稳定。因此这里的 ``__all__`` 是空的，这是刻意的，不是遗漏。
"""

from . import actions, expectations, locator, translate, waits

__all__: list[str] = []

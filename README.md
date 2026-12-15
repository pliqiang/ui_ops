# ui_ops

与业务无关的 UI 自动化基础库（Playwright 之上的第二层封装）。

本仓库是从 `elbe-ui-platform` 的 `base/ui_ops` 独立出来的快照；原项目中的旧框架包、业务层与用例不在本仓库内。

## 文档

- [框架说明（使用、测试与自检）](base/ui_ops/README.md)
- [架构设计](doc/architecture/README.md)
- [阶段任务总览](doc/tasks/README.md)

设计图：

- [ui_ops 框架设计流程](doc/diagrams/framework-design-flow.html)
- [ui_ops 包依赖与跨层调用](doc/diagrams/framework-package-dependencies.html)
- [ui_ops 包设计方案](doc/diagrams/framework-package-design.html)

## 环境与测试

要求 Python 3.10–3.13，Playwright 钉定在 1.62.0。

```powershell
python -m pip install -e ".[test]"
python -m playwright install chromium
python -m pytest base/ui_ops/tests -q
```

可选依赖组见 [pyproject.toml](pyproject.toml)：`ocr`、`allure`、`stealth`、`test`。

## 核心概念

| 概念 | 谁创建 | 一句话职责 |
|---|---|---|
| `Scope` | 框架（每个 BrowserContext 一个） | 页面与身份的唯一权威；导航与业务事件等待的入口 |
| `View` | 使用方 | 一个页面/区域的契约：`route` + 定位器声明 + 意图方法 |
| `Element` / `ElementList` | 框架 | 可交互、可取值、可收窄、可遍历的页面对象 |
| `Check` | 使用方调用 | 断言；语义与 Playwright `expect` 一致 |

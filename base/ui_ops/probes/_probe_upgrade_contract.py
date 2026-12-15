"""升级契约探针：**私有面还在不在、形状变没变**（秒级，按退出码回答）。

## 它解决什么问题

`probes/README.md` 的「结论失效条件」列了 7 个要重跑的探针，但那是**给人看的清单**——
升级时人得记着、跑完还得肉眼比对结果。而 `cloakbrowser` 平均 **2.6 天发一版**
（`07` §14.3），靠人记着不现实。

本探针把「升级前后**必须保持不变**」的那些事实变成**机器可判的契约**，
用退出码回答「这一版能不能用」：

* **exit 0** = 七项契约全部成立 → 可以只更新 `TESTED_PAIRS` 收口；
* **exit 1** = 有契约被破坏 → 按每项的指引处理（或回滚到上一版）。

## 它**不**检查什么（重要，别误用）

**不检查反检测效果**。那要跑 `_probe_stealth_source` / `_probe_coexist` /
`_probe_humanize` 等重探针（需要真浏览器、分钟级）。
本探针是**秒级的第一道闸**：它回答「**接口还在不在**」，不回答「**效果还好不好**」。

完整的升级流程因此是两步：

```powershell
# 第一步（秒级）：契约还在吗
.venv\\Scripts\\python.exe base\\ui_ops\\probes\\_probe_upgrade_contract.py

# 第二步（分钟级）：效果还一样吗 —— 按 probes/README.md 的清单逐个重跑
.venv\\Scripts\\python.exe base\\ui_ops\\probes\\_probe_stealth_source.py
# …其余六项
```

## 为什么这七项（每一项都对应 `backend.py` 的一处真实依赖）

见 `probes/README.md` 的表格。判据是「**我们真的在用**」而不是「看起来重要」：
破坏任一项，`ui_ops` 的 stealth 档位就有具体功能失效，而且失败点会离原因很远。

## 运行环境

用项目解释器跑（结论才对应框架钉住的 Playwright）：

```powershell
$env:PYTHONIOENCODING="utf-8"   # Windows 下中文输出需要
.venv\\Scripts\\python.exe base\\ui_ops\\probes\\_probe_upgrade_contract.py
```
"""

from __future__ import annotations

import sys
from pathlib import Path

#: Windows 控制台默认是 GBK，输出里的「✅/❌」会抛 UnicodeEncodeError。
#: **本探针必须能在不设任何环境变量的情况下独立跑通**（README 里就是这么教人用的），
#: 所以自己把标准输出切到 UTF-8，而不是要求调用方先设 PYTHONIOENCODING。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001 - 老解释器/被重定向时忽略，退化成 replace 也不会崩
        pass

#: `binary_info()` 的键形状契约（backend 的 version_status() 读其中三个）
EXPECTED_BINARY_INFO_KEYS = frozenset(
    {"version", "tier", "bundled_version", "platform", "binary_path", "installed", "download_url"}
)

#: `get_default_stealth_args()` 必须含有的形态（值会变，形态不能变）
EXPECTED_STEALTH_ARG_PREFIXES = ("--no-sandbox", "--fingerprint", "--fingerprint-platform")


class Contract:
    """一项契约的检查结果。"""

    def __init__(self, name: str, why: str) -> None:
        self.name = name
        self.why = why
        self.passed = False
        self.detail = ""
        self.fix = ""

    def ok(self, detail: str = "") -> "Contract":
        self.passed = True
        self.detail = detail
        return self

    def fail(self, detail: str, fix: str = "") -> "Contract":
        self.passed = False
        self.detail = detail
        self.fix = fix
        return self


def _check_importable() -> Contract:
    c = Contract("包可导入 + binary_info() 可调", "backend 的每个入口都从这里开始")
    try:
        import cloakbrowser  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        return c.fail(f"{type(exc).__name__}: {exc}", "确认包已安装：uv pip install --no-deps cloakbrowser==<版>")
    try:
        info = cloakbrowser.binary_info()
    except Exception as exc:  # noqa: BLE001
        return c.fail(f"binary_info() 抛 {type(exc).__name__}: {exc}", "该入口被改动；检查包的发行说明")
    return c.ok(f"binary_info() 返回 {len(info)} 个键")


def _check_version_channels() -> Contract:
    c = Contract(
        "版本三通道可读（CHROMIUM_VERSION / get_chromium_version() / binary_info）",
        "取不到期望版本就无法钉二进制版本",
    )
    try:
        import cloakbrowser
        from cloakbrowser import config

        display = getattr(cloakbrowser, "CHROMIUM_VERSION", None)
        platform_value = config.get_chromium_version()
        effective = cloakbrowser.binary_info().get("version")
    except Exception as exc:  # noqa: BLE001
        return c.fail(f"{type(exc).__name__}: {exc}", "`config.get_chromium_version()` 是我们的私有依赖点；被移除时需改用公开面")
    if not display or not platform_value:
        return c.fail(f"展示值={display!r} 平台值={platform_value!r}", "两者之一为空，pinned_version() 会失败")
    return c.ok(f"展示={display} 平台={platform_value} 生效={effective}")


def _check_binary_info_shape() -> Contract:
    c = Contract("binary_info() 键形状不变（7 个键）", "version_status() 读其中 version / bundled_version / installed")
    try:
        import cloakbrowser

        keys = set(cloakbrowser.binary_info().keys())
    except Exception as exc:  # noqa: BLE001
        return c.fail(f"{type(exc).__name__}: {exc}")
    missing = EXPECTED_BINARY_INFO_KEYS - keys
    if missing:
        return c.fail(f"缺少键 {sorted(missing)}", "backend 的 version_status() 会报出错误事实")
    return c.ok(f"7 个键齐全：{sorted(keys)}")


def _check_binary_info_is_pure_read() -> Contract:
    c = Contract("binary_info() 零网络活动", "它是纯读入口；有副作用会在装配期意外触发下载（536MB）")
    try:
        import cloakbrowser
        import cloakbrowser.download as dl
    except Exception as exc:  # noqa: BLE001
        return c.fail(f"{type(exc).__name__}: {exc}")

    calls: list[str] = []
    original_get = None
    original_download = None
    try:
        import httpx

        original_get = httpx.get

        def _spy(*args, **kwargs):  # type: ignore[no-untyped-def]
            calls.append(f"httpx.get{args[:1]}")
            return original_get(*args, **kwargs)

        httpx.get = _spy  # type: ignore[assignment]
    except Exception:  # noqa: BLE001 - 没装 httpx 时跳过这一半，用另一半兜
        pass
    try:
        original_download = getattr(dl, "_download_and_extract", None)
        if original_download is not None:
            def _no_download(*args, **kwargs):  # type: ignore[no-untyped-def]
                calls.append("_download_and_extract")
                raise AssertionError("binary_info() 不该触发下载")

            dl._download_and_extract = _no_download  # type: ignore[assignment]
        info = cloakbrowser.binary_info()  # 被检查的调用
    except Exception as exc:  # noqa: BLE001
        return c.fail(f"调用时抛 {type(exc).__name__}: {exc}", "纯读入口产生了副作用")
    finally:
        if original_get is not None:
            try:
                import httpx

                httpx.get = original_get  # type: ignore[assignment]
            except Exception:  # noqa: BLE001
                pass
        if original_download is not None:
            dl._download_and_extract = original_download  # type: ignore[assignment]

    if calls:
        return c.fail(f"产生了 {len(calls)} 次网络/下载活动：{calls[:3]}", "纯读入口被改成会触发下载")
    return c.ok(f"零网络活动（installed={info.get('installed')}）")


def _check_private_binary_path() -> Contract:
    c = Contract(
        "download.get_binary_path(version=) 仍在",
        "backend 用它解析「钉住版本的期望路径」（不下载）",
    )
    try:
        import cloakbrowser.download as dl
    except Exception as exc:  # noqa: BLE001
        return c.fail(f"cloakbrowser.download 不可导入：{exc}")
    getter = getattr(dl, "get_binary_path", None)
    if getter is None:
        return c.fail(
            "该函数不存在",
            "0.5.10 起它**移到 config.py 但仍在 download 里 re-export**；若彻底移除，"
            "改用公开的 binary_info(browser_version=…)",
        )
    try:
        import cloakbrowser

        pinned = cloakbrowser.config.get_chromium_version()
        path = getter(version=pinned)
    except Exception as exc:  # noqa: BLE001
        return c.fail(f"调用失败：{type(exc).__name__}: {exc}")
    return c.ok(f"get_binary_path(version={pinned}) -> {Path(str(path)).name}")


def _check_private_download() -> Contract:
    c = Contract(
        "download._download_and_extract(version=) 仍在",
        "唯一能下载**指定版本**的入口（公开面 ensure_binary 没有 version 参数）",
    )
    try:
        import cloakbrowser.download as dl
    except Exception as exc:  # noqa: BLE001
        return c.fail(f"cloakbrowser.download 不可导入：{exc}")
    if not hasattr(dl, "_download_and_extract"):
        return c.fail(
            "该函数不存在",
            "这是私有面仅存的钉版本下载入口；若被移除，改用公开的 "
            "ensure_binary(browser_version=…) + 关掉自动更新（CLOAKBROWSER_AUTO_UPDATE=false）",
        )
    return c.ok("入口存在（本探针**不调用它**——它会真的下载 536MB）")


def _check_stealth_args_shape() -> Contract:
    c = Contract(
        "get_default_stealth_args() 形态不变",
        "反检测参数；形态变了 stealth 档位的收益前提就变了",
    )
    try:
        import cloakbrowser

        args = list(cloakbrowser.get_default_stealth_args())
    except Exception as exc:  # noqa: BLE001
        return c.fail(f"{type(exc).__name__}: {exc}")
    missing = [p for p in EXPECTED_STEALTH_ARG_PREFIXES if not any(a.startswith(p) for a in args)]
    if missing:
        return c.fail(
            f"缺少 {missing}；实际 {args}",
            "反检测参数形态变了 —— 必须重跑 _probe_stealth_source 与 _probe_route_a 确认收益还在",
        )
    return c.ok(f"{args}")


def main() -> int:
    checks = (
        _check_importable,
        _check_version_channels,
        _check_binary_info_shape,
        _check_binary_info_is_pure_read,
        _check_private_binary_path,
        _check_private_download,
        _check_stealth_args_shape,
    )

    print("=" * 78)
    print("  升级契约探针：私有面还在不在、形状变没变")
    print("=" * 78)
    try:
        from importlib.metadata import version

        print(f"  cloakbrowser 包版本 = {version('cloakbrowser')}")
        print(f"  playwright         = {version('playwright')}")
    except Exception as exc:  # noqa: BLE001
        print(f"  版本元数据读取失败：{exc}")
    print()

    results = [check() for check in checks]
    for index, item in enumerate(results, 1):
        mark = "✅" if item.passed else "❌"
        print(f"  {mark} {index}. {item.name}")
        if item.detail:
            print(f"       {item.detail}")
        if not item.passed and item.fix:
            print(f"       → {item.fix}")

    failed = [r for r in results if not r.passed]
    print()
    print("=" * 78)
    if failed:
        print(f"  结论：❌ {len(failed)}/{len(results)} 项契约被破坏 —— **不要直接升级**")
        print("  处理：按每项的 → 指引修，或回滚到上一版")
        print("  回滚：uv pip install --python .venv\\Scripts\\python.exe --no-deps cloakbrowser==<旧版>")
        return 1
    print(f"  结论：✅ {len(results)}/{len(results)} 项契约成立")
    print("  下一步（契约成立**不等于**效果没变）:")
    print("    1. 按 probes/README.md 的清单重跑那批重探针（分钟级）")
    print("    2. 更新 compat.TESTED_PAIRS 的 cloakbrowser 版本与证据")
    print("    3. 改 pyproject.toml 的 stealth 可选组 + uv lock")
    return 0


if __name__ == "__main__":
    sys.exit(main())

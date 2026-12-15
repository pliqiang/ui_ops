"""``engine/backend.py`` 的回归测试：**纯数据提供者**，不是启动器。

设计依据：``doc/architecture/07-launch-profiles.md`` §3.1、§3.4、§12.4（决策 C8、C10）。

两条最关键的断言值得单独说明：

1. **绝不调用 ``ensure_binary()``**：这类测试用「假模块 + 调用记录」而不是
   静态扫描，因为它的危害是**行为性的**（起后台线程查 PyPI、可能下载 536MB、
   改写版本标记），只有真的调用才会发生；
2. **``ignore_default_args`` 逐字断言**：漏掉 ``--enable-unsafe-swiftshader``
   会让 WebGL 退化成 ``SwiftShader``——一个静默失效，必须钉死。

「未安装」这条路径**显式强制**（``sys.modules[...] = None``），不依赖本机装了什么 ——
R8 之前它靠的是「本机 ``.venv`` 恰好没装」这个环境事实，而 §13.6.6 的 B 路线
把 ``cloakbrowser`` 装进了 ``.venv``（为了在项目解释器上重跑独立二进制探针）。
「已安装」那条用注入的假模块覆盖。这样三条路径都测得到，
而不是只测开发机恰好装了的那一种。
"""

from __future__ import annotations

import ast
import re
import sys
import types
from pathlib import Path
from types import MappingProxyType

import pytest

from ui_ops.engine.backend import (
    BINARY_PATH_ENV,
    Backends,
    BrowserBackend,
    CloakBrowserBackend,
    PlaywrightBackend,
)
from ui_ops.engine import compat
from ui_ops.errors import ConfigError, FrameworkError

FAKE_MODULE = "fake_cloakbrowser_for_tests"
PINNED = "146.0.7680.177.5"
#: 一个与展示值**不同**的平台版本，用来守「不能用 CHROMIUM_VERSION 当平台值」
PLATFORM_ONLY = "145.0.7632.109.2"


def _install_fake(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    installed: bool = True,
    version: str = PINNED,
    pinned: str = PINNED,
    display: str | None = None,
    stealth_args: tuple[str, ...] = ("--no-sandbox", "--fingerprint=123"),
    pinned_exists: bool = True,
    download_error: Exception | None = None,
) -> tuple[list[str], Path]:
    """注入一个假的 ``cloakbrowser`` 模块（含 ``config`` / ``download`` 子模块）。

    :param version: ``binary_info()['version']`` —— **实际会生效**的版本（可被漂移改写）
    :param pinned: ``config.get_chromium_version()`` —— **当前平台**期望的版本
    :param display: 公开常量 ``CHROMIUM_VERSION``；``None`` 时等于 ``pinned``。
        传入与 ``pinned`` 不同的值即可模拟「跨平台展示值 ≠ 本平台版本」
    :param pinned_exists: 钉住版本的二进制在不在缓存里
    :param download_error: 让下载抛这个异常（测失败路径）
    :return: （调用记录, 钉住版本的期望二进制路径）
    """
    display_version = pinned if display is None else display
    cache = tmp_path / "cache"
    (cache / f"chromium-{pinned}").mkdir(parents=True, exist_ok=True)
    effective_dir = cache / f"chromium-{version}"
    effective_dir.mkdir(parents=True, exist_ok=True)
    binary = effective_dir / "chrome.exe"
    # ⚠️ 只在 installed=True 时写：version == pinned 时两个目录会重合，
    # 无条件写会把下面的 pinned_exists=False 悄悄覆盖掉（第一版就踩了这个坑）
    if installed:
        binary.write_text("stub", encoding="utf-8")
    pinned_binary = cache / f"chromium-{pinned}" / "chrome.exe"
    if pinned_exists:
        pinned_binary.write_text("stub", encoding="utf-8")

    calls: list[str] = []
    module = types.ModuleType(FAKE_MODULE)

    def binary_info() -> dict:
        calls.append("binary_info")
        return {
            "installed": installed,
            "binary_path": str(binary),
            "version": version,
            # 真实实现里 bundled_version == 公开常量 CHROMIUM_VERSION（跨平台展示值）
            "bundled_version": display_version,
            "platform": "windows-x64",
            "cache_dir": str(effective_dir),
        }

    def get_default_stealth_args() -> list[str]:
        calls.append("get_default_stealth_args")
        return list(stealth_args)

    def ensure_binary(*args: object, **kwargs: object) -> str:
        calls.append("ensure_binary")
        raise AssertionError("绝不能调用 ensure_binary()：它会触发自动更新并改写版本标记")

    module.binary_info = binary_info  # type: ignore[attr-defined]
    module.get_default_stealth_args = get_default_stealth_args  # type: ignore[attr-defined]
    module.ensure_binary = ensure_binary  # type: ignore[attr-defined]
    module.CHROMIUM_VERSION = display_version  # type: ignore[attr-defined]

    # config 子模块：**当前平台**的版本在这里（get_chromium_version）。
    # 它不在 __all__ 里，但它是唯一能拿到平台版本的入口 ——
    # 公开常量 CHROMIUM_VERSION 是跨平台展示值，不能当平台值用。
    config = types.ModuleType(f"{FAKE_MODULE}.config")

    def get_chromium_version() -> str:
        calls.append("get_chromium_version")
        return pinned

    config.get_chromium_version = get_chromium_version  # type: ignore[attr-defined]
    config.CHROMIUM_VERSION = display_version  # type: ignore[attr-defined]
    module.config = config  # type: ignore[attr-defined]

    # 它的 download 子模块：钉版本要用到的三个入口都在这里（都是私有的，见 backend 模块文档）
    download = types.ModuleType(f"{FAKE_MODULE}.download")

    def get_binary_path(version: str | None = None, pro: bool = False) -> Path:
        calls.append(f"get_binary_path({version})")
        return cache / f"chromium-{version or pinned}" / "chrome.exe"

    def _download_and_extract(version: str | None = None) -> None:
        calls.append(f"_download_and_extract({version})")
        if download_error is not None:
            raise download_error
        target = cache / f"chromium-{version or pinned}" / "chrome.exe"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("downloaded", encoding="utf-8")

    download.get_binary_path = get_binary_path  # type: ignore[attr-defined]
    download._download_and_extract = _download_and_extract  # type: ignore[attr-defined]
    download.DOWNLOAD_BASE_URL = "https://example.invalid"  # type: ignore[attr-defined]
    module.download = download  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, FAKE_MODULE, module)
    monkeypatch.setitem(sys.modules, f"{FAKE_MODULE}.config", config)
    monkeypatch.setitem(sys.modules, f"{FAKE_MODULE}.download", download)
    return calls, pinned_binary


def test_playwright_backend_is_uniformly_trivial():
    """官方后端三个方法都是平凡的：存在的意义是让 ``Profile.backend`` 永远有值。"""
    backend = PlaywrightBackend()
    assert backend.binary_path() is None
    assert backend.default_args() == ()
    assert backend.ignore_default_args() == ()
    assert backend.name == "playwright"
    assert "chromium" in backend.engines


def test_backends_registry_and_protocol():
    """注册表是显式的；两个后端都满足 ``BrowserBackend`` 协议。"""
    assert set(Backends.names()) == {"playwright", "cloakbrowser"}
    assert isinstance(Backends.get("playwright"), PlaywrightBackend)
    assert isinstance(Backends.get("cloakbrowser"), CloakBrowserBackend)

    # runtime_checkable 的协议检查：结构对得上就行，不要求继承
    for name in Backends.names():
        assert isinstance(Backends.get(name), BrowserBackend)

    with pytest.raises(ConfigError) as info:
        Backends.get("patchright")
    assert "patchright" in str(info.value)
    assert isinstance(info.value, FrameworkError)


def test_register_custom_backend_and_table_view_is_read_only():
    """阶段 4.1：``Backends.register`` 是唯一的扩展入口；``TABLE`` 视图只读。

    自定义后端走**结构协议**（不要求继承 ``BrowserBackend``）——登记后
    ``names`` / ``get`` 即收录，重名与坏入参当场报错；注册表是进程级类状态，
    用例退出前必须还原。
    """
    snapshot = dict(Backends._TABLE)
    try:

        class _Patchright:  # 鸭子类型：结构满足协议即可，不要求继承
            name = "patchright"
            engines = frozenset({"chromium"})
            launch_styles = frozenset({"launch"})

            def binary_path(self):
                return None

            def prepared_binary_path(self):
                return None

            def default_args(self):
                return ()

            def ignore_default_args(self):
                return ()

        custom = _Patchright()
        assert Backends.register(custom) is custom
        assert Backends.get("patchright") is custom
        assert "patchright" in Backends.names()

        with pytest.raises(ConfigError) as info:
            Backends.register(_Patchright())
        assert "已被占用" in str(info.value)

        with pytest.raises(ConfigError) as info:
            Backends.register("playwright")  # type: ignore[arg-type]
        assert "BrowserBackend" in str(info.value)

        assert isinstance(Backends.TABLE, MappingProxyType)
        with pytest.raises(TypeError):
            Backends.TABLE["patchright"] = custom  # type: ignore[index]
    finally:
        Backends._TABLE.clear()
        Backends._TABLE.update(snapshot)


def test_cloakbrowser_backend_reads_binary_without_side_effects(monkeypatch, tmp_path):
    """正常路径：只用 ``binary_info()`` 读路径与版本，**零副作用**。"""
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    calls, binary = _install_fake(monkeypatch, tmp_path)
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)

    assert backend.binary_path() == str(binary)
    assert backend.binary_version() == PINNED
    assert backend.default_args() == ("--no-sandbox", "--fingerprint=123")
    assert backend.ignore_default_args() == CloakBrowserBackend.DEFAULT_IGNORE_ARGS

    # 关键断言 ①：副作用入口一次都没有 —— 既没起后台线程，也没下载
    assert "ensure_binary" not in calls
    assert not [c for c in calls if c.startswith("_download_and_extract")]
    assert "binary_info" in calls


def test_ignore_default_args_is_pinned_literally(monkeypatch, tmp_path):
    """关键断言 ②：两个被忽略的默认参数**逐字**钉死。

    它们都不在 ``cloakbrowser.__all__`` 里（因此不能 import 它的私有常量），
    漏掉 ``--enable-unsafe-swiftshader`` 会让 WebGL renderer 退化成
    ``SwiftShader``——实测确认的静默失效。
    """
    _install_fake(monkeypatch, tmp_path)
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)
    assert backend.ignore_default_args() == ("--enable-automation", "--enable-unsafe-swiftshader")
    assert "--enable-unsafe-swiftshader" in backend.ignore_default_args()
    assert "--enable-automation" in backend.ignore_default_args()
    # 是元组不是列表：调用方会把它合入 launch_options，可变容器容易被就地改写
    assert isinstance(backend.ignore_default_args(), tuple)


def test_binary_path_env_overrides_cache_and_is_strict(monkeypatch, tmp_path):
    """``CLOAKBROWSER_BINARY_PATH`` 优先于缓存；设了但不存在时**报错不回退**。

    回退会让使用者以为自己设置生效了 —— 那正是本包要消灭的静默失效。
    """
    calls, cached = _install_fake(monkeypatch, tmp_path)
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)
    explicit = tmp_path / "my-chrome.exe"
    explicit.write_text("stub", encoding="utf-8")

    # ① 环境变量生效，并且**根本不读**缓存（因此 binary_info 一次都没调）
    monkeypatch.setenv(BINARY_PATH_ENV, str(explicit))
    assert backend.binary_path() == str(explicit)
    assert calls == [], f"显式指定了二进制却仍去探测缓存：{calls}"

    # ② 指向不存在的文件 → ConfigError（含环境变量名，便于定位）
    missing = tmp_path / "nope.exe"
    monkeypatch.setenv(BINARY_PATH_ENV, str(missing))
    with pytest.raises(ConfigError) as info:
        backend.binary_path()
    assert BINARY_PATH_ENV in str(info.value)
    assert str(missing) in str(info.value)

    # ③ 清空环境变量后回落到缓存那份
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    assert backend.binary_path() == str(cached)


def test_binary_not_installed_raises_config_error_with_fix_command(monkeypatch, tmp_path):
    """已安装包但二进制缺失：装配期报错，且报错里**有修复命令**。"""
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    # 钉住的那份也不在，才能走到「没有二进制」这条路径
    calls, _ = _install_fake(monkeypatch, tmp_path, installed=False, pinned_exists=False)
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)

    with pytest.raises(ConfigError) as info:
        backend.binary_path()
    message = str(info.value)
    assert "cloakbrowser install" in message

    # 只读入口仍然没有被副作用入口顶替
    assert "ensure_binary" not in calls


def test_missing_package_gives_install_command(monkeypatch):
    """包根本没装（本机 ``.venv`` 的真实情况）：给出可执行的安装命令。"""
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    backend = CloakBrowserBackend(module_name="definitely_not_installed_pkg_xyz")

    with pytest.raises(ConfigError) as info:
        backend.binary_path()
    message = str(info.value)
    assert "pip install definitely_not_installed_pkg_xyz" in message
    assert "install" in message

    # default_args 走同一条加载路径，因此也是 ConfigError 而不是 ImportError
    with pytest.raises(ConfigError):
        backend.default_args()


def test_missing_expected_api_is_reported_as_config_error(monkeypatch):
    """对方 API 改名/缺失时给出「请升级」，而不是 ``AttributeError``。"""
    bare = types.ModuleType("bare_cloak_for_tests")
    monkeypatch.setitem(sys.modules, "bare_cloak_for_tests", bare)
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    backend = CloakBrowserBackend(module_name="bare_cloak_for_tests")

    with pytest.raises(ConfigError) as info:
        backend.binary_path()
    assert "binary_info" in str(info.value)

    with pytest.raises(ConfigError) as info:
        backend.default_args()
    assert "get_default_stealth_args" in str(info.value)


def test_real_cloakbrowser_is_not_required_by_import():
    """本模块 import 时**不得**拖入可选依赖：没装 cloakbrowser 也能 import 它。

    这条守的是「装了才用」的可用性：把 import 放在模块顶层会让
    整个 ``ui_ops.engine`` 在没装反爬依赖的环境里直接不可用。

    用 AST 而不是子串匹配 —— 散文里提到这个包名是合法的
    （Phase 1 吃过「子串扫描把守护规则的说明判成违规」的亏）。
    """
    source = (
        Path(__file__).resolve().parent.parent / "ui_ops" / "engine" / "backend.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source)

    top_level: list[str] = []
    for node in tree.body:  # 只看模块顶层，函数内的惰性 import 是设计要求的
        if isinstance(node, ast.Import):
            top_level.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_level.append(node.module)

    assert not any("cloakbrowser" in name for name in top_level), top_level
    # 正面证据：函数里**确实**有 importlib 的动态加载（否则上面那条可能只是「没写 import」）
    assert "importlib" in source


# ══════════════════════════════════════════════════════════════════════════════
# C10 修订（R8）：「启动前检查版本，不一致就下载对应版本」
#
# 需求方原话是「版本不匹配尝试**通过命令**下载对应版本的二进制文件」。
# **实测结论：那条路不存在** ——
#   ``cloakbrowser install``（CLI）    不接受任何参数（``usage: … [-h]``）
#   ``ensure_binary(license_key=None)`` 没有 version 参数
# 唯一能钉版本的是私有 ``download._download_and_extract(version=…)``。
# 因此下面的测试守的是**实际可用的那条路径**，并把「读」与「修」分开。
# ══════════════════════════════════════════════════════════════════════════════


def test_version_status_is_pure_read(monkeypatch, tmp_path):
    """体检**零副作用**：只比对版本，绝不下载。"""
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    calls, _ = _install_fake(monkeypatch, tmp_path)
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)

    status = backend.version_status()
    assert status.pinned == PINNED
    assert status.effective == PINNED
    assert status.pinned_installed is True
    assert status.matches is True
    assert status.drifted is False
    assert PINNED in status.describe()

    # 关键：体检不产生任何下载
    assert not [c for c in calls if c.startswith("_download_and_extract")]
    assert "ensure_binary" not in calls


def test_drifted_version_is_detected(monkeypatch, tmp_path):
    """被自动更新改写后：``effective`` 变新、``pinned`` 不变 → 判为漂移。

    这正是「我们全部实测结论的前提可能已经没了」的那一刻，
    因此必须能被**机械判定**，而不是靠人记得去看。
    """
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    _install_fake(monkeypatch, tmp_path, version="147.0.0.1", pinned=PINNED)
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)

    status = backend.version_status()
    assert status.pinned == PINNED
    assert status.effective == "147.0.0.1"
    assert status.drifted is True
    assert status.matches is False
    assert "不一致" in status.describe()

    # 纯读仍不下载；而且漂移时 binary_path() **优先回到钉住的那份**
    assert backend.binary_path() is not None
    assert PINNED in str(backend.binary_path())


def test_prepared_path_repairs_drift_by_downloading_the_pinned_version(monkeypatch, tmp_path):
    """漂移 → ``prepared_binary_path()`` 下载**对应版本**（不是最新版）并返回它的路径。"""
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    calls, pinned_binary = _install_fake(
        monkeypatch, tmp_path, version="147.0.0.1", pinned=PINNED, pinned_exists=False
    )
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)

    # 准备前：钉住的那份不在
    assert backend.version_status().pinned_installed is False

    result = backend.prepared_binary_path()
    assert result == str(pinned_binary)
    assert pinned_binary.exists()

    # 关键：下载的是**钉住的版本**，不是 effective 的那个
    downloads = [c for c in calls if c.startswith("_download_and_extract")]
    assert downloads == [f"_download_and_extract({PINNED})"], downloads
    assert "ensure_binary" not in calls


def test_prepared_path_is_a_noop_when_versions_match(monkeypatch, tmp_path):
    """版本一致时**一次下载都不发生**（否则每次跑测试都要下 536MB）。"""
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    calls, pinned_binary = _install_fake(monkeypatch, tmp_path)
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)

    assert backend.prepared_binary_path() == str(pinned_binary)
    assert not [c for c in calls if c.startswith("_download_and_extract")], calls


def test_prepared_path_download_failure_gives_manual_commands(monkeypatch, tmp_path):
    """下载失败要**说清怎么手工修**，而不是只抛一个网络异常。"""
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    _install_fake(
        monkeypatch,
        tmp_path,
        version="147.0.0.1",
        pinned=PINNED,
        pinned_exists=False,
        download_error=OSError("connection reset"),
    )
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)

    with pytest.raises(ConfigError) as info:
        backend.prepared_binary_path()
    message = str(info.value)
    assert "connection reset" in message          # 保留原始错误，不吞
    assert PINNED in message                       # 说清要的是哪一版
    assert f"{FAKE_MODULE} install" in message     # 给出可执行的手工路径
    assert BINARY_PATH_ENV in message


def test_explicit_env_skips_the_version_check_entirely(monkeypatch, tmp_path):
    """使用者已经用 ``CLOAKBROWSER_BINARY_PATH`` 自己钉住了 → 连体检都不做。

    这是「使用者的显式选择优先于我们的自动修复」：否则我们会去下载一份
    他根本不会用的二进制。
    """
    calls, _ = _install_fake(monkeypatch, tmp_path, version="147.0.0.1", pinned_exists=False)
    mine = tmp_path / "mine.exe"
    mine.write_text("stub", encoding="utf-8")
    monkeypatch.setenv(BINARY_PATH_ENV, str(mine))

    backend = CloakBrowserBackend(module_name=FAKE_MODULE)
    assert backend.prepared_binary_path() == str(mine)
    assert not [c for c in calls if c.startswith("_download_and_extract")], calls
    assert calls == [], f"显式指定后不该再探测对方的缓存：{calls}"


def test_pinned_version_is_the_platform_version_not_the_display_constant(monkeypatch, tmp_path):
    """**``CHROMIUM_VERSION`` 不能当平台版本用** —— 这是本轮修掉的一个真 bug。

    它的语义是「跨平台的最新值，仅供展示/参考」（源码注释原话），
    而同一发行版里 **macOS / linux-arm64 / x64 是三个不同的版本号**
    （实测 0.4.3 与 0.5.10 的 ``PLATFORM_CHROMIUM_VERSIONS`` 都是这样）。
    拿展示值当平台值会**两个方向同时错**：

    * 按错误的版本算缓存路径 → 在 macOS 上触发一次**该平台并不存在**的下载；
    * 把实际正常的平台版判成「漂移」→ 每次运行都报假警。

    正确的入口是不在 ``__all__`` 里的 ``config.get_chromium_version()``。
    """
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    _install_fake(
        monkeypatch,
        tmp_path,
        version=PLATFORM_ONLY,
        pinned=PLATFORM_ONLY,
        display=PINNED,  # 展示值与平台值不同，正是真实里 macOS 的情形
    )
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)

    assert backend.pinned_version() == PLATFORM_ONLY, "必须取平台版本，不能取展示值"

    status = backend.version_status()
    assert status.effective == PLATFORM_ONLY
    assert status.matches is True
    assert status.drifted is False, "展示值与平台值不同**不是**漂移，不能报假警"

    # 平台版本就是会被真正使用的那一份：路径解析也要跟着它
    assert backend.binary_path() is not None
    assert PLATFORM_ONLY in str(backend.binary_path())
    assert PINNED not in str(backend.binary_path())


def test_pinned_version_falls_back_to_the_display_constant(monkeypatch, tmp_path):
    """拿不到 ``config.get_chromium_version`` 时回落展示值，而不是报错。

    回落是**降级**不是等价：它在 macOS 上会给出错误的平台版本，
    因此只在子模块/函数缺失（版本太旧或结构又改了）时使用 ——
    那时的正确行为是「照旧能跑」而不是「因为拿不到就崩」。
    """
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    _install_fake(monkeypatch, tmp_path)
    # 把 config 子模块从 sys.modules 里摘掉，模拟「取不到」
    monkeypatch.delitem(sys.modules, f"{FAKE_MODULE}.config")
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)
    monkeypatch.setattr(backend, "_config_module", lambda: None)

    assert backend.pinned_version() == PINNED


def test_pinned_version_is_not_hardcoded():
    """钉住版本从对方读，**不写字面量**。

    硬编码会让「我们钉的是哪一版」与包装器悄悄分叉 ——
    而升级包装器本来就应该把两边一起换掉。
    """
    source = (
        Path(__file__).resolve().parent.parent / "ui_ops" / "engine" / "backend.py"
    ).read_text(encoding="utf-8")
    assert "CHROMIUM_VERSION" in source
    # 五段式版本号（146.0.7680.177.5）不得作为字面量出现在实现里
    literals = re.findall(r"\b\d+\.\d+\.\d+\.\d+\.\d+\b", source)
    assert not literals, f"backend.py 里出现了版本号字面量 {literals}；应当从 CHROMIUM_VERSION 读"


def test_protocol_declares_the_read_act_split():
    """协议里**同时**有 ``binary_path``（读）与 ``prepared_binary_path``（读+改）。

    合成一个方法的后果很具体：任何走 ``binary_path()`` 做诊断的代码
    （打印配置、写证据包、跑 ``--help``）都会顺手触发一次 536MB 下载。
    """
    assert hasattr(BrowserBackend, "binary_path")
    assert hasattr(BrowserBackend, "prepared_binary_path")

    for backend in (PlaywrightBackend(), CloakBrowserBackend(module_name=FAKE_MODULE)):
        assert callable(backend.binary_path)
        assert callable(backend.prepared_binary_path)
    # 官方后端没有「准备」这一步
    assert PlaywrightBackend().binary_path() is None
    assert PlaywrightBackend().prepared_binary_path() is None


# ── R8 反向铆钉：组合（Playwright × Chromium）必须与实测记录一致 ──────────────

#: 实测表里**独立二进制**那一对的 Chromium 版本（从记录读，不在测试里写死）
_TESTED_CHROMIUM = next(
    pair.chromium for pair in compat.TESTED_PAIRS if pair.chromium is not None
)
#: 实测表里**独立二进制**那一对用的 Playwright 版本
_TESTED_PW_FOR_INDEPENDENT = next(
    pair.playwright for pair in compat.TESTED_PAIRS if pair.chromium is not None
)


def _pin_playwright(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    """把「已安装的 Playwright 版本」固定住。

    ``pairing_note()`` 会读真实环境（本项目即 ``compat.REQUIRED_VERSION``），
    而它在**独立二进制**这一来源上**不一定是**实测过的那个版本 ——
    因此测试必须显式控制它，否则断言会随运行环境漂移。
    """
    monkeypatch.setattr(compat, "installed_version", lambda: version)


def test_pairing_note_is_silent_when_the_pair_is_in_the_record(monkeypatch, tmp_path):
    """组合与实测记录一致时不报警（用**记录里那一对**，不写死版本号）。"""
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    _pin_playwright(monkeypatch, _TESTED_PW_FOR_INDEPENDENT)
    _install_fake(
        monkeypatch, tmp_path, version=_TESTED_CHROMIUM, pinned=_TESTED_CHROMIUM
    )
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)
    assert backend.pairing_note() is None


def test_pairing_note_catches_the_binary_being_swapped(monkeypatch, tmp_path):
    """``effective`` 被改写（用上了别的 Chromium）→ 必须报出来。"""
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    _pin_playwright(monkeypatch, _TESTED_PW_FOR_INDEPENDENT)
    _install_fake(monkeypatch, tmp_path, version="147.0.0.1", pinned=_TESTED_CHROMIUM)
    note = CloakBrowserBackend(module_name=FAKE_MODULE).pairing_note()
    assert note is not None
    assert "147.0.0.1" in note


def test_pairing_note_catches_the_wrapper_being_upgraded(monkeypatch, tmp_path):
    """**包装器升级**让 ``CHROMIUM_VERSION`` 变了 → 也要报出来。

    这一条最隐蔽：若只查 ``effective``，包装器升级后 ``effective`` 往往还停在旧值，
    于是「我们钉的目标换了」这件事完全没人知道 —— 组合已经在无声中变了。
    """
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    _pin_playwright(monkeypatch, _TESTED_PW_FOR_INDEPENDENT)
    _install_fake(monkeypatch, tmp_path, version=_TESTED_CHROMIUM, pinned="148.0.0.1")
    note = CloakBrowserBackend(module_name=FAKE_MODULE).pairing_note()
    assert note is not None, "只查 effective 会漏掉包装器升级"
    assert "148.0.0.1" in note


def test_pairing_note_catches_an_untested_playwright_on_a_known_binary(monkeypatch, tmp_path):
    """二进制是**验过的那一个**、Playwright 却不是 → 仍然必须报。

    这条守的是「只比对 Chromium 一端会漏掉」的那类问题：
    二进制完全正确，但驱动版本没验过，这个组合一样不可信。
    （R8 期间真实发生过一次同型错误：常量把「1.48.0 × 146」写成已验证，
    而那时它从没跑过 —— 见 ``test_engine_compat.py`` 的同名守卫。）
    """
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    _pin_playwright(monkeypatch, "1.60.0")  # 实测表里没有这个版本
    _install_fake(
        monkeypatch, tmp_path, version=_TESTED_CHROMIUM, pinned=_TESTED_CHROMIUM
    )
    note = CloakBrowserBackend(module_name=FAKE_MODULE).pairing_note()
    assert note is not None, "只比 Chromium 会漏掉「Playwright 那一端没验过」"
    assert "1.60.0" in note
    assert _TESTED_CHROMIUM in note


def test_pairing_note_is_silent_on_the_pair_verified_in_this_repo(monkeypatch, tmp_path):
    """§13.6.6 的 B 路线补齐后，项目 ``.venv`` 那一对必须**安静通过**（缺口已关闭）。

    这一对（``REQUIRED_VERSION`` × 实测 Chromium）就是本轮重跑全部探针换来的结论，
    因此它必须同时出现在实测表里 —— 否则说明表与 ``REQUIRED_VERSION`` 分叉了。
    """
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    _pin_playwright(monkeypatch, compat.REQUIRED_VERSION)
    _install_fake(
        monkeypatch, tmp_path, version=_TESTED_CHROMIUM, pinned=_TESTED_CHROMIUM
    )
    backend = CloakBrowserBackend(module_name=FAKE_MODULE)
    assert backend.pairing_note() is None
    assert (compat.REQUIRED_VERSION, _TESTED_CHROMIUM) in {
        (pair.playwright, pair.chromium) for pair in compat.TESTED_PAIRS
    }


def test_pairing_note_never_downloads(monkeypatch, tmp_path):
    """核对组合是**纯读**：不能因为要多报一条警告就触发下载。"""
    monkeypatch.delenv(BINARY_PATH_ENV, raising=False)
    _pin_playwright(monkeypatch, _TESTED_PW_FOR_INDEPENDENT)
    calls, _ = _install_fake(
        monkeypatch, tmp_path, version="147.0.0.1", pinned_exists=False
    )
    CloakBrowserBackend(module_name=FAKE_MODULE).pairing_note()
    assert not [c for c in calls if c.startswith("_download_and_extract")], calls
    assert "ensure_binary" not in calls


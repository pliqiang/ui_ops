"""G2 · `docker` 档位的 per-worker 端点分配（`07-launch-profiles.md` §5.5 / §七 步骤 7）。

**背景**：`docker` 档位的 `IsolationPolicy` 声明 `endpoint="per_worker"`，
意图是「每个 worker 连自己的浏览器端点」：

```
gw0 → 9222 → Chrome 1
gw1 → 9223 → Chrome 2
gw2 → 9224 → Chrome 3
```

但在此之前**没有任何代码把 worker 序号映射成端口**——`-n 4` 下四个 worker
全都连 `--po-endpoint` 给的那同一个端点，即 `REMAINING_WORK.md` 里的 **G2**。
本文件守护这个映射。

**为什么映射是纯函数**：`engine/` 不得 import pytest（架构约束 1，
`test_architecture.py::test_only_engine_and_adapter_touch_playwright` 的姊妹规则）。
因此「worker 标识 → 端点」必须是**不依赖 pytest 的纯函数**，
由 pytest 层在装配期调用后把结果传进 `EngineOptions.endpoint`。

**判据只有纯逻辑**（毫秒级、零外部依赖）：映射正确性、边界、报错、幂等、接线生效。

> **容器端到端不在这里。** 曾有一条用 `wslc` 起四个容器、验证「四路各连各的」的用例，
> 已移除：它验证的是**容器环境的能力**，而不是本包的契约——把
> `endpoint_for_worker` 改坏时，下面这些纯逻辑判据会立刻变红，
> 容器用例红不红都一样；而它默认跳过，作为回归网**价值为零**，
> 留着反而会让人以为回归网依赖容器。
> 该验证属于「环境事实」，按本仓库惯例归 `probes/`（见 `probes/README.md` 的分工），
> 结论与失效条件记在 `doc/architecture/07-launch-profiles.md` §七.2。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from ui_ops.engine.endpoint import (
    DEFAULT_BASE_PORT,
    endpoint_for_worker,
    worker_index,
)
from ui_ops.errors import ConfigError

# ══════════════════════════════════════════════════════════════════════════
# 一、worker 标识 → 序号
# ══════════════════════════════════════════════════════════════════════════
def test_worker_index_parses_xdist_ids():
    """xdist 的 worker 标识是 ``gw0`` / ``gw1`` …（**从 0 开始**）。

    非并行时 `PYTEST_XDIST_WORKER` 是空串 —— 那时视为 0 号（单 worker 占第一个端口）。
    """
    assert worker_index("gw0") == 0
    assert worker_index("gw1") == 1
    assert worker_index("gw2") == 2
    assert worker_index("gw11") == 11, "两位数不能只取最后一位"
    assert worker_index("") == 0, "非并行（空串）视为 0 号"
    assert worker_index(None) == 0


def test_worker_index_rejects_unparsable_ids():
    """解析不出来时**报错而不是静默当 0**——否则四路会全连第一个端口。"""
    for bad in ("worker1", "gw", "gwX", "1", "gw-1"):
        with pytest.raises(ConfigError) as info:
            worker_index(bad)
        assert "gw" in str(info.value), f"{bad!r} 的报错应说明期望格式"


# ══════════════════════════════════════════════════════════════════════════
# 二、端点映射（文档 §5.5 的 gw0→9222 / gw1→9223 / gw2→9224）
# ══════════════════════════════════════════════════════════════════════════
def test_endpoint_matches_documented_mapping():
    """逐字对齐文档给出的三行映射（这是本功能的**规格**，不是我的发明）。"""
    base = "http://127.0.0.1:9222"
    assert endpoint_for_worker(base, "gw0") == "http://127.0.0.1:9222"
    assert endpoint_for_worker(base, "gw1") == "http://127.0.0.1:9223"
    assert endpoint_for_worker(base, "gw2") == "http://127.0.0.1:9224"


def test_endpoint_preserves_scheme_and_host():
    """只改端口，**不动** scheme / host / 路径 —— 否则会静默连到别处。"""
    assert endpoint_for_worker("http://10.0.0.5:9222", "gw3") == "http://10.0.0.5:9225"
    assert endpoint_for_worker("https://grid.internal:9222", "gw1") == "https://grid.internal:9223"
    # ws 端点也支持（ws 策略用同一套分配）
    assert (
        endpoint_for_worker("ws://127.0.0.1:9222/devtools/browser/abc", "gw1")
        == "ws://127.0.0.1:9223/devtools/browser/abc"
    )


def test_endpoint_default_base_port():
    """不带端口时用约定的基准端口，而不是报错。"""
    assert DEFAULT_BASE_PORT == 9222
    assert endpoint_for_worker("http://127.0.0.1", "gw2") == "http://127.0.0.1:9224"


def test_endpoint_is_idempotent_for_worker_zero():
    """0 号 worker 必须**原样返回**（含路径）——单 worker 场景零行为变化。"""
    base = "http://127.0.0.1:9222"
    assert endpoint_for_worker(base, "gw0") == base
    ws = "ws://127.0.0.1:9222/devtools/browser/abc"
    assert endpoint_for_worker(ws, "gw0") == ws


def test_endpoint_rejects_empty_base():
    """没有基准端点时给出可操作的报错（不是拼出一个 ``http://:9222``）。"""
    for empty in ("", None):
        with pytest.raises(ConfigError) as info:
            endpoint_for_worker(empty, "gw1")
        assert "endpoint" in str(info.value).lower()


def test_endpoint_rejects_overflowing_port():
    """端口加偏移后越界（>65535）时必须报错，不能静默回绕或连到别的服务。"""
    with pytest.raises(ConfigError) as info:
        endpoint_for_worker("http://127.0.0.1:65530", "gw10")
    assert "65535" in str(info.value) or "端口" in str(info.value)


# ══════════════════════════════════════════════════════════════════════════
# 三、纯函数性质（保证它可以安全地在装配期被多次调用）
# ══════════════════════════════════════════════════════════════════════════
def test_endpoint_is_pure_and_stable():
    """同样的输入必须给出同样的输出（装配期会重复求值，不能有隐藏状态）。"""
    base = "http://127.0.0.1:9222"
    first = endpoint_for_worker(base, "gw2")
    for _ in range(5):
        assert endpoint_for_worker(base, "gw2") == first


def test_endpoint_module_does_not_import_pytest():
    """架构约束：`engine/` 不得依赖 pytest（本函数要能在纯脚本里用）。

    在**子进程**里导入并检查 `sys.modules`，因为本测试进程早已加载了 pytest。
    """
    code = (
        "import sys;"
        f"sys.path.insert(0, r'{Path(__file__).resolve().parents[1]}');"
        "from ui_ops.engine import endpoint;"
        "endpoint.endpoint_for_worker('http://127.0.0.1:9222', 'gw1');"
        "print('PYTEST' if 'pytest' in sys.modules else 'CLEAN')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8"
    )
    assert proc.returncode == 0, proc.stderr
    assert "CLEAN" in proc.stdout, "engine/endpoint.py 不应把 pytest 拉进来"


# ══════════════════════════════════════════════════════════════════════════
# 五、接线：插件在装配期把 per_worker 档位的端点偏移掉
# ══════════════════════════════════════════════════════════════════════════
def test_plugin_allocates_endpoint_for_docker_profile():
    """`docker` 档位（`endpoint=per_worker`）经插件展开后，端点已按 worker 偏移。

    这是 G2 的**接线判据**：纯函数正确但没人调用，等于没修。
    """
    from ui_ops import pytest_plugin

    options = pytest_plugin.PluginOptions(profile="docker", endpoint="http://127.0.0.1:9222")

    assert options.engine_options(worker="gw0").endpoint == "http://127.0.0.1:9222"
    assert options.engine_options(worker="gw1").endpoint == "http://127.0.0.1:9223"
    assert options.engine_options(worker="gw3").endpoint == "http://127.0.0.1:9225"


def test_plugin_leaves_shared_endpoint_profiles_alone():
    """`attached` 档位的 `endpoint=shared` —— **不偏移**（它接的就是用户那一个浏览器）。

    这条防的是「把偏移做成无条件」：那会让 attached 去连一个不存在的端口。
    """
    from ui_ops import pytest_plugin

    options = pytest_plugin.PluginOptions(profile="attached", endpoint="http://127.0.0.1:9222")
    for worker in ("gw0", "gw1", "gw7"):
        assert options.engine_options(worker=worker).endpoint == "http://127.0.0.1:9222"


def test_plugin_without_profile_is_unchanged():
    """无档位（默认 `launch`）时端点原样透传——引入本功能**零行为变化**。"""
    from ui_ops import pytest_plugin

    options = pytest_plugin.PluginOptions(endpoint="http://127.0.0.1:9222")
    assert options.engine_options(worker="gw1").endpoint == "http://127.0.0.1:9222"


def test_plugin_endpoint_allocation_is_opt_out_by_omitting_worker():
    """不传 worker 时按 0 号处理（= 原样），保证既有调用点不受影响。"""
    from ui_ops import pytest_plugin

    options = pytest_plugin.PluginOptions(profile="docker", endpoint="http://127.0.0.1:9222")
    assert options.engine_options().endpoint == "http://127.0.0.1:9222"


# ══════════════════════════════════════════════════════════════════════════
# 六、可诊断性：连接失败时能说清「这个端口是怎么来的」
# ══════════════════════════════════════════════════════════════════════════
def test_offset_records_the_base_endpoint():
    """偏移后必须记下**基准端点**，否则失败时无从解释端口来历。

    实测动机：`docker` 档位下 `-n 4` 把 `--po-endpoint=http://127.0.0.1:9222`
    偏移成 `…:9223`，容器少起一个时原始报错只有 `ECONNREFUSED …:9223`，
    使用者会困惑「我明明配的是 9222」。
    """
    from ui_ops import pytest_plugin

    options = pytest_plugin.PluginOptions(profile="docker", endpoint="http://127.0.0.1:9222")
    resolved = options.engine_options(worker="gw1")
    assert resolved.endpoint == "http://127.0.0.1:9223"
    assert resolved.endpoint_base == "http://127.0.0.1:9222", (
        "偏移后应记下基准端点，供失败信息解释端口来历"
    )


def test_no_offset_means_no_base_recorded():
    """没发生偏移时 `endpoint_base` 保持 None——不制造无意义的「来历」。"""
    from ui_ops import pytest_plugin

    plain = pytest_plugin.PluginOptions(endpoint="http://127.0.0.1:9222")
    assert plain.engine_options(worker="gw1").endpoint_base is None

    attached = pytest_plugin.PluginOptions(profile="attached", endpoint="http://127.0.0.1:9222")
    assert attached.engine_options(worker="gw1").endpoint_base is None

    zero = pytest_plugin.PluginOptions(profile="docker", endpoint="http://127.0.0.1:9222")
    assert zero.engine_options(worker="gw0").endpoint_base is None, (
        "0 号是恒等变换，等于没偏移，不该声称有来历"
    )


def test_cdp_failure_message_explains_per_worker_offset():
    """CDP 连接失败的消息必须点明「端口是 per-worker 偏移得来的」。"""
    from ui_ops.engine.strategies import CdpConnect
    from ui_ops.engine.options import EngineOptions
    from ui_ops.errors import EngineError

    options = EngineOptions(
        strategy="cdp",
        endpoint="http://127.0.0.1:9223",
        endpoint_base="http://127.0.0.1:9222",
    )

    class BrokenPlaywright:
        class chromium:  # noqa: N801 - 模拟 playwright 的属性形状
            @staticmethod
            def connect_over_cdp(endpoint, **kwargs):
                raise RuntimeError("connect ECONNREFUSED 127.0.0.1:9223")

    with pytest.raises(EngineError) as info:
        CdpConnect().open(BrokenPlaywright(), options, stack=None, owner="scope#1")

    message = str(info.value)
    assert "9223" in message, "应保留实际连接的端点"
    assert "9222" in message, "应说明基准端点"
    assert "per-worker" in message, "应点明这是 per-worker 偏移"


def test_ws_failure_message_explains_per_worker_offset():
    """WebSocket 策略同样要说清来历（它与 CDP 共用分配器）。"""
    from ui_ops.engine.strategies import WsConnect
    from ui_ops.engine.options import EngineOptions
    from ui_ops.errors import EngineError

    options = EngineOptions(
        strategy="ws",
        endpoint="ws://127.0.0.1:9223/devtools/browser/x",
        endpoint_base="ws://127.0.0.1:9222/devtools/browser/x",
    )

    class BrokenPlaywright:
        class chromium:
            @staticmethod
            def connect(endpoint, **kwargs):
                raise RuntimeError("boom")

    with pytest.raises(EngineError) as info:
        WsConnect().open(BrokenPlaywright(), options, stack=None, owner="scope#1")

    assert "per-worker" in str(info.value)


def test_failure_message_without_base_stays_clean():
    """没偏移过的端点失败时**不加**那段解释——不制造噪音。"""
    from ui_ops.engine.strategies import CdpConnect
    from ui_ops.engine.options import EngineOptions
    from ui_ops.errors import EngineError

    options = EngineOptions(strategy="cdp", endpoint="http://127.0.0.1:9222")

    class BrokenPlaywright:
        class chromium:
            @staticmethod
            def connect_over_cdp(endpoint, **kwargs):
                raise RuntimeError("boom")

    with pytest.raises(EngineError) as info:
        CdpConnect().open(BrokenPlaywright(), options, stack=None, owner="scope#1")

    assert "per-worker" not in str(info.value)

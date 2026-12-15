"""补充探针：humanize 的真实性能代价 + 与 we 引擎所有权模型的交互。"""
import statistics
import time
from pathlib import Path

import cloakbrowser

URL = Path(__file__).with_name("_probe_humanize.html").resolve().as_uri()
N = 8


def bench(humanize):
    b = cloakbrowser.launch(headless=True, humanize=humanize)
    pg = b.new_page()
    pg.goto(URL)
    loc = pg.locator("#f")
    loc.click(timeout=30000)  # warm-up，排除首次初始化
    samples = []
    for _ in range(N):
        t0 = time.perf_counter()
        loc.click(timeout=30000)
        samples.append((time.perf_counter() - t0) * 1000)
    b.close()
    return samples


print(f"单次 locator.click 往返耗时（{N} 次，已 warm-up，headless）")
for flag in (False, True):
    s = bench(flag)
    print(f"  humanize={flag!s:<5} 中位数 {statistics.median(s):8.1f} ms   "
          f"最小 {min(s):8.1f}   最大 {max(s):8.1f}")

# 一个典型用例的交互数放大
print()
print("放大到用例级：假设一个用例 20 次交互、100 个用例，单 worker 纯点击开销")

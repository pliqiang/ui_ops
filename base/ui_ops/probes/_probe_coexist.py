"""决定性探针：cloakbrowser.launch() 能否与「我们自己拥有的 Playwright 驱动」共存？

这是「CloakBrowser 能不能做成我们 engine 的一个 backend」的判决性问题。

我们的 engine（base/ui_ops/ui_ops/engine/engine.py:303）自己做：
    Driver(sync_playwright().start())        ← 我们自己拥有驱动
    playwright.chromium.launch(...)          ← 我们的 strategy 自己 launch

而 cloakbrowser.launch()（browser.py:203）内部又自己做一次
    sync_playwright().start()                ← 第二个驱动，且不是我们拥有的

用法：python _probe_coexist.py <scenario>
"""
import sys

SCENARIOS = (
    "1_own_first",        # 我们的驱动先起，再 cloakbrowser.launch()
    "2_cloak_first",      # cloakbrowser.launch() 先起，再我们自己的驱动
    "3_relaunch",         # launch -> close -> 再 launch
    "4_two_live",         # launch -> (不关) -> 再 launch
    "5_our_launch_after", # cloakbrowser.launch() 后，用我们自己的驱动 launch
)


def scenario(name):
    import cloakbrowser

    if name == "1_own_first":
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        print("  我们自己的驱动已启动")
        try:
            b = cloakbrowser.launch(headless=True)
            print(f"  [OK] cloakbrowser.launch 成功: {b}")
            b.close()
        except Exception as e:
            print(f"  [FAIL] {type(e).__name__}: {str(e)[:200]}")
        try:
            pw.stop()
            print("  我们自己的驱动 pw.stop() 成功")
        except Exception as e:
            print(f"  pw.stop() 失败: {type(e).__name__}: {str(e)[:150]}")

    elif name == "2_cloak_first":
        b = cloakbrowser.launch(headless=True)
        print("  cloakbrowser.launch 成功")
        from playwright.sync_api import sync_playwright
        try:
            pw = sync_playwright().start()
            print("  [OK] 我们的驱动后启动成功")
            pw.stop()
        except Exception as e:
            print(f"  [FAIL] 我们的驱动启动失败: {type(e).__name__}: {str(e)[:200]}")
        b.close()

    elif name == "3_relaunch":
        b = cloakbrowser.launch(headless=True)
        print("  第 1 次 launch 成功")
        b.close()
        print("  已 close")
        try:
            b2 = cloakbrowser.launch(headless=True)
            print("  [OK] 第 2 次 launch 成功（串行可复用）")
            b2.close()
        except Exception as e:
            print(f"  [FAIL] 第 2 次 launch 失败: {type(e).__name__}: {str(e)[:200]}")

    elif name == "4_two_live":
        b = cloakbrowser.launch(headless=True)
        print("  第 1 个 browser 存活")
        try:
            b2 = cloakbrowser.launch(headless=True)
            print("  [OK] 第 2 个并发 launch 成功")
            b2.close()
        except Exception as e:
            print(f"  [FAIL] 并发 launch 失败: {type(e).__name__}: {str(e)[:200]}")
        b.close()

    elif name == "5_our_launch_after":
        b = cloakbrowser.launch(headless=True)
        print("  cloakbrowser.launch 成功")
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        try:
            browser = pw.chromium.launch(headless=True)
            print("  [OK] 用我们自己的驱动 launch chromium 成功")
            browser.close()
        except Exception as e:
            print(f"  [FAIL] 我们自己 launch 失败: {type(e).__name__}: {str(e)[:200]}")
        pw.stop()
        b.close()


if __name__ == "__main__":
    name = sys.argv[1]
    print("=" * 74)
    print(f"场景 {name}")
    print("=" * 74)
    try:
        scenario(name)
    except Exception as e:
        print(f"  [FAIL] 场景整体失败: {type(e).__name__}: {str(e)[:250]}")

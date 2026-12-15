"""生命周期探针：二进制路线真的不引入新的生命周期语义吗？

要回答三个具体问题：
  1. 我们的驱动 + 它的二进制：browser.close() 之后，那个 chrome 进程真的死了吗？
  2. 关掉 browser 之后，驱动还能再起一个吗？（per-worker 复用的前提）
  3. pw.stop() 是否幂等？（封装路线会把 pw.stop() 塞进 browser.close，
     导致我们的资源栈在 Driver 层再 stop 一次 —— 这是「双重 stop」）

只用我们自己的驱动，不调 cloakbrowser.launch()。
"""
import time

from playwright.sync_api import sync_playwright

IGNORE = ["--enable-automation", "--enable-unsafe-swiftshader"]


def cloak_args():
    import cloakbrowser
    return cloakbrowser.get_default_stealth_args()


def cloak_path():
    import cloakbrowser
    return cloakbrowser.binary_info()["binary_path"]


def chrome_procs():
    """当前活着的、路径含 cloakbrowser 的进程数（psutil 不可用则返回 None）。"""
    try:
        import psutil
    except ImportError:
        return None
    me = __import__("os").getpid()
    found = []
    for p in psutil.process_iter(["pid", "name", "exe"]):
        try:
            if p.info["pid"] == me:
                continue
            exe = (p.info.get("exe") or "").lower()
            if "cloakbrowser" in exe and "chrome" in exe:
                found.append(p.info["pid"])
        except Exception:
            pass
    return found


def main():
    import cloakbrowser
    path = cloak_path()
    args = cloak_args()
    print(f"cloakbrowser {cloakbrowser.__version__}")
    print(f"二进制 {path}")
    psutil_ok = chrome_procs() is not None
    print(f"psutil 可用: {psutil_ok}")
    print()

    pw = sync_playwright().start()
    print("  我们的驱动已启动")

    # --- 问题 1：browser.close() 后 chrome 进程死了吗 ---
    b = pw.chromium.launch(executable_path=path, headless=True,
                           args=args, ignore_default_args=IGNORE)
    pg = b.new_page()
    pg.goto("about:blank")
    before = chrome_procs()
    print(f"  [1] launch 后存活 chrome 进程: {before if psutil_ok else '(无 psutil)'}")
    b.close()
    time.sleep(1.5)
    after = chrome_procs()
    print(f"  [1] browser.close() 后存活: {after if psutil_ok else '(无 psutil)'}")
    print(f"  [1] browser.is_connected() = {b.is_connected()}")
    if psutil_ok:
        print(f"  [1] => 进程{'已回收 ✅' if not after else '仍在 ❌'}")

    # --- 问题 2：驱动还能再起一个吗 ---
    try:
        b2 = pw.chromium.launch(executable_path=path, headless=True,
                                args=args, ignore_default_args=IGNORE)
        pg2 = b2.new_page()
        pg2.goto("about:blank")
        print(f"  [2] 同一驱动再起一个: OK, is_connected={b2.is_connected()}  ✅")
        b2.close()
    except Exception as e:
        print(f"  [2] 同一驱动再起一个: FAIL {type(e).__name__}: {str(e)[:120]}  ❌")

    # --- 问题 2b：驱动上同时活着两个（多 worker 场景） ---
    try:
        b3 = pw.chromium.launch(executable_path=path, headless=True,
                                args=args, ignore_default_args=IGNORE)
        b4 = pw.chromium.launch(executable_path=path, headless=True,
                                args=args, ignore_default_args=IGNORE)
        print(f"  [2b] 驱动上并发 2 个: {b3.is_connected()}, {b4.is_connected()}  ✅")
        b3.close()
        b4.close()
    except Exception as e:
        print(f"  [2b] 并发 2 个: FAIL {type(e).__name__}: {str(e)[:120]}  ❌")

    # --- 问题 3：pw.stop() 幂等吗 ---
    pw.stop()
    print("  [3] 第一次 pw.stop(): OK")
    try:
        pw.stop()
        print("  [3] 第二次 pw.stop(): 未报错 => 幂等 ✅")
    except Exception as e:
        print(f"  [3] 第二次 pw.stop(): 抛 {type(e).__module__}.{type(e).__name__}"
              f" => 不幂等 ❌  （封装路线会让资源栈撞上这个）")
        print(f"      消息: {str(e)[:150]}")

    time.sleep(1.0)
    leftover = chrome_procs()
    print()
    print(f"  收尾后残留 chrome 进程: {leftover if psutil_ok else '(无 psutil)'}")


if __name__ == "__main__":
    main()

"""启动/关闭生命周期探针（对照）：换 executable_path 会不会改变 Playwright 的启动关闭语义？

回答三件事：
  1. Playwright 拉起的 chrome 进程，**父进程是谁**？（= 谁拥有它、谁会杀它）
  2. 换二进制（自带 chromium → cloak 二进制）后，`browser.close()` 的回收行为一样吗？
  3. 启动参数三件套（executable_path / args / ignore_default_args）里，
     哪些会进入 Playwright 的生命周期机制？—— 答案应当是「都不进入」。

对照两组，同一驱动：
  A. Playwright 自带 chromium
  B. CloakBrowser 二进制
"""
import time

import psutil
from playwright.sync_api import sync_playwright

IGNORE = ["--enable-automation", "--enable-unsafe-swiftshader"]


def chrome_pids():
    """当前存活的 chromium 系浏览器进程（排除本进程）。"""
    import os
    me = os.getpid()
    out = {}
    for p in psutil.process_iter(["pid", "name", "exe"]):
        try:
            if p.info["pid"] == me:
                continue
            name = (p.info.get("name") or "").lower()
            if name in ("chrome.exe", "chromium.exe", "headless_shell.exe"):
                out[p.info["pid"]] = (p.info.get("exe") or "")
        except Exception:
            pass
    return out


def describe_new(before):
    """列出新出现的浏览器进程，以及它们的父进程名（关键证据）。"""
    after = chrome_pids()
    new = {pid: exe for pid, exe in after.items() if pid not in before}
    rows = []
    for pid, exe in sorted(new.items()):
        try:
            proc = psutil.Process(pid)
            ppid = proc.ppid()
            try:
                pname = psutil.Process(ppid).name()
            except Exception:
                pname = "?"
        except Exception:
            ppid, pname = "?", "?"
        rows.append((pid, ppid, pname, exe))
    return rows


def case(label, launch_kwargs):
    print("=" * 78)
    print(f"{label}")
    print("=" * 78)
    before = chrome_pids()

    b = None
    try:
        b = pw.chromium.launch(headless=True, **launch_kwargs)
    except Exception as e:
        print(f"  launch FAIL: {type(e).__name__}: {str(e)[:120]}")
        return

    rows = describe_new(before)
    print(f"  launch 后新增浏览器进程: {len(rows)} 个")
    parents = {}
    for pid, ppid, pname, exe in rows:
        parents.setdefault((ppid, pname), 0)
        parents[(ppid, pname)] += 1
        mark = "cloakbrowser" if "cloakbrowser" in exe.lower() else (
            "ms-playwright" if "playwright" in exe.lower() or "ms-playwright" in exe.lower()
            else "?")
        print(f"    pid={pid:<8} ppid={ppid:<8} 父进程={pname:<14} [{mark}]")

    # 关键：父进程是谁
    for (ppid, pname), n in parents.items():
        print(f"  ⇒ 父进程 {pname}(pid={ppid}) 持有 {n} 个子进程  "
              f"{'← Playwright 驱动 ✅' if 'node' in pname.lower() else ''}")

    # 关闭行为
    b.close()
    time.sleep(1.5)
    after = chrome_pids()
    leftover = {pid: exe for pid, exe in after.items() if pid not in before}
    print(f"  browser.close() → is_connected={b.is_connected()}")
    print(f"  browser.close() → 残留 {len(leftover)} 个  "
          f"{'✅ 全回收' if not leftover else '❌ ' + str(list(leftover))}")

    # 串行复用
    try:
        b2 = pw.chromium.launch(headless=True, **launch_kwargs)
        ok = b2.is_connected()
        b2.close()
        print(f"  同一驱动串行再起: {'✅' if ok else '❌'}")
    except Exception as e:
        print(f"  同一驱动串行再起: ❌ {type(e).__name__}: {str(e)[:100]}")
    print()


if __name__ == "__main__":
    import cloakbrowser
    path = cloakbrowser.binary_info()["binary_path"]
    args = cloakbrowser.get_default_stealth_args()
    print(f"cloakbrowser {cloakbrowser.__version__}")
    print(f"二进制 {path}")
    print()

    pw = sync_playwright().start()

    case("A. Playwright 自带 chromium（基线：不换二进制）", {})
    case("B. CloakBrowser 二进制（换 executable_path + args + ignore_default_args）",
         dict(executable_path=path, args=args, ignore_default_args=IGNORE))

    pw.stop()
    time.sleep(1.0)
    print(f"pw.stop() 后残留浏览器进程: {len(chrome_pids())}")

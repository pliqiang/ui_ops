"""核实：pw.stop() 之后那 30 个浏览器进程是「我们泄漏的」还是「用户自己的 Chrome」。

判据：按 exe 路径分组。我们的两组只可能来自 ms-playwright 或 cloakbrowser；
用户自己的 Chrome 来自 Program Files / LocalAppData。
"""
import time
from collections import Counter

import psutil
from playwright.sync_api import sync_playwright

IGNORE = ["--enable-automation", "--enable-unsafe-swiftshader"]


def bucket(exe: str) -> str:
    e = exe.lower()
    if "cloakbrowser" in e:
        return "我们的 cloakbrowser"
    if "ms-playwright" in e:
        return "我们的 ms-playwright"
    if "program files" in e or "localappdata" in e:
        return "用户自己的 Chrome"
    return f"其他({exe})"


def survey():
    import os
    me = os.getpid()
    c = Counter()
    for p in psutil.process_iter(["pid", "name", "exe"]):
        try:
            if p.info["pid"] == me:
                continue
            if (p.info.get("name") or "").lower() not in (
                    "chrome.exe", "chromium.exe", "headless_shell.exe"):
                continue
            c[bucket(p.info.get("exe") or "")] += 1
        except Exception:
            pass
    return c


def dump(label, c):
    print(f"  {label}:")
    for k, v in sorted(c.items()):
        print(f"    {v:>4} 个  {k}")


print("=" * 78)
print("基线（还没启动任何东西）")
print("=" * 78)
base = survey()
dump("系统现有浏览器进程", base)

import cloakbrowser
path = cloakbrowser.binary_info()["binary_path"]

pw = sync_playwright().start()
b = pw.chromium.launch(executable_path=path, headless=True,
                       args=cloakbrowser.get_default_stealth_args(),
                       ignore_default_args=IGNORE)
b.new_page().goto("about:blank")
print()
print("=" * 78)
print("启动 cloakbrowser 后")
print("=" * 78)
during = survey()
dump("系统现有浏览器进程", during)

b.close()
pw.stop()
time.sleep(2.0)

print()
print("=" * 78)
print("browser.close() + pw.stop() 之后")
print("=" * 78)
after = survey()
dump("系统现有浏览器进程", after)

print()
print("=" * 78)
print("判定（只看「我们那两个桶」的增减）")
print("=" * 78)
ours = ("我们的 cloakbrowser", "我们的 ms-playwright")
for k in ours:
    print(f"  {k}: 基线 {base.get(k,0)} → 启动后 {during.get(k,0)} → 收尾后 {after.get(k,0)}"
          f"   {'✅ 已回收' if after.get(k,0) <= base.get(k,0) else '❌ 有泄漏'}")
print(f"  用户自己的 Chrome: 基线 {base.get('用户自己的 Chrome',0)} → "
      f"启动后 {during.get('用户自己的 Chrome',0)} → 收尾后 {after.get('用户自己的 Chrome',0)}"
      f"   （不受我们影响）")

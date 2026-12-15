"""文档契约测试：让「文档与事实不一致」在发生的那一刻变红。

**为什么需要这一组**：本套文档已经漂移过多次，而且**每次都是人工核对才发现的**——

* `02-target-architecture.md` 的模块清单漏登记 6 个模块 / 2182 行（见 `REMAINING_WORK.md` §6.2）；
* `doc/tasks/README.md` 的阶段状态表七行全写「待开始」，而 Phase 0–5 早已完成（同文件 §6.3）；
* `phase-0` / `phase-1` 两张任务表共 19 行状态全错、三个产出物落点与文档不符；
* `doc/tasks/README.md` 与 `REMAINING_WORK.md` 的包规模/用例数**互不相同**，且都过期；
* `REMAINING_WORK.md` 引用了一个**并不存在**的「`08` 篇」；
* `07-launch-profiles.md` 里的「我们钉住的版本」在升级到 1.62.0 后仍是 1.48.0。

**人工校一轮的结论是：这类问题会再来一次。** 因此这里把四条最容易漂移、且**可机械判定**的事实
固化成测试。判据都取「唯一权威源」，不靠散文匹配：

============  ==========================================  ==========================
检查           权威源                                       守护什么
============  ==========================================  ==========================
模块清单       `ui_ops/` 下的实际 `.py` 文件                新增模块必须登记进 02 篇
文档引用       `doc/architecture/` 下的实际文件             不许引用不存在的「NN 篇」
阶段状态       `doc/tasks/*.md` 各阶段任务表的实际状态列     已完成阶段不许留「待开始」
版本钉定       `pyproject.toml` 的 `playwright==X.Y.Z`      文档里声明的钉定版本必须一致
============  ==========================================  ==========================

**关于「版本钉定」的约定**：文档里凡写成 **`playwright==A.B.C`（三位版本）** 的地方，
一律视为「**当前钉定**」的声明，必须等于 `pyproject.toml`。
叙述**历史**时请写成两位（`playwright==1.48`）或不带 `==`——这样历史记录与当前事实不会互相干扰。

**关于豁免**：`__init__.py` 按约定不进模块清单（它没有独立职责）。
拿不到文档目录时整组 `skip`——宁可少报一条，也不要因为仓库布局不同就制造假问题
（与 `ui/view.py` 的「只报真问题」同一判据）。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_DIR = TESTS_DIR.parent / "ui_ops"
REPO_ROOT = TESTS_DIR.parents[2]

ARCH_DOCS = REPO_ROOT / "doc" / "architecture"
TASK_DOCS = REPO_ROOT / "doc" / "tasks"
TASKS_README = TASK_DOCS / "README.md"
PYPROJECT = REPO_ROOT / "pyproject.toml"
MODULE_LIST_DOC = ARCH_DOCS / "02-target-architecture.md"

#: 模块清单里不要求的文件（没有独立职责，且每个包都有）
MODULE_LIST_EXEMPT = {"__init__.py"}

#: 文档扫描范围：这三处是「事实性声明」的所在
DOC_SCAN_ROOTS = [ARCH_DOCS, TASK_DOCS, REPO_ROOT / "base" / "ui_ops", REPO_ROOT]

_pytestmark = pytest.mark.skipif(
    not ARCH_DOCS.is_dir() or not PYPROJECT.is_file(),
    reason="仓库文档布局不完整（doc/architecture 或 pyproject.toml 缺失），跳过文档契约检查",
)


def _doc_files() -> list[Path]:
    """参与检查的文档（去重、排序，失败信息稳定）。"""
    files: set[Path] = set()
    for root in DOC_SCAN_ROOTS:
        if root == REPO_ROOT:
            files.update(REPO_ROOT.glob("*.md"))
        elif root.is_dir():
            files.update(root.rglob("*.md"))
    return sorted(files)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _rel(path: Path) -> str:
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:  # pragma: no cover - 扫描范围内都是仓库内文件
        return str(path)


# ══════════════════════════════════════════════════════════════════════════
# 1. 模块清单必须覆盖每一个模块文件
# ══════════════════════════════════════════════════════════════════════════
def test_module_list_covers_every_module_file():
    """`02` 篇第四节（权威模块清单）必须提到 `ui_ops/` 下每一个 `.py`。

    新增一个模块而忘记登记时，这条测试**在那一刻**失败，而不是等几轮之后被人偶然发现。
    失败信息直接列出缺哪些文件名，照着补一行即可。
    """
    actual = {
        path.name
        for path in PACKAGE_DIR.rglob("*.py")
        if "__pycache__" not in path.parts
    }
    assert actual, f"没有扫到任何模块文件，PACKAGE_DIR 是否写错了：{PACKAGE_DIR}"

    section = _read(MODULE_LIST_DOC).split("## 四、模块清单", 1)
    assert len(section) == 2, f"{_rel(MODULE_LIST_DOC)} 里找不到「## 四、模块清单」小节"
    listing = section[1].split("\n---", 1)[0]

    # 允许带路径前缀的写法（清单里 `adapters/allure.py` 指的是 evidence/adapters/allure.py）
    mentioned = {
        Path(name).name
        for name in re.findall(r"`((?:[\w.-]+/)*[A-Za-z_][A-Za-z0-9_]*\.py)`", listing)
    }
    expected = actual - MODULE_LIST_EXEMPT
    missing = sorted(expected - mentioned)

    assert not missing, (
        "以下模块没有登记进「02-target-architecture.md」第四节的模块清单：\n  "
        + "\n  ".join(missing)
        + "\n请在该节补一行（含职责），或确认它确实不该存在。"
    )


# ══════════════════════════════════════════════════════════════════════════
# 2. 文档之间的引用必须指向真实存在的篇目
# ══════════════════════════════════════════════════════════════════════════
def test_doc_references_point_to_existing_files():
    """`doc/architecture/` 里对「NN-xxx.md」的**链接**与对「NN 篇」的**指代**都必须真实存在。

    这条守卫的是一次真实事故：`REMAINING_WORK.md` 引用了「`08` 篇」，
    而 `doc/architecture/` 下只到 `07`——读者按图索骥会一无所获。
    """
    existing = {path.name for path in ARCH_DOCS.glob("*.md")}
    assert existing, f"{_rel(ARCH_DOCS)} 下没有任何 md"

    link_pattern = re.compile(r"\]\((\d{2}-[A-Za-z0-9_.-]+\.md)\)")
    ref_pattern = re.compile(r"`(\d{2})\s*篇`|(?<![\w`])(\d{2})\s*篇")

    problems: list[str] = []
    for doc in _doc_files():
        for lineno, line in enumerate(_read(doc).splitlines(), 1):
            for target in link_pattern.findall(line):
                if target not in existing:
                    problems.append(f"{_rel(doc)}:{lineno} 链接到不存在的 {target}")
            for backticked, bare in ref_pattern.findall(line):
                number = backticked or bare
                if not any(name.startswith(f"{number}-") for name in existing):
                    problems.append(
                        f"{_rel(doc)}:{lineno} 引用了不存在的「{number} 篇」"
                    )

    assert not problems, "文档引用了不存在的篇目：\n  " + "\n  ".join(problems)


# ══════════════════════════════════════════════════════════════════════════
# 3. 阶段总览的状态必须与各阶段任务表的实际状态一致
# ══════════════════════════════════════════════════════════════════════════
def _phase_overview() -> dict[str, str]:
    """从 `doc/tasks/README.md` 的阶段总览表里取出「阶段文件 → 状态文本」。"""
    overview: dict[str, str] = {}
    for line in _read(TASKS_README).splitlines():
        match = re.match(r"\|\s*\[Phase \d+\]\(([\w.-]+\.md)\)\s*\|(.*)\|\s*$", line)
        if not match:
            continue
        cells = [cell.strip() for cell in match.group(2).split("|")]
        overview[match.group(1)] = cells[-1] if cells else ""
    return overview


def test_completed_phases_have_no_pending_tasks():
    """总览里标「已完成」的阶段，其任务表里**不得**还有「待开始」的行。

    这正是真实发生过的矛盾：Phase 0 与 Phase 1 早已完成，而两张任务表 19 行全写「待开始」。
    反向不检查（「暂缓」的阶段当然可以有待开始），因为那是合法的中间态。
    """
    overview = _phase_overview()
    assert overview, f"没能从 {_rel(TASKS_README)} 解析出阶段总览表"

    problems: list[str] = []
    for filename, status in sorted(overview.items()):
        if "已完成" not in status:
            continue
        task_file = TASK_DOCS / filename
        assert task_file.is_file(), f"总览表引用了不存在的任务文件 {filename}"
        pending = [
            lineno
            for lineno, line in enumerate(_read(task_file).splitlines(), 1)
            if re.search(r"\|\s*待开始\s*\|", line)
        ]
        if pending:
            problems.append(
                f"{filename} 在总览里是「已完成」，但任务表第 {pending} 行仍写着「待开始」"
            )

    assert not problems, "阶段状态自相矛盾：\n  " + "\n  ".join(problems)


# ══════════════════════════════════════════════════════════════════════════
# 4. 文档里声明的「当前钉定」版本必须等于 pyproject
# ══════════════════════════════════════════════════════════════════════════
def _pinned_playwright() -> str:
    match = re.search(r'"playwright==(\d+\.\d+\.\d+)"', _read(PYPROJECT))
    assert match, f"{_rel(PYPROJECT)} 里找不到 playwright==X.Y.Z 的钉定"
    return match.group(1)


def test_docs_declare_the_pinned_playwright_version():
    """文档里任何 `playwright==A.B.C`（三位）都必须等于 `pyproject.toml` 的钉定。

    约定见模块 docstring：三位版本 = 当前钉定的声明；叙述历史请用两位或不带 `==`。
    这条守卫的是一次真实事故：升级到 1.62.0 之后，`07` 篇里「我们钉住的」「`pip install`
    命令」「已经写在 pyproject 里」三处仍是 1.48.0。
    """
    pinned = _pinned_playwright()
    pattern = re.compile(r"playwright==(\d+\.\d+\.\d+)")

    stale: list[str] = []
    for doc in _doc_files():
        for lineno, line in enumerate(_read(doc).splitlines(), 1):
            for version in pattern.findall(line):
                if version != pinned:
                    stale.append(
                        f"{_rel(doc)}:{lineno} 写着 playwright=={version}，"
                        f"而 pyproject.toml 钉的是 {pinned}"
                    )

    assert not stale, (
        "文档声明的钉定版本与 pyproject.toml 不一致：\n  "
        + "\n  ".join(stale)
        + "\n（若这处是在叙述历史，请把版本写成两位 `playwright==X.Y` 或不带 `==`。）"
    )

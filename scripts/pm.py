#!/usr/bin/env python3
"""project-manager 的状态机与门禁校验：只做确定性的事。

做：记账、验物、卡门、恢复现场。
不做：判断产物好坏、决定该做什么。判断归评审体，决策归人。

用法见 `python scripts/pm.py --help`。退出码见 references/protocol.md。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys

SCHEMA = "pm/1"
STATE_DIR = ".pm"

# 一个人工闸口 = 一个「机器不能替人签的字」。
GATES = {
    "G1": "对外承诺与报价（技术标、报价单、承诺清单对外发出前）",
    "G2": "范围基线（in-scope / out-of-scope / 验收口径）",
    "G3": "变更批准（范围、工期、金额发生变化）",
    "G4": "不可逆操作（生产发布、删数据、对外发送）",
    "G5": "验收签字与责任归属",
    "G6": "合同与回款动作",
}

# 阶段表 = 这条流程的唯一权威定义。脚本与文档必须一致。
STAGES = [
    {
        "id": "S0",
        "name": "接单与信息收集",
        "requires": ["01-intake/intake-brief.md"],
        "contains": [
            {"path": "01-intake/intake-brief.md", "any": ["甲方", "客户"], "label": "写明了甲方是谁"},
            {"path": "01-intake/intake-brief.md", "any": ["目标", "要解决"], "label": "写明了项目目标"},
            {"path": "01-intake/intake-brief.md", "any": ["工期", "截止", "交付时间"], "label": "写明了时间约束"},
            {"path": "01-intake/intake-brief.md", "any": ["决策人", "拍板", "负责人"], "label": "指明了决策人"},
        ],
        "human": None,
        "next": "把甲方、目标、预算、工期、决策人、资料源写进 01-intake/intake-brief.md",
    },
    {
        "id": "S1",
        "name": "投标与方案",
        "requires": ["02-bid/tech-proposal.md", "02-bid/commitments.md"],
        # 不走投标可以跳过，但承诺清单的等价物不能省：后面所有对照都以它为基准。
        "skip_requires": ["02-bid/commitments.md"],
        "contains": [
            {"path": "02-bid/commitments.md", "any": ["指标"], "label": "承诺清单可量化（写明了指标）"},
        ],
        "human": "G1",
        "next": "按招标要求出技术标与承诺清单，对外前必须过人",
    },
    {
        "id": "S2",
        "name": "立项与章程",
        "requires": ["03-charter/project-charter.md"],
        "contains": [
            {"path": "03-charter/project-charter.md", "any": ["范围外", "不包含", "out-of-scope", "不做"], "label": "out-of-scope 非空"},
            {"path": "03-charter/project-charter.md", "any": ["验收口径", "验收标准", "怎么算验收"], "label": "验收口径已前置"},
            {"path": "03-charter/project-charter.md", "any": ["干系人", "决策链"], "label": "干系人与决策链"},
        ],
        "human": "G2",
        "next": "把承诺清单搬进章程，写清范围进出与验收口径，请人确认基线",
    },
    {
        "id": "S3",
        "name": "需求澄清",
        "requires": ["04-requirements/requirements.md"],
        "contains": [
            {"path": "04-requirements/requirements.md", "any": ["验收判据", "验收标准", "EARS"], "label": "每条需求带验收判据"},
            {"path": "04-requirements/requirements.md", "any": ["未决", "待确认", "开放问题"], "label": "未决问题单独列出"},
        ],
        "human": None,
        "next": "把章程目标细化为可验收的需求，未决问题单列并指定谁答",
    },
    {
        "id": "S4",
        "name": "拆解与分派",
        "requires": ["05-plan/wbs.md", "05-plan/task-tracker.csv", "05-plan/env-checklist.md"],
        # 台账是给机器看的：列齐、行齐、必填列不空，才算「有人负责、有人跟踪」。
        "csv": [{
            "path": "05-plan/task-tracker.csv",
            "columns": ["任务ID", "负责人", "截止", "完成标准", "状态"],
            "nonempty": ["任务ID", "负责人", "截止", "完成标准", "状态"],
            "min_rows": 1,
        }],
        "ledger": True,
        "contains": [
            {"path": "05-plan/env-checklist.md", "any": ["服务器", "云资源", "主机"], "label": "环境清单含服务器/云资源"},
            {"path": "05-plan/env-checklist.md", "any": ["网络", "白名单", "端口"], "label": "含网络与白名单"},
            {"path": "05-plan/env-checklist.md", "any": ["域名", "证书", "备案"], "label": "含域名与证书"},
            {"path": "05-plan/env-checklist.md", "any": ["中间件", "缓存", "消息队列"], "label": "含中间件"},
            {"path": "05-plan/env-checklist.md", "any": ["数据库"], "label": "含数据库"},
            {"path": "05-plan/env-checklist.md", "any": ["账号", "权限"], "label": "含账号权限"},
            {"path": "05-plan/env-checklist.md", "any": ["联调", "数据"], "label": "含客户数据与联调窗口"},
        ],
        "human": None,
        "next": "把需求拆成任务卡并建台账（每行有负责人/截止/完成标准），同时把环境与客户侧依赖合成一份清单",
    },
    {
        "id": "S5",
        "name": "开发与测试",
        "requires": ["06-build/test-report.md", "06-build/release-record.md"],
        "contains": [
            {"path": "06-build/test-report.md", "any": ["通过", "失败", "结论"], "label": "测试报告有明确结论"},
            # 结论必须能指到结果，否则只是四个字
            {"path": "06-build/test-report.md", "any": ["用例", "通过率", "证据", "实测", "报告路径"],
             "label": "结论可追溯到具体结果"},
            {"path": "06-build/release-record.md",
             "all": ["版本", "环境", "执行人", "回滚"],
             "label": "发布记录含版本/环境/执行人/回滚"},
            {"path": "06-build/release-record.md", "any": ["冒烟", "健康检查", "验证"],
             "label": "发布后有冒烟验证证据"},
            {"path": "06-build/release-record.md", "any": ["未完成", "异常", "遗留"],
             "label": "未完成项/异常已列（没有就写「无」）"},
        ],
        "tasks_closed": True,
        "human": None,
        "next": "按需求实现并测试，逐条留实测证据；发布走 ssh-ops 并生成发布记录",
    },
    {
        "id": "S6",
        "name": "交付文档",
        "requires": ["07-docs/doc-index.md", "07-docs/gap-list.md"],
        "contains": [
            {"path": "07-docs/doc-index.md", "any": ["读者", "验收人", "责任人"], "label": "每份文档有读者与验收人"},
            {"path": "07-docs/doc-index.md", "any": ["部署手册", "操作手册"], "label": "含部署/操作手册"},
        ],
        "tasks_closed": True, "human": None,
        "next": "按合同与技术标承诺倒推文档清单，逐份定读者与验收人，出缺口清单",
    },
    {
        "id": "S7",
        "name": "验收",
        "requires": ["08-acceptance/acceptance-matrix.md", "08-acceptance/acceptance-report-signed.md"],
        "contains": [
            {"path": "08-acceptance/acceptance-matrix.md", "any": ["证据", "实测"], "label": "对照表逐条有证据"},
            {"path": "08-acceptance/acceptance-matrix.md", "any": ["遗留", "有条件"], "label": "遗留项单独标注"},
        ],
        "human": "G5",
        "next": "组织验收：承诺逐条对实测，签字当天触发回款",
    },
    {
        "id": "S8",
        "name": "收尾与复盘",
        "requires": ["09-closure/retro.md", "09-closure/payment-record.md"],
        "contains": [
            {"path": "09-closure/retro.md", "any": ["偏差", "原因", "教训"], "label": "复盘有估算偏差归因"},
        ],
        "human": None,
        "next": "回款节点、质保交接、复盘（重点写估算偏差与未重视的信号）",
    },
]

STAGE_IDS = [s["id"] for s in STAGES]
STAGE_BY_ID = {s["id"]: s for s in STAGES}

EXIT_OK = 0
EXIT_BAD_STATE = 2
EXIT_GATE_FAIL = 3
EXIT_BLOCKED = 4
EXIT_NEED_HUMAN = 5


# ---------------------------------------------------------------- 基础

def now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def die(msg: str, code: int) -> "NoReturn":  # type: ignore[name-defined]
    print(msg, file=sys.stderr)
    sys.exit(code)


def state_path(project: str) -> str:
    return os.path.join(project, STATE_DIR, "project.json")


def abs_path(project: str, rel: str) -> str:
    """把状态里用正斜杠写的相对路径还原成本机路径，避免正反斜杠混排。"""
    return os.path.join(project, *rel.rstrip("/").split("/"))


def load(project: str) -> dict:
    p = state_path(project)
    if not os.path.isfile(p):
        die(f"状态文件不存在：{p}\n先跑 pm.py init --project \"{project}\" ...", EXIT_BAD_STATE)
    try:
        with open(p, encoding="utf-8") as f:
            st = json.load(f)
    except json.JSONDecodeError as e:
        die(f"状态文件不是合法 JSON：{p}\n{e}", EXIT_BAD_STATE)
    if st.get("schema") != SCHEMA:
        die(f"状态文件 schema 不是 {SCHEMA}：{st.get('schema')!r}", EXIT_BAD_STATE)
    return st


def save(project: str, st: dict) -> None:
    st["updated_at"] = now()
    p = state_path(project)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, p)


def log_event(project: str, event: str, stage: str = "", note: str = "", by: str = "agent") -> None:
    rec = {"ts": now(), "event": event, "stage": stage, "by": by, "note": note}
    with open(os.path.join(project, STATE_DIR, "log.jsonl"), "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def read_log(project: str, n: int = 5) -> list:
    p = os.path.join(project, STATE_DIR, "log.jsonl")
    if not os.path.isfile(p):
        return []
    with open(p, encoding="utf-8") as f:
        lines = [l for l in f.read().splitlines() if l.strip()]
    out = []
    for l in lines[-n:]:
        try:
            out.append(json.loads(l))
        except json.JSONDecodeError:
            pass
    return out


TASK_COLUMNS = ["任务ID", "负责人", "截止", "完成标准", "状态", "阶段",
                "最近更新", "阻塞项", "阻塞责任人", "升级对象", "依赖任务", "备注"]
REQUIRED_COLUMNS = TASK_COLUMNS[:5]

STATUS_MAP = {
    "todo": "todo", "待办": "todo", "未开始": "todo",
    "doing": "doing", "进行中": "doing", "在做": "doing",
    "done": "done", "完成": "done", "已完成": "done",
    "blocked": "blocked", "阻塞": "blocked", "卡住": "blocked",
    # 三种「没做成」必须分开：取消=业务上不做；待人工=本环境做不了、人来做；
    # 不适用=经判断这条压根不属于本项目。合并成一个 drop 会让交付缺口从统计里消失。
    "drop": "drop", "取消": "drop", "不做": "drop",
    "manual": "manual", "待人工": "manual", "未完成待人工": "manual", "转人工": "manual",
    "na": "na", "不适用": "na", "N/A": "na",
}
OPEN_STATUS = ("todo", "doing", "blocked", "manual")


def norm_stage(text: str):
    """把 S5 / s5 / 5 归一成 S5。空值表示「属于当前阶段」。返回 (sid, err)。"""
    raw = (text or "").strip()
    if not raw:
        return "", None
    m = re.match(r"^[Ss]?(\d{1,2})$", raw)
    if not m:
        return "", f"阶段写法无法识别：{raw!r}（用 S5 这样）"
    sid = "S" + m.group(1)
    if sid not in STAGE_BY_ID:
        return "", f"阶段 {sid} 不存在（共 S0–S8）"
    return sid, None


def today() -> datetime.date:
    return datetime.date.today()


def parse_date(text: str):
    """只认三种写法，别的当格式错误——跟踪靠日期，猜日期等于没跟踪。"""
    t = (text or "").strip().replace("/", "-").replace(".", "-")
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%m-%d"):
        try:
            d = datetime.datetime.strptime(t, fmt).date()
            if fmt == "%m-%d":
                d = d.replace(year=today().year)
            return d
        except ValueError:
            continue
    return None


def overdue_days(task: dict):
    """完成/取消/不适用的任务不算逾期；待人工不算跟踪失效——它是已知缺口，不是没人跟。
    截止日期不可解析返回 None（由门禁单独报错）。"""
    if task.get("status") in ("done", "drop", "na"):
        return 0
    if task.get("status") == "manual":
        return 0
    d = parse_date(task.get("due", ""))
    if d is None:
        return None
    return max(0, (today() - d).days)


def task_dir(project: str) -> str:
    return os.path.join(project, "05-plan")


def tracker_path(project: str) -> str:
    return os.path.join(project, "05-plan", "task-tracker.csv")


def render_tracker(project: str, st: dict) -> None:
    """把台账从 project.json 渲染成 CSV（人工可读的那一份）。"""
    import csv as _csv
    os.makedirs(task_dir(project), exist_ok=True)
    path = tracker_path(project)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = _csv.writer(f)
        w.writerow(TASK_COLUMNS)
        for t in st.get("tasks", []):
            w.writerow([
                t.get("id", ""), t.get("owner", ""), t.get("due", ""),
                t.get("done_when", ""), t.get("status", "todo"),
                t.get("stage", ""),
                t.get("updated", ""), t.get("block_what", ""),
                t.get("block_owner", ""), t.get("escalate_to", ""),
                t.get("deps", ""), t.get("note", ""),
            ])
    os.replace(tmp, path)


def read_tracker(path: str):
    """返回 (rows, errors)。errors 是列级问题，不阻断解析但要让门禁报出来。"""
    import csv as _csv
    errors, rows = [], []
    if not os.path.isfile(path):
        return rows, [f"{path} 不存在"]
    with open(path, encoding="utf-8-sig", newline="") as f:
        rd = _csv.DictReader(f)
        header = rd.fieldnames or []
        missing = [c for c in REQUIRED_COLUMNS if c not in header]
        if missing:
            errors.append(f"台账缺列：{'、'.join(missing)}（需要 {'、'.join(REQUIRED_COLUMNS)}）")
            return rows, errors
        for i, raw in enumerate(rd, start=2):
            row = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
            if not row.get("任务ID"):
                continue
            status = STATUS_MAP.get(row.get("状态", ""), "")
            if not status:
                errors.append(f"第 {i} 行「{row['任务ID']}」状态无法识别：{row.get('状态')!r}"
                              f"（可用 待办/进行中/完成/阻塞/待人工/不适用/取消）")
                status = "todo"
            if status == "na" and not row.get("备注"):
                errors.append(f"第 {i} 行「{row['任务ID']}」标了不适用却没写理由"
                              f"（备注列写清为什么不属于本项目；不适用不阻塞，但必须留痕）")
            if status == "manual" and not row.get("备注"):
                errors.append(f"第 {i} 行「{row['任务ID']}」标了待人工却没写理由"
                              f"（备注列写清转给谁、怎么算完成；待人工仍挡阶段收口）")
            tstage, terr = norm_stage(row.get("阶段", ""))
            if terr:
                errors.append(f"第 {i} 行「{row['任务ID']}」{terr}")
            rows.append({
                "id": row["任务ID"], "owner": row.get("负责人", ""), "due": row.get("截止", ""),
                "done_when": row.get("完成标准", ""), "status": status,
                "stage": tstage,
                "updated": row.get("最近更新", ""), "block_what": row.get("阻塞项", ""),
                "block_owner": row.get("阻塞责任人", ""), "escalate_to": row.get("升级对象", ""),
                "deps": row.get("依赖任务", ""), "note": row.get("备注", ""),
            })
    return rows, errors


def task_flags(st: dict) -> dict:
    """逾期未升级、阻塞无责任人、日期不可解析——这三类才是「跟踪失效」的信号。"""
    late_no_escalate, blocked_no_owner, bad_due = [], [], []
    for t in st.get("tasks", []):
        od = overdue_days(t)
        if od is None:
            bad_due.append(t["id"])
        elif od > 0 and not t.get("escalate_to"):
            late_no_escalate.append((t["id"], od, t.get("owner", "")))
        if t.get("status") == "blocked" and not t.get("block_owner"):
            blocked_no_owner.append(t["id"])
    return {"late": late_no_escalate, "blocked_no_owner": blocked_no_owner, "bad_due": bad_due}


def is_skipped(st: dict, sid: str) -> bool:
    return sid in st.get("skipped", {})


def next_stage(sid: str):
    i = STAGE_IDS.index(sid)
    return STAGE_IDS[i + 1] if i + 1 < len(STAGE_IDS) else None


# ---------------------------------------------------------------- 验物

def check_stage(project: str, st: dict, sid: str) -> list:
    """返回 [(条目, 是否通过, 说明)]。只验存在性与关键词，不判内容质量。"""
    stage = STAGE_BY_ID[sid]
    skipped = is_skipped(st, sid)
    reqs = stage.get("skip_requires") if skipped else stage["requires"]
    items = []

    if skipped:
        items.append((f"{sid} 已跳过", True, st["skipped"][sid].get("reason", "")))

    for rel in reqs or []:
        p = abs_path(project, rel)
        if rel.endswith("/"):
            ok = os.path.isdir(p)
            items.append((rel, ok, "目录存在" if ok else "目录缺失"))
        elif os.path.isfile(p):
            size = os.path.getsize(p)
            items.append((rel, size > 0, f"{size} 字节"))
        else:
            items.append((rel, False, "文件不存在"))

    # 关键词底线只对本次实际要求的产物生效：跳过阶段的等价物同样要过这条线。
    for c in stage.get("contains", []):
        if c["path"] not in (reqs or []):
            continue
        p = abs_path(project, c["path"])
        label = f"{c['path']} → {c['label']}"
        if not os.path.isfile(p):
            items.append((label, False, "文件不存在，无法检查"))
            continue
        with open(p, encoding="utf-8", errors="replace") as f:
            txt = f.read()
        if c.get("all"):
            miss = [k for k in c["all"] if k not in txt]
            items.append((label, not miss,
                          "字段齐" if not miss else f"缺 {'、'.join(miss)}"))
        else:
            hit = [k for k in c["any"] if k in txt]
            items.append((label, bool(hit),
                          f"命中「{hit[0]}」" if hit else f"未命中任何 {'/'.join(c['any'])}"))

    # 台账结构：列齐、必填列不空、行数够。只看「有人负责」不够，得看字段真的填了。
    for spec in stage.get("csv", []):
        rows, errs = read_tracker(abs_path(project, spec["path"]))
        label = f"{spec['path']} 台账结构"
        if errs:
            items.append((label, False, "；".join(errs[:2])))
            continue
        empties = []
        for r in rows:
            for col in spec.get("nonempty", []):
                key = {"任务ID": "id", "负责人": "owner", "截止": "due",
                       "完成标准": "done_when", "状态": "status"}[col]
                if not r.get(key):
                    empties.append(f"{r.get('id') or '?'}.{col}")
        enough = len(rows) >= int(spec.get("min_rows", 1))
        if not enough:
            items.append((label, False, f"只有 {len(rows)} 行，至少 {spec['min_rows']} 行"))
        elif empties:
            items.append((label, False, f"{len(empties)} 处必填为空：{'、'.join(empties[:4])}"))
        else:
            items.append((label, True, f"{len(rows)} 行，必填列无空值"))

    # 状态与台账是否已同步：写了 CSV 但没进状态，等于没跟踪。
    if stage.get("ledger"):
        n_state = len(st.get("tasks", []))
        items.append(("台账已同步到项目状态", n_state > 0,
                      f"状态里 {n_state} 条任务" if n_state else "状态里没有任务，先跑 task sync"))

    # 阶段收口只看本阶段的任务：别的阶段的活可以并行在跑，不能拿它挡本段出口。
    if stage.get("tasks_closed"):
        mine, others = [], []
        for t in st.get("tasks", []):
            if t.get("status") not in OPEN_STATUS:
                continue
            ts = t.get("stage") or ""
            (mine if ts in ("", sid) else others).append(f"{t['id']}({ts})")
        detail = "全部收口" if not mine else f"未收口 {len(mine)} 条：{'、'.join(mine[:6])}"
        if others:
            detail += f"；并行未算 {len(others)} 条：{'、'.join(others[:4])}"
        items.append((f"{sid} 阶段任务已收口（完成或明确取消）", not mine, detail))

    # 命令型验收：能写成命令的判据，不要写成自述。
    for chk in st.get("checks", []):
        if chk.get("stage") != sid:
            continue
        cmd = chk.get("cmd", "")
        want = int(chk.get("expect_exit", 0))
        try:
            r = subprocess.run(cmd, shell=True, cwd=project, capture_output=True, text=True, timeout=180)
            got, tail = r.returncode, (r.stdout + r.stderr).strip().splitlines()
        except subprocess.TimeoutExpired:
            got, tail = -1, ["超时（180s）"]
        except Exception as e:  # noqa: BLE001
            got, tail = -1, [str(e)]
        ok = got == want
        last = tail[-1][:80] if tail else ""
        items.append((f"命令验收 {chk.get('id','?')}：{chk.get('desc') or cmd}",
                      ok, f"exit {got}（期望 {want}）" + (f"｜{last}" if not ok and last else "")))

    gate = stage.get("human")
    if gate and not skipped:
        g = st.get("gates", {}).get(gate, {})
        ok = bool(g.get("approved"))
        detail = f"{g.get('by')} @ {g.get('at')}" if ok else "未批准（机器不能替人签这个字）"
        items.append((f"人工闸口 {gate} {GATES[gate]}", ok, detail))
    return items


def gate_failed_reason(items: list) -> int:
    """只有人工闸口没过 → 5（该找人）；其余不过 → 3（该回去干活）。"""
    fails = [i for i in items if not i[1]]
    if fails and all(i[0].startswith("人工闸口") for i in fails):
        return EXIT_NEED_HUMAN
    return EXIT_GATE_FAIL


def print_items(items: list) -> None:
    for label, ok, detail in items:
        mark = "PASS" if ok else "FAIL"
        print(f"  [{mark}] {label}" + (f" — {detail}" if detail else ""))


# ---------------------------------------------------------------- 命令

def cmd_init(a) -> int:
    project = a.project
    if os.path.isfile(state_path(project)):
        die(f"已有状态文件，不覆盖：{state_path(project)}\n要看现状用 status，要接管用 jump。", EXIT_BAD_STATE)
    os.makedirs(os.path.join(project, STATE_DIR), exist_ok=True)
    for s in STAGES:
        d = os.path.join(project, s["requires"][0].split("/")[0])
        os.makedirs(d, exist_ok=True)
        keep = os.path.join(d, ".gitkeep")
        if not os.path.isfile(keep):
            open(keep, "a", encoding="utf-8").close()
    st = {
        "schema": SCHEMA,
        "project": {
            "name": a.name,
            "client": a.client or "",
            "mode": a.mode,
            "goal": a.goal or "",
            "budget": a.budget or "",
            "deadline": a.deadline or "",
        },
        "stage": "S0",
        "stage_status": "open",
        "skipped": {},
        "done": [],
        "gates": {g: {"approved": False, "by": "", "at": "", "ref": "", "note": ""} for g in GATES},
        "checks": [],
        "tasks": [],
        "blockers": [],
        "created_at": now(),
        "updated_at": now(),
    }
    if a.mode == "internal" and not a.keep_bid:
        st["skipped"]["S1"] = {"reason": "内部立项，无投标环节", "at": now(), "by": "agent"}
    save(project, st)
    log_event(project, "init", "S0", f"{a.name}（{a.mode}）")
    print(f"已初始化：{state_path(project)}")
    print(f"当前阶段：S0 {STAGE_BY_ID['S0']['name']}")
    print(f"下一步：{STAGE_BY_ID['S0']['next']}")
    return EXIT_OK


def cmd_status(a) -> int:
    st = load(a.project)
    cur = st["stage"]
    print(f"项目：{st['project']['name']}  [{st['project']['mode']}]")
    if st["project"]["client"]:
        print(f"甲方：{st['project']['client']}")
    if st["project"]["deadline"]:
        print(f"截止：{st['project']['deadline']}")
    print(f"阶段：{cur} {STAGE_BY_ID[cur]['name']}  ({st['stage_status']})")
    print("")
    for s in STAGES:
        sid = s["id"]
        if sid in st["done"]:
            mark = "done  "
        elif is_skipped(st, sid):
            mark = "skip  "
        elif sid == cur:
            mark = ">>现在"
        else:
            mark = "todo  "
        gate = s.get("human")
        g = ""
        if gate and not is_skipped(st, sid):
            g = f"  [{gate}{'✓' if st['gates'][gate]['approved'] else '·'}]"
        print(f"  {mark} {sid} {s['name']}{g}")
    open_bl = [b for b in st["blockers"] if not b.get("resolved")]
    if open_bl:
        print("\n未解决阻塞：")
        for b in open_bl:
            print(f"  {b['id']} [{b['stage']}] {b['what']}  需：{b.get('need') or '—'}  自 {b['since'][:10]}")
    if st.get("tasks"):
        done = sum(1 for t in st["tasks"] if t["status"] == "done")
        flags = task_flags(st)
        line = f"\n任务台账：{len(st['tasks'])} 条 / 完成 {done}"
        if flags["late"]:
            line += f" / **逾期未升级 {len(flags['late'])}**"
        print(line)

    items = check_stage(a.project, st, cur)
    fails = [i for i in items if not i[1]]
    print(f"\n当前阶段门禁：{len(items) - len(fails)}/{len(items)} 通过")
    if fails:
        print_items(fails)
    print(f"下一步：{STAGE_BY_ID[cur]['next']}")
    return EXIT_BLOCKED if open_bl else EXIT_OK


def cmd_gate(a) -> int:
    st = load(a.project)
    sid = a.stage or st["stage"]
    if sid not in STAGE_BY_ID:
        die(f"未知阶段：{sid}", EXIT_BAD_STATE)
    items = check_stage(a.project, st, sid)
    print(f"{sid} {STAGE_BY_ID[sid]['name']} 门禁：")
    print_items(items)
    fails = [i for i in items if not i[1]]
    if not fails:
        print("\n门禁通过。")
        return EXIT_OK
    code = gate_failed_reason(items)
    tail = "等人签字，不是等人干活" if code == EXIT_NEED_HUMAN else "回去把缺的产物补上"
    print(f"\n{len(fails)} 项未过 → {tail}")
    return code


def cmd_advance(a) -> int:
    st = load(a.project)
    cur = st["stage"]
    nxt = next_stage(cur)
    if nxt is None:
        print("已在最后一个阶段。用 close 收口。")
        return EXIT_OK
    if a.to and a.to != nxt:
        die(f"只能推进到下一阶段 {nxt}，不能跳到 {a.to}（要接管在跑的项目用 jump）", EXIT_BAD_STATE)
    flags = task_flags(st)
    if flags["bad_due"]:
        print(f"[FAIL] 截止日期无法识别：{'、'.join(flags['bad_due'])}（跟踪靠日期）")
        return EXIT_GATE_FAIL
    if flags["late"]:
        print("[阻塞] 逾期且未升级的任务，先把升级对象定下来：")
        for tid, od, owner in flags["late"]:
            print(f"  {tid} 逾期 {od} 天（负责人 {owner or '未填'}）")
        return EXIT_BLOCKED

    open_bl = [b for b in st["blockers"] if not b.get("resolved")]
    if open_bl:
        for b in open_bl:
            print(f"[阻塞] {b['id']} [{b['stage']}] {b['what']}  需：{b.get('need') or '—'}")
        print(f"\n{len(open_bl)} 个阻塞未解决，不推进。")
        return EXIT_BLOCKED
    items = check_stage(a.project, st, cur)
    fails = [i for i in items if not i[1]]
    if fails:
        print_items(fails)
        print(f"\n{cur} 门禁未过，不推进。")
        return gate_failed_reason(items)
    if cur not in st["done"]:
        st["done"].append(cur)
    st["stage"] = nxt
    st["stage_status"] = "open"
    save(a.project, st)
    log_event(a.project, "advance", nxt, f"{cur} → {nxt}", a.by)
    print(f"{cur} 通过，进入 {nxt} {STAGE_BY_ID[nxt]['name']}")
    print(f"下一步：{STAGE_BY_ID[nxt]['next']}")
    return EXIT_OK


def cmd_approve(a) -> int:
    st = load(a.project)
    if a.gate not in GATES:
        die(f"未知闸口：{a.gate}（可用：{', '.join(GATES)}）", EXIT_BAD_STATE)
    if not a.by:
        die("必须写 --by：谁批准的。闸口记录的价值全在这个名字上。", EXIT_BAD_STATE)
    st["gates"][a.gate] = {"approved": True, "by": a.by, "at": now(), "ref": a.ref or "", "note": a.note or ""}
    save(a.project, st)
    log_event(a.project, "approve", st["stage"], f"{a.gate} by {a.by} {a.note}", "human")
    print(f"已记录 {a.gate}：{a.by} @ {now()[:19]}")
    if a.ref:
        print(f"依据：{a.ref}")
    return EXIT_OK


def cmd_skip(a) -> int:
    st = load(a.project)
    if a.stage not in STAGE_BY_ID:
        die(f"未知阶段：{a.stage}", EXIT_BAD_STATE)
    if not a.reason:
        die("跳过必须写 --reason：为什么要跳，依据是什么。", EXIT_BAD_STATE)
    st["skipped"][a.stage] = {"reason": a.reason, "at": now(), "by": a.by}
    if a.stage not in st["done"]:
        st["done"].append(a.stage)
    if st["stage"] == a.stage:
        nxt = next_stage(a.stage)
        st["stage"] = nxt or a.stage
    save(a.project, st)
    log_event(a.project, "skip", a.stage, a.reason, a.by)
    print(f"{a.stage} 已标记跳过：{a.reason}")
    print(f"当前阶段：{st['stage']} {STAGE_BY_ID[st['stage']]['name']}")
    return EXIT_OK


def cmd_jump(a) -> int:
    st = load(a.project)
    if a.to not in STAGE_BY_ID:
        die(f"未知阶段：{a.to}", EXIT_BAD_STATE)
    if not a.reason:
        die("接管在跑的项目必须写 --reason：依据是什么（哪些产出已存在、谁确认的）。", EXIT_BAD_STATE)
    idx = STAGE_IDS.index(a.to)
    for sid in STAGE_IDS[:idx]:
        if sid in st["done"]:
            continue
        st["skipped"][sid] = {"reason": f"接手在跑项目，据「{a.reason}」判定已完成", "at": now(), "by": a.by}
        st["done"].append(sid)
    st["stage"] = a.to
    st["stage_status"] = "open"
    save(a.project, st)
    log_event(a.project, "jump", a.to, a.reason, a.by)
    print(f"已接管：{a.to} {STAGE_BY_ID[a.to]['name']}；之前的阶段记为「按已有产出推定完成」。")
    print("注意：推定完成不等于验过。验收时这些阶段的产物照样要能指向实物。")
    return EXIT_OK


def cmd_block(a) -> int:
    st = load(a.project)
    sid = a.stage or st["stage"]
    bid = f"B{len(st['blockers']) + 1}"
    st["blockers"].append({
        "id": bid, "stage": sid, "what": a.what, "need": a.need or "",
        "owner": a.owner or "", "since": now(), "resolved": False, "resolution": "",
    })
    st["stage_status"] = "blocked"
    save(a.project, st)
    log_event(a.project, "block", sid, f"{bid} {a.what}", a.by)
    print(f"已记录阻塞 {bid}（{sid}）：{a.what}")
    print("带着阻塞不推进；要么解决，要么升级给人。")
    return EXIT_BLOCKED


def cmd_unblock(a) -> int:
    st = load(a.project)
    for b in st["blockers"]:
        if b["id"] == a.id:
            b["resolved"] = True
            b["resolution"] = a.note or ""
            b["resolved_at"] = now()
            if not [x for x in st["blockers"] if not x["resolved"]]:
                st["stage_status"] = "open"
            save(a.project, st)
            log_event(a.project, "unblock", b["stage"], f"{a.id} {a.note}", a.by)
            print(f"{a.id} 已解决：{a.note or '（未写说明）'}")
            return EXIT_OK
    die(f"没有这个阻塞：{a.id}", EXIT_BAD_STATE)


def cmd_decide(a) -> int:
    """人做的决定，落成一条可追溯记录：谁、什么时候、决定了什么、依据。"""
    st = load(a.project)
    d = {"id": f"D{len(st.get('decisions', [])) + 1}", "at": now(), "by": a.by,
         "what": a.what, "ref": a.ref or "", "stage": st["stage"]}
    st.setdefault("decisions", []).append(d)
    save(a.project, st)
    log_event(a.project, "decide", st["stage"], f"{d['id']} {a.by}: {a.what}", "human")
    print(f"已记录决定 {d['id']}：{a.by} 决定「{a.what}」")
    return EXIT_OK


def cmd_resume(a) -> int:
    """新会话进来的第一件事：重建现场，不靠记忆。"""
    project = a.project
    st = load(project)
    cur = st["stage"]
    print("=" * 60)
    print(f"项目：{st['project']['name']}   [{st['project']['mode']}]")
    print(f"目标：{st['project'].get('goal') or '（未写）'}")
    print(f"阶段：{cur} {STAGE_BY_ID[cur]['name']}  ({st['stage_status']})")
    print("=" * 60)

    print("\n最近发生的事：")
    ev = read_log(project, a.tail)
    if not ev:
        print("  （无记录）")
    for e in ev:
        print(f"  {e['ts'][:16]}  {e['event']:<8} {e['stage'] or '-':<3} {e['note']}")

    open_bl = [b for b in st["blockers"] if not b.get("resolved")]
    if open_bl:
        print("\n未解决阻塞（先处理这些，别开始新活）：")
        for b in open_bl:
            print(f"  {b['id']} [{b['stage']}] {b['what']}")
            print(f"      需要：{b.get('need') or '—'}  责任：{b.get('owner') or '—'}")

    if st.get("decisions"):
        print("\n最近的人的决定：")
        for d in st["decisions"][-3:]:
            print(f"  {d['at'][:10]} {d['by']}：{d['what']}")

    if st.get("tasks"):
        flags = task_flags(st)
        closed = ("done", "drop", "na")
        done = sum(1 for t in st["tasks"] if t["status"] == "done")
        unclosed = sum(1 for t in st["tasks"] if t["status"] not in closed)
        print(f"\n任务台账：{len(st['tasks'])} 条 / 完成 {done} / 未收口 {unclosed}")
        if flags["late"]:
            print("逾期且未升级（先定升级对象，再谈推进）：")
            for tid, od, owner in flags["late"]:
                print(f"  {tid} 逾期 {od} 天（{owner or '未填负责人'}）")

    items = check_stage(project, st, cur)
    fails = [i for i in items if not i[1]]
    print(f"\n当前阶段门禁：{len(items) - len(fails)}/{len(items)} 通过")
    if fails:
        print_items(fails)

    print("\n唯一推荐的下一步：")
    if open_bl:
        print(f"  处理阻塞 → python scripts/pm.py unblock \"{project}\" --id {open_bl[0]['id']} --note \"...\"")
    elif fails:
        if gate_failed_reason(items) == EXIT_NEED_HUMAN:
            print(f"  找人签字 → 话术：把闸口条目、影响、默认方案摆给人，拿到明确的「同意」再记 approve")
        else:
            print(f"  {STAGE_BY_ID[cur]['next']}")
    else:
        print(f"  python scripts/pm.py advance \"{project}\"")
    return EXIT_OK


def cmd_close(a) -> int:
    st = load(a.project)
    items = check_stage(a.project, st, "S8")
    fails = [i for i in items if not i[1]]
    if fails:
        print_items(fails)
        print("\nS8 门禁未过，不能收口。")
        return gate_failed_reason(items)
    st["done"] = sorted(set(st["done"] + STAGE_IDS))
    st["stage_status"] = "closed"
    save(a.project, st)
    log_event(a.project, "close", "S8", a.note or "", a.by)
    print(f"项目已收口。{a.note or ''}")
    return EXIT_OK


def cmd_check(a) -> int:
    """状态文件自检：结构合法、阶段存在、闸口名合法、被引用的产物确实在。"""
    st = load(a.project)
    bad = []
    if st["stage"] not in STAGE_BY_ID:
        bad.append(f"stage 非法：{st['stage']}")
    for g in st.get("gates", {}):
        if g not in GATES:
            bad.append(f"未知闸口：{g}")
    for d in st["done"]:
        if d not in STAGE_BY_ID:
            bad.append(f"done 里有未知阶段：{d}")
    for sid in st["skipped"]:
        if sid not in STAGE_BY_ID:
            bad.append(f"skipped 里有未知阶段：{sid}")
    seen_ids = set()
    for t in st.get("tasks", []):
        if not t.get("id"):
            bad.append("tasks 里有条目缺 id")
            continue
        if t["id"] in seen_ids:
            bad.append(f"tasks 里 {t['id']} 重复")
        seen_ids.add(t["id"])
        if t.get("status") not in STATUS_MAP.values():
            bad.append(f"tasks {t['id']} 状态非法：{t.get('status')!r}")
        if t.get("due") and parse_date(t["due"]) is None:
            bad.append(f"tasks {t['id']} 截止无法识别：{t['due']!r}")
        if t.get("stage") and t["stage"] not in STAGE_BY_ID:
            bad.append(f"tasks {t['id']} 阶段非法：{t['stage']!r}")
    for c in st.get("checks", []):
        if c.get("stage") not in STAGE_BY_ID:
            bad.append(f"checks {c.get('id')} 指向未知阶段 {c.get('stage')}")
        if not c.get("cmd"):
            bad.append(f"checks {c.get('id')} 没有 cmd")
    if bad:
        for b in bad:
            print(f"[FAIL] {b}")
        return EXIT_BAD_STATE
    print("状态文件结构合法。")
    print(f"阶段 {st['stage']}，已完成 {len(st['done'])} 段，跳过 {len(st['skipped'])} 段，"
          f"未解决阻塞 {len([b for b in st['blockers'] if not b.get('resolved')])} 个。")
    return EXIT_OK


def cmd_task_sync(a) -> int:
    """把台账 CSV 收进项目状态，并回写成规范格式。CSV 是输入，状态才是真相。"""
    st = load(a.project)
    path = a.file or tracker_path(a.project)
    rows, errs = read_tracker(path)
    if errs:
        for e in errs:
            print(f"[FAIL] {e}")
        print("\n台账不合格，先补列补齐再同步。")
        return EXIT_GATE_FAIL
    if not rows:
        print("[FAIL] 台账里没有任何任务行（任务ID 列为空）。")
        return EXIT_GATE_FAIL

    problems, seen = [], set()
    for r in rows:
        if r["id"] in seen:
            problems.append(f"{r['id']} 重复")
        seen.add(r["id"])
        for k, name in (("owner", "负责人"), ("due", "截止"), ("done_when", "完成标准")):
            if not r[k]:
                problems.append(f"{r['id']} 缺{name}")
        if r["due"] and parse_date(r["due"]) is None:
            problems.append(f"{r['id']} 截止「{r['due']}」无法识别（用 2026-12-05）")
    if problems:
        for p_ in problems:
            print(f"[FAIL] {p_}")
        print("\n台账有硬伤，不导入。跟踪靠字段，缺字段就跟踪不了。")
        return EXIT_GATE_FAIL

    for r in rows:
        if not r.get("updated"):
            r["updated"] = now()[:10]
    st["tasks"] = rows
    save(a.project, st)
    render_tracker(a.project, st)
    log_event(a.project, "task-sync", st["stage"], f"{len(rows)} 条任务")
    print(f"已同步 {len(rows)} 条任务到项目状态，台账回写为规范格式。")
    return cmd_tasks(a)


def cmd_task_set(a) -> int:
    st = load(a.project)
    task = next((t for t in st.get("tasks", []) if t["id"] == a.id), None)
    if not task:
        die(f"没有这个任务：{a.id}（先 task sync）", EXIT_BAD_STATE)
    if a.status:
        if a.status not in STATUS_MAP:
            die(f"状态只能是 {'/'.join(sorted(set(STATUS_MAP)))}", EXIT_BAD_STATE)
        task["status"] = STATUS_MAP[a.status]
        if task["status"] == "blocked" and not (a.block_what or task.get("block_what")):
            die("标阻塞必须写 --block-what：卡在什么上。", EXIT_BAD_STATE)
        if task["status"] == "na" and not (a.note or task.get("note")):
            die("标不适用必须写 --note：为什么这条不属于本项目。", EXIT_BAD_STATE)
        if task["status"] == "manual" and not (a.note or task.get("note")):
            die("标待人工必须写 --note：转给谁、怎么算完成。", EXIT_BAD_STATE)
    for field, key in (("owner", "owner"), ("due", "due"), ("done_when", "done_when"),
                       ("block_what", "block_what"), ("block_owner", "block_owner"),
                       ("escalate_to", "escalate_to"), ("note", "note"), ("deps", "deps")):
        val = getattr(a, field, None)
        if val:
            task[key] = val
    if getattr(a, "stage", None):
        tsid, terr = norm_stage(a.stage)
        if terr:
            die(terr, EXIT_BAD_STATE)
        task["stage"] = tsid
    if task.get("status") == "done":
        task["block_what"] = ""
        task["block_owner"] = ""
    task["updated"] = now()[:10]
    save(a.project, st)
    render_tracker(a.project, st)
    log_event(a.project, "task-set", st["stage"], f"{task['id']} → {task['status']}", a.by)
    print(f"{task['id']} 已更新：{task['status']}"
          + (f"｜阶段 {task['stage']}" if task.get("stage") else "")
          + (f"｜负责人 {task['owner']}" if task.get("owner") else "")
          + (f"｜截止 {task['due']}" if task.get("due") else ""))
    return cmd_tasks(a)


def cmd_tasks(a) -> int:
    st = load(a.project)
    tasks = st.get("tasks", [])
    if not tasks:
        print("状态里还没有任务台账。先在 05-plan/task-tracker.csv 写任务，再跑 task sync。")
        return EXIT_OK
    print(f"{'ID':<6}{'阶段':<6}{'负责人':<8}{'截止':<12}{'状态':<8}{'逾期':<6}{'升级':<10}阻塞")
    print("-" * 62)
    for t in tasks:
        od = overdue_days(t)
        od_s = "?" if od is None else (str(od) + "天" if od else "-")
        print(f"{t['id']:<6}{t.get('stage','') or '本段':<6}{t.get('owner',''):<8}{t.get('due',''):<12}"
              f"{t.get('status',''):<8}{od_s:<6}{t.get('escalate_to','') or '-':<10}"
              f"{t.get('block_what','') or '-'}")
    done = sum(1 for t in tasks if t["status"] == "done")
    drop = sum(1 for t in tasks if t["status"] == "drop")
    manual = sum(1 for t in tasks if t["status"] == "manual")
    na = sum(1 for t in tasks if t["status"] == "na")
    flags = task_flags(st)
    print("-" * 62)
    # 待人工仍算未收口：它会挡阶段出口，不能从缺口统计里消失。
    print(f"共 {len(tasks)} 条：完成 {done}，取消 {drop}，待人工 {manual}，不适用 {na}，"
          f"未收口 {len(tasks) - done - drop - na}")
    if flags["bad_due"]:
        print(f"[FAIL] 截止日期无法识别：{'、'.join(flags['bad_due'])}（跟踪靠日期，格式错等于没截止）")
    if flags["blocked_no_owner"]:
        print(f"[!] 阻塞但没写责任人：{'、'.join(flags['blocked_no_owner'])}")
    if flags["late"]:
        print("[!] 逾期且未升级：")
        for tid, od, owner in flags["late"]:
            print(f"    {tid} 逾期 {od} 天（负责人 {owner or '未填'}）→ 该定升级对象了")
        print("    升级：python scripts/pm.py task set <根> --id <ID> --escalate-to <升级给谁> --note <依据>")
    if flags["bad_due"]:
        return EXIT_GATE_FAIL
    if flags["late"] or flags["blocked_no_owner"]:
        return EXIT_BLOCKED
    return EXIT_OK


def cmd_brief(a) -> int:
    """生成可直接发给执行体的阶段委托书：标准原样、路径绝对、边界明确。"""
    project = os.path.abspath(a.project)
    st = load(a.project)
    sid = a.stage or st["stage"]
    if sid not in STAGE_BY_ID:
        die(f"未知阶段：{sid}", EXIT_BAD_STATE)
    stage = STAGE_BY_ID[sid]
    skipped = is_skipped(st, sid)
    reqs = stage.get("skip_requires") if skipped else stage["requires"]

    print(f"# 阶段委托：{sid} {stage['name']}")
    print()
    print("你是本阶段的执行体。做完就交，不要顺手做下一阶段的事。")
    print()
    print("## 项目")
    print(f"- 名称：{st['project']['name']}")
    if st["project"]["client"]:
        print(f"- 甲方：{st['project']['client']}")
    if st["project"]["goal"]:
        print(f"- 目标：{st['project']['goal']}")
    if st["project"]["deadline"]:
        print(f"- 截止：{st['project']['deadline']}")
    print()
    print("## 必须产出（绝对路径，缺一件就不算完成）")
    for rel in reqs or []:
        print(f"- {abs_path(project, rel)}")
    print()
    print("## 验收标准（原样，不许改写、不许「理解」）")
    n = 1
    if not skipped:
        for c in stage.get("contains", []):
            print(f"{n}. {c['path']} 中要写清：{c['label']}（关键词底线：{'/'.join(c['any'])}）")
            n += 1
        for spec in stage.get("csv", []):
            print(f"{n}. {spec['path']} 列齐（{'、'.join(spec['columns'])}），每行必填不空；"
                  f"模板见 `templates/task-tracker-template.csv`；写完必须跑 `pm.py task sync`")
            n += 1
        if stage.get("tasks_closed"):
            print(f"{n}. 本阶段任务全部收口（完成或明确取消）；"
                  f"台账里标了别的阶段的任务不算，可并行在跑")
            n += 1
        if stage.get("human"):
            print(f"{n}. 本阶段有人工闸口 {stage['human']}（{GATES[stage['human']]}）——"
                  f"你只负责把材料准备到可以签字，签字不是你的事")
            n += 1
    print(f"{n}. 交活时按 `templates/stage-handoff.md` 的格式回：产物路径、落到哪条判据、自己知道的缺口、尝试过但无效的")
    print()
    print("## 可改范围")
    scope_dir = abs_path(project, reqs[0].split("/")[0]) if reqs else project
    print(f"- 只能动 {scope_dir} 下的文件")
    print("- 其他阶段目录一律不碰；`.pm/` 一个字都不许改（状态只由 pm.py 写）")
    print("- 范围外确实需要改的，停下来在交接单「需要人决定」里写清，不要自己扩")
    print()
    print("## 执行方式")
    print("1. 先在本环境里找有没有能做这件事的技能或工具——技能清单、命令行、仓库脚本都算")
    print("2. 找到对口的就按它的说明执行；一个够用就别硬凑第二个")
    print("3. 找不到就自己完成，不要为了「用上某个技能」而套一个不对口的")
    print("4. 用不用技能，验收标准不变")
    print()
    print("## 边界")
    print("- 不替人做决定：范围、报价、发布、验收结论四类，只能提出建议")
    print("- 不把「待确认」写成「已满足」；不知道就写不知道")
    if skipped:
        print(f"- 本阶段已被标记跳过（{st['skipped'][sid].get('reason', '')}），只需补齐上述产物")
    open_bl = [b for b in st["blockers"] if not b.get("resolved") and b["stage"] == sid]
    if open_bl:
        print()
        print("## 先看这个：本阶段有未解决阻塞")
        for b in open_bl:
            print(f"- {b['id']}：{b['what']}（需要：{b.get('need') or '—'}）")
        print("阻塞未解时，只做不依赖它的部分，并在交接单里说明。")
    return EXIT_OK


def cmd_addcheck(a) -> int:
    """登记一条命令型验收：门禁时真跑，不看自述。"""
    st = load(a.project)
    if a.stage not in STAGE_BY_ID:
        die(f"未知阶段：{a.stage}", EXIT_BAD_STATE)
    cid = f"C{len(st.get('checks', [])) + 1}"
    st.setdefault("checks", []).append({
        "id": cid, "stage": a.stage, "cmd": a.cmd,
        "expect_exit": a.expect_exit, "desc": a.desc or "",
        "blocker": True, "added_at": now(),
    })
    save(a.project, st)
    log_event(a.project, "addcheck", a.stage, f"{cid} {a.cmd}")
    print(f"已登记 {cid}（{a.stage}）：{a.cmd}  期望 exit {a.expect_exit}")
    print("它会在 gate / advance 时真的跑一遍，退出码不符合就不放行。")
    return EXIT_OK


def cmd_checks(a) -> int:
    st = load(a.project)
    if not st.get("checks"):
        print("没有登记任何命令型验收。能写成命令的判据，建议登记（addcheck）。")
        return EXIT_OK
    for c in st["checks"]:
        print(f"  {c['id']}  [{c['stage']}]  {c.get('desc') or ''}")
        print(f"        {c['cmd']}   期望 exit {c.get('expect_exit', 0)}")
    return EXIT_OK


def cmd_show(a) -> int:
    print(open(state_path(a.project), encoding="utf-8").read())
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="project-manager 状态机与门禁")
    sub = p.add_subparsers(dest="cmd", required=True)

    def proj_arg(sp):
        sp.add_argument("project", help="项目根目录（绝对或相对路径）")

    sp = sub.add_parser("init", help="初始化项目状态与阶段目录")
    proj_arg(sp)
    sp.add_argument("--name", required=True)
    sp.add_argument("--client", default="")
    sp.add_argument("--mode", choices=["external", "internal"], default="external")
    sp.add_argument("--goal", default="")
    sp.add_argument("--budget", default="")
    sp.add_argument("--deadline", default="")
    sp.add_argument("--keep-bid", action="store_true", help="内部立项但也要走方案/报价")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("status", help="一行一阶段看全局")
    proj_arg(sp)
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("gate", help="只验某个阶段的门禁，不改状态")
    proj_arg(sp)
    sp.add_argument("--stage", default=None)
    sp.set_defaults(func=cmd_gate)

    sp = sub.add_parser("advance", help="过门禁后推进到下一阶段")
    proj_arg(sp)
    sp.add_argument("--to", default=None)
    sp.add_argument("--by", default="agent")
    sp.set_defaults(func=cmd_advance)

    sp = sub.add_parser("approve", help="记录人工闸口批准（必须写谁批的）")
    proj_arg(sp)
    sp.add_argument("--gate", required=True)
    sp.add_argument("--by", required=True)
    sp.add_argument("--ref", default="")
    sp.add_argument("--note", default="")
    sp.set_defaults(func=cmd_approve)

    sp = sub.add_parser("skip", help="跳过某阶段（必须写原因）")
    proj_arg(sp)
    sp.add_argument("--stage", required=True)
    sp.add_argument("--reason", required=True)
    sp.add_argument("--by", default="agent")
    sp.set_defaults(func=cmd_skip)

    sp = sub.add_parser("jump", help="接管在跑的项目，直接落到某阶段")
    proj_arg(sp)
    sp.add_argument("--to", required=True)
    sp.add_argument("--reason", required=True)
    sp.add_argument("--by", default="agent")
    sp.set_defaults(func=cmd_jump)

    sp = sub.add_parser("block", help="记一个阻塞")
    proj_arg(sp)
    sp.add_argument("--what", required=True)
    sp.add_argument("--need", default="")
    sp.add_argument("--owner", default="")
    sp.add_argument("--stage", default=None)
    sp.add_argument("--by", default="agent")
    sp.set_defaults(func=cmd_block)

    sp = sub.add_parser("unblock", help="解决一个阻塞")
    proj_arg(sp)
    sp.add_argument("--id", required=True)
    sp.add_argument("--note", default="")
    sp.add_argument("--by", default="agent")
    sp.set_defaults(func=cmd_unblock)

    sp = sub.add_parser("decide", help="记一条人的决定")
    proj_arg(sp)
    sp.add_argument("--what", required=True)
    sp.add_argument("--by", required=True)
    sp.add_argument("--ref", default="")
    sp.set_defaults(func=cmd_decide)

    sp = sub.add_parser("resume", help="新会话重建现场：状态+最近事件+阻塞+下一步")
    proj_arg(sp)
    sp.add_argument("--tail", type=int, default=5)
    sp.set_defaults(func=cmd_resume)

    sp = sub.add_parser("close", help="收口")
    proj_arg(sp)
    sp.add_argument("--note", default="")
    sp.add_argument("--by", default="agent")
    sp.set_defaults(func=cmd_close)

    sp = sub.add_parser("check", help="状态文件自检")
    proj_arg(sp)
    sp.set_defaults(func=cmd_check)

    sp = sub.add_parser("task", help="任务台账：同步 CSV / 更新状态")
    tsub = sp.add_subparsers(dest="tcmd", required=True)
    p2 = tsub.add_parser("sync", help="把 05-plan/task-tracker.csv 收进项目状态")
    proj_arg(p2)
    p2.add_argument("--file", default=None)
    p2.set_defaults(func=cmd_task_sync)
    p2 = tsub.add_parser("set", help="更新一条任务的字段或状态")
    proj_arg(p2)
    p2.add_argument("--id", required=True)
    p2.add_argument("--status", default=None)
    p2.add_argument("--owner", default=None)
    p2.add_argument("--due", default=None)
    p2.add_argument("--done-when", default=None)
    p2.add_argument("--block-what", default=None)
    p2.add_argument("--block-owner", default=None)
    p2.add_argument("--escalate-to", default=None)
    p2.add_argument("--note", default=None)
    p2.add_argument("--deps", default=None)
    p2.add_argument("--stage", default=None, help="任务归属阶段，S5/S6；留空表示当前阶段")
    p2.add_argument("--by", default="agent")
    p2.set_defaults(func=cmd_task_set)

    sp = sub.add_parser("tasks", help="任务台账一览（逾期/阻塞/升级）")
    proj_arg(sp)
    sp.set_defaults(func=cmd_tasks)

    sp = sub.add_parser("addcheck", help="登记一条命令型验收（门禁时真跑）")
    proj_arg(sp)
    sp.add_argument("--stage", required=True)
    sp.add_argument("--cmd", required=True)
    sp.add_argument("--desc", default="")
    sp.add_argument("--expect-exit", type=int, default=0)
    sp.set_defaults(func=cmd_addcheck)

    sp = sub.add_parser("checks", help="列出已登记的命令型验收")
    proj_arg(sp)
    sp.set_defaults(func=cmd_checks)

    sp = sub.add_parser("brief", help="生成可直接发给执行体的阶段委托书")
    proj_arg(sp)
    sp.add_argument("--stage", default=None)
    sp.set_defaults(func=cmd_brief)

    sp = sub.add_parser("show", help="打印状态文件原文")
    proj_arg(sp)
    sp.set_defaults(func=cmd_show)
    return p


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端试跑：把「PM 入口能不能真的推着项目走」变成可复算的断言。

    python examples/replay.py

不依赖 bash，Windows / Linux / macOS 都能直接跑。只写临时目录，不碰仓库。
退出码非 0 表示试跑失败。

两段：
  Part A 机制断言 —— 缺件拦、人工闸口拦、阻塞拦、跳阶段拦住、接管与恢复可用、
                    命令型验收、任务跟踪、阶段化收口、坏状态文件能识别
  Part B 全链路走通 —— 九段真实产物依次过关，直到 close
"""

import csv
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
PM = [sys.executable, str(ROOT / "scripts" / "pm.py")]
ENV = dict(os.environ, PYTHONIOENCODING="utf-8")

passed = 0
failed = 0
ON_WIN = os.name == "nt"


def _c(text, code):
    if not sys.stdout.isatty():
        return text
    return f"\033[{code}m{text}\033[0m"


def ok(label):
    global passed
    passed += 1
    print(f"  {_c('PASS', '32')}  {label}")


def no(label, out=""):
    global failed
    failed += 1
    print(f"  {_c('FAIL', '31')}  {label}")
    for line in (out or "").strip().splitlines()[:8]:
        print(f"        {line}")


def pm(*args):
    return subprocess.run(PM + [str(a) for a in args], cwd=str(ROOT),
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=ENV)


def expect(want, label, *args):
    r = pm(*args)
    got = r.returncode
    if got == want:
        ok(f"{label} → exit {got}")
    else:
        no(f"{label} → 期望 {want} 实得 {got}", (r.stdout or "") + (r.stderr or ""))
    return r


def write(path, text):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def stage_of(root):
    data = json.loads((pathlib.Path(root) / ".pm" / "project.json").read_text(encoding="utf-8"))
    return data["stage"]


def assert_stage(root, want, label):
    got = stage_of(root)
    if got == want:
        ok(f"{label}（阶段 {got}）")
    else:
        no(f"{label}（期望 {want} 实得 {got}）")


def gate_item(root, stage, key, want_pass, label):
    """只看门禁里的某一项，不受同阶段其他缺件干扰。"""
    r = pm("gate", root, "--stage", stage)
    lines = [ln for ln in (r.stdout or "").splitlines() if key in ln]
    if not lines:
        no(f"{label}（门禁没报这一项）", r.stdout)
        return
    line = lines[0]
    hit = ("[PASS]" in line) == want_pass
    detail = line.split("—")[-1].strip() if "—" in line else line.strip()
    ok(f"{label} — {detail}") if hit else no(f"{label} → {line.strip()}")


def assert_contains(text, needle, label):
    if needle in text:
        ok(label)
    else:
        no(label)


TRACKER_HEADER = ["任务ID", "负责人", "截止", "完成标准", "状态", "阶段",
                  "最近更新", "阻塞项", "阻塞责任人", "升级对象", "依赖任务", "备注"]


def write_tracker(path, rows):
    """用 csv.writer 造台账，避免手写逗号数错列导致假失败。"""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(TRACKER_HEADER)
    w.writerows(rows)
    write(path, buf.getvalue())


TMP = pathlib.Path(tempfile.mkdtemp(prefix="pm-replay-"))
try:
    A = TMP / "proj-a"
    B = TMP / "proj-b"
    C = TMP / "proj-c"

    print("== Part A 机制断言 ==")
    pm("init", A, "--name", "视频巡检系统", "--client", "某局",
       "--goal", "200 路视频巡检", "--deadline", "2027-04")
    expect(3, "S0 无产物时 gate 拦截", "gate", A, "--stage", "S0")
    expect(3, "S0 无产物时 advance 拦截", "advance", A)
    assert_stage(A, "S0", "未被空推进")

    out = pm("brief", A).stdout
    assert_contains(out, "intake-brief.md", "brief 给出必产物的绝对路径")
    assert_contains(out, "验收标准", "brief 附验收标准原文")

    write(A / "01-intake" / "intake-brief.md", """# 接单简报
甲方：某局信息中心
目标：建一套视频巡检系统，覆盖 200 路
工期：5 个月，2027-04 交付
决策人：王主任（信息中心主任）
资料源：招标文件 v3、现有平台接口文档
""")
    expect(0, "S0 产物齐备后推进", "advance", A)
    assert_stage(A, "S1", "进入投标阶段")

    write(A / "02-bid" / "tech-proposal.md", """# 技术标
评分办法技术分 60，拆出 23 个采分点，逐点对应章节。
""")
    write(A / "02-bid" / "commitments.md", """# 承诺清单
承诺指标：并发 200 路、识别准确率 92%、响应 <2s、可用率 99.5%
承诺范围：三个前端页面 + 后端接口
承诺交付物：系统、部署手册、操作手册、培训 2 场
""")
    expect(5, "S1 产物齐但无人签字 → 该找人", "advance", A)
    assert_stage(A, "S1", "人工闸口前不推进")
    pm("approve", A, "--gate", "G1", "--by", "李经理(商务)", "--note", "报价 300 万，承诺清单已核")
    expect(0, "G1 批准后推进", "advance", A)
    assert_stage(A, "S2", "进入章程")

    write(A / "03-charter" / "project-charter.md", """# 项目章程
目标：200 路视频巡检，准确率 92%
干系人：王主任（拍板）、张工（技术对接）、李经理（商务）
""")
    expect(3, "章程缺 out-of-scope → 机械拦截", "gate", A, "--stage", "S2")
    with open(A / "03-charter" / "project-charter.md", "a", encoding="utf-8") as f:
        f.write("范围外：不含大屏定制、不含三年运维、不含第三方算法授权费\n"
                "验收口径：试运行 30 天，按四项承诺指标实测\n")
    expect(5, "章程补齐但基线未确认 → 该找人", "gate", A, "--stage", "S2")

    pm("block", A, "--what", "客户不接受试运行 30 天，要求 60 天",
       "--need", "商务与客户谈定试运行期", "--owner", "李经理")
    assert_contains(pm("brief", A).stdout, "未解决阻塞",
                    "brief 会把阻塞写在最显眼处")
    expect(4, "有阻塞时 advance 拒绝", "advance", A)
    out = pm("resume", A).stdout
    assert_contains(out, "客户不接受试运行", "resume 能捞回阻塞现场")
    assert_contains(out, "unblock", "resume 给出唯一下一步")

    pm("unblock", A, "--id", "B1", "--note", "客户同意 30 天 + 10 天观察期")
    expect(5, "阻塞解除后仍卡在 G2", "advance", A)
    pm("approve", A, "--gate", "G2", "--by", "王主任(甲方)",
       "--ref", "邮件 2026-11-20", "--note", "范围与验收口径确认")
    expect(0, "G2 批准后推进", "advance", A)
    assert_stage(A, "S3", "进入需求")

    expect(2, "跳阶段被拒（只能逐段推）", "advance", A, "--to", "S6")

    pm("init", B, "--name", "内部数据平台", "--mode", "internal", "--goal", "内部报表统一")
    assert_stage(B, "S0", "内部立项")
    assert_contains(pm("status", B).stdout, "skip   S1", "内部立项自动跳过投标")
    expect(0, "接管在跑项目", "jump", B, "--to", "S4",
           "--reason", "WBS 与任务卡已在共享盘，张工确认")
    assert_stage(B, "S4", "接管后落到拆解阶段")

    pm("init", C, "--name", "官网改版", "--client", "某公司")
    write(C / "01-intake" / "intake-brief.md", """# 接单简报
甲方：某公司市场部
目标：官网改版
工期：6 周
决策人：赵总
""")
    expect(0, "外部项目跳过投标（有原因）", "skip", C, "--stage", "S1",
           "--reason", "直客委托，无招标")
    expect(0, "S0 推进到已被跳过的 S1", "advance", C)
    expect(3, "跳过投标但无承诺清单 → 仍拦", "gate", C, "--stage", "S1")
    write(C / "02-bid" / "commitments.md", "# 承诺清单\n\n待商务确认后补充。\n")
    expect(3, "承诺清单只有占位符 → 关键词底线仍拦", "gate", C, "--stage", "S1")
    write(C / "02-bid" / "commitments.md", """# 承诺清单（源自客户邮件与三次会议纪要）
承诺指标：首屏 1.5s 内、移动端适配、可用率 99.5%
承诺交付物：改版站点、后台操作手册
""")
    expect(0, "承诺清单齐备（跳过投标无需 G1）", "advance", C)
    assert_stage(C, "S2", "跳过投标后进入章程")

    print("  命令型验收（防自述假绿）：")
    E = TMP / "proj-chk"
    pm("init", E, "--name", "命令验收测试")
    write(E / "01-intake" / "intake-brief.md", """# 接单简报
甲方：某甲方
目标：验证命令型门禁
工期：4 周
决策人：某主任
""")
    check_cmd = ('"%s" -c "import os,sys;sys.exit(0 if os.path.isfile(\'01-intake/ok.flag\') else 1)"'
                 % sys.executable)
    pm("addcheck", E, "--stage", "S0", "--cmd", check_cmd, "--desc", "证据文件必须真实存在")
    expect(3, "自述齐备但命令验不过 → 不放行", "gate", E, "--stage", "S0")
    write(E / "01-intake" / "ok.flag", "")
    expect(0, "命令验过 → 放行", "gate", E, "--stage", "S0")
    expect(0, "登记后可在 checks 里查到", "checks", E)

    print("  任务跟踪：")
    F = TMP / "proj-track"
    pm("init", F, "--name", "跟踪测试")
    write(F / "05-plan" / "task-tracker.csv", """任务ID,负责人,截止,完成标准,状态,阶段,最近更新,阻塞项,阻塞责任人,升级对象,依赖任务,备注
T9,小王,2026-11-15,验收判据全过,阻塞,S5,2026-11-21,等客户素材,吴工,,,素材未到
""")
    pm("task", "sync", F)
    expect(4, "逾期未升级 → tasks 报阻塞", "tasks", F)
    expect(0, "登记升级对象后解除", "task", "set", F, "--id", "T9",
           "--escalate-to", "周总监", "--note", "已书面催办")

    print("  阶段化收口（并行任务不挡本段）：")
    G = TMP / "proj-scope"
    pm("init", G, "--name", "阶段收口测试")
    pm("jump", G, "--to", "S5", "--reason", "直接验收口规则")
    write(G / "05-plan" / "task-tracker.csv", """任务ID,负责人,截止,完成标准,状态,阶段,最近更新,阻塞项,阻塞责任人,升级对象,依赖任务,备注
T1,小李,2026-12-05,首屏 1.5s,完成,S5,2026-11-21,,,,,
T5,小王,2026-12-28,文档清单齐,待办,S6,2026-11-21,,,,,并行启动
""")
    pm("task", "sync", G)
    gate_item(G, "S5", "阶段任务已收口", True, "S6 并行任务未收口不挡 S5 出口")
    pm("task", "set", G, "--id", "T1", "--status", "进行中")
    gate_item(G, "S5", "阶段任务已收口", False, "本阶段任务未收口 → S5 不放行")
    pm("task", "set", G, "--id", "T1", "--status", "完成")
    gate_item(G, "S6", "阶段任务已收口", False, "S6 任务未收口 → S6 不放行")

    print("  三种「没做成」分开记（待人工 / 不适用 / 取消）：")
    H = TMP / "proj-status"
    pm("init", H, "--name", "状态三分测试")
    pm("jump", H, "--to", "S5", "--reason", "直接验台账门禁")
    write_tracker(H / "05-plan" / "task-tracker.csv", [
        ["T1", "小李", "2026-12-05", "首屏 1.5s", "待人工", "S5", "2026-11-22",
         "本环境拍不了", "张三", "周总监", "", "转张三拍摄后改成完成"],
        ["T2", "小王", "2026-12-12", "文档清单齐", "不适用", "S5", "2026-11-22",
         "", "", "", "", "直客委托没有投标阶段"],
        ["T3", "小张", "2026-12-20", "联调无阻塞", "取消", "S5", "2026-11-22",
         "", "", "", "", "业务上决定不做"],
        ["T4", "小王", "2026-12-28", "上线冒烟", "待办", "S5", "2026-11-22",
         "", "", "", "", ""],
    ])
    expect(0, "三分状态台账可同步", "task", "sync", H)
    gate_item(H, "S5", "阶段任务已收口", False, "待人工 + 待办 → S5 不放行")
    assert_contains(pm("tasks", H).stdout,
                    "完成 0，取消 1，待人工 1，不适用 1，未收口 2",
                    "tasks 分列统计：待人工仍算未收口")
    expect(2, "task set 待人工无理由 → 拒绝", "task", "set", H,
           "--id", "T4", "--status", "待人工")
    expect(2, "task set 不适用无理由 → 拒绝", "task", "set", H,
           "--id", "T4", "--status", "不适用")
    expect(0, "task set 不适用带理由 → 接受", "task", "set", H,
           "--id", "T4", "--status", "不适用", "--note", "不在本期交付范围")
    expect(0, "待人工转完成", "task", "set", H, "--id", "T1", "--status", "完成")
    gate_item(H, "S5", "阶段任务已收口", True, "不适用 / 取消不挡出口，待人工收口后放行")
    assert_contains(pm("tasks", H).stdout,
                    "完成 1，取消 1，待人工 0，不适用 2，未收口 0",
                    "tasks 汇总随状态变化正确重算")

    write_tracker(TMP / "bad-na.csv", [
        ["T9", "小王", "2026-12-28", "做完", "不适用", "S5", "2026-11-22",
         "", "", "", "", ""],
    ])
    expect(3, "台账里不适用无理由 → sync 拒绝", "task", "sync", H,
           "--file", str(TMP / "bad-na.csv"))
    write_tracker(TMP / "bad-manual.csv", [
        ["T9", "小王", "2026-12-28", "做完", "待人工", "S5", "2026-11-22",
         "", "", "", "", ""],
    ])
    expect(3, "台账里待人工无理由 → sync 拒绝", "task", "sync", H,
           "--file", str(TMP / "bad-manual.csv"))

    write(TMP / "bad-stage.csv", """任务ID,负责人,截止,完成标准,状态,阶段
T1,小李,2026-12-05,首屏,完成,第5段
""")
    expect(3, "台账阶段写法非法 → sync 拒绝", "task", "sync", G, "--file",
           str(TMP / "bad-stage.csv"))

    print("  坏状态文件：")
    bak = (A / ".pm" / "project.json").read_text(encoding="utf-8")
    write(A / ".pm" / "project.json",
          '{"schema":"pm/1","stage":"S99","gates":{},"done":[],"skipped":{},"blockers":[]}')
    expect(2, "未知阶段被判非法", "check", A)
    write(A / ".pm" / "project.json", "not json")
    expect(2, "非法 JSON 被识别", "status", A)
    write(A / ".pm" / "project.json", bak)

    print()
    print("== Part B 全链路走通（九段，含三个人工闸口）==")
    D = TMP / "proj-d"
    pm("init", D, "--name", "客户门户改版", "--client", "某零售集团",
       "--goal", "门户改版上线", "--deadline", "2027-02", "--budget", "80 万")
    for sub in ("01-intake", "02-bid", "03-charter", "04-requirements",
                "05-plan", "06-build", "07-docs", "08-acceptance", "09-closure"):
        (D / sub).mkdir(parents=True, exist_ok=True)

    write(D / "01-intake" / "intake-brief.md", """# 接单简报
甲方：某零售集团 数字化部
目标：门户改版，提升移动端转化
工期：2027-02 前上线
决策人：周总监
预算：80 万
""")
    pm("advance", D)

    write(D / "02-bid" / "tech-proposal.md", """# 技术方案
12 个采分点逐条响应，架构为前后端分离 + CDN。
""")
    write(D / "02-bid" / "commitments.md", """# 承诺清单
承诺指标：首屏 1.5s、移动端 LCP 2.5s、可用率 99.5%
承诺范围：首页、商品页、会员中心
承诺交付物：站点、后台、操作手册
""")
    pm("approve", D, "--gate", "G1", "--by", "陈总(公司)", "--note", "报价 80 万")
    pm("advance", D)

    write(D / "03-charter" / "project-charter.md", """# 项目章程
目标：门户改版上线，三项承诺指标达标
干系人：周总监（拍板）、吴工（技术）、陈总（商务）
范围外：不含小程序改造、不含内容运营
验收口径：上线后连续 7 天监测指标达标，逐条对照承诺
""")
    pm("approve", D, "--gate", "G2", "--by", "周总监(甲方)", "--note", "范围确认")
    pm("advance", D)

    write(D / "04-requirements" / "requirements.md", """# 需求规格
R1 首页改版：首屏 1.5s 内可交互（验收判据：EARS 句式 + 实测）
R2 商品页：移动端 LCP ≤2.5s（验收判据：Lighthouse 实测）
未决问题：会员中心是否保留旧入口 —— 待周总监答复（11-25）
""")
    pm("advance", D)

    write(D / "05-plan" / "wbs.md", """# WBS
T1 首页重构 / T2 商品页重构 / T3 联调 / T4 上线
T5 交付文档包（与开发并行，落 S6）
客户侧依赖与环境合并成一份：见 env-checklist.md
""")
    write(D / "05-plan" / "task-tracker.csv", """任务ID,负责人,截止,完成标准,状态,阶段,最近更新,阻塞项,阻塞责任人,升级对象,依赖任务,备注
T1,小李,2026-12-05,首屏 1.5s,待办,S5,2026-11-21,,,,,含动效
T2,小张,2026-12-12,LCP 2.5s,待办,S5,2026-11-21,,,,T1,
T3,小李,2026-12-20,联调无阻塞缺陷,待办,S5,2026-11-21,,,,T2,等客户网络
T4,小王,2026-12-28,上线后冒烟全通,待办,S5,2026-11-21,,,,T3,
T5,小王,2027-01-25,文档清单齐且逐份有验收人,待办,S6,2026-11-21,,,,,S5 期间并行启动
""")
    write(D / "05-plan" / "env-checklist.md", """| 项 | 责任人 | 截止 | 验证方法 | 结果 |
| 服务器/云资源 | 吴工 | 12-01 | ssh 看规格 | 待办 |
| 网络与白名单 | 吴工 | 12-01 | curl 通 | 待办 |
| 域名与证书 | 客户 | 12-05 | https 无告警 | 待办 |
| 中间件 | 吴工 | 12-03 | ping 通 | 待办 |
| 数据库 | 吴工 | 12-03 | 连接串可连 | 待办 |
| 账号权限 | 吴工 | 12-01 | 能重启服务 | 待办 |
| 客户数据与联调窗口 | 张工 | 12-20 | 联调通过 | 待办 |
""")
    expect(3, "台账未同步 → S4 不放行", "gate", D, "--stage", "S4")
    pm("task", "sync", D)
    expect(0, "台账同步后 S4 通过", "gate", D, "--stage", "S4")
    expect(0, "S4 → S5", "advance", D)

    write(D / "06-build" / "test-report.md", """# 测试报告
47 条用例，通过 45，失败 2（低优先级兼容）
结论：可上线。证据：reports/ut-2027-01-18.html
""")
    write(D / "06-build" / "release-record.md", """# 发布记录
版本：v1.2.0（commit 7c1d9aa）
目标环境：生产 cn-east-1
部署时间：2027-01-18 22:10
回滚：上一版 v1.1.3，脚本 release/rollback.sh，预发演练 3 分钟恢复
冒烟：健康检查 200，登录链路通，证据 reports/smoke-0118.log
未完成：无
""")
    expect(3, "发布记录缺执行人 → 不放行", "gate", D, "--stage", "S5")
    with open(D / "06-build" / "release-record.md", "a", encoding="utf-8") as f:
        f.write("执行人：小李\n")
    expect(3, "记录补齐但本阶段任务未收口 → 仍不放行", "gate", D, "--stage", "S5")
    for t in ("T1", "T2", "T3", "T4"):
        pm("task", "set", D, "--id", t, "--status", "完成")
    expect(0, "S5 任务收口后通过（T5 在 S6 不算）", "gate", D, "--stage", "S5")
    expect(0, "S5 → S6", "advance", D)

    write(D / "07-docs" / "doc-index.md", """# 文档索引
部署手册（读者：客户运维，验收人：吴工）
操作手册（读者：客户运营，验收人：周总监）
测试报告（读者：吴工，验收人：吴工）
缺口清单：培训材料待排期，责任人 陈总
""")
    write(D / "07-docs" / "gap-list.md", """# 缺口清单
培训材料 —— 缺，责任人 陈总，截止 01-25
""")
    expect(3, "文档齐但 T5 未收口 → S6 不放行", "gate", D, "--stage", "S6")
    pm("task", "set", D, "--id", "T5", "--status", "完成")
    expect(0, "T5 收口后 S6 通过", "gate", D, "--stage", "S6")
    expect(0, "S6 → S7", "advance", D)

    write(D / "08-acceptance" / "acceptance-matrix.md", """# 验收对照表
承诺 1 首屏 1.5s —— 实测 1.32s —— 通过 —— 证据：报告 P3
承诺 2 LCP 2.5s —— 实测 2.41s —— 通过 —— 证据：报告 P4
遗留：兼容性问题 2 项，不影响本期验收，承诺 2 周内修复
""")
    write(D / "08-acceptance" / "acceptance-report-signed.md", """# 验收报告（签字）
结论：通过。签字人 周总监，2027-02-03，扫描件 acceptance-signed.pdf
""")
    expect(5, "验收报告在但未记 G5 → 该找人", "advance", D)
    pm("approve", D, "--gate", "G5", "--by", "周总监(甲方)",
       "--ref", "签字扫描件 2027-02-03", "--note", "验收通过，遗留 2 项不影响本期")
    pm("advance", D)

    write(D / "09-closure" / "retro.md", """# 复盘
工期偏差 +9 天，原因：CDN 备案比估算晚 9 天，信号在第 1 周已出现但未升级
教训：客户侧依赖要提前两周催办
""")
    write(D / "09-closure" / "payment-record.md", """# 回款记录
首款 40% 2026-12-01 到账；尾款 60% 验收后 15 个工作日内，预计 2027-02-24
""")
    expect(0, "S8 门禁通过", "gate", D, "--stage", "S8")
    expect(0, "项目收口", "close", D, "--note", "验收通过，尾款在途")
    assert_contains(pm("status", D).stdout, "closed", "收口后状态为 closed")
    try:
        stage_of(D)
        ok("状态文件仍可解析")
    except Exception:  # noqa: BLE001
        no("状态文件损坏")

    print()
    print("----------------------------------------")
    print(f"PASS {passed}   FAIL {failed}")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

sys.exit(0 if failed == 0 else 1)

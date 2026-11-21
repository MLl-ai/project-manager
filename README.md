# project-manager

项目驱动入口：持有项目状态、逐段派活、机械验证交接物、遇人闸口停下、断点续跑。

与 `skill-router` 里 `workflows/project-lifecycle` 的分工：那是**流程说明**（看完知道顺序），这是**驱动器**（记着项目走到哪、下一步干什么、谁欠什么）。

## 安装

技能必须出现在技能清单里才会被调用。Windows 上建目录联接（不需要管理员权限）：

```powershell
New-Item -ItemType Junction -Path "$env:USERPROFILE\.workbuddy\skills\project-manager" -Target "D:\mll\skills\project-manager"
```

macOS / Linux：

```bash
ln -s /d/mll/skills/project-manager ~/.workbuddy/skills/project-manager
```

装完需要让技能清单重新扫描（重启客户端或新开会话）。验证：

```bash
head -3 ~/.workbuddy/skills/project-manager/SKILL.md
```

## 快速开始

```bash
python scripts/pm.py init <项目根> --name "项目名" --client "甲方" --goal "目标" --deadline "2027-04"
python scripts/pm.py resume <项目根>     # 我在哪、谁在等我、下一步
python scripts/pm.py gate   <项目根>     # 差什么
python scripts/pm.py brief  <项目根>     # 派什么（输出即委托书）
python scripts/pm.py task sync <项目根>  # 任务台账进状态
python scripts/pm.py tasks  <项目根>     # 逾期/阻塞/升级一屏看完
python scripts/pm.py advance <项目根>    # 过门禁才推进
```

## 自测

```bash
python examples/replay.py  # 57 条断言：拦截、闸口、阻塞、跳过、接管、恢复、台账跟踪、阶段化收口、九段走通
```

## 文件

| 文件 | 是什么 |
|---|---|
| `SKILL.md` | 入口正文：主循环、九段、闸口、自动边界、反模式 |
| `references/protocol.md` | 状态 schema、阶段表、命令、退出码 |
| `references/stages.md` | 每段真正要拿到什么、最容易翻的车 |
| `scripts/pm.py` | 状态机与门禁，纯标准库，无外部依赖 |
| `templates/` | 交接单、闸口记录、任务台账 CSV 模板、环境清单模板 |
| `examples/replay.py` | 端到端试跑，可反复复算（纯 Python，无需 bash） |

状态写在项目里的 `.pm/`，不写在本目录——技能包要能整个拷走。

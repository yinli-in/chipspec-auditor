# ChipSpec-Auditor

> 基于芯片原厂手册规范（`ChipSpec`）的嘉立创EDA 原理图与 PCB 布局联合体检 AI Agent Skill  
> 参赛话题：`#嘉立创EDA AI生态热身赛`

## 项目简介

常规 EDA 的 ERC / DRC 只能检查“线有没有连、间距够不够”，无法逐颗芯片核验原厂芯片手册（Datasheet）中的电路约束与 PCB **Layout Guidelines**（如 LDO/DCDC 输入输出及自举电容离芯片焊盘过远、反馈分压电阻算错输出电压、USB-UART 的 `V3`/`VCC` 退耦违例、无线模组天线净空区违例等）。

**ChipSpec-Auditor** 是一款面向嘉立创EDA专业版（`lceda-pro` CLI 与 `.eprj3` 工程）的开源 **Agent Skill + 本地确定性审计引擎**，与嘉立创自带 **CBB 复用模块** 互补（CBB 管复用，本项目管按原厂手册验货），且**不限制板框形状、层数或整板器件数量**：

- **零猜测识别**：优先通过立创 C 编号（`Supplier Part`）和制造商料号识别 IC，按「封装 + 焊盘号」定义引脚，顺着焊盘级网表拓扑匹配外围器件，绝不靠位号或网名瞎猜。
- **双路数据融合**：离线解析 `.eprj3` / `.epcb2` 提取器件料号、阻容值与自带 Datasheet 链接；在线调用 `lceda-pro` CLI 读取已应用旋转的精确焊盘绝对坐标、网络与 DRC，并直接高亮跳转定位违规点。
- **严格三态输出**：每条检查输出 `PASS` / `FAIL` / `UNKNOWN` 及原厂手册出处；信息缺失或拓扑多义时如实报 `UNKNOWN`，由大模型结合上下文给出中文整改建议与复核指引。

## 环境要求

- **Python 3.10+**（核心引擎零第三方依赖，仅使用 Python 标准库）
- **嘉立创EDA专业版桌面客户端 v4.1.118+**（已在 `v4.1.126` 实测通过；离线模式可仅解析本地 `.eprj3` 文件）
- 任意支持 `SKILL.md` 的 AI Agent 宿主（Antigravity、Claude Code、Codex、嘉立创 Agent 等）

## 快速开始

```bash
# 1. 校验内置 ChipSpec 规范包
python -m chipspec_auditor validate-specs

# 2. 探测本机嘉立创EDA CLI 状态
python -m chipspec_auditor detect

# 3. 对本地 .eprj3 工程执行体检（默认优先离线+在线融合，加 --offline 仅离线解析）
python -m chipspec_auditor audit --project "C:/path/to/MyBoard/MyBoard.eprj3"

# 4. 在线联调并在嘉立创EDA窗口高亮首个违规网络与定位坐标
python -m chipspec_auditor audit --project "C:/path/to/MyBoard/MyBoard.eprj3" --highlight

# 5. 运行自动化单元测试
python -m unittest discover -s tests -v
```

> 注：在仓库根目录运行前，如未安装包可先设置 `PYTHONPATH=src`（或执行 `pip install -e . --no-build-isolation`）。

## 目标验收表

详见 [ACCEPTANCE.md](./ACCEPTANCE.md)（持续随开发里程碑更新实测证据与完成度）。

## 目录结构

```text
chipspec-auditor/
├── SKILL.md                  # AI Agent 技能说明书
├── ACCEPTANCE.md             # 带权重的立项目标验收表
├── schemas/                  # ChipSpec JSON Schema 定义
├── chipspecs/                # 经人工校审、带手册出处的芯片规范包
├── src/chipspec_auditor/     # 离线 .eprj3 解析、CLI 桥接与三态体检引擎
├── tests/                    # 正常/埋坑/异常场景自动化测试
└── benchmarks/               # 多模型横向实测矩阵与运行日志
```

## 开源协议

MIT License，详见 [LICENSE](./LICENSE)。

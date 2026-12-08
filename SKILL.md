---
name: chipspec-auditor
description: >-
  Audit JLCEDA Pro / EasyEDA Pro (.eprj3) schematics and PCB layouts against
  manufacturer datasheet specifications (ChipSpec packs) using deterministic
  pad-level netlist topology matching and live lceda-pro CLI geometry/highlight
  integration. Trigger when the user asks to audit a board against chip
  datasheets, check decoupling/layout rules, verify LDO/DCDC/USB-UART/MCU
  circuits in EasyEDA, or draft a new ChipSpec from datasheet sections.
---

# ChipSpec-Auditor Skill

本技能指导 AI Agent 驱动本地确定性脚本与嘉立创EDA专业版 CLI（`lceda-pro`），对真实 `.eprj3` 工程执行**有原厂手册依据的原理图与 PCB 布局联合体检**。

## 核心工作铁律（禁止违反）

1. **绝不凭记忆编造引脚、距离或手册条文**：所有器件识别、焊盘距离和电气连接必须先运行本地确定性引擎 `chipspec_auditor` 获取 JSON 证据，再基于证据做解释与整改建议。
2. **绝不掩盖 `UNKNOWN`**：遇到缺失立创 C 编号、缺失电容值/耐压、或拓扑多义时，引擎会输出 `UNKNOWN`；Agent 必须明确告知用户缺失字段，不得强行改成 `PASS` 或 `FAIL`。
3. **写操作需用户确认**：高亮（`highlightNet`）和跳转视野（`navigateToCoordinates`）属于无损视图操作可直接执行；任何修改原理图/PCB 图元的操作必须先汇报修改方案并获得用户确认。
4. **Windows 输出注意**：不要在 PowerShell 中直接用 `$x = & lceda-pro ...` 捕获输出，统一通过本仓库的 Python CLI 桥接器执行。

## 标准执行流程

### 1. 环境探测与规范包校验
```bash
PYTHONPATH=src python -m chipspec_auditor validate-specs
PYTHONPATH=src python -m chipspec_auditor detect
```

### 2. 执行工程联合体检
- 当工程位于嘉立创EDA 项目目录且客户端可用时（在线精确焊盘坐标 + 可选画布高亮）：
  ```bash
  PYTHONPATH=src python -m chipspec_auditor audit --project "<path/to/board.eprj3>" --json
  ```
- 若需要直接在窗口内高亮首个违规点：追加 `--highlight`。
- 若客户端未运行或工程路径在项目目录外：自动降级或手动加 `--offline` 执行离线 `.eprj3` 体检，并在报告中清晰说明当前为离线模式（坐标若存在非零旋转时需在在线模式复核）。

### 3. 解读结果与给出整改闭环
拿到体检 JSON 后，按以下结构向用户汇报：
- **摘要**：命中芯片清单、`PASS / FAIL / UNKNOWN` 数量统计、运行模式（在线精确 / 离线降级）。
- **逐项 `FAIL` 定位**：列出位号、立创 C 编号、实测值（毫米距离/反算电压）、违反的原厂手册章节出处，以及具体可执行的改线/挪件建议。
- **逐项 `UNKNOWN` 核查提示**：说明缺失信息或歧义拓扑，给出候选判断请用户确认。
- **整改后复检**：用户按建议修改并保存后，再次运行 `audit` 验证 `FAIL` 归零，输出前后对比。

### 4. 扩展新芯片（ChipSpec 起草流）
当板子上出现尚未内置的芯片时，向用户索取该芯片手册的「Pin Configuration」「Typical Application」与「Layout Guidelines」段落，按 `schemas/chipspec.schema.json` 生成候选 JSON 草稿并标注手册版本与章节，运行 `validate-specs` 通过后提示用户人工核对再入库。

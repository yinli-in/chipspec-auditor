# ChipSpec-Auditor

> 基于原厂芯片手册证据链与确定性几何/拓扑工具箱的嘉立创EDA 原理图与 PCB 布局联合体检工具（MCP Server + CLI + AI Agent Skill）  
> 参赛话题：`#嘉立创EDA AI生态热身赛`

## 项目简介

常规 EDA 的 ERC / DRC 只会查“线通不通、间距够不够”，但真正导致板子起不来、电源发烫、比较器没高电平或晶振停振的，往往是违背了**芯片原厂手册（Datasheet）里的外围约束与 PCB 布局指南**：比如稳压器 `EN` 脚悬空导致下游断电、开漏输出直连 MCU 忘了加上拉、去耦/复位电容离芯片焊盘过远、高速走线或铺铜闯入晶振净空区。

**ChipSpec-Auditor** 是一套面向嘉立创EDA专业版（`lceda-pro` CLI 与 `.eprj3` 工程）的开源 **确定性测量工具箱 + 原厂手册证据链审查 Skill / MCP Server**，与嘉立创自带 **CBB 复用模块**天然互补（CBB 管复用，本项目管按手册验货），且**不限制板框形状、层数或整板器件数量**：

- **零型号硬编码的整板盲扫**：直接解析真实 `.eprj3` 目录与新版 `.epro2` 归档（自动合并 `*.esch2` 原理图符号引脚名与 `.epcb2` PCB 物理走线/过孔/铺铜/圆形及凹多边形净空区），自动过滤 `DNP` / `NC` / `空贴` / `Add into BOM=No` 占位件、解析欧标/毫欧/EIA 阻容值并追踪磁珠隔离模拟电源与总线多跳终端，按通用电气角色自动发现整板待查任务，不依赖提前手写“芯片规则库”。
- **把测量和引文全部交给确定性代码**：焊盘精确测距、2-hop 外围电路追踪、精确圆形/凹多边形物理净空侵入扫描、原厂 PDF 检索/批量翻页（自动清洗 `\uE000-\uF8FF` 不可见字体字符）全由本地工具完成；最终报告里的手册原文由代码按页码锚点从真实 PDF 逐字回填，并强制校验**原厂手册要求 / 工具工程基线 / 工具实测数据**三栏分立，杜绝幻觉与瞎编。
- **防误报、拒答红线与一键可视化报告**：内置并联去耦保护（高频小电容 `<=100nF` 在 `5.0mm` 内 + 储能电容在 `10.0mm` 内不误报）与 2-hop 灌电流 LED 拓扑识别；手册未明确规定的项强制输出 `NOT_IN_DATASHEET`；内置零第三方依赖的 `render-report`，一键把三栏 JSON 与改板 diff 渲染为带彩色状态徽章与筛选按钮的**单文件离线 HTML / Markdown 报告**。
- **双形态零漂移交付**：内置零外部框架依赖的 **JSON-RPC 2.0 MCP Server（stdio）** 与 **CLI**，与无头多模型评测脚本 `eval_runner.py` 强制共用同一份 `tool_registry.py`（11 个统一工具与 JSON Schema）；支持在线调用 `lceda-pro` 在画布中直接高亮违规网络、跳转视野，并在改板后输出毫米级 `diff_audit_snapshots` 复检对比。

## 实测亮点（低成本小模型追平旗舰模型）

在包含 4 颗真实芯片（TLV75733PDBVR、双 LM393BIDR、STM32G070CBT6）、5 个真实故障、3 个防误报陷阱电路和 2 条拒答红线的**无人工清单整板盲扫**评测中（详见 [benchmarks/README.md](./benchmarks/README.md)）：

| 方案 / 模型 | 真 Bug 检出 | 陷阱电路误报 | 单轮工具调用 | PDF 原文代码回填 | 3 轮 FAIL 一致率 (Jaccard) |
| --- | :---: | :---: | :---: | :---: | :---: |
| 早期 5 条硬编码规则原型 | 2/5 | 1/3（误伤并联去耦） | — | 无 | — |
| **新范式盲扫 — Gemini Flash（3 轮独立）** | **5/5（全 3 轮）** | **0/3** | **12 次** | **30/30（100%）** | **1.000** |
| **新范式盲扫 — OpenAI Codex CLI（跨厂商对照）** | **4/5** | **0/3** | **12 次** | 7/8（顺手抓出 `\uF020` 边界已修） | 跨厂商 4 轮均值 **0.900** |

## 环境要求

- **Python 3.10+** 与 **PyMuPDF**（`pip install pymupdf`，已在 `pyproject.toml` 声明；MCP Server 与无头 HTTP 评测器均使用 Python 标准库，零额外框架依赖）
- **嘉立创EDA专业版桌面客户端 v4.1.118+**（已在 `v4.1.126` 实测通过；离线模式无需打开客户端即可解析 `.eprj3` 与 `.json` 快照）
- 任意支持 MCP 或 `SKILL.md` 的 AI Agent 宿主（Antigravity、Codex CLI、Claude Code、嘉立创 Agent 等，**无需额外购买 API Key**）

## 快速开始（30 秒离线复现公开样例）

```bash
# 安装依赖（或本地可编辑安装）
pip install -e .

# 1. 对公开样例 1 执行零硬编码整板盲扫
python -m chipspec_auditor discover --project examples/case1_power_ldo_faults/before_faults.json

# 2. 单次打包查证多颗 IC（含并联去耦保护、浮空 EN 下游负载追踪与去重 PDF 目录）
python -m chipspec_auditor inspect-ic --project examples/case1_power_ldo_faults/before_faults.json --designators U1,U9 --pdf-dir examples/sample_pdfs

# 3. 校验三栏报告结构并从离线 PDF 逐字回填原文
python -m chipspec_auditor hydrate --draft examples/case1_power_ldo_faults/sample_draft_report.json --pdf-dir examples/sample_pdfs --out /tmp/case1_hydrated.json

# 4. 改板后毫米级复检对比（精确输出 delta_mm 与问题清零状态）
python -m chipspec_auditor diff-snapshots --before examples/case1_power_ldo_faults/before_faults.json --after examples/case1_power_ldo_faults/after_fixed.json > /tmp/case1_diff.json

# 5. 一键渲染单文件离线可视化 HTML / Markdown 三栏报告（附改板对比块）
python -m chipspec_auditor render-report --report /tmp/case1_hydrated.json --diff /tmp/case1_diff.json --out /tmp/case1_report.html
python -m chipspec_auditor render-report --report /tmp/case1_hydrated.json --diff /tmp/case1_diff.json --out /tmp/case1_report.md

# 6. 对真实 .eprj3 工程在嘉立创EDA画布高亮并跳转定位
python -m chipspec_auditor highlight --project "C:/path/to/MyBoard/MyBoard.eprj3" --net "+3V3" --x-mil 422.8 --y-mil 0.0

# 7. 运行全量自动化单元测试（含 MCP stdio 进程间端到端测试）
PYTHONPATH=src python -m unittest discover -s tests -v
```

更多公开样例（电源 LDO、双比较器 2-hop 陷阱、MCU 复位与晶振物理净空区）见 [examples/README.md](./examples/README.md)。

## 多宿主 MCP 极简接入配置

仓库自带标准 stdio MCP Server（`python -m chipspec_auditor mcp-serve`，同时兼容换行 NDJSON 与 `Content-Length` 两种帧协议），配合根目录 [SKILL.md](./SKILL.md) 即可直接接入主流宿主：

- **Antigravity / Claude Desktop（`mcp_config.json`）**：
  ```json
  {
    "mcpServers": {
      "chipspec-auditor": {
        "command": "python",
        "args": ["-m", "chipspec_auditor", "mcp-serve"],
        "env": { "PYTHONPATH": "/path/to/chipspec-auditor/src" }
      }
    }
  }
  ```
- **OpenAI Codex CLI（`~/.codex/config.toml`）**：
  ```toml
  [mcp_servers.chipspec-auditor]
  command = "python"
  args = ["-m", "chipspec_auditor", "mcp-serve"]
  env = { PYTHONPATH = "/path/to/chipspec-auditor/src" }
  ```
- **Claude Code**：
  ```bash
  claude mcp add chipspec-auditor -e PYTHONPATH=/path/to/chipspec-auditor/src -- python -m chipspec_auditor mcp-serve
  ```

## 目标验收表

详见 [ACCEPTANCE.md](./ACCEPTANCE.md)。

## 目录结构

```text
chipspec-auditor/
├── SKILL.md                  # 标准化 AI Agent 审查技能说明书（含多宿主接入指南）
├── ACCEPTANCE.md             # 带权重的立项目标验收表与验证命令
├── src/chipspec_auditor/
│   ├── eprj3_parser.py       # 离线 .eprj3/.epro2 解析（合并 *.esch2 引脚名、DNP 标记与精确圆形/多边形净空）
│   ├── value_parser.py       # 欧标/后缀/毫欧/EIA 阻容值与中英文 DNP 标记解析器
│   ├── discovery.py          # 零型号硬编码整板盲扫、DNP 排除、磁珠模拟轨、多 IC 打包与毫米级 diff_audit_snapshots
│   ├── keepout.py            # 精确圆形/凹多边形/矩形 PCB 物理净空扫描与报告级 diff_audit_reports
│   ├── pdf_tools.py          # 原厂 PDF 下载缓存、PUA/控制字符清洗、去重目录、全文搜索、多页读取与逐字提取
│   ├── report_hydrator.py    # 强制三栏结构 + 状态枚举 + 防虚假归因校验 + PDF 原文代码回填器
│   ├── report_renderer.py    # 零第三方依赖的单文件离线 HTML / Markdown 三栏可视化报告渲染器
│   ├── cli_bridge.py         # 嘉立创EDA专业版 lceda-pro CLI 在线融合与画布高亮跳转
│   ├── tool_registry.py      # MCP / CLI / 无头评测器共享的 11 个统一工具定义与 JSON Schema 注册表
│   ├── mcp_server.py         # 零第三方框架依赖的 JSON-RPC 2.0 MCP stdio 服务
│   ├── cli.py                # 统一命令行入口
│   └── eval_runner.py        # 零依赖 OpenAI 兼容无头多模型评测脚本
├── examples/                 # 3 组公开可复现前后对比样例 + 离线测试 PDF
├── benchmarks/               # 多模型与范式 PK 实测汇总数据及报告
├── chipspecs/ & schemas/     # 兼容保留的内置快速预检规范包
└── tests/                    # 全量确定性单元测试与 MCP 端到端测试
```

## 开源协议

MIT License，详见 [LICENSE](./LICENSE)。

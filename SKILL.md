---
name: chipspec-auditor
description: >-
  Datasheet-evidence-chain schematic and PCB layout auditor for JLCEDA Pro /
  EasyEDA Pro (.eprj3, native .epro2 archives, and portable JSON snapshots).
  Provides 11 unified MCP Server and CLI tools for zero-hardcoding whole-board
  discovery (power/DNP/charge-pump/USB-C/I2C/UART/CAN/RS485/SPI/crystal),
  batched multi-IC topology and capacitor-distance measurement, exact circular
  and concave-polygon physical keepout scanning, anti-cheat verbatim PDF quote
  backfilling, offline HTML/Markdown 3-column report rendering, live EDA canvas
  highlighting, and millimeter-level before/after fix verification. Trigger when
  the user asks to audit a PCB/schematic against chip datasheets, check
  decoupling/reset/enable/open-collector/keepout/UART/crystal rules in EasyEDA,
  highlight failing nets, or verify post-fix layout changes.
---

# ChipSpec-Auditor Skill

- 本技能指导 AI Agent 通过**同一套确定性工具箱**（11 个统一工具，支持 **MCP Server** 或 **CLI** 双形态，零额外 API Key），对嘉立创EDA专业版（`lceda-pro` / `.eprj3` / `.epro2`）工程执行**原厂手册证据链驱动的原理图 + PCB 物理布局盲审**，生成离线三栏可视化 HTML/Markdown 报告，并在画布中高亮定位、复检闭环。

## 必须死守的 4 条工程铁律

1. **所有测量与引文必须出自工具，严禁凭记忆编造**：
   - 引脚连接、2-hop 外围拓扑、电容焊盘距离、物理净空侵入全部来自本地确定性工具；
   - 手册原文**严禁模型自行背诵或改写**，必须提交 `(pdf_id, datasheet_page, quote_anchor)` 交由 `hydrate_audit_report` 从真实 PDF 逐字回填校验。
2. **严格三栏分立（禁止把工程基线嫁祸给原厂手册）**：
   - 每条审查结论必须明确分清三栏：`datasheet_requirement`（原厂手册实际说的定性/定量要求）、`engineering_baseline`（工具可配置工程阈值，如局部去耦 `5.0mm`、并联储能 `10.0mm`、复位电容 `5.0mm`，不适用时填 `null`）、`tool_evidence`（确定性工具实测数据）。
   - 若手册只写“as close as possible”而工具按 `5.0mm` 标出 `EXCEEDS_BASELINE`，**绝不允许**写“原厂手册规定了 5.0mm”。
3. **并联去耦保护与 2-hop 拓扑核查（零误报红线）**：
   - 电源脚存在多颗并联去耦电容且满足“高频小电容 `<=100nF` 在 `5.0mm` 内 + 储能电容在 `10.0mm` 内”时，工具输出 `WITHIN_BASELINE (parallel_decoupling_ok=true)`，不得误判为超距。
   - 开漏/集电极开路输出脚（如比较器 `OUT`）必须查 2-hop 拓扑：若经限流电阻 + LED 灌电流接电源轨（低电平点亮）属于合法灌电流拓扑，不得误判为缺少上拉。
4. **严格四态输出与拒答红线**：
   - 每条结论的状态只能是 `PASS` / `FAIL` / `NOT_IN_DATASHEET` / `UNKNOWN`；
   - 若所给 PDF 手册未明确规定某项外围规则（如未用通道接法、BOOT0 外部终接要求），必须如实标 `NOT_IN_DATASHEET`，严禁脑补通用常识充当手册要求。

## 标准盲审工作流（低调用次数、低 Token）

无论在 MCP 模式还是 CLI 模式，均按以下 **5 步**执行（实测整板 4 颗 IC 仅需 ~12 次工具调用）：

### 第 1 步：零硬编码整板盲扫（1 次调用）
- **MCP**: `discover_board(project="<path/to/board.eprj3>")`
- **CLI**: `PYTHONPATH=src python -m chipspec_auditor discover --project "<path/to/board.eprj3>"`
- 自动获取整板全部 IC 列表、自动发现的待查任务 ID、物理净空区扫描结果及工程基线配置。

### 第 2 步：多 IC 打包查证 + PDF 缓存（1 次打包调用）
- 如需下载原厂 PDF，对带 `datasheet_url` 的 IC 调用 `fetch_and_cache_datasheet(url, pdf_dir, pdf_id)`（支持直链 PDF 和立创商城 HTML 页自动提取 `atta.szlcsc.com` PDF）。
- 用**单次**打包调用一次性拉取所有目标 IC 的引脚映射、2-hop 子图、电容距离基线、稳压器浮空 `EN` 下游活跃负载 IC 以及**按 `pdf_id` 去重的精简 PDF 目录**：
  - **MCP**: `inspect_ic_context(project="...", designators=["U1","U6","U7","U9"], pdf_dir="...")`
  - **CLI**: `PYTHONPATH=src python -m chipspec_auditor inspect-ic --project "..." --designators U1,U6,U7,U9 --pdf-dir "..."`

### 第 3 步：按需精准翻阅原厂手册 PDF
- 先看上一步返回的 `deduplicated_pdf_toc_index`（有书签看 `toc_matches`，无书签看 `toc_fallback_keyword_pages`；若出现 `warning: "SCANNED_OR_NO_EXTRACTABLE_TEXT_PDF"` 或缺少 PDF 文件，则对应 IC 直接优雅降级为 `UNKNOWN`，`pdf_id: null`，严禁编造引文）。
- 按需精准检索与**单次多页批量读取**（自动清洗 `\uE000-\uF8FF` 不可见字符，多词搜索自动支持同页全词回退）：
  - **MCP**: `search_pdf_pages(pdf_dir, pdf_id, query)` / `read_pdf_pages(pdf_dir, pdf_id, pages=[17, 19, 20])`
  - **CLI**:
    ```bash
    PYTHONPATH=src python -m chipspec_auditor search-pdf --pdf-dir "<pdf_dir>" --pdf-id "<pdf_id>" --query "decoupling capacitor"
    PYTHONPATH=src python -m chipspec_auditor read-pdf --pdf-dir "<pdf_dir>" --pdf-id "<pdf_id>" --pages 8,9,22
    ```
- 若需扫描自定义净空区域，调用 `inspect_region_keepout`（CLI: `keepout --project ... --x1 ... --y1 ... --x2 ... --y2 ... --layers 1,2`）。注意 `has_hard_intrusion: false` 且铺铜标为 `is_outer_pour_boundary_only: true` 时仅代表整板铺铜外框覆盖，勿盲目误报。

### 第 4 步：三栏校验与 PDF 原文代码回填（必跑门禁）
- 将全部结论按以下**标准三栏草稿 JSON 结构**写入文件：
  ```json
  {
    "board_name": "board_name",
    "findings": [
      {
        "task_id": "U1_PIN5_OUT_DECOUPLING",
        "status": "PASS | FAIL | NOT_IN_DATASHEET | UNKNOWN",
        "pdf_id": "CHIP_PDF_ID_OR_NULL",
        "datasheet_page": 8,
        "quote_anchor": "short exact phrase copied from read-pdf output (or null)",
        "datasheet_requirement": "What the datasheet actually says (NEVER put 5.0mm tool baseline here)",
        "engineering_baseline": {"metric": "local_decoupling_max_mm", "limit_mm": 5.0, "source": "tool_engineering_baseline"},
        "tool_evidence": {"nearest_cap": "C2", "distance_mm": 8.2, "flag": "EXCEEDS_BASELINE"},
        "reasoning": "Keep datasheet wording and tool engineering baseline strictly separate."
      }
    ]
  }
  ```
- 调用校验与回填门禁：
  - **MCP**: `hydrate_audit_report(draft_path, pdf_dir, out_path)`
  - **CLI**: `PYTHONPATH=src python -m chipspec_auditor hydrate --draft "<draft.json>" --pdf-dir "<pdf_dir>" --out "<final.json>"`
- 确认 `validation_passed == true`、`failed == 0`、`schema_errors == []`、`honesty_errors == []` 后，可一键渲染单文件离线可视化报告供工程师/评委直接打开查看：
  - **MCP**: `render_audit_report(report_path="<final.json>", out_path="<report.html>", format="html", diff_path="<diff.json>")`
  - **CLI**: `PYTHONPATH=src python -m chipspec_auditor render-report --report "<final.json>" --out "<report.html>" [--diff "<diff.json>"]`（扩展名为 `.md` 时自动输出 Markdown）。

### 第 5 步：EDA 画布高亮定位 → 改后毫米级复检闭环
- **高亮定位**（无损视图操作，可直接执行）：
  - **MCP**: `highlight_and_focus_finding(project="...", highlight_net="+3V3", focus_mil=[422.8, 0.0])`
  - **CLI**: `PYTHONPATH=src python -m chipspec_auditor highlight --project "..." --net "+3V3" --x-mil 422.8 --y-mil 0.0`
- **改后毫米级复检**：工程师挪动电容/补上拉/清净空并保存后，调用 `diff_audit_snapshots(before_project, after_project)`（CLI: `diff-snapshots --before ... --after ...`），精确输出每颗电容的毫米变化量（`delta_mm`）、浮空 `EN` 修复、净空清零与 `all_baseline_issues_cleared` 状态。

## 多宿主 MCP 极简接入配置（零 API Key）

本仓库内置零第三方 MCP 框架依赖的 JSON-RPC 2.0 stdio 服务（`python -m chipspec_auditor mcp-serve`），已在以下主流宿主格式验证通过：

### 1. Antigravity / Claude Desktop（`mcp_config.json`）
```json
{
  "mcpServers": {
    "chipspec-auditor": {
      "command": "python",
      "args": ["-m", "chipspec_auditor", "mcp-serve"],
      "env": {
        "PYTHONPATH": "/path/to/chipspec-auditor/src"
      }
    }
  }
}
```

### 2. OpenAI Codex CLI（`~/.codex/config.toml`）
```toml
[mcp_servers.chipspec-auditor]
command = "python"
args = ["-m", "chipspec_auditor", "mcp-serve"]
env = { PYTHONPATH = "/path/to/chipspec-auditor/src" }
```

### 3. Claude Code（命令行一键注册）
```bash
claude mcp add chipspec-auditor -e PYTHONPATH=/path/to/chipspec-auditor/src -- python -m chipspec_auditor mcp-serve
```

> 注：如果已通过 `pip install -e .` 安装到当前 Python 环境，上述配置中的 `PYTHONPATH` 环境变量可省略。Windows 下切勿在 PowerShell 中直接用 `$x = & lceda-pro ...` 捕获输出，统一由本工具箱的 Python 桥接层调用。

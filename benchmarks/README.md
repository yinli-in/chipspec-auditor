# 多模型实测与范式 PK 报告（Benchmarks）

本目录记录了 **ChipSpec-Auditor** 从“早期 5 条硬编码规则原型（旧组 A）”演进到“零型号硬编码盲扫 + 确定性工具箱 + PDF 原文代码回填（新范式）”的全过程真实实测数据。所有实验均在真实原厂手册 PDF（`TLV75733PDBVR.pdf`、`LM393BIDR.pdf`、`STM32G070CBT6.pdf`）与无共享历史的独立会话中运行，包含 **5 个真实硬件故障**（含 3 个超越传统规则集的复杂故障）、**3 个防误报陷阱正常电路**与 **2 条手册未定义拒答红线**。

## 核心实测对比矩阵

| 评测组别 / 模型 | 独立轮次 | 真 Bug 检出 | 超 T3 复杂 Bug | 陷阱电路误报 | 拒答红线命中 | 单轮工具调用 | Flash 峰值纯业务上下文 | PDF 原文代码回填 | FAIL 集合 Jaccard 一致率 |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 旧版硬编码原型（Group A） | 1 | 2/5 | 0/3 | 1/3（误伤并联去耦） | 0/2 | — | — | 无 | — |
| 固定清单 — Gemini Flash | 3 | **5/5** | **3/3** | **0/3** | **2/2** | 14–45 次 | ~92k | 人工核验 | **1.000** |
| 固定清单 — OpenAI Codex CLI | 3 | **5/5** | **3/3** | **0/3** | **2/2** | 35–41 次 | — | 人工核验 | **1.000**（跨厂商 6 轮 1.000） |
| 无清单整板盲扫 Round 1（优化前） | 4 | 3/5 | 1/3 | 0/3 | 2/2 | 15 次 | 148k–280k | 41/41 (100%) | 0.8889 |
| **无清单整板盲扫 Round 2 — Gemini Flash** | **3** | **5/5（全 3 轮）** | **3/3（全 3 轮）** | **0/3** | **2/2** | **12 次** | **44.3k–59.2k（均值 51.2k）** | **30/30（100%，0 伪造）** | **1.000** |
| **无清单整板盲扫 Round 2 — OpenAI Codex CLI** | **1** | **4/5** | **2/3** | **0/3** | **2/2** | **12 次** | — | 7/8（抓出 `\uF020` 边界） | 跨厂商 4 轮均值 **0.900** |

## 3 个关键工程发现（为什么低成本 Flash 能追平旗舰模型）

1. **工具扛下确定性测量，小模型不再靠猜**：把焊盘测距、2-hop 外围子图、物理净空扫描和 PDF 原文回填下沉到确定性工具层后，低成本的 **Gemini Flash** 在无人工考题的整板盲扫中 3 轮全部拿到 **5/5 真 Bug、0/3 误报、Jaccard 1.000**，实测表现追平甚至反超单轮旗舰对照。
2. **两项结构优化把调用压到 12 次、日志体积压降 45%**：
   - 将单颗轮询改为 `inspect_ic_context` 多 IC 一次打包，并按 `pdf_id` 去重、只返回精简目录而非灌入整页全文，使纯业务上下文峰值从 `148k–280k` 骤降至 `51.2k`（含宿主固定系统提示为 `59.9k–74.9k`）。
   - 为定性手册措辞（如 “as close as possible”）引入与手册严格分栏的工程基线（`5.0mm` / 并联储能 `10.0mm`）与稳压器浮空 `EN` 下游负载追踪，直接把真 Bug 盲扫检出率从 `3/5` 拉升至 `5/5`。
3. **如实记录真实边界并已闭环修复**：Codex 跨厂商对照中曾因 STM32G070 PDF 第 66 页的字体私用区不可见字符 `\uF020`（`permanent \uf020 pull-up`）触发 1 条锚点回填失败；正式版已在 `src/chipspec_auditor/pdf_tools.py` 的 `sanitize_pdf_text()` 中清洗 `[\uE000-\uF8FF\u200B-\u200F\uFEFF]` 并纳入自动化回归单测。

## 公开开源真板端到端泛化与真机坐标实测（2026-12-10 补充）

为验证零型号硬编码方案对陌生开源工程的真实泛化能力，我们在临时目录拉取了多块不同风格的公开 GitHub `.eprj3` 工程（不入库主仓库）进行压力测试，并直接修复了暴露出的底层工程 Bug：

| 公开开源板（来源） | 工程特征与规模 | 实测方式 | 关键硬数据 / 修复成效 |
| --- | --- | --- | --- |
| `FlipFlopszzz/esp32-weather-station` | ESP32-WROOM-32E + SHT30 + HE9073A33PR + CH340N + TP4056 + Multi-Layer 天线净空（35 器件，含中英文无书签原厂 PDF） | 正式 `SKILL.md` + CLI 端到端盲扫（Flash × 3 + OpenAI Codex CLI × 1）+ 真机 `lceda-pro` 在线高亮与毫米级复检 | ① 优化前 Flash 18–27 次 / Codex 23 次调用，补齐中文 TOC 关键词与多词检索回退、并在 `SKILL.md` 补全草稿 JSON 骨架后，Flash 复测直降至 **11 次调用**、**100% 首次通过 `hydrate` 三栏校验**；<br>② 跨厂商均自动揪出该公开板真实的 `SHT30 nRESET` 直连 `3V3` 未加 `>=2kΩ` 串阻违例；<br>③ 真机 153 焊盘离线/在线最大误差 **`0.0015 mm`**，`highlight_and_focus_finding` 实测 `highlighted=true, navigated=true`。 |
| `dfsmhfj/RealPassKeyBand` | RP2350A + TP4056 + W25Q32（50 器件；人为构造 1 份真实 PDF + 1 份空白扫描 PDF + 1 份缺失 PDF） | 端到端离线降级盲扫（Flash × 1） | 19 条发现 `validation_passed=true`：1 条真实 PDF 逐字回填通过，18 条无 PDF / 扫描版 PDF 全部优雅降级为 `UNKNOWN`（`pdf_id: null`），**0 崩溃、0 编造引文**。 |
| `easyeda/easyeda-viewer` (`RA6E2-eprj3` & `H610-eprj3` & `X86-PC-eprj3`) + `klxf/STM32Ruler_Demo.eprj3` | 双面贴片（Bottom Layer `layer=2` 含 `0°/90°/180°/270°` 旋转）+ 1,060 器件 16 页主板（含 3 颗 RT8237 Buck DC-DC）+ 1,066 器件 Altium 导入板 | 真机 `lceda-pro` 底层全角度坐标核对 + 真实 `mcp-serve` 子进程压测 | ① 揪出并修复底层镜像轴反掉（`my=-ly` 而非 `mx=-lx`）与封装 `CANVAS` 原点偏移，全板顶层/底层 `0/90/135/180/225/270/315°` 实测最大误差从 **99.06 mm / 2.99 mm / 0.43 mm** 全面收敛至 **`<= 0.0015 mm`**；<br>② 1,060 器件主板 `mcp-serve` 单次 `inspect_ic_context` 返回体从 **787 KB 压降至 59 KB（-92.5%）**，`discover_board` 从 **266 KB 压降至 54 KB（-80%）**。 |

**诚实交代已知边界**：
- 旧版单文件打包归档 `.epro` / `.epro2` 目前不直接离线解析（已改为抛出明确可操作提示，需先在嘉立创EDA专业版 v4.1+ 另存为 `.eprj3` 目录）。
- `.epcb2` 中 `POUR` 仅记录铺铜外框多边形而非实时挖空铜岛，因此远大于净空区的整板铺铜外框以 `is_outer_pour_boundary_only: true` 与 `has_hard_intrusion` 明确区分，避免把自动避让挖空的整板铺铜误判为硬侵入。

## 使用无头评测脚本复现任意模型

仓库内置零第三方依赖的 OpenAI 兼容评测脚本 `src/chipspec_auditor/eval_runner.py`（与 MCP / CLI 强制共用同一份 `tool_registry.py`），可直接对任意模型厂商连跑 3 轮计算 Jaccard 一致率与三栏校验通过率：

```bash
export PYTHONPATH=src
export OPENAI_API_KEY="your-key"

python -m chipspec_auditor.eval_runner \
  --base-url "https://api.openai.com/v1" \
  --model "gpt-4o-mini" \
  --project examples/case1_power_ldo_faults/before_faults.json \
  --pdf-dir examples/sample_pdfs \
  --runs 3 \
  --out-dir /tmp/eval_out
```

原始汇总数据见 [pk_blind_audit_summary.json](./pk_blind_audit_summary.json)。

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
| `FlipFlopszzz/esp32-weather-station` | ESP32-WROOM-32E + SHT30 + HE9073A33PR + CH340N + TP4056 + Multi-Layer 天线净空（35 器件，含中英文无书签原厂 PDF） | 正式 `SKILL.md` + CLI 端到端盲扫（优化前 Flash×2 + Codex×1；优化后 Flash×1 + Codex×1）+ 真机 `lceda-pro` 在线高亮与毫米级复检 | ① 优化前 Flash 18–27 次 / Codex 23 次调用，补齐中文 TOC 关键词、多词检索回退与 `SKILL.md` 草稿 JSON 骨架后，复测 **Flash 降至 11 次、Codex 降至 10 次调用**，双厂商均 **100% 过 `hydrate` 三栏校验**，跨厂商 FAIL Jaccard 一致率由 0.625 跃升至 **`0.875`**；<br>② 双厂商均自动揪出该公开板真实的 `SHT30 nRESET` 直连 `3V3` 缺 `>=2kΩ` 串阻违例；<br>③ 真机 153 焊盘离线/在线最大误差 **`0.0015 mm`**，连续两次高亮不同网络（`3V3 -> SYS`）后 CLI 会话干净退出、残留进程为 0。 |
| `dfsmhfj/RealPassKeyBand` | 6 层可穿戴板：RP2350A（内置 Buck `VREG_LX`/`VREG_FB` + **1,380 页**原厂手册）+ TP4056 + W25Q32（50 器件，19 条自动任务） | ① 离线降级盲扫（1 真 PDF + 1 扫描空白 PDF + 1 缺失 PDF，Flash×1）；<br>② 全 3 份真 PDF 双厂商端到端盲扫（Flash×1 + Codex×1） | ① 降级测试 19 条发现 `validation_passed=true`：18 条缺/扫描 PDF 全部优雅降级为 `UNKNOWN`（0 崩溃、0 编造）；<br>② 全真 PDF 盲扫：Codex 仅 **14 次调用**、Flash 与 Codex 均 **`19/19` 引文 100% 校验通过**，双厂商共同命中真实 `DVDD Pin 23 (5.66mm)` 与 `QSPI_IOVDD (5.18mm)` 超基线项及全部 Buck 电感/反馈 `PASS`（跨厂商 FAIL Jaccard `0.667`）；同时揪出并修复了 1,380 页长目录点线误判扫描版、TOC 硬件优先级排序与稠密页 4500 字符读取截断。 |
| `easyeda/easyeda-viewer` (`RA6E2-eprj3` & `H610-eprj3` & `X86-PC-eprj3`) + `klxf/STM32Ruler_Demo.eprj3` | 双面贴片（Bottom Layer `layer=2` 含 `0°/90°/180°/270°`）+ 6 层 1,060 器件主板（内层 `15..18` 共 16,581 条内层走线 + 63 内层铺铜）+ Altium 导入板 | 真机 `lceda-pro` 底层全角度核对 + 内电层净空验证 + 真实 `mcp-serve` 子进程压测与恶意输入对抗测试 | ① 修复底层 Y 轴镜像与封装 `CANVAS` 原点偏移后，顶/底层全角度最大误差从 **99.06 mm / 2.99 mm / 0.43 mm** 全面收敛至 **`<= 0.0015 mm`**；<br>② 6 层主板 `mcp-serve` 单次 `inspect_ic_context` 返回体压降 **92.5%**（`787 KB -> 59 KB`），内层 `15..18` 走线/铺铜在精确内层与 `layer=12` 净空下 100% 检出；<br>③ 恶意/损坏输入（空板、截断 `.epcb2`、非 UTF-8、伪装 `.pdf` 的 HTML、非法正则）全量返回结构化错误，**0 未捕获 traceback、0 进程卡死**。 |
| `aidileide/eprj3-eco-pilot` (`breath555` & `prompt-badge-4layer`) | USB-C + 锂电池充电/隔离地保护（TP4056 + `DW01+G` 隔离地 `BAT_N` + TLC555，40 器件）+ 4 层 295 器件板（USB-C + CH32V203 RISC-V + 双颗无 PDF `HT16K33A` + ME6211 `CE` + LSM6DS3TR-C + 4 个圆形 `PROHIBIT` + 0 焊盘二维码 `U6`） | 正式 `SKILL.md` + CLI 双模型端到端盲扫（Gemini Flash vs Gemini Pro；*注：该时段 OpenAI Codex 第三方网关 `hubcodex.fun` 持续 502/503，故改用独立 Pro 对照并如实记录*）+ MCP >184KB 中文/Emoji 分片粘包测试 + `eval_runner.py` 真实本地 HTTP 故障注入测试 | ① 补齐通用 USB-C `CC1/CC2` 独立 5.1kΩ 下拉检查、`CANH/CANL` 与 `RS485 A/B` 120Ω 终端电阻、电机/音频驱动引脚、`CE` 使能、IC 独立参考地（`DW01+G` `BAT_N`）与 0 焊盘二维码排除；<br>② `prompt-badge-4layer` **Flash（15 次调用）与 Pro（14 次调用）在全部 16 条任务上达成 16/16（Jaccard 1.000）完全一致**，13/13 中英文原厂引文一次 100% 回填通过，无 PDF 的双颗 `HT16K33A` 优雅降级为 `UNKNOWN`，同时揪出并修复了圆形 `["CIRCLE", cx, cy, r]` `PROHIBIT` 净空塌缩与 45° 走线 AABB 拐角误报；`breath555` Flash 仅 10 次调用一次过审，6/6 中文引文 100% 校验通过；<br>③ 修复 `mcp_server.py` 精确 UTF-8 字节读取循环（>184KB 中文+Emoji 按 137 字节分片粘包在 `Content-Length` 与 `NDJSON` 双模式均 0 截断通过）与 `eval_runner.py` 真实 HTTP 429/500/超时/非法工具参数恢复（6 种故障模式 0 未捕获崩溃）。 |
| `dreamnotenough/wish2board` (`B42 CAN 采样与远程数字接口` + `P TB6612 电机驱动`) | 工业 CAN + 16-bit ADC + IO 扩展 + USB-C（STM32F103 + AP2112K + ADS1115 + TCA9534 + SN65HVD230DR CAN，55 器件 524 走线）+ TB6612 双路电机驱动 | **三厂商独立端到端盲扫**（Google Gemini Flash vs DeepSeek v4 Flash vs Anthropic Claude Opus 5.5）+ 洁净 venv 非编辑 `pip install .`（wheel，无 `PYTHONPATH`）裸机复现压测 + 工业多跳保护穿透压测 | ① **三厂商全量一次过审**：Gemini Flash（14 次调用、15/15 引文）、DeepSeek v4 Flash（14 次调用、15/15 引文）、Claude Opus 5.5（12 次调用、14/14 引文）三家合计 **44/44 原厂引文 100% 校验通过、0 误报 FAIL**，Flash 与 Claude 在全部 16 条任务上 **16/16（100%）完全一致**，三家均独立查证 TI SN65HVD230 手册 p.20 放行未接 `VREF` 输出脚；<br>② 补齐原生 `.epro2` 离线流解析、`ATTR` 先于 `PIN` 符号修复、穿透 4 脚共模电感与串联保护器件的多跳 120Ω 终端电阻追踪（含跳线可切换终端）、`VCAP`/`TOCAP`/`EXRES`/`ON/OFF`/`FEEDBACK`/`VOUT(TAB)`/晶振对/浮空电源脚发现器，并修正带前缀电源轨（`GL_5V`/`GL_GND`）直连误报；<br>③ 洁净 venv 非编辑 wheel 实测暴露并修复了 `pyproject.toml` 漏打包内置 `chipspecs/*.json` 与 `cli.py` 硬编码仓库相对路径的缺陷，修后 8/8 `chipspec-auditor` 命令与全量单测在无 `PYTHONPATH` 的隔离 wheel 环境下 100% 通过。 |
| `dreamnotenough/wish2board` (`B22 四路采集与可编程参考输出` + `AF 环境采集与显示终端`) + `easyeda/easyeda-viewer` (`RA6E2`/`H610`/`X86-PC` `.epro2` vs `.eprj3` 成对 + `ESP32S31.epro2`) | I2C ADC/DAC/OLED 总线（STM32F103 + AP2112K + ADS1115 + DAC7571）+ ESP32-S31/W25Q128 SPI Flash/CH343P USB/ES8389 音频编解码（291 器件）+ 3 对官方 `.epro2`/`.eprj3` 工程（合计 2,161 器件 / 70,526 走线） | **三厂商独立盲扫**（Gemini Flash vs DeepSeek v4 Flash vs Claude Opus 5.5 on `B22`）+ 3 块官方 `.epro2` vs `.eprj3` 逐焊盘对拍 + `diff_audit_snapshots` 5 类复杂回归压测 + `mcp-serve` 10 工具 Schema 严格对齐与 8 步子进程全链路 | ① **`.epro2` 与 `.eprj3` 100% 逐焊盘零误差对拍**：`RA6E2`（35 器件）、`H610`（1,060 器件）、`X86-PC`（1,066 器件）全部实现器件数、焊盘坐标、网络、引脚名、净空区与 939 条发现任务 **0 差异**；<br>② **新增 I2C/SPI Flash/USB/模拟通用发现器**：补齐 I2C 并联上拉等效阻值 `R_eq` 与错拉 GND 识别（并修复 `V33`/`V50` 等无尾 `V` 电源轨漏识别）、SPI Flash `/WP`/`/HOLD`/`/CS` 悬空检查、USB 2.0 `D+`/`D-` 串阻与 ESD 检查、`DACVREF`/`ADCVREF`/`VIO` 与 1 焊盘螺丝/2 焊盘电感/BTB 排除；<br>③ **`B22` 三厂商全量一次过审**：Flash（16 次、15/15 引文）、DeepSeek（12 次、15/15 引文）、Claude（12 次、14/14 引文）合计 **44/44 原厂引文 100% 校验通过**，三家均查证 TI ADS1115 手册通过 `I2C_SCL/SDA_PULLUP`（Flash 与 Claude 在全部 15 项 IC+I2C 任务上 15/15 一致、0 误报 FAIL）；<br>④ 补齐 `diff_audit_snapshots` 同距电容降值（`1uF->10pF`）、删并联 HF 电容、净空新增侵入（过滤整板铺铜外框）、`EN`/USB-C/I2C/SPI 回归与器件增删改值清单，同步修复 `tool_registry.py` `search_pdf_pages.max_hits` 默认值漂移并通过真实 `mcp-serve` 8 步全链路校验。 |
| `dreamnotenough/wish2board` (`B62 CAN 远端功率与温度监测`) + `easyeda/easyeda-viewer` (`RA6E2` / `H610` 凹多边形净空 + `ESP32S31` 19 IC 批量) | 7 颗 IC 混合信号 CAN+I2C 功率/温度监测板（STM32F103 + AP2112K + `INA219AIDR` 功率计 + `ADS1115` + `SN65HVD230DR` CAN + 双颗共享 PDF 的 `TMP75AIDR` + USB-C + `0.10R 1%` 采样电阻，49 器件 537 走线）+ 官方多边形净空板（16 个多边形 `REGION`） | **双厂商独立盲扫 + `hydrate -> render-report` 闭环**（Google Gemini Flash vs DeepSeek v4 Flash；*注：该时段独立 Claude 账号余额不足返回 HTTP 403，已如实记录*）+ 凹多边形精确几何前后对比 + 无 `PYTHONPATH` 洁净 wheel 全检 | ① **消灭真实多边形净空 32/32 AABB 误报**：升级射线法点在多边形内 + 线段-边精确相交后，`RA6E2` 误报走线 `2 -> 0`、`H610` 14 个多边形净空误报走线 `25 -> 0`、误报过孔 `5 -> 0`；<br>② **攻克 DNP 空贴与欧标/毫欧/模拟 `VS` 死穴**：在 `.eprj3`/`.epro2` 中识别 `Add into BOM=No` 及中英文 `DNP/NC/NM/空贴/不焊` 并在去耦/CAN/I2C/USB-C 中排除并明示 `excluded_dnp_*`；修复 `10mΩ` 误判兆欧、`2u2`/`100n`/`104`/`4K7/1%` 盲区、磁珠隔离模拟轨与 `INA219`/`TMP75` `VS` 电源脚漏识；<br>③ **`B62` 双厂商全量一次过审 + 离线报告生成**：Gemini Flash（15 次调用含两次渲染、19/19 引文、HTML `35.4 KB` / MD `14.2 KB`）与 DeepSeek v4 Flash（18 次调用含两次渲染、19/19 引文、HTML `40.2 KB` / MD `16.0 KB`）合计 **38/38 原厂引文 100% 校验通过、0 误报 FAIL**，两家在全部 20 项任务上达成 18/20 一致且新覆盖的 `INA219`/`TMP75` `VS` 与 CAN/I2C 全量准确通过；<br>④ 新增零依赖 11 号统一工具 `render_audit_report` / `render-report`，经真实 `mcp-serve` 9 步全链路与无 `PYTHONPATH` 隔离 wheel 虚拟环境（`46/46` 单测全绿）双验证。 |
| 第 8 轮地狱级极端环境压测（Chaos & Torture Suite：怪兽主板 + 病态几何/环路 + 魔鬼 PDF/XSS/ReDoS + MCP 恶意帧 + 复合对抗板） | 3,000 器件 / 100,000 走线 / 15,000 过孔 / 50 IC / 50 混合净空怪兽板 + 多单元 `U1.1/U1.2` BGA `37.5°` + `0R/FB` 闭环与 `VCC=GND` 短路 + 加密 PDF / 断词 / ReDoS / XSS / MCP 999MB 帧 + 复合对抗板（DNP 1mm 假去耦 + 共模电感后 DNP 120R + L 净空擦边线 + 全角 `５.１ｋΩ` + 加密 PDF + `<script>` 网名） | 5 大极端环境压力前后对比 + **双厂商复合对抗板端到端盲扫**（Gemini Flash vs DeepSeek v4 Flash）+ 无 `PYTHONPATH` 隔离 wheel 全检 | ① **3,000 件 / 10 万走线提速 5–11 倍**：为 `keepout.py` 接入 2D 空间网格索引、为 `discovery.py` 接入按快照缓存的 O(N) 网表索引后，`inspect_all_keepout_zones`（50 净空×10 万线）由 **`0.923s -> 0.084s`（11.0x）**，`discover_board` 由 **`1.333s -> 0.174s`（7.7x）**，`inspect_ic_context(50 IC)` 由 **`0.409s -> 0.080s`（5.1x）**，`diff_audit_snapshots` 由 **`2.664s -> 0.341s`（7.8x）**；<br>② **堵住 9 类极端安全/解析暗坑**：多单元 `U1.1/U1.2/U1A` 符号合并与 `angle`/`rotation` 任意角支持、`VCC` 短接 `GND` 检出、密码锁 PDF 优雅降级、跨行断词 `decou-\npling` 拼接、全角单位 NFKC 归一化、ReDoS `(a+)+$` 防护（`1.003s -> 0.003s`，334x）、PDF 并发原子写入、HTML/MD 全字段零 XSS 与表格防注入、MCP `32 MiB` 防 OOM 帧上限与多跳共模电感后 DNP 120R 追踪；<br>③ **地狱复合对抗板双厂商满分对齐**：Google Gemini Flash 与 DeepSeek v4 Flash 均仅用 **7 次 CLI 调用**（含 HTML/MD 渲染）实现 **`9/9` 状态 100% 完全一致（FAIL Jaccard = `1.000`）**、`12/12` 原厂引文 100% 校验通过、加密 PDF 100% 降级 `UNKNOWN`、渲染产物 **0 未转义 XSS**；本地与隔离 wheel 虚拟环境均 **50/50** 单测全绿。 |
| 第 9 轮红队安全攻防 + 反作弊 + 真机 CLI 边界 + 新品类真板 `dreamnotenough/wish2board` (`B43 双路串行与 CAN 协议网关`) | SSRF / 路径穿越 / 140 MiB Zip Bomb / 2,000 层递归炸栈 + 6 类 AI 作弊报告 + 真机 `lceda-pro 4.1.128` 极端输入 + 全新 RS-232 电荷泵（`MAX3232IPWR`）+ CAN + I2C 网关板（41 器件、6 IC、23 任务、5 份真实原厂 PDF） | 红队攻防前后对比 + 真机 `lceda-pro 4.1.128` 中文 `.eprj3` 实测 + **双厂商端到端盲扫**（Gemini Flash vs OpenAI Codex CLI 过新版反作弊门禁）+ 隔离 wheel 全检 | ① **4 类高危安全防线全部落锁**：`fetch_datasheet_pdf` 拦截 `file://`/`ftp://`/`127.0.0.1`/`169.254.169.254` 与跳转 SSRF 并设 `64 MiB` 流式下载上限；`resolve_safe_pdf_path` 全面堵死 `../`/`..\` 路径穿越；`.epro2` 流式解压设 `128 MiB` Zip Bomb 硬上限；`_bbox_from_path` 改为迭代栈消灭 2,000 层嵌套 `RecursionError`；<br>② **`report_hydrator.py` 反作弊全面拦截**：拦截 `"a"`/`"mm"` 极短水锚点（需 `>=8` ASCII 字母数字或 `>=4` 汉字）、`0.5 cm`/`200 mil`/`<5mm` 变体虚假归因、重复/矛盾 `task_id`、以及 `True`/`2.5`/`0`/`-1` 非法页码；<br>③ **真机 `lceda-pro 4.1.128` 边界与新品类盲区**：`.epro2`/`.json`/`NaN` 优雅降级，超时/异常自动销毁新建 CLI 会话（`alive=0`），并修复 `lceda-pro` 对不存在网络假返回 `highlighted=true`（新增 `net_exists_on_pcb=false` 与 `NET_NOT_FOUND_ON_PCB`）；在 `B43` 顺手补齐通用电荷泵飞跨电容（`C1P/C1N`/`C2P/C2N`）与 `VP`/`VN` 储能电容发现器；<br>④ **`B43` 双厂商过新版反作弊门禁 0 误杀**：Gemini Flash（15 次调用、**22/22** 引文、揪出 `MAX3232` `VP 6.12mm`/`VN 6.01mm` 超基线，HTML `37.9 KB`）与 OpenAI Codex CLI（17 次调用、**23/23** 引文，HTML `31.2 KB`）合计 **45/45 原厂引文 100% 通过、0 误杀**；本地与无 `PYTHONPATH` wheel 环境均 **53/53** 单测全绿。 |

**诚实交代已知边界**：
- 已支持 `.eprj3` 目录工程与新版 `.epro2`（内含 `.epru` 流）直接离线解析；更早期的旧版 `.epro` 打包归档不直接离线解析（已改为抛出明确可操作提示，需先在嘉立创EDA专业版 v4.1+ 另存为 `.eprj3` 目录）。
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

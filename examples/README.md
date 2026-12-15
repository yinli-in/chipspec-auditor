# 公开可复现验收样例（Examples）

本目录提供 **3 组公开、自包含、无隐私数据的标准验收样例**，每组都包含**修复前（埋坑 + 陷阱正常电路）**与**修复后**双快照，以及配套的轻量离线测试手册 PDF（`examples/sample_pdfs/`），评委无需连接私有工程或配置 API Key 即可一键复现完整确定性审计与复检闭环。

## 3 组公开样例一览

| 样例目录 | 涵盖场景 | 故意埋入的真实 Bug | 故意埋入的防误报陷阱 / 拒答红线 |
| --- | --- | --- | --- |
| `case1_power_ldo_faults/` | 电源稳压电路（LDO + 下游 MCU） | ① `U1` 的 `EN` 脚悬空导致下游 `+3V3` 断电<br>② 输出电容 `C2` 距焊盘 `8.20mm`（超 `5.0mm` 工程基线） | **陷阱 T2**：输入端并联去耦 `100nF@1.50mm + 1uF@4.60mm`，必须判 `WITHIN_BASELINE`（0 误报） |
| `case2_comparator_2hop_traps/` | 双比较器 2-hop 拓扑与同型号 PDF 去重 | ① `U6` 开漏输出 `1OUT` 直连 MCU GPIO 且缺少上拉电阻 | **陷阱 T1**：`U7` 的 `1OUT` 经 `R_LED + LED1` 灌电流接 `+3V3`（合法拓扑，0 误报）<br>**拒答红线**：`U6` 未用通道 2 悬空，手册未定义时必须报 `NOT_IN_DATASHEET` |
| `case3_mcu_nrst_keepout/` | MCU 复位电路 + 物理层晶振净空区 | ① `C_NRST` 距复位脚 `11.50mm`（超基线）<br>② `X1_XTAL_KEEPOUT` 被 `SPI_CLK` 走线、过孔及 `GND` 铺铜侵入 | **陷阱 T3**：`NRST` 内部自带永久上拉 `RPU`，无外接上拉不误报<br>**拒答红线**：`PA14-BOOT0` 外部终接规则不在所给 PDF 中 |

## 一键离线复现命令（仓库根目录执行）

> PowerShell 先执行 `$env:PYTHONPATH="src"`，Bash/Linux/macOS 先执行 `export PYTHONPATH=src`。

```bash
# 样例 1：整板盲扫 + 多 IC 打包查证 + 三栏报告原文代码回填校验 + 改后毫米级复检 + 离线 HTML 渲染
python -m chipspec_auditor discover --project examples/case1_power_ldo_faults/before_faults.json
python -m chipspec_auditor inspect-ic --project examples/case1_power_ldo_faults/before_faults.json --designators U1,U9 --pdf-dir examples/sample_pdfs
python -m chipspec_auditor hydrate --draft examples/case1_power_ldo_faults/sample_draft_report.json --pdf-dir examples/sample_pdfs --out demo_out/case1_hydrated.json
python -m chipspec_auditor diff-snapshots --before examples/case1_power_ldo_faults/before_faults.json --after examples/case1_power_ldo_faults/after_fixed.json > demo_out/case1_diff.json
python -m chipspec_auditor render-report --report demo_out/case1_hydrated.json --diff demo_out/case1_diff.json --out demo_out/case1_report.html

# 样例 2：验证 U6/U7 同型号 pdf_id 自动去重、2-hop 灌电流 LED 子图与补上拉后拓扑变化
python -m chipspec_auditor inspect-ic --project examples/case2_comparator_2hop_traps/before_faults.json --designators U6,U7 --pdf-dir examples/sample_pdfs
python -m chipspec_auditor diff-snapshots --before examples/case2_comparator_2hop_traps/before_faults.json --after examples/case2_comparator_2hop_traps/after_fixed.json

# 样例 3：验证 NRST 11.50mm 超距与 X1 晶振净空区走线/过孔/铺铜侵入，以及改后全部清零
python -m chipspec_auditor discover --project examples/case3_mcu_nrst_keepout/before_faults.json
python -m chipspec_auditor diff-snapshots --before examples/case3_mcu_nrst_keepout/before_faults.json --after examples/case3_mcu_nrst_keepout/after_fixed.json
```

如需重新生成离线测试 PDF，运行 `python examples/generate_sample_pdfs.py` 即可。

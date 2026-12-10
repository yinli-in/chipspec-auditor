# 目标验收表（ChipSpec-Auditor）

> 参赛话题：`#嘉立创EDA AI生态热身赛`  
> 说明：每条目标均对应可公开复现的确定性命令与仓库内证据路径，如实记录当前状态，不虚报未完成项。

| 序号 | 核心目标 | 量化验收标准 | 权重 | 验证命令 / 证据路径 | 当前状态 |
| --- | --- | --- | --- | --- | --- |
| G1 | 零硬编码整板盲扫与三栏证据链协议 | 自动解析真实 `.eprj3`（`*.esch2` 符号引脚名 + `.epcb2` 物理层）生成任务；严格四态枚举 + 三栏分立校验 + PDF 原文代码 100% 逐字回填（拦截虚假归因） | 20% | `PYTHONPATH=src python -m unittest discover -s tests -v`；`src/chipspec_auditor/discovery.py`、`report_hydrator.py` | **已完成并验证**（真实 99 器件 `.eprj3` 产出 20 任务；盲扫 30/30 原文回填 100%，0 伪造） |
| G2 | 双路采集、物理净空扫描与防误报拓扑引擎 | 支持离线 `.eprj3`/JSON 快照 + 在线 `lceda-pro` CLI 精确旋转坐标；内置并联去耦保护（`<=100nF@5mm + bulk@10mm`）、浮空 `EN` 下游负载追踪、2-hop 子图与走线/过孔/铺铜净空扫描 | 20% | `python -m chipspec_auditor inspect-ic ...`；`tests/test_discovery_and_keepout.py` | **已完成并验证**（盲扫陷阱误报 0/3，真 Bug 检出 5/5） |
| G3 | 双形态统一工具箱（MCP Server + CLI + Skill） | MCP Server（stdio NDJSON + Content-Length）、CLI 与无头评测器共用唯一 `tool_registry.py` Schema，0 漂移；提供 ≥2 个主流宿主极简配置并验证语法 | 20% | `python -m chipspec_auditor list-tools`；`tests/test_mcp_and_registry.py`；`SKILL.md` | **已完成并验证**（10 个统一工具通过 subprocess MCP 端到端测试；已提供 Antigravity / Codex / Claude Code 三宿主配置） |
| G4 | EDA 画布高亮定位与改后毫米级复检闭环 | `highlight_and_focus_finding` 驱动 `lceda-pro` 高亮网络并跳转坐标；`diff_audit_snapshots` 输出精确 `delta_mm`、拓扑变化与净空清零状态 | 15% | `python -m chipspec_auditor diff-snapshots --before ... --after ...`；`examples/` | **已完成并验证**（3 组公开样例前后 diff 全部验证 `all_baseline_issues_cleared=true`） |
| G5 | 多模型横向兼容性实测与无头评测器 | 同一盲扫基准实测 ≥2 家主流模型厂商并公开 Jaccard 一致率、调用次数与 Token 压降数据；提供 OpenAI 兼容无头 `eval_runner.py` 供评委复现 | 15% | `benchmarks/README.md`、`benchmarks/pk_blind_audit_summary.json`、`src/chipspec_auditor/eval_runner.py` | **已完成核心双厂商实测**（Gemini Flash × 3 Jaccard 1.000 + OpenAI Codex CLI 实测对照 0.900；后续可继续补充国产低成本模型） |
| G6 | 开源交付、公开测试集与演示视频 | 连续真实 Git Commit、中文 README、≥3 个公开可运行前后对比样例（附离线 PDF）、正常+异常演示视频与社区反馈 | 10% | GitHub 仓库、`examples/README.md` | **代码与公开样例已完成**（待录制上传正常+异常演示视频并补充社区反馈链接） |

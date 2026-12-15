# 目标验收表（ChipSpec-Auditor）

> 参赛话题：`#嘉立创EDA AI生态热身赛`  
> 说明：每条目标均对应可公开复现的确定性命令与仓库内证据路径，如实记录当前状态，不虚报未完成项。

| 序号 | 核心目标 | 量化验收标准 | 权重 | 验证命令 / 证据路径 | 当前状态 |
| --- | --- | --- | --- | --- | --- |
| G1 | 零硬编码整板盲扫与三栏证据链协议 | 自动解析真实 `.eprj3` 与原生 `.epro2`（合并多单元 `*.esch2` 引脚名 + `.epcb2` 物理层、DNP 过滤）；严格四态枚举 + 三栏分立反作弊校验 + PDF 原文代码 100% 逐字回填 + SSRF/路径穿越/Zip Bomb 安全防线 | 20% | `python -m unittest discover -s tests -v`；`src/chipspec_auditor/discovery.py`、`report_hydrator.py`、`pdf_tools.py` | **已完成并验证**（54/54 单元测试全绿；10 轮多板实测累计 200+ 真实原厂引文 100% 逐字回填，0 伪造） |
| G2 | 双路采集、物理净空扫描与防误报拓扑引擎 | 支持离线 `.eprj3`/`.epro2`/JSON 快照 + 在线 `lceda-pro` CLI 精确旋转坐标（顶/底层全角度误差 `<=0.0015mm`）；内置并联去耦保护、浮空 `EN` 下游追踪、2-hop 子图、I2C/USB-C/UART/CAN/RS485/SPI Flash/电荷泵/晶振平衡检测、精确圆形与凹多边形净空（2D 空间网格加速 11x） | 20% | `chipspec-auditor inspect-ic ...`；`tests/test_discovery_and_keepout.py` | **已完成并验证**（盲扫陷阱误报 0/3，真 Bug 检出 5/5；3,000 器件/10 万走线主板盲扫 0.174s） |
| G3 | 双形态统一工具箱（MCP Server + CLI + Skill + 可视化报告） | MCP Server（stdio NDJSON + Content-Length 防 OOM 帧上限）、CLI 与无头评测器共用唯一 `tool_registry.py`（11 个统一工具含零依赖离线 HTML/MD `render_audit_report`），0 漂移；提供 ≥2 个主流宿主极简配置并验证 | 20% | `chipspec-auditor list-tools`；`tests/test_mcp_and_registry.py`；`SKILL.md` | **已完成并验证**（11 个统一工具通过真实 `mcp-serve` 9 步子进程全链路与隔离 wheel 环境验证；已提供 Antigravity / Codex / Claude Code 三宿主配置） |
| G4 | EDA 画布高亮定位与改后毫米级复检闭环 | `highlight_and_focus_finding` 驱动 `lceda-pro` 高亮网络（含不存在网络诚实检测）并跳转坐标，异常自动销毁会话（0 僵尸进程）；`diff_audit_snapshots` 输出精确 `delta_mm`、拓扑/接口/容值回归与净空清零状态 | 15% | `chipspec-auditor diff-snapshots --before ... --after ...`；`chipspec-auditor render-report --diff ...`；`examples/` | **已完成并验证**（`lceda-pro 4.1.128` 真机高亮跳转 + 0 残余会话实测通过；3 组公开样例前后 diff 与对比 HTML 全部验证清零） |
| G5 | 多模型横向兼容性实测与无头评测器 | 同一盲扫基准与多块公开开源真板实测 ≥2 家主流模型厂商并公开 Jaccard 一致率、调用次数与 Token 压降数据；提供 OpenAI 兼容无头 `eval_runner.py` 供评委复现 | 15% | `benchmarks/README.md`、`benchmarks/pk_blind_audit_summary.json`、`src/chipspec_auditor/eval_runner.py` | **已完成四厂商多板实测**（Google Gemini Flash、OpenAI Codex CLI、DeepSeek v4 Flash、Anthropic Claude Opus 5.5 跨 10+ 公开真板与对抗板横评落盘） |
| G6 | 开源交付、公开测试集与演示视频 | 连续真实 Git Commit、中文 README、≥3 个公开可运行前后对比样例（附离线 PDF）、离线可视化 HTML 报告、正常+异常演示视频与社区反馈 | 10% | GitHub 仓库、`examples/README.md` | **代码、公开样例、全链真机彩排与 2 分钟分镜脚本已完成**（待按脚本录屏上传并补充社区反馈链接） |

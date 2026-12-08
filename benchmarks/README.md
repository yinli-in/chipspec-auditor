# 多模型横向兼容性实测目录（Benchmarks）

本目录用于存放同一版本 `ChipSpec-Auditor` 在同一组测试工程上，分别接入多家主流大模型厂商（如 Google Gemini、Anthropic Claude、OpenAI GPT、DeepSeek、Qwen 等）的完整可复现运行记录，包括：

- 模型厂商、精确模型名称与版本
- 运行命令与测试样例版本
- 确定性内核三态输出一致率
- 模型在违例解释、歧义消解与手册规范抽取上的准确率与幻觉率矩阵

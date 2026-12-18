# Bandit 扫描记录

- 工具：Bandit 1.9.4
- 命令：`python -m bandit -r code server.py demo.py -f json -o analyze/Bandit/bandit-report.json`
- 范围：业务包、HTTP 服务和演示入口，共 2471 行
- 结果：3 条 medium-confidence B608；逐条检查后均为 SQL 结构动态拼接的误报，详细见 `false_positive.json`。
- 真实缺陷：0；误报：3；本次发现集误报率为 3/3。此比例仅针对本次报告，不代表工具总体能力。

# Pylance 静态诊断记录

使用 VS Code/Pylance 对工作区执行 `workspace/diagnostic`。

- 修复前：`demo.py`、`server.py`、`tests/test_ticketing.py` 的导入均指向已不存在的 `event_ticketing` 包；诊断与 unittest 的 `ModuleNotFoundError` 相互印证。
- 修复后：缺失导入和类型错误为 0。仅剩 `code/payments.py` 两条未使用模拟金额参数的提示，因模拟支付接口需维持统一签名，判定为非缺陷提示。
- 另外清理了诊断发现的无用 import，并把数据库事务生成器返回类型改为 `Generator`。
- Pylance 诊断属于本地编辑器分析结果，不是形式化证明。

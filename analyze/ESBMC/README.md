# ESBMC 形式化验证记录

已配置 ESBMC 8.9.0（`C:\Users\29628\bin\esbmc.exe`）。项目级验证一次性传入 `code/**/*.py`，ESBMC 在 `code/validation.py:54` 的 `Decimal(str(value))` 处退出码 4，报告 `Decimal() with non-constant arguments is not supported`。ESBMC 在源码属性检查前停止，未生成 SARIF，也未得到源码级真阳性结论。`true_positive.json` 中记录的是项目级分析被阻塞的实际工具执行结果，不代表发现源码缺陷；`false_positive.json` 保持为空。

以 ESBMC 自带的 `vscode-esbmc/examples/index_out_of_range.py` 验证工具可用性：ESBMC 正确报告 `IndexError`，退出码 1。该示例验证了工具本身可运行，不能替代对项目源码的完整形式化验证。

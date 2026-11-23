# 活动票务与报名系统

本项目依据 lab1需求和 lab2 UML图实现了一个可运行的本地票务系统。

## 运行环境

- Python 3.11及以上
- 无第三方依赖
- SQLite随Python标准库提供

## 快速运行

```powershell
python demo.py
python server.py
python -m unittest discover -s tests -v
```

演示脚本会创建组织者、平台管理员、核销人员和购票用户，并完成活动发布、审核和一次支付。

本地HTTP服务默认监听：

<http://127.0.0.1:8080>

## 验证脚本

`demo.py` 使用固定演示时钟生成一条完整数据链路。其数据保存于 `data/demo.sqlite3`。

测试覆盖：

- 同一活动同一身份证重复购票拦截
- 发起者不能购买自己活动
- 支付回调幂等
- 首次核销成功并禁止重复核销
- 24小时退票及阶梯扣费

## 接口说明

所有JSON接口位于 `/api`下。除注册、登录和活动浏览外，其他接口通过：

```text
Authorization: Bearer <token>
```

携带会话令牌。

主要接口：

- `POST /api/users/register` 注册实名用户
- `POST /api/users/login` 登录
- `POST /api/activities` 创建活动草稿
- `POST /api/activities/{id}/submit` 提交审核
- `POST /api/activities/{id}/review` 平台审核
- `GET /api/activities` 浏览公开活动
- `POST /api/orders` 创建购票订单
- `POST /api/orders/{id}/pay` 支付
- `POST /api/waitlist` 加入候补
- `POST /api/refunds` 用户退票
- `POST /api/tickets/{id}/verify` 核销
- `GET /api/maintenance` 执行到期维护

支付渠道使用本地模拟适配器，不会产生真实资金流。真实渠道需要实现
`PaymentGateway`的`charge()`和`refund()`接口并注入`Application`。

"""创建演示数据并运行一条完整购票链路。"""

from datetime import timedelta

from event_ticketing.application import Application
from event_ticketing.clock import Clock


fixed = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
clock = Clock(lambda: fixed)
app = Application("data/demo.sqlite3", clock=clock)

organizer = app.users.register(
    "organizer", "password123", "张组织者",
    "110101199001010011", "13800000001",
)
admin = app.users.register(
    "admin", "password123", "平台管理员",
    "110101199002020022", "13800000002",
)
checker = app.users.register(
    "checker", "password123", "核销人员",
    "110101199003030033", "13800000003",
)
customer = app.users.register(
    "customer", "password123", "李观众",
    "110101199004040044", "13800000004",
)
app.users.grant_role(admin["id"], "ADMIN")
app.users.grant_role(checker["id"], "CHECKER")

activity = app.activities.create_draft(
    organizer["id"],
    {
        "title": "校园音乐节",
        "intro": "一场面向全校师生的校园音乐活动",
        "description": "包含开场、乐队表演、合唱与抽奖环节。",
        "start_time": (fixed + timedelta(days=7)).isoformat(),
        "end_time": (fixed + timedelta(days=7, hours=3)).isoformat(),
        "sale_start_time": fixed.isoformat(),
        "location": "体育馆",
        "total_quota": 2,
        "ticket_types": [
            {"name": "普通票", "price": "99.00", "quota": 2},
        ],
    },
)
activity = app.activities.submit_for_review(
    organizer["id"], activity["id"]
)
app.activities.review(admin["id"], activity["id"], "APPROVED", "符合发布要求")

order = app.orders.create_order(
    customer["id"],
    activity["id"],
    activity["ticket_types"][0]["id"],
    [{"name": "李观众", "id_card": "110101199004040044"}],
)
order = app.orders.pay(customer["id"], order["id"])

print("演示数据创建完成")
print("组织者编号:", organizer["id"])
print("平台管理员编号:", admin["id"])
print("核销人员编号:", checker["id"])
print("购票用户编号:", customer["id"])
print("活动编号:", activity["id"])
print("订单编号:", order["id"])
print("门票编号:", order["tickets"][0]["id"])

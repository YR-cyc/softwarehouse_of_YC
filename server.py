"""标准库实现的本地 HTTP JSON API。"""

import json
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from event_ticketing.application import Application
from event_ticketing.errors import ApplicationError


app = Application()


class Handler(BaseHTTPRequestHandler):
    server_version = "TicketingSystem/1.0"

    def log_message(self, format: str, *args: object) -> None:
        sys.stderr.write(
            "%s - - [%s] %s\n"
            % (self.address_string(), self.date_time_string(), format % args)
        )

    def _json(self, status: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length == 0:
            return {}
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
        except json.JSONDecodeError:
            from event_ticketing.errors import ValidationError
            raise ValidationError("请求体必须是合法 JSON")
        if not isinstance(value, dict):
            from event_ticketing.errors import ValidationError
            raise ValidationError("请求体必须是 JSON 对象")
        return value

    def _user_id(self) -> int:
        authorization = self.headers.get("Authorization", "")
        if not authorization.startswith("Bearer "):
            from event_ticketing.errors import AuthenticationError
            raise AuthenticationError("缺少 Bearer 会话令牌")
        user_id = app.tokens.resolve(authorization[7:].strip())
        if user_id is None:
            from event_ticketing.errors import AuthenticationError
            raise AuthenticationError("会话令牌无效")
        return user_id

    def do_POST(self) -> None:
        try:
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            data = self._body()
            if parts == ["api", "users", "register"]:
                user_id = app.users.register(
                    data.get("username"), data.get("password"),
                    data.get("real_name"), data.get("id_card"), data.get("phone"),
                )["id"]
                token = app.tokens.issue(user_id)
                self._json(201, {"token": token, "user": app.users.get_user(user_id)})
                return
            if parts == ["api", "users", "login"]:
                user = app.users.login(data.get("username"), data.get("password"))
                self._json(200, {"token": app.tokens.issue(user["id"]), "user": user})
                return
            user_id = self._user_id()
            if parts == ["api", "activities"]:
                self._json(201, app.activities.create_draft(user_id, data))
                return
            if len(parts) == 5 and parts[:3] == ["api", "activities", parts[2]] and parts[3] == "submit":
                pass
            if len(parts) == 4 and parts[:2] == ["api", "activities"] and parts[3] == "submit":
                activity_id = int(parts[2])
                self._json(200, app.activities.submit_for_review(user_id, activity_id))
                return
            if len(parts) == 4 and parts[:2] == ["api", "activities"] and parts[3] == "cancel":
                activity_id = int(parts[2])
                self._json(200, app.activities.cancel(
                    user_id, activity_id, data.get("reason", ""), data.get("force", False)
                ))
                return
            if len(parts) == 4 and parts[:2] == ["api", "activities"] and parts[3] == "review":
                activity_id = int(parts[2])
                self._json(200, app.activities.review(
                    user_id, activity_id, data.get("result", ""),
                    data.get("comment", ""),
                ))
                return
            if parts == ["api", "orders"]:
                attendees = data.get("attendees")
                self._json(201, app.orders.create_order(
                    user_id, int(data["activity_id"]), int(data["ticket_type_id"]),
                    attendees,
                ))
                return
            if len(parts) == 4 and parts[:2] == ["api", "orders"] and parts[3] == "pay":
                order_id = int(parts[2])
                key = self.headers.get("Idempotency-Key")
                self._json(200, app.orders.pay(user_id, order_id, key))
                return
            if len(parts) == 4 and parts[:2] == ["api", "orders"] and parts[3] == "cancel":
                order_id = int(parts[2])
                self._json(200, app.orders.cancel_pending(user_id, order_id))
                return
            if parts == ["api", "waitlist"]:
                self._json(201, app.waitlist.join(
                    user_id, int(data["activity_id"]), int(data["ticket_type_id"]),
                    data.get("attendee_name"), data.get("attendee_id_card"),
                ))
                return
            if len(parts) == 4 and parts[:2] == ["api", "waitlist"] and parts[3] == "draw":
                activity_id = int(parts[2])
                self._json(200, app.waitlist.draw(
                    activity_id, int(data["ticket_type_id"])
                ))
                return
            if parts == ["api", "refunds"]:
                self._json(201, app.refunds.apply(
                    user_id, int(data["ticket_id"]), data.get("reason", "")
                ))
                return
            if len(parts) == 4 and parts[:2] == ["api", "tickets"] and parts[3] == "verify":
                ticket_id = int(parts[2])
                self._json(200, app.verification.verify(
                    user_id, ticket_id, data.get("attendee_id_card")
                ))
                return
            if parts == ["api", "appeals"]:
                self._json(201, app.risk.submit_appeal(
                    user_id, data.get("reason", "")
                ))
                return
            if len(parts) == 4 and parts[:2] == ["api", "appeals"] and parts[3] == "resolve":
                appeal_id = int(parts[2])
                self._json(200, app.risk.resolve_appeal(
                    user_id, appeal_id, data.get("approve") is True,
                    data.get("resolution", ""),
                ))
                return
            self._json(404, {"code": "not_found", "message": "接口不存在"})
        except ApplicationError as exc:
            self._json(exc.status_code, {"code": exc.code, "message": exc.message})
        except (KeyError, TypeError, ValueError) as exc:
            self._json(400, {"code": "bad_request", "message": str(exc)})

    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            query = parse_qs(parsed.query)
            if parts == ["api", "maintenance"]:
                self._json(200, app.maintenance())
                return
            if parts == ["api", "activities"]:
                self._json(200, app.activities.browse(
                    query.get("keyword", [""])[0],
                    query.get("status", [None])[0],
                    int(query.get("limit", ["100"])[0]),
                ))
                return
            if len(parts) == 3 and parts[:2] == ["api", "activities"]:
                self._json(200, app.activities.get(int(parts[2])))
                return
            user_id = self._user_id()
            if parts == ["api", "orders"]:
                self._json(200, app.orders.list_for_user(user_id))
                return
            if len(parts) == 3 and parts[:2] == ["api", "orders"]:
                self._json(200, app.orders.get(user_id, int(parts[2])))
                return
            if parts == ["api", "waitlist"]:
                self._json(200, app.waitlist.list_for_user(user_id))
                return
            if parts == ["api", "refunds"]:
                self._json(200, app.refunds.list_for_user(user_id))
                return
            if parts == ["api", "notifications"]:
                self._json(200, app.notifications.list_for_user(user_id))
                return
            if parts == ["api", "audit"]:
                self._json(200, app.audit.list_logs(limit=int(query.get("limit", ["100"])[0])))
                return
            self._json(404, {"code": "not_found", "message": "接口不存在"})
        except ApplicationError as exc:
            self._json(exc.status_code, {"code": exc.code, "message": exc.message})
        except (KeyError, TypeError, ValueError) as exc:
            self._json(400, {"code": "bad_request", "message": str(exc)})


def main() -> None:
    host = "127.0.0.1"
    port = int(__import__("os").environ.get("PORT", "8080"))
    print(f"活动票务系统运行于 http://{host}:{port}")
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()

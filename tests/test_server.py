import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class ServerRequestTests(unittest.TestCase):
    def test_invalid_utf8_json_body_returns_validation_error(self):
        project_root = Path(__file__).resolve().parents[1]
        script = """
import io
from server import Handler
from code.errors import ValidationError

handler = object.__new__(Handler)
handler.headers = {"Content-Length": "1"}
handler.rfile = io.BytesIO(b"\\xff")
try:
    handler._body()
except ValidationError:
    pass
else:
    raise SystemExit("invalid UTF-8 was accepted")
"""
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(project_root)
        with tempfile.TemporaryDirectory() as working_directory:
            result = subprocess.run(
                [sys.executable, "-c", script],
                cwd=working_directory,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_body_rejects_negative_and_oversized_content_length(self):
        project_root = Path(__file__).resolve().parents[1]
        script = """
import io
from server import Handler
from code.errors import PayloadTooLargeError, ValidationError

handler = object.__new__(Handler)
handler.headers = {"Content-Length": "-1"}
handler.rfile = io.BytesIO(b"")
try:
    handler._body()
except ValidationError:
    pass
else:
    raise SystemExit("negative Content-Length was accepted")

handler.headers = {"Content-Length": "65537"}
handler.rfile = io.BytesIO(b"")
try:
    handler._body()
except PayloadTooLargeError:
    pass
else:
    raise SystemExit("oversized Content-Length was accepted")
"""
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(project_root)
        with tempfile.TemporaryDirectory() as working_directory:
            result = subprocess.run(
                [sys.executable, "-c", script],
                cwd=working_directory,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_maintenance_admin_check(self):
        project_root = Path(__file__).resolve().parents[1]
        script = """
from pathlib import Path
import server
from code.application import Application
from code.errors import AuthorizationError

server.app = Application(Path.cwd() / "test.sqlite3")
normal = server.app.users.register(
    "normal", "password123", "普通用户",
    "110101199001010011", "13800000001",
)
admin = server.app.users.register(
    "admin", "password123", "管理员",
    "110101199002020022", "13800000002",
)
server.app.users.grant_role(admin["id"], "ADMIN")
handler = object.__new__(server.Handler)
try:
    handler._require_admin(normal["id"])
except AuthorizationError:
    pass
else:
    raise SystemExit("normal user passed admin check")
handler._require_admin(admin["id"])
server.app.database.close()
del server.app
"""
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(project_root)
        with tempfile.TemporaryDirectory() as working_directory:
            result = subprocess.run(
                [sys.executable, "-c", script],
                cwd=working_directory,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()

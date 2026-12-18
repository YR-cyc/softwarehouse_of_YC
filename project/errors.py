"""应用错误及其 HTTP 映射。"""


class ApplicationError(Exception):
    """可安全返回给 API 调用方的业务错误。"""

    status_code = 400
    code = "application_error"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ValidationError(ApplicationError):
    status_code = 400
    code = "validation_error"


class PayloadTooLargeError(ApplicationError):
    status_code = 413
    code = "payload_too_large"


class AuthenticationError(ApplicationError):
    status_code = 401
    code = "authentication_error"


class AuthorizationError(ApplicationError):
    status_code = 403
    code = "authorization_error"


class NotFoundError(ApplicationError):
    status_code = 404
    code = "not_found"


class ConflictError(ApplicationError):
    status_code = 409
    code = "conflict"


class PaymentError(ApplicationError):
    status_code = 502
    code = "payment_error"

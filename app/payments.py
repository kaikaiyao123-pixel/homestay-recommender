"""支付网关适配层：把支付能力抽象成可插拔 Provider。

当前内置 MockProvider（自建模拟收银台）：离线可运行、零外部依赖，
能完整覆盖下单锁库存、支付确认、幂等、超时释放、退款与回调验签。
后续接入真实网关（Stripe / 支付宝 / 微信支付）只需新增一个 Provider
实现 `sign` / `verify_notify` 并通过环境变量 PAYMENT_PROVIDER 切换，
业务层（database.py / main.py）无需改动。
"""

import hashlib
import hmac
import os

DEFAULT_MOCK_SECRET = "homestay-mock-pay-secret"


class PaymentProvider:
    """支付网关抽象基类。"""

    name = "base"

    def sign(self, payment_no: str, amount: int, status: str) -> str:
        raise NotImplementedError

    def verify_notify(self, payload: dict) -> bool:
        raise NotImplementedError

    def trade_no(self, payment_no: str) -> str:
        """第三方交易号：Mock 下由支付单号确定性派生。"""
        return "{0}-{1}".format(self.name.upper(), payment_no)


class MockProvider(PaymentProvider):
    """模拟支付网关：用 HMAC-SHA256 对回调做签名校验，模拟真实网关验签。"""

    name = "mock"

    def __init__(self, secret: str | None = None):
        self.secret = secret or os.getenv("MOCK_PAYMENT_SECRET", DEFAULT_MOCK_SECRET)

    @staticmethod
    def _message(payment_no: str, amount: int, status: str) -> str:
        return "{0}|{1}|{2}".format(payment_no, int(amount), status)

    def sign(self, payment_no: str, amount: int, status: str) -> str:
        message = self._message(payment_no, amount, status)
        return hmac.new(self.secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()

    def verify_notify(self, payload: dict) -> bool:
        try:
            expected = self.sign(
                str(payload["payment_no"]), int(payload["amount"]), str(payload["status"])
            )
        except (KeyError, TypeError, ValueError):
            return False
        return hmac.compare_digest(expected, str(payload.get("sign", "")))


def current_provider_name() -> str:
    """当前生效的支付网关名（环境变量 PAYMENT_PROVIDER，默认 mock）。"""
    return (os.getenv("PAYMENT_PROVIDER", "mock").strip().lower() or "mock")


def get_provider(name: str | None = None) -> PaymentProvider | None:
    """按名称取 Provider；未实现的网关返回 None（不支持的网关直接拒绝）。"""
    target = (name or current_provider_name()).strip().lower()
    if target == "mock":
        return MockProvider()
    return None

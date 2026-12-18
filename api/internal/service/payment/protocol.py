"""支付网关适配器协议基类与异常（独立模块，避免与具体渠道适配器循环导入）。

适配器通过 PaymentConfigService.decrypt_payload 获取解密后的商户配置，
管理端「系统配置-支付配置」页面填写正确的商户参数并启用渠道后即可直接使用：
  - wechat: 微信 Native 扫码支付（app_id/mch_id/serial_no/private_key/api_v3_key/notify_url）
  - alipay: 支付宝电脑网站支付（app_id/private_key/ali_public_key/notify_url/return_url）
"""


class PaymentChannelNotConfigured(Exception):
    """支付渠道未开通：未配置密钥或未启用。"""


class PaymentRefundError(Exception):
    """支付渠道退款失败（可转人工处理，不抛成 500）。"""


class PaymentGatewayProtocol:
    provider: str = ""

    def __init__(self, config: dict | None = None):
        self.config = config or {}

    def create_payment(self, order, *, channel: str = "web") -> dict:
        """返回前端支付参数（收银台 URL / 预支付单 / 二维码内容）。

        `channel` 区分客户端形态（2026-12-04 打通 Web 支付链路时引入）：
        - `web`：桌面浏览器 → 跳转页（支付宝 page）/ 扫码（微信 native）
        - `h5`：手机浏览器或 App 内系统浏览器 → H5 跳转（支付宝 wap / 微信 h5）

        适配器按自身能力选择形态；不支持的形态应降级到可用的形态并如实
        返回 `pay_type`，前端据此决定跳转还是展示二维码。

        注意：`pay_type` 不等于「只有一种用法」。`pay_url`（page/h5）本身是
        URL，同样可以渲染成二维码；`code_url`（native）也可以被保存或长按识别。
        手机上「扫自己屏幕」的替代路径是**保存二维码到相册**后用微信/支付宝
        扫一扫选图，或直接**长按识别**——所以移动端并非只能用 H5。
        选 h5 的理由是「跳转唤起 App 更顺手」，不是「native 在手机上不可用」。
        """
        raise NotImplementedError

    def verify_callback(self, payload, headers: dict | None = None) -> dict:
        """校验异步回调签名并返回 {order_no, transaction_id, paid, amount}。"""
        raise NotImplementedError

    def query_status(self, order_no: str) -> dict:
        """主动查询订单状态，返回 {status, transaction_id}。"""
        raise NotImplementedError

    def refund(self, order, *, amount: float, refund_no: str, reason: str = "") -> dict:
        """原路退款（支持部分退款），返回 {refund_id, status, refund_no}。

        - `amount`：本次退款金额（元）；微信按分、支付宝按两位小数元提交；
        - `refund_no`：商户侧退款单号（幂等键，同一订单重试应复用同一单号）；
        - 渠道未配置/未启用抛 `PaymentChannelNotConfigured`，渠道拒绝或网络失败抛 `PaymentRefundError`。
        """
        raise NotImplementedError
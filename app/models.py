"""数据模型定义：房源、用户偏好、反馈、订单。"""

from datetime import datetime

from pydantic import BaseModel, Field, model_validator


class ListingImage(BaseModel):
    """房源上传图片（管理后台维护，前台只读）。"""

    id: int = Field(description="图片 id")
    url: str = Field(description="访问地址 /uploads/xxx")
    width: int = Field(default=0, ge=0, description="宽（px）")
    height: int = Field(default=0, ge=0, description="高（px）")
    size_bytes: int = Field(default=0, ge=0, description="文件大小（字节）")
    original_name: str = Field(default="", description="上传时的原始文件名（仅展示）")
    is_cover: bool = Field(default=False, description="是否封面")
    sort_order: int = Field(default=0, description="展示顺序")
    created_at: datetime | None = Field(default=None, description="上传时间")


class Listing(BaseModel):
    """民宿房源。"""

    id: int
    title: str
    location: str
    price_per_night: int = Field(gt=0, description="每晚价格（元）")
    rating: float = Field(ge=0, le=5, description="评分 0-5")
    tags: list[str] = Field(default_factory=list, description="结构化风格标签")
    description: str = ""
    max_guests: int = Field(ge=1, default=2)
    bedrooms: int = Field(ge=1, default=1)
    image_url: str = ""
    available_rooms: int = Field(ge=0, default=0, description="剩余可订房间数")
    lat: float | None = Field(default=None, ge=-90, le=90, description="纬度（GCJ-02，近似值）")
    lng: float | None = Field(default=None, ge=-180, le=180, description="经度（GCJ-02，近似值）")
    cover_url: str = Field(default="", description="封面图地址（/uploads/...），未上传时为空")
    images: list[ListingImage] = Field(default_factory=list, description="房源图片列表（详情接口返回）")


class UserPreference(BaseModel):
    """用户找房偏好，作为推荐系统的输入。"""

    destination: str = Field(default="", description="目的地，空串表示不限")
    budget_min: int = Field(ge=0, default=0)
    budget_max: int = Field(ge=0, default=100000)
    guests: int = Field(ge=1, default=2)
    tags: list[str] = Field(default_factory=list, description="用户偏好的风格标签")

    @model_validator(mode="after")
    def validate_budget_range(self) -> "UserPreference":
        if self.budget_min > self.budget_max:
            raise ValueError("budget_min 不能大于 budget_max")
        return self


class Feedback(BaseModel):
    """用户对推荐房源的行为反馈。"""

    listing_id: int
    action: str = Field(description="行为类型：favorite / skip / dislike")
    reason: str = Field(default="", description="不喜欢的原因（可选）")
    client_id: str = Field(default="anonymous", description="用户标识，用于隔离不同用户的反馈")

    @staticmethod
    def is_valid_action(action: str) -> bool:
        return action in {"favorite", "skip", "dislike"}


class OrderItem(BaseModel):
    """订单列表中的一条：预订信息 + 房源展示信息。"""

    id: int = Field(description="订单号")
    listing_id: int = Field(description="房源 id")
    title: str = Field(description="房源标题")
    location: str = Field(description="房源地点")
    price_per_night: int = Field(ge=0, description="房源当前每晚价格（元）")
    tags: list[str] = Field(default_factory=list, description="房源标签，供前端选择插画")
    cover_url: str = Field(default="", description="封面图地址（/uploads/...），未上传时为空")
    booked_at: datetime = Field(description="预订时间（ISO 格式）")
    code: str = Field(default="", description="可读订单号")
    check_in: str = Field(default="", description="入住日期 YYYY-MM-DD")
    check_out: str = Field(default="", description="离店日期 YYYY-MM-DD（不占当晚）")
    nights: int = Field(ge=0, default=0, description="晚数")
    rooms: int = Field(ge=0, default=1, description="间数")
    guests: int = Field(ge=0, default=1, description="入住人数")
    unit_price: int = Field(ge=0, default=0, description="下单时单价快照（元/晚）")
    total_price: int = Field(ge=0, default=0, description="订单总价（元）")
    status: str = Field(default="confirmed", description="订单状态")
    payment_no: str = Field(default="", description="关联支付单号")
    payment_status: str = Field(default="", description="支付状态：pending/paid/failed/closed/refunded")
    payment_amount: int = Field(default=0, ge=0, description="支付金额（分）")
    paid_at: datetime | None = Field(default=None, description="支付成功时间")
    hold_expires_at: datetime | None = Field(default=None, description="待支付订单库存保留截止时间")
    can_pay: bool = Field(default=False, description="当前是否可支付")
    can_check_in: bool = Field(default=False, description="当前是否可办理入住")
    can_check_out: bool = Field(default=False, description="当前是否可办理退房")
    can_cancel: bool = Field(default=False, description="当前是否可取消")


class OrderEvent(BaseModel):
    """订单状态流转事件（时间线）。"""

    from_status: str = Field(default="")
    to_status: str = Field(default="")
    actor: str = Field(default="")
    note: str = Field(default="")
    created_at: datetime = Field(description="事件时间")


class PaymentEvent(BaseModel):
    """支付事件（审计 / 收银台时间线）。"""

    type: str = Field(default="")
    payload: str = Field(default="")
    created_at: datetime = Field(description="事件时间")


class OrderDetailResponse(BaseModel):
    """订单详情 + 状态时间线 + 支付事件时间线。"""

    order: OrderItem
    events: list[OrderEvent] = Field(default_factory=list)
    payment_events: list[PaymentEvent] = Field(default_factory=list)


class OrderListResponse(BaseModel):
    """当前身份的订单列表（分页）。"""

    total: int = Field(ge=0, description="该身份的订单总数")
    limit: int = Field(gt=0, description="每页条数")
    offset: int = Field(ge=0, description="偏移量")
    items: list[OrderItem] = Field(default_factory=list)


class OrderStatsResponse(BaseModel):
    """当前身份的订单统计。"""

    total_orders: int = Field(ge=0, description="累计预订间数")
    total_spent: int = Field(ge=0, description="累计消费（元，按每晚价格累加）")

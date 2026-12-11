from pydantic import BaseModel, Field, field_validator


class ChatRequest(BaseModel):
    question: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description="用户的一句自然语言提问",
        examples=["今天深圳穿什么？"],
    )
    session_id: str = Field(
        default="default",
        min_length=1,
        max_length=64,
        description="会话 ID，同一个 ID 共享 Redis 记忆",
        examples=["demo-001"],
    )

    @field_validator("question")
    @classmethod
    def _strip_question(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("问题不能为空")
        return value


class OutfitCard(BaseModel):
    band: str = Field(description="体感温度分档，如 温热 / 微凉")
    summary: str = Field(description="一句话穿搭结论")
    upper: str = Field(description="上装建议")
    lower: str = Field(description="下装建议")
    accessories: list[str] = Field(default_factory=list, description="配件")
    carry: list[str] = Field(default_factory=list, description="携带物")
    tips: list[str] = Field(default_factory=list, description="注意事项")
    basis: str = Field(default="", description="判断依据")


class ChatResponse(BaseModel):
    answer: str = Field(description="小晴的自然语言回答")
    card: OutfitCard | None = Field(default=None, description="结构化穿搭卡")
    data_time: str | None = Field(default=None, description="天气数据时间")

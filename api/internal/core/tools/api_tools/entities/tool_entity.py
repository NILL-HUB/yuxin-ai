from pydantic import BaseModel,Field

class ToolEntity(BaseModel):
    """ API工具实体信息 记录了创建LangChain工具所需的配置信息"""
    id: str = Field(default="",description="API工具提供者对应的id")
    name: str = Field(default="",description="API工具的名称")
    url: str = Field(default="",description="API工具发起请求的URL地址")
    method: str = Field(default="get",description="API工具发起请求的方法")
    description: str = Field(default="",description="API工具的描述信息")
    headers: list[dict] = Field(default_factory=list,description="API工具的请求头信息（已解析明文，凭证来自模型池 KEY 池）")
    parameters: list[dict] = Field(default_factory=list,description="API工具的参数列表信息")
    # 资源池与计费上下文：resource_id = resource_pool_config(id, model_type='api_tool')
    resource_id: str = Field(default="",description="模型池资源行ID（按次计价与凭证来源）")
    account_id: str = Field(default="",description="用户账号ID；为空表示平台承担、不扣费")
    task_id: str = Field(default="",description="任务/消息ID，用于计费幂等")
    credential_key_id: str = Field(default="",description="命中的 KEY 池行ID（失败熔断/额度累计）")
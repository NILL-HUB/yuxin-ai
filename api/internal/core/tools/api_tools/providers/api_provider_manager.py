import logging
from dataclasses import dataclass
from typing import Type, Optional, Callable
from injector import inject
import requests
from langchain_core.tools import StructuredTool
from pydantic import BaseModel,create_model, Field
from internal.core.tools.api_tools.entities import ToolEntity,ParameterTypeMap, ParameterIn

logger = logging.getLogger(__name__)

DEFAULT_API_TOOL_TIMEOUT_SECONDS = 30

@inject
@dataclass
class ApiProviderManager(BaseModel):
    """ API工具提供者管理器 能根据传递的工具配置信息生成自定义LangChain工具"""
    @classmethod
    def _create_tool_func_from_tool_entity(cls,tool_entity:ToolEntity) -> Callable:
        """根据传递的信息创建发起API请求的函数"""

        def tool_func(**kwargs) -> str:
            """API工具请求函数"""
            # 1. 定义变量存储来自path/query/header/cookie/request_body
            parameters = {
                ParameterIn.PATH: {},
                ParameterIn.HEADER: {},
                ParameterIn.QUERY: {},
                ParameterIn.COOKIE: {},
                ParameterIn.REQUEST_BODY: {},
            }
            # 2.更改参数结构映射
            parameter_map = {parameter.get("name"): parameter for parameter in tool_entity.parameters}
            # headers 已由 ApiToolResourceService 解析为明文（凭证优先来自模型池 KEY 池），
            # 运行时不再直接解密 api_tool_provider.headers。
            header_map = {
                header.get("key"): header.get("value")
                for header in tool_entity.headers
                if isinstance(header, dict) and header.get("key")
            }

            # 3.循环遍历传递的所有字段并校验
            for key, value in kwargs.items():
                # 4.提取简直对关联的字段并校验
                parameter = parameter_map.get(key)
                if parameter is None:
                    continue

                # 5.将参数存储到合适的位置上 默认在query上
                parameters[parameter.get("in", ParameterIn.QUERY)][key] = value

            # 6.构建request请求并返回采集的内容
            response = requests.request(
                method=tool_entity.method,
                url=tool_entity.url.format(**parameters[ParameterIn.PATH]),
                params=parameters[ParameterIn.QUERY],
                json=parameters[ParameterIn.REQUEST_BODY],
                headers={**header_map,**parameters[ParameterIn.HEADER]},
                cookies=parameters[ParameterIn.COOKIE],
                timeout=DEFAULT_API_TOOL_TIMEOUT_SECONDS,
            )
            # 7.KEY 池动态路由：成功累计额度、失败熔断（与 LLM 调用同一套 KEY 池语义）
            try:
                from internal.extension.database_extension import db
                from internal.service.runtime_model_pool_service import RuntimeModelPoolService

                pool = RuntimeModelPoolService(db=db)
                if tool_entity.credential_key_id:
                    if response.ok:
                        pool.record_key_success(tool_entity.credential_key_id, credits_used=1)
                    else:
                        pool.record_key_failure(
                            tool_entity.credential_key_id,
                            immediate=response.status_code in (401, 403, 404),
                        )
            except Exception:
                logger.warning(
                    "API 工具 KEY 健康度记录失败 provider=%s", tool_entity.id, exc_info=True
                )

            # 8.按次计费：与 web_search 一致，成功调用后扣费并写对账事件；
            # 无账号/无定价行/特性不可计费时由计费服务自行跳过。
            if response.ok:
                try:
                    from internal.service.api_tool_billing_service import charge_api_tool

                    import hashlib as _hashlib
                    import json as _json

                    params_digest = _hashlib.sha1(
                        _json.dumps(
                            kwargs, sort_keys=True, ensure_ascii=False, default=str
                        ).encode("utf-8")
                    ).hexdigest()[:16]
                    charge_api_tool(
                        tool_entity.account_id or None,
                        model_id=tool_entity.resource_id,
                        task_id=tool_entity.task_id,
                        provider=tool_entity.id,
                        tool_name=tool_entity.name,
                        params_digest=params_digest,
                    )
                except Exception:
                    logger.warning(
                        "API 工具计费失败 provider=%s tool=%s",
                        tool_entity.id,
                        tool_entity.name,
                        exc_info=True,
                    )
            return response.text

        return tool_func
    @classmethod
    def _create_model_from_parameters(cls, parameters: list[dict]) -> Type[BaseModel]:
        """根据传递的parameters参数创建BaseModel子类"""
        fields = {}
        for parameter in parameters:
            field_name = parameter.get("name")
            field_type = ParameterTypeMap.get(parameter.get("type"), str)
            field_required = parameter.get("required", True)
            field_description = parameter.get("description", "")

            fields[field_name] = (
                field_type if field_required else Optional[field_type],
                Field(description=field_description)
            )
        return create_model("DynamicModel", **fields)

    def get_tool(self, tool_entity: ToolEntity) -> BaseModel:
        """根据传递的配置获取自定义API工具"""
        return StructuredTool.from_function(
            func=self._create_tool_func_from_tool_entity(tool_entity),
            name=f"{tool_entity.id}_{tool_entity.name}",
            description=tool_entity.description,
            args_schema=self._create_model_from_parameters(tool_entity.parameters)
        )

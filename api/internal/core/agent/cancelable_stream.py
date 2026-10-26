"""可取消的 LLM 异步流消费（停止生成的核心实现，单一权威）。

背景：LangChain 的 ``astream`` 在两次产出之间可能长时间阻塞（长推理、上游排队、
网络等待），实测可达数分钟。若只在「拿到下一个 chunk 之后」检查停止令牌，用户
点击停止后仍要等下一个 token 才能退出——表现为前端流迟迟不结束。

做法：用独立 asyncio Task 驱动上游流、经有界队列转交；消费者按固定间隔
（``poll_interval``）检查停止令牌。命中后 cancel 该 Task——CancelledError 会抛进
上游异步生成器的 await 点，触发其 finally 关闭网络连接，因此不会留下悬挂的
async generator（历史缺陷：直接 ``break`` 后生成器悬挂，图收尾阻塞数分钟）。

只服务「用户可停止」的 LLM 流（首页助手/多智能体/深度思考）；无令牌时零开销透传。
"""
import asyncio
from typing import Any, AsyncIterator


async def iterate_cancelable(
    stream: AsyncIterator[Any],
    cancel_token: Any,
    *,
    poll_interval: float = 0.2,
) -> AsyncIterator[Any]:
    """把 ``stream`` 包装成可被 ``cancel_token`` 立即打断的异步迭代器。

    Args:
        stream: 上游 LLM 异步流（如 ``llm.astream(messages)``）。
        cancel_token: 具备 ``is_cancelled()`` 的停止令牌；None 时原样透传。
        poll_interval: 无新 chunk 时的令牌轮询间隔（秒），决定停止延迟上限。
    """
    if cancel_token is None:
        async for item in stream:
            yield item
        return

    queue: asyncio.Queue = asyncio.Queue(maxsize=64)
    sentinel = object()
    failure: list[BaseException] = []

    async def _pump() -> None:
        try:
            async for item in stream:
                await queue.put(item)
                if cancel_token.is_cancelled():
                    return
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 - 原样转交给调用方
            failure.append(exc)
        finally:
            try:
                await queue.put(sentinel)
            except asyncio.CancelledError:
                pass

    pump_task = asyncio.create_task(_pump())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=poll_interval)
            except asyncio.TimeoutError:
                if cancel_token.is_cancelled():
                    return
                continue
            if item is sentinel:
                if failure:
                    raise failure[0]
                return
            yield item
            if cancel_token.is_cancelled():
                # 先把已到达的 chunk 交给调用方（已推送片段保留），再结束迭代
                return
    finally:
        if not pump_task.done():
            pump_task.cancel()
        try:
            await pump_task
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 - 收尾阶段不再向调用方抛二次异常
            pass

"""记忆全链路回路 E2E：写入 → 幂等 → 浅检索 → 深读 → 软删 → 清理。

用真实模型/ASR/视觉/ffmpeg 跑一遍，输出 PASS/FAIL 表；结束后定向删除本轮
写入的记忆与媒体资产（message_id 前缀 e2e-loop-），不污染测试账号。
"""

from __future__ import annotations

import time

from app.http.app import app

IMG = "https://dashscope.oss-cn-beijing.aliyuncs.com/images/dog_and_girl.jpeg"
AUD = "https://dashscope.oss-cn-beijing.aliyuncs.com/audios/welcome.mp3"
VID = "https://media.w3.org/2010/05/sintel/trailer.mp4"
EMAIL = "realpath_p0@scale500.local"
CONV = "8cd2e265-85ef-40e2-b2b3-fa7339c471f1"
PREFIX = f"e2e-loop-{int(time.time())}"


def main() -> None:
    with app.app_context():
        from app.http.module import injector
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.model import Account
        from internal.service.memory.media_memory_service import MediaMemoryService
        from internal.service.memory.memory_governor import MemoryGovernor
        from internal.service.memory.memory_write_service import MemoryWriteService
        from internal.service.memory.retriever import MemoryRetriever
        from sqlalchemy import text

        account = db.session.query(Account).filter(Account.email == EMAIL).one()
        owner = MemoryOwnerKey.for_user(account.id).to_key()
        svc = injector.get(MemoryWriteService)
        media = injector.get(MediaMemoryService)
        governor = MemoryGovernor(db=db)
        retriever = MemoryRetriever()
        checks: list[bool] = []

        def chk(name: str, ok: bool, detail: str = "") -> None:
            checks.append(bool(ok))
            print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}", flush=True)

        def write(query: str, answer: str, suffix: str, **kwargs) -> dict:
            return (
                svc.write_from_conversation(
                    account,
                    query,
                    answer,
                    CONV,
                    message_id=f"{PREFIX}-{suffix}",
                    **kwargs,
                )
                or {}
            )

        # 1) 文本写入
        r = write("记忆回路测试：我女儿最喜欢去滨江公园喂鸽子。", "记住了。", "text")
        chk("1 write_text", r.get("status") in {"full", "summary", "diary"}, str(r.get("status")))

        # 2) 幂等（同 message_id 重写）
        r2 = write("记忆回路测试：我女儿最喜欢去滨江公园喂鸽子。", "记住了。", "text")
        chk(
            "2 idempotent",
            r2.get("status") == "skipped" and r2.get("reason") == "duplicate_message",
            str(r2.get("status")),
        )

        # 3) 浅检索命中正文摘要
        ctx = str(
            retriever.retrieve_for_chat(
                "我女儿最喜欢去哪儿喂鸽子", owner, top_k=12, max_chars=6000
            )
            or ""
        )
        chk("3 shallow_recall", "滨江公园" in ctx, f"chars={len(ctx)}")

        # 4) 音频：ASR 全文 + 深读
        write("这段语音备忘讲的是明天开会。", "好。", "audio", audio_urls=[AUD])
        hit = media.read(owner_key=owner, query="刚才那段录音说了什么")
        blob = str(hit.get("transcript") or "") + str(hit.get("summary") or "")
        chk("4 audio_deep_read", bool(hit.get("found")) and "阿里云" in blob)

        # 5) 图片：完整详细描述
        write("这张照片里是我女儿在沙滩玩。", "好。", "image", image_urls=[IMG])
        hit_img = media.read(owner_key=owner, query="那张照片里的狗长什么样")
        detail_len = len(str(hit_img.get("detail_text") or ""))
        chk("5 image_detail_read", bool(hit_img.get("found")) and detail_len > 200, f"len={detail_len}")

        # 6) 视频：时间轴
        write("这段动画预告片帮我记住。", "好。", "video", video_urls=[VID])
        hit_v = media.read(owner_key=owner, query="那个动画预告片讲了什么")
        segs = len(hit_v.get("timeline") or [])
        chk("6 video_timeline", bool(hit_v.get("found")) and segs >= 2, f"segs={segs}")

        # 7) 软删 → 资产不可读（read 校验源记忆 status）
        video_media_id = str(hit_v.get("media_id") or "")
        row = db.session.execute(
            text(
                "SELECT um.embedding_node_id FROM user_memory um "
                "JOIN memory_media_asset a ON a.memory_id = um.id "
                "WHERE a.id = :mid LIMIT 1"
            ),
            {"mid": video_media_id},
        ).first()
        node_id = str(row[0]) if row else ""
        deleted = bool(node_id) and governor.soft_delete_memory(node_id, owner)
        after = media.read(owner_key=owner, query="那个动画预告片讲了什么")
        chk(
            "7 soft_delete_asset_blocked",
            deleted and not (after.get("found") and str(after.get("media_id")) == video_media_id),
            f"deleted={deleted} found={after.get('found')}",
        )

        # 8) 清理本轮写入（定向，按 message_id 前缀；hard delete 同时清资产）
        rows = db.session.execute(
            text(
                "SELECT DISTINCT embedding_node_id FROM user_memory "
                "WHERE metadata->>'message_id' LIKE :p"
            ),
            {"p": f"{PREFIX}-%"},
        ).all()
        node_ids = [str(node) for (node,) in rows if node]
        cleaned = 0
        if node_ids:
            # 不走 governor：脚本环境未必注入图驱动，用 extension 的 driver
            # 强制删图 + 资产 + PG 行，保证可重复清理、零残留。
            from internal.extension.neo4j_extension import get_driver

            driver = get_driver()
            if driver is not None:
                with driver.session() as session:
                    session.run(
                        "MATCH (n) WHERE n.node_id IN $ids DETACH DELETE n",
                        ids=node_ids,
                    )
            db.session.execute(
                text(
                    "DELETE FROM memory_media_asset WHERE memory_id IN "
                    "(SELECT id FROM user_memory WHERE metadata->>'message_id' LIKE :p)"
                ),
                {"p": f"{PREFIX}-%"},
            )
            cleaned = int(
                db.session.execute(
                    text(
                        "DELETE FROM user_memory WHERE metadata->>'message_id' LIKE :p"
                    ),
                    {"p": f"{PREFIX}-%"},
                ).rowcount
                or 0
            )
            db.session.commit()
        left = int(
            db.session.execute(
                text(
                    "SELECT count(*) FROM user_memory WHERE metadata->>'message_id' LIKE :p"
                ),
                {"p": f"{PREFIX}-%"},
            ).scalar()
            or 0
        )
        chk("8 cleanup", cleaned >= 4 and left == 0, f"deleted={cleaned} left={left}")
        print(f"SUMMARY {sum(checks)}/{len(checks)}", flush=True)


if __name__ == "__main__":
    main()

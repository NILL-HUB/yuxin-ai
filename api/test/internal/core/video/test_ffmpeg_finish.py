"""成片精修命令构造单测（`internal.core.video.ffmpeg_finish`）。

重点覆盖 2026-10-13 实测暴露的三类缺陷的守卫：
1. 字幕出框 → `compute_subtitle_style` 必须给出安全区（MarginV/MarginL/R + WrapStyle）
2. 段间响度落差 → `gain_for_loudness` 对齐增益与 `build_finish_command` 的逐段 volume
3. BGM 长度不匹配 → 循环 + 按成片时长 atrim + 侧链压低 + amix
"""

import pytest

from internal.core.video.ffmpeg_finish import (
    GRADE_PRESETS,
    atempo_chain,
    build_clip_normalize_command,
    build_finish_command,
    build_loudness_analysis_command,
    build_loudness_normalize_command,
    build_stabilize_detect_command,
    compute_subtitle_style,
    gain_for_loudness,
    normalize_plan,
    parse_loudness_json,
    parse_loudness_report,
    render_ass,
)


def _plan(**overrides):
    plan = {
        "clips": [
            {"document_id": "d1", "in_sec": 0.8, "out_sec": 4.6, "grade": "warm_soft"},
            {"document_id": "d2", "in_sec": 0.5, "out_sec": 4.5, "speed": 1.25},
        ],
        "transitions": {"type": "fade", "duration_sec": 0.35},
        "audio": {"loudness_lufs": -14, "denoise": True},
        "subtitles": {"cues": [{"start": 0, "end": 4, "text": "抄经，是给自己的一场静心"}]},
        "output": {"width": 1080, "height": 1920, "fps": 30, "name": "测试成片"},
    }
    plan.update(overrides)
    return plan


class TestNormalizePlan:
    def test_defaults_and_validation(self):
        normalized = normalize_plan(_plan())
        assert normalized["transitions"]["duration_sec"] == 0.35
        assert normalized["audio"]["loudness_lufs"] == -14.0
        assert normalized["output"]["width"] == 1080
        assert len(normalized["clips"]) == 2
        assert normalized["clips"][1]["speed"] == 1.25

    def test_rejects_empty_clips(self):
        with pytest.raises(ValueError, match="至少需要一段"):
            normalize_plan({"clips": [], "output": {}})

    def test_rejects_bad_speed_and_grade(self):
        with pytest.raises(ValueError, match="speed"):
            normalize_plan(_plan(clips=[{"document_id": "d1", "speed": 9.0}]))
        with pytest.raises(ValueError, match="grade"):
            normalize_plan(_plan(clips=[{"document_id": "d1", "grade": "科幻"}]))

    def test_rejects_bad_cue_range(self):
        with pytest.raises(ValueError, match="结束时间"):
            normalize_plan(
                _plan(subtitles={"cues": [{"start": 3, "end": 1, "text": "x"}]})
            )

    def test_keeps_per_item_knowledge_base(self):
        normalized = normalize_plan(
            _plan(
                clips=[{"document_id": "d1", "knowledge_base_id": "音乐库"}],
                audio={"bgm": {"document_id": "b1", "knowledge_base_id": "音乐库"}},
            )
        )
        assert normalized["clips"][0]["knowledge_base_id"] == "音乐库"
        assert normalized["audio"]["bgm"]["knowledge_base_id"] == "音乐库"


class TestSubtitleSafety:
    def test_style_has_safe_area_and_wrap(self):
        style = compute_subtitle_style(1080, 1920)
        assert "WrapStyle=0" in style  # 自动换行 → 长句不再溢出画面
        assert "MarginV=230" in style  # 12% × 1920，避开平台底部 UI
        assert "MarginL=65" in style and "MarginR=65" in style
        assert "FontSize=61" in style
        assert "Outline=3" in style

    def test_style_scales_with_output(self):
        small = compute_subtitle_style(720, 1280)
        assert "FontSize=41" in small and "MarginV=154" in small


class TestAudioHelpers:
    def test_atempo_chain_within_single_stage(self):
        assert atempo_chain(1.0) == "anull"
        assert atempo_chain(1.25) == "atempo=1.2500"

    def test_atempo_chain_splits_extremes(self):
        assert atempo_chain(4.0) == "atempo=2.0,atempo=2.0000"
        assert atempo_chain(0.25) == "atempo=0.5,atempo=0.5000"

    def test_gain_alignment_clamped(self):
        assert gain_for_loudness(-20.0, -14.0) == 6.0
        assert gain_for_loudness(-53.9, -14.0) == 12.0  # 近静音段不无限抬升底噪
        assert gain_for_loudness(None, -14.0) == 0.0

    def test_parse_loudness_json(self):
        stderr = (
            '[Parsed_loudnorm_0 @ 0x1] \n{\n\t"input_i" : "-23.41",\n'
            '\t"input_tp" : "-3.20"\n}'
        )
        assert parse_loudness_json(stderr) == pytest.approx(-23.41)
        assert parse_loudness_json("no json here") is None
        assert parse_loudness_json('{"input_i" : "-inf"}') is None


class TestBuildFinishCommand:
    def _cmd(self, **kwargs):
        return build_finish_command(
            "ffmpeg",
            clip_paths=kwargs.get("clip_paths", ["/w/c1.mp4", "/w/c2.mp4"]),
            clip_durations=kwargs.get("clip_durations", [5.0, 5.0]),
            plan=kwargs.get("plan") or normalize_plan(_plan()),
            output="/w/out.mp4",
            srt_path=kwargs.get("srt_path", "/w/sub.srt"),
            bgm_path=kwargs.get("bgm_path"),
            bgm_gain_db=kwargs.get("bgm_gain_db", 0.0),
        )

    def test_graph_covers_all_stages(self):
        """装配图：转场 + 首尾 fade + 安全区字幕 + 音频拼接 + 真峰护栏。

        响度归一**不**在装配遍：装配产物还要测一遍 I/TP/LRA，再由
        `build_loudness_normalize_command` 做第二遍精确归一（单一权威）。
        """
        cmd = self._cmd()
        graph = cmd[cmd.index("-filter_complex") + 1]
        for token in (
            "xfade=transition=fade",    # 转场
            "fade=t=in", "fade=t=out",  # 首尾淡入淡出
            "subtitles=filename=",  # 字幕（显式 ASS，样式在文件头，不再 force_style）
            "acrossfade=d=0.350",                  # 音频拼接
            "alimiter=limit=-1.0dB",               # 进 AAC 前的真峰护栏
        ):
            assert token in graph, f"滤镜图缺少 {token}"
        assert "loudnorm" not in graph, "装配遍不做响度归一（改由成片级第二遍完成）"
        assert "trim=start=" not in graph  # 掐头去尾在逐段归一里完成
        assert "-t" in cmd and "-movflags" in cmd
        # 采样率必须显式落回 48k（防 loudnorm 把音轨带成 96k）
        assert cmd[cmd.index("-ar") + 1] == "48000"

    def test_per_clip_gain_applied_in_normalize(self):
        plan = normalize_plan(_plan())
        plan["clips"][0]["gain_db"] = 12.0
        cmd = build_clip_normalize_command(
            "ffmpeg", source="/w/in.mp4", output="/w/n.mp4",
            clip=plan["clips"][0], width=1080, height=1920, fps=30,
        )
        assert "volume=12.00dB" in cmd[cmd.index("-af") + 1]

    def test_bgm_loop_trim_duck_mix(self):
        plan = normalize_plan(
            _plan(audio={"loudness_lufs": -14, "bgm": {"document_id": "b1", "gain_db": -18}})
        )
        cmd = self._cmd(plan=plan, bgm_path="/w/bgm.mp3", bgm_gain_db=-4.0)
        assert "-stream_loop" in cmd  # 短 BGM 循环铺满
        graph = cmd[cmd.index("-filter_complex") + 1]
        assert "atrim=start=0.000:end=" in graph  # 按成片长度截片段
        assert "volume=-4.00dB" in graph
        assert "sidechaincompress=" in graph      # 原声侧链压低 BGM
        assert "asplit=2" in graph                # 原声分流（标签只能消费一次）
        assert "amix=inputs=2" in graph

    def test_no_transition_uses_concat(self):
        plan = normalize_plan(_plan(transitions={"type": "none"}))
        graph = self._cmd(plan=plan)[self._cmd(plan=plan).index("-filter_complex") + 1]
        assert "concat=n=2:v=1:a=0" in graph
        assert "xfade" not in graph


def test_build_stabilize_detect_command():
    cmd = build_stabilize_detect_command(
        "ffmpeg", source="/w/in.mp4", transform_file="/w/t.trf"
    )
    assert "vidstabdetect" in cmd[cmd.index("-vf") + 1]
    assert "result='/w/t.trf'" in cmd[cmd.index("-vf") + 1]  # 路径统一走 _filter_path 转义
    assert "-an" in cmd, "分析遍应跳过音频解码（只看画面）"
    assert cmd[-1] == "-"  # 只分析不写视频


def test_normalize_command_carries_stabilize_and_audio_chain():
    """逐段归一：防抖变换 + 掐头去尾 + 变速 + 调色 + 降噪/增益 + 统一规格（低内存独立一遍）。"""
    plan = normalize_plan(_plan())
    clip = plan["clips"][1]  # speed=1.25 的那段
    clip["gain_db"] = 6.0
    cmd = build_clip_normalize_command(
        "ffmpeg", source="/w/in.mp4", output="/w/norm.mp4", clip=clip,
        width=1080, height=1920, fps=30, transform_file="/w/t.trf",
    )
    video = cmd[cmd.index("-vf") + 1]
    audio = cmd[cmd.index("-af") + 1]
    for token in ("vidstabtransform=", "unsharp", "trim=start=0.500:end=4.500",
                  "setpts=(PTS-STARTPTS)/1.2500", "scale=1080:1920", "fps=30"):
        assert token in video, f"视频链缺少 {token}"
    for token in ("atrim=start=0.500:end=4.500", "atempo=1.2500", "highpass=f=80",
                  "afftdn=nf=-25", "volume=6.00dB", "aresample=48000"):
        assert token in audio, f"音频链缺少 {token}"
    assert "-ar" in cmd and cmd[cmd.index("-ar") + 1] == "48000"


def test_build_loudness_analysis_command():
    cmd = build_loudness_analysis_command("ffmpeg", source="/w/in.mp4")
    assert "print_format=json" in cmd[cmd.index("-af") + 1]
    assert "-vn" in cmd, "响度分析遍应跳过视频解码"
    assert cmd[-1] == "-"


def test_grade_presets_are_known_set():
    assert set(GRADE_PRESETS) == {"none", "warm_soft", "clean_cool", "vivid"}


class TestRenderAss:
    def test_ass_header_playres_and_pixel_style(self):
        """ASS 的 PlayRes 必须是输出尺寸 → FontSize/Margin 都是像素，不随默认 PlayRes 缩放。"""
        ass = render_ass(
            [{"start": 0, "end": 4, "text": "抄经，是给自己的一场静心"}],
            width=1080, height=1920,
        )
        assert "PlayResX: 1080" in ass and "PlayResY: 1920" in ass
        assert "Style: Default,Noto Serif CJK SC,61," in ass  # 1920×3.2%
        assert ",65,65,230,1" in ass  # MarginL/R=6%宽, MarginV=12%高
        assert "Dialogue: 0,0:00:00.00,0:00:04.00,Default" in ass

    def test_cjk_hard_wrap_every_14_chars(self):
        """CJK 无空格：必须按字数硬换行（libass 智能换行不会断句）。"""
        ass = render_ass(
            [{"start": 0, "end": 3, "text": "钰字辈合伙人女性共创平台邀你成为合伙人"}],
            width=1080, height=1920,
        )
        dialogue = [line for line in ass.splitlines() if line.startswith("Dialogue:")][0]
        assert "\\N" in dialogue
        body = dialogue.rsplit(",,", 1)[1]  # 文本是最后一个字段
        assert len(body.split("\\N")[0]) == 14

    def test_skips_empty_and_zero_length_cues(self):
        ass = render_ass(
            [{"start": 0, "end": 0, "text": "零长度"}, {"start": 1, "end": 2, "text": "  "}],
            width=720, height=1280,
        )
        assert "Dialogue:" not in ass


# ── 成片级两遍响度归一（2026-10-13 实测缺陷守卫） ──────────────────────────
#
# 背景：装配遍内的单遍 loudnorm 只是近似——实测成片 -12.19 LUFS（目标 -14，
# 偏 1.8dB）、真峰 -1.45（规格 ≤ -1.5），且音轨被带成 96kHz。修复：装配遍只
# 混音 + 真峰护栏；装配后测一遍，再用 measured_* 走第二遍精确归一。


class TestLoudnessNormalize:
    def test_deterministic_gain_from_measured_values(self):
        """响度不达标的主约束：gain = target − measured_I（本例实测 -11.85 → -2.15dB）。"""
        cmd = build_loudness_normalize_command(
            "ffmpeg", source="/w/in.mp4", output="/w/out.mp4",
            measured={"input_i": "-11.85", "input_tp": "-1.49"},
            target_lufs=-14.0,
        )
        chain = cmd[cmd.index("-af") + 1]
        assert "volume=-2.15dB" in chain
        # 样本峰限幅器兜底 + 采样率落回 48k
        assert "alimiter=limit=-1.50dB" in chain
        assert "aresample=48000" in chain
        # 视频流复制：归一不得重编码画面
        assert cmd[cmd.index("-c:v") + 1] == "copy"
        assert cmd[cmd.index("-ar") + 1] == "48000"
        assert "loudnorm" not in chain  # 不再依赖 loudnorm 的模式自适应

    def test_true_peak_constraint_wins_when_crest_factor_high(self):
        """峰值约束更严时以峰值优先：宁可少 1dB 响度，也不许真峰越界。"""
        cmd = build_loudness_normalize_command(
            "ffmpeg", source="/w/in.mp4", output="/w/out.mp4",
            measured={"input_i": "-14.0", "input_tp": "-0.50"},
        )
        chain = cmd[cmd.index("-af") + 1]
        assert "volume=-1.00dB" in chain  # -1.5 - (-0.5) = -1.0 更严

    def test_quiet_material_gets_boost_within_peak(self):
        cmd = build_loudness_normalize_command(
            "ffmpeg", source="/w/in.mp4", output="/w/out.mp4",
            measured={"input_i": "-20.0", "input_tp": "-8.0"},
        )
        chain = cmd[cmd.index("-af") + 1]
        assert "volume=6.00dB" in chain  # 响度 +6 比峰值上限 +6.5 更严

    def test_report_parser_returns_full_block(self):
        stderr = (
            "[Parsed_loudnorm_0 @ 0x1] \n{\n"
            '\t"input_i" : "-12.19",\n\t"input_tp" : "-1.45",\n'
            '\t"input_lra" : "4.90",\n\t"input_thresh" : "-22.70",\n'
            '\t"target_offset" : "-0.72"\n}\n'
        )
        report = parse_loudness_report(stderr)
        assert report is not None
        assert report["input_tp"] == "-1.45"
        assert parse_loudness_json(stderr) == pytest.approx(-12.19)
        assert parse_loudness_report("no json here") is None


# ── 字幕换行：标点优先（词不被切断） ───────────────────────────────────────


class TestSubtitleWrapping:
    def _dialogue(self, text: str, *, max_chars: int = 14) -> str:
        import internal.core.video.ffmpeg_finish as mod

        ass = render_ass(
            [{"start": 0, "end": 3, "text": text}],
            width=1080, height=1920, font_name="X",
        )
        _ = max_chars, mod
        return [line for line in ass.splitlines() if line.startswith("Dialogue:")][0]

    def test_breaks_at_punctuation_not_mid_word(self):
        """17 字含顿号/逗号：必须在标点处断开，不得把「遇见自己」切成「遇/见自己」。"""
        dialogue = self._dialogue("唱佛歌、执笔落墨，在修行里遇见自己")
        body = dialogue.rsplit(",,", 1)[1]
        assert "\\N" in body
        first, second = body.split("\\N", 1)
        assert first == "唱佛歌、执笔落墨，"   # 标点处断行
        assert second == "在修行里遇见自己"
        assert "遇见" in second  # 词完整

    def test_short_text_stays_single_line(self):
        dialogue = self._dialogue("一炷心香，一纸经文")
        assert "\\N" not in dialogue

    def test_long_unpunctuated_text_still_hard_wraps(self):
        """无标点长句没有可依赖的断点：仍按字数兜底切分。"""
        dialogue = self._dialogue("钰字辈女性共创平台邀请每一位想修行的女性加入我们共创")
        body = dialogue.rsplit(",,", 1)[1]
        assert "\\N" in body
        assert all(len(line) <= 14 for line in body.split("\\N"))


# ── 变速片段的时长不得二次除以 speed（转场/结尾截断守卫） ───────────────────


def test_clip_duration_is_post_speed_probe():
    import internal.core.video.ffmpeg_finish as mod

    plan = normalize_plan(_plan())
    clip = plan["clips"][1]  # speed=1.25 的那段
    assert clip["speed"] == 1.25
    # 归一后 ±probe 得到的就是成片时长（setpts/atempo 已生效），不再除 speed
    assert mod._clip_duration(clip, 4.0) == pytest.approx(4.0)


# ── 滤镜路径转义（Windows 绝对路径，2026-10-13 实测） ──────────────────────
#
# 背景：filtergraph 的 `:` 是选项分隔符。Windows 盘符路径裸写进去必然解析失败：
# `vidstabdetect=...:result=C:/Users/...` 报 "No option name near '/Users/...'"，
# 探测遍整条失败 → 防抖静默失效（成片看不出防抖，但也没报错）。
# 统一由 `_filter_path` 转义：反斜杠转正斜杠 + 转义 `:`/`'` + 单引号包裹。


def test_filter_path_escapes_windows_drive_colon():
    from internal.core.video.ffmpeg_finish import _filter_path

    escaped = _filter_path(r"C:\Users\me\AppData\Local\Temp\w\s1.trf")
    assert escaped == "'C\:/Users/me/AppData/Local/Temp/w/s1.trf'"


def test_stabilize_detect_escapes_transform_path():
    cmd = build_stabilize_detect_command(
        "ffmpeg", source=r"C:\w\in.mp4", transform_file=r"C:\w\s1.trf"
    )
    vf = cmd[cmd.index("-vf") + 1]
    assert "result='C\:/w/s1.trf'" in vf, vf


def test_normalize_escapes_transform_input_path():
    plan = normalize_plan(_plan())
    clip = dict(plan["clips"][0])
    clip["stabilize"] = True
    cmd = build_clip_normalize_command(
        "ffmpeg", source=r"C:\w\in.mp4", output=r"C:\w\out.mp4", clip=clip,
        width=1080, height=1920, fps=30, transform_file=r"C:\w\s1.trf",
    )
    vf = cmd[cmd.index("-vf") + 1]
    assert "vidstabtransform=input='C\:/w/s1.trf'" in vf, vf


def test_finish_escapes_subtitle_path():
    plan = normalize_plan(_plan())
    cmd = build_finish_command(
        "ffmpeg", clip_paths=["/w/c1.mp4", "/w/c2.mp4"], clip_durations=[5.0, 5.0],
        plan=plan, output="/w/out.mp4", srt_path=r"C:\w\sub.ass",
    )
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "subtitles=filename='C\:/w/sub.ass'" in graph, graph


# ── 调色预设别名归一（2026-10-13 实测：模型写 "warm" 被拒 → 整链卡死） ──────


def test_grade_aliases_normalize_natural_wording():
    """模型写自然说法（warm/暖/冷调…）应被归一为规范预设，而不是直接拒绝。"""
    from internal.core.video.ffmpeg_finish import normalize_plan

    for raw, expected in (
        ("warm", "warm_soft"),
        ("Warm_Soft", "warm_soft"),
        ("暖调", "warm_soft"),
        ("clean", "clean_cool"),
        ("冷调", "clean_cool"),
        ("鲜艳", "vivid"),
        ("不调色", "none"),
    ):
        plan = normalize_plan({
            "clips": [{"document_id": "d1", "in_sec": 0, "out_sec": 3, "grade": raw}],
        })
        assert plan["clips"][0]["grade"] == expected, raw


def test_unknown_grade_still_rejected_with_readable_message():
    """真正非法的值仍要拦下（并给出可选值），避免静默产出错误风格。"""
    import pytest

    from internal.core.video.ffmpeg_finish import normalize_plan

    with pytest.raises(ValueError, match="grade 非法"):
        normalize_plan({
            "clips": [{"document_id": "d1", "in_sec": 0, "out_sec": 3, "grade": "赛博朋克"}],
        })

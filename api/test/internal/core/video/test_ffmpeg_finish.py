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
    estimate_output_seconds,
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
    # 2026-10-16 扩展：+cinematic/mono/fresh/film（用户「剪辑效果差点意思」）
    assert set(GRADE_PRESETS) == {
        "none", "warm_soft", "clean_cool", "vivid",
        "cinematic", "mono", "fresh", "film",
    }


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

    def test_silent_measured_values_do_not_produce_infinite_gain(self):
        """纯静音成片（无 BGM 的图片/静音视频）：loudnorm 报 -inf，增益必须为 0。

        2026-11 实测缺陷：`float("-inf")` 是合法浮点，参与 min() 后得到
        `volume=infdB`，ffmpeg 编出的“静音”音轨是满幅直流（-1.5dB RMS）→ 爆音。
        """
        for payload in (
            {"input_i": "-inf", "input_tp": "-inf"},
            {"input_i": "nan", "input_tp": "nan"},
            {"input_i": "-110.0", "input_tp": "-90.0"},
        ):
            cmd = build_loudness_normalize_command(
                "ffmpeg", source="/w/in.mp4", output="/w/out.mp4", measured=payload,
            )
            chain = cmd[cmd.index("-af") + 1]
            assert "volume=0.00dB" in chain, chain
            assert "inf" not in chain and "nan" not in chain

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


# ── 开场大标题（Title 双样式 ASS）与画中画覆盖层（2026-10-14 自主性优化） ────
#
# 背景：此前成片只有底部字幕、无开场大字标题、无画中画/贴纸层，且抽出音频被标成
# video——不符合合格短视频规范。本轮给成片引擎补两层：cue.role=title → Title 样式；
# plan.overlays → 叠加层（锚点定位 + 时间窗 + 循环铺满）。


class TestCueRoleAndTitleStyle:
    def test_cue_role_aliases(self):
        from internal.core.video.ffmpeg_finish import normalize_cue_role

        assert normalize_cue_role("title") == "title"
        assert normalize_cue_role("标题") == "title"
        assert normalize_cue_role("大标题") == "title"
        assert normalize_cue_role("hook") == "title"
        assert normalize_cue_role("字幕") == "subtitle"
        assert normalize_cue_role("旁白") == "subtitle"
        assert normalize_cue_role(None) == "subtitle"
        assert normalize_cue_role("whatever") == "subtitle"

    def test_normalize_plan_preserves_cue_role(self):
        """守卫丢字段断链：role 必须穿过 normalize_plan（render_ass 靠它分流样式）。"""
        plan = normalize_plan(_plan(
            subtitles={"cues": [
                {"start": 0, "end": 3, "text": "抄经静心", "role": "标题"},
                {"start": 3, "end": 8, "text": "加入钰字辈合伙人"},
            ]},
        ))
        cues = plan["subtitles"]["cues"]
        assert cues[0]["role"] == "title"
        assert cues[1]["role"] == "subtitle"

    def test_render_ass_emits_title_style_on_top_layer(self):
        ass = render_ass(
            [
                {"start": 0, "end": 3, "text": "抄经，一场静心", "role": "title"},
                {"start": 3, "end": 8, "text": "加入钰字辈合伙人"},
            ],
            width=1080, height=1920,
        )
        assert "Style: Title," in ass
        title_lines = [l for l in ass.splitlines() if ",Title," in l and l.startswith("Dialogue:")]
        default_lines = [l for l in ass.splitlines() if ",Default," in l and l.startswith("Dialogue:")]
        assert len(title_lines) == 1 and len(default_lines) == 1
        # Title 用 layer=1（压在普通字幕之上）、顶部居中（Alignment=8）、大字（1920×7%≈134）
        assert title_lines[0].startswith("Dialogue: 1,")
        style_line = [l for l in ass.splitlines() if l.startswith("Style: Title,")][0]
        fields = style_line.split(",")
        assert int(fields[2]) == 134  # Fontsize ≈ 1920×7%
        assert fields[18] == "8"      # Alignment 顶部居中
        assert fields[15] == "3"      # BorderStyle=3（铺底框）

    def test_title_wraps_at_8_chars(self):
        ass = render_ass(
            [{"start": 0, "end": 3, "text": "钰字辈合伙人女性共创平台欢迎你", "role": "title"}],
            width=1080, height=1920,
        )
        dialogue = [l for l in ass.splitlines() if l.startswith("Dialogue:")][0]
        body = dialogue.rsplit(",,", 1)[1]
        assert len(body.split(chr(92) + "N")[0]) == 8


class TestOverlayLayer:
    def test_normalize_plan_overlays_defaults_and_validation(self):
        plan = normalize_plan(_plan(overlays=[
            {"document_id": "sticker1", "start": 2, "end": 6, "width": 300},
        ]))
        overlay = plan["overlays"][0]
        assert overlay["anchor"] == "bottom_right"  # 缺省锚点
        assert overlay["margin"] == 40
        assert overlay["opacity"] == 1.0
        assert overlay["width"] == 300

    def test_overlay_width_minimum_and_max_count(self):
        with pytest.raises(ValueError, match="width 至少"):
            normalize_plan(_plan(overlays=[
                {"document_id": "s", "start": 0, "end": 2, "width": 10},
            ]))
        with pytest.raises(ValueError, match="最多 6 个"):
            normalize_plan(_plan(overlays=[
                {"document_id": f"s{i}", "start": 0, "end": 2, "width": 200}
                for i in range(7)
            ]))

    def test_overlay_position_anchors(self):
        from internal.core.video.ffmpeg_finish import _overlay_position

        ov = {"width": 200, "margin": 40, "anchor": "bottom_right"}
        assert _overlay_position(ov, width=1080, height=1920) == (840, 1680)
        ov["anchor"] = "top_left"
        assert _overlay_position(ov, width=1080, height=1920) == (40, 40)
        ov["anchor"] = "top_right"
        assert _overlay_position(ov, width=1080, height=1920) == (840, 40)
        ov["anchor"] = "center"
        assert _overlay_position(ov, width=1080, height=1920) == (440, 860)
        # 显式 x/y 优先于锚点
        ov_xy = {"width": 200, "x": 111, "y": 222}
        assert _overlay_position(ov_xy, width=1080, height=1920) == (111, 222)

    def test_build_finish_command_overlay_chain(self):
        plan = normalize_plan(_plan(overlays=[
            {"document_id": "sticker1", "start": 2.0, "end": 6.0, "width": 300,
             "anchor": "bottom_right"},
        ]))
        cmd = build_finish_command(
            "ffmpeg", clip_paths=["/w/c1.mp4", "/w/c2.mp4"], clip_durations=[5.0, 5.0],
            plan=plan, output="/w/out.mp4",
            srt_path="/w/sub.ass", overlay_paths=["/w/ov0.png"],
        )
        # 覆盖层输入：循环铺满可见时间段
        joined = " ".join(cmd)
        assert "-stream_loop -1 -i /w/ov0.png" in joined, joined
        graph = cmd[cmd.index("-filter_complex") + 1]
        # 缩放 + 时间对齐（贴纸 0 时刻 → 成片 start）+ 时间窗可见 + 结束后透传
        assert "scale=300:-2" in graph
        assert "setpts=PTS-STARTPTS+2.000/TB" in graph
        assert "overlay=x=740:y=1580" in graph  # 1080-300-40, 1920-300-40
        assert "enable='between(t,2.000,6.000)'" in graph
        assert "eof_action=pass" in graph

    def test_overlay_paths_must_match_plan(self):
        plan = normalize_plan(_plan(overlays=[
            {"document_id": "s1", "start": 0, "end": 2, "width": 200},
        ]))
        with pytest.raises(ValueError, match="一一对应"):
            build_finish_command(
                "ffmpeg", clip_paths=["/w/c1.mp4"], clip_durations=[5.0],
                plan=plan, output="/w/out.mp4",
            )

    def test_overlay_sits_below_subtitles(self):
        """字幕必须最后叠加（在最上层）：overlay 标签出现早于 subtitles 标签。"""
        plan = normalize_plan(_plan(overlays=[
            {"document_id": "s1", "start": 0, "end": 2, "width": 200},
        ]))
        cmd = build_finish_command(
            "ffmpeg", clip_paths=["/w/c1.mp4", "/w/c2.mp4"], clip_durations=[5.0, 5.0],
            plan=plan, output="/w/out.mp4",
            srt_path="/w/sub.ass", overlay_paths=["/w/ov0.png"],
        )
        graph = cmd[cmd.index("-filter_complex") + 1]
        assert graph.index("overlay=") < graph.index("subtitles=filename=")

class TestSpeedCurveAndEffects:
    """变速曲线 / 光流补帧 / 转场枚举（2026-10-16 用户需求：曲线变速 + 光流补帧 + 更多转场）。"""

    def test_speed_curve_normalization_and_validation(self):
        from internal.core.video.ffmpeg_finish import normalize_speed_curve

        # 端点自动补齐（首点 pos>0 → 前插；末点 pos<1 → 后补）
        points = normalize_speed_curve([{"pos": 0.3, "speed": 0.5}, {"pos": 0.8, "speed": 2.0}])
        assert points[0] == {"pos": 0.0, "speed": 0.5}
        assert points[-1] == {"pos": 1.0, "speed": 2.0}
        # 乱序输入按 pos 排序
        points = normalize_speed_curve(
            [{"pos": 1.0, "speed": 2.0}, {"pos": 0.0, "speed": 1.0}]
        )
        assert [p["pos"] for p in points] == [0.0, 1.0]

        for bad in (
            [{"pos": 0, "speed": 1}],  # 少于 2 点
            [{"pos": -0.1, "speed": 1}, {"pos": 1, "speed": 1}],
            [{"pos": 0, "speed": 9}, {"pos": 1, "speed": 1}],
            [{"pos": 0.5, "speed": 1}, {"pos": 0.5, "speed": 1}],  # 重复 pos
            [{"pos": 0, "speed": "x"}, {"pos": 1, "speed": 1}],
        ):
            with pytest.raises(ValueError):
                normalize_speed_curve(bad)

    def test_curve_integral_constant_speed_matches_linear(self):
        from internal.core.video.ffmpeg_finish import curve_output_time, normalize_speed_curve

        # 常速曲线（两点同速）：F(t) = t / s —— 与解析解一致
        curve = normalize_speed_curve([{"pos": 0.0, "speed": 2.0}, {"pos": 1.0, "speed": 2.0}])
        assert curve_output_time(curve, 10.0, 4.0) == pytest.approx(2.0, rel=1e-6)

    def test_curve_integral_slow_segment_extends_time(self):
        from internal.core.video.ffmpeg_finish import curve_output_time, normalize_speed_curve

        # 子弹时间：中段 0.5x 慢放——输出时长必须显著大于素材时长
        curve = normalize_speed_curve(
            [
                {"pos": 0.0, "speed": 1.0},
                {"pos": 0.4, "speed": 1.0},
                {"pos": 0.6, "speed": 0.5},
                {"pos": 1.0, "speed": 1.0},
            ]
        )
        out_sec = curve_output_time(curve, 2.0, 2.0)
        assert out_sec > 2.0  # 慢段必然拉长

    def test_normalize_plan_accepts_curve_and_optical_flow(self):
        normalized = normalize_plan(
            _plan(
                clips=[
                    {
                        "document_id": "d1",
                        "in_sec": 0.0,
                        "out_sec": 4.0,
                        "speed_curve": [
                            {"pos": 0.0, "speed": 1.0},
                            {"pos": 0.5, "speed": 0.5},
                            {"pos": 1.0, "speed": 1.0},
                        ],
                        "interpolate": "光流",
                    }
                ]
            )
        )
        clip = normalized["clips"][0]
        assert clip["speed"] == 1.0  # 曲线优先：固定 speed 归一
        assert len(clip["speed_curve"]) == 3
        assert clip["interpolate"] == "optical_flow"

    def test_normalize_plan_rejects_curve_without_out_sec_and_bad_interpolate(self):
        with pytest.raises(ValueError, match="out_sec 必填"):
            normalize_plan(
                _plan(
                    clips=[
                        {
                            "document_id": "d1",
                            "in_sec": 0.0,
                            "speed_curve": [
                                {"pos": 0.0, "speed": 1.0},
                                {"pos": 1.0, "speed": 0.5},
                            ],
                        }
                    ]
                )
            )
        with pytest.raises(ValueError, match="interpolate 非法"):
            normalize_plan(
                _plan(clips=[{"document_id": "d1", "in_sec": 0, "out_sec": 3, "interpolate": "magic"}])
            )

    def test_transition_types_extended_with_aliases(self):
        for transition, expected in (
            ("叠化", "dissolve"),
            ("slideleft", "slideleft"),
            ("fadeblack", "fadeblack"),
            ("", "fade"),
        ):
            normalized = normalize_plan(_plan(transitions={"type": transition, "duration_sec": 0.4}))
            assert normalized["transitions"]["type"] == expected
        with pytest.raises(ValueError, match="transitions.type 非法"):
            normalize_plan(_plan(transitions={"type": "explode", "duration_sec": 0.4}))

    def test_normalize_command_uses_filter_complex_for_curve(self):
        from internal.core.video.ffmpeg_finish import normalize_speed_curve

        curve = normalize_speed_curve(
            [{"pos": 0.0, "speed": 1.0}, {"pos": 0.5, "speed": 0.5}, {"pos": 1.0, "speed": 1.0}]
        )
        cmd = build_clip_normalize_command(
            "ffmpeg",
            source="in.mp4",
            output="out.mp4",
            clip={
                "document_id": "d", "in_sec": 0.0, "out_sec": 4.0, "speed": 1.0,
                "speed_curve": curve, "interpolate": "none", "grade": "none",
                "stabilize": False, "denoise": True, "gain_db": 0,
            },
            width=1080, height=1920, fps=30,
        )
        joined = " ".join(cmd)
        assert "-filter_complex" in cmd and "-map" in cmd
        assert "[vout]" in joined and "[aout]" in joined
        assert "concat=n=" in joined  # 音频分段拼接
        assert "atempo=" in joined
        assert "setpts=(" in joined  # 曲线表达式
        assert "lt(T\\," in joined  # filtergraph 逗号已转义（否则 No such filter）
        assert "-vf" not in cmd  # 曲线走 filter_complex 路径

    def test_normalize_command_injects_minterpolate(self):
        cmd = build_clip_normalize_command(
            "ffmpeg",
            source="in.mp4",
            output="out.mp4",
            clip={
                "document_id": "d", "in_sec": 0.0, "out_sec": 3.0, "speed": 0.5,
                "speed_curve": None, "interpolate": "optical_flow", "grade": "none",
                "stabilize": False, "denoise": True, "gain_db": 0,
            },
            width=1080, height=1920, fps=30,
        )
        joined = " ".join(cmd)
        assert "minterpolate=fps=30" in joined and "mi_mode=mci" in joined

    def test_real_ffmpeg_curve_duration_matches_integral(self):
        """真实 ffmpeg 数值验证：子弹时间曲线的输出时长 == 积分推导（±0.25s）。

        纯字符串断言无法证明表达式数学正确；本用例生成 2s testsrc 素材，
        应用分段线性速度曲线，实测输出时长——锁死"表达式与音频分段共用同一
        数学"的承诺。
        """
        import os
        import subprocess
        import tempfile

        from internal.core.vision.vision_invoke import (
            _resolve_ffmpeg_exe,
            probe_duration_sec,
        )
        from internal.core.video.ffmpeg_finish import curve_output_time, normalize_speed_curve

        exe = _resolve_ffmpeg_exe()
        work = tempfile.mkdtemp(prefix="curve-test-")
        src_video = os.path.join(work, "src.mp4")
        subprocess.run(
            [
                exe, "-y",
                "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=30",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                src_video,
            ],
            check=True, capture_output=True, timeout=120,
        )
        curve = normalize_speed_curve(
            [
                {"pos": 0.0, "speed": 1.0},
                {"pos": 0.4, "speed": 1.0},
                {"pos": 0.6, "speed": 0.5},
                {"pos": 1.0, "speed": 1.0},
            ]
        )
        expected = curve_output_time(curve, 2.0, 2.0)
        out_video = os.path.join(work, "out.mp4")
        cmd = build_clip_normalize_command(
            exe,
            source=src_video,
            output=out_video,
            clip={
                "document_id": "d", "in_sec": 0.0, "out_sec": 2.0, "speed": 1.0,
                "speed_curve": curve, "interpolate": "none", "grade": "none",
                "stabilize": False, "denoise": False, "gain_db": 0,
            },
            width=320, height=240, fps=30,
        )
        subprocess.run(cmd, check=True, capture_output=True, timeout=180)
        real_sec = probe_duration_sec(out_video)
        assert real_sec > 0
        assert abs(real_sec - expected) < 0.25, (
            f"曲线输出时长 {real_sec:.2f}s 与积分推导 {expected:.2f}s 偏差过大"
        )
    def test_real_ffmpeg_optical_flow_render_succeeds(self):
        """真实 ffmpeg：0.5x 慢放 + 光流补帧能渲染成功且时长正确（帧率补回目标）。

        小尺寸（320×240/1s 源）跑真光流——minterpolate 是 CPU 光流、分钟级/1080p，
        故此处只验证"链路可用 + 时长语义"；成片在用户桌面端执行（重任务外化）。
        """
        import os
        import subprocess
        import tempfile

        from internal.core.vision.vision_invoke import _resolve_ffmpeg_exe, probe_duration_sec

        exe = _resolve_ffmpeg_exe()
        work = tempfile.mkdtemp(prefix="flow-test-")
        src_video = os.path.join(work, "src.mp4")
        subprocess.run(
            [
                exe, "-y",
                "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=15",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                src_video,
            ],
            check=True, capture_output=True, timeout=120,
        )
        out_video = os.path.join(work, "out.mp4")
        cmd = build_clip_normalize_command(
            exe,
            source=src_video,
            output=out_video,
            clip={
                "document_id": "d", "in_sec": 0.0, "out_sec": 1.0, "speed": 0.5,
                "speed_curve": None, "interpolate": "optical_flow", "grade": "cinematic",
                "stabilize": False, "denoise": False, "gain_db": 0,
            },
            width=320, height=240, fps=30,
        )
        subprocess.run(cmd, check=True, capture_output=True, timeout=300)
        real_sec = probe_duration_sec(out_video)
        assert real_sec == pytest.approx(2.0, abs=0.3), f"慢放 0.5x 输出应约 2s，实测 {real_sec:.2f}s"


class TestEstimateOutputSeconds:
    """计划视角的成片时长估算（2026-10-19 真机缺陷守卫）。

    实测：3 段共 15.0s + fade 0.4s 的成片是 **14.233s**——转场让相邻段各重叠 0.4s。
    Agent 之前无从在计划阶段算清这件事，只好出片后用 ffprobe 反推、判「未达标」再重来。
    """

    def test_subtracts_transition_overlap(self):
        plan = normalize_plan(_plan(
            clips=[
                {"document_id": "d1", "in_sec": 0.0, "out_sec": 5.0},
                {"document_id": "d2", "in_sec": 0.0, "out_sec": 5.0},
                {"document_id": "d3", "in_sec": 0.0, "out_sec": 5.0},
            ],
            transitions={"type": "fade", "duration_sec": 0.4},
        ))
        # 15.0 − 2×0.4 = 14.2（与真机 14.233 的差异来自源材质帧对齐）
        assert estimate_output_seconds(plan) == pytest.approx(14.2, abs=0.01)

    def test_speed_and_none_transition(self):
        plan = normalize_plan(_plan(
            clips=[
                {"document_id": "d1", "in_sec": 0.0, "out_sec": 4.0, "speed": 2.0},  # 2.0s
                {"document_id": "d2", "in_sec": 0.0, "out_sec": 3.0},                # 3.0s
            ],
            transitions={"type": "none", "duration_sec": 0.5},
        ))
        assert estimate_output_seconds(plan) == pytest.approx(5.0, abs=0.01)

    def test_never_negative(self):
        plan = normalize_plan(_plan(
            clips=[
                {"document_id": "d1", "in_sec": 0.0, "out_sec": 0.5},
                {"document_id": "d2", "in_sec": 0.0, "out_sec": 0.5},
            ],
            transitions={"type": "fade", "duration_sec": 1.0},
        ))
        assert estimate_output_seconds(plan) == 0.0


class TestImageClipNormalize:
    """图片（静帧）素材进成片：循环铺满 + 静音音轨。

    2026-11 真机缺陷：纯图片草稿（1080×1920、1 段 in=0/out=15）渲染失败——
    图片没有 15 秒时长，`trim=start=0:end=15` 只留下单帧（≈0.04s），
    `build_finish_command` 实测总时长 <0.5s 直接报「成片时长过短」。
    """

    @staticmethod
    def _clip(**overrides):
        clip = {
            "document_id": "img", "in_sec": 0.0, "out_sec": 15.0, "speed": 1.0,
            "speed_curve": None, "interpolate": "none", "grade": "none",
            "stabilize": True, "denoise": True, "gain_db": 0,
        }
        clip.update(overrides)
        return clip

    def test_image_command_loops_for_planned_window(self):
        cmd = build_clip_normalize_command(
            "ffmpeg", source="card.png", output="norm.mp4",
            clip=self._clip(), width=1080, height=1920, fps=30,
            source_is_image=True, source_has_audio=False,
        )
        joined = " ".join(cmd)
        # 单帧循环铺满计划窗口，而不是 trim 单帧
        assert "-loop" in cmd and "1" in cmd
        assert "-framerate" in cmd and "30" in cmd
        assert "-t" in cmd and "15.000" in cmd
        assert "trim=start" not in joined
        assert "atempo" not in joined
        # 静音音轨（装配遍按 [i:a] 拼接，缺音轨会失败）
        assert "anullsrc" in joined
        # 与视频片段同规格
        assert "scale=1080:1920" in joined and "fps=30" in joined and "format=yuv420p" in joined
        # 防抖对静帧无意义：不得注入 vidstab
        assert "vidstabtransform" not in joined

    def test_image_requires_positive_window(self):
        with pytest.raises(ValueError, match="out_sec"):
            build_clip_normalize_command(
                "ffmpeg", source="card.png", output="norm.mp4",
                clip=self._clip(out_sec=None), width=1080, height=1920, fps=30,
                source_is_image=True,
            )

    def test_video_command_keeps_trim_and_vf(self):
        """普通视频（有音轨）行为不变：仍走 trim/变速 + -vf/-af。"""
        cmd = build_clip_normalize_command(
            "ffmpeg", source="in.mp4", output="out.mp4",
            clip=self._clip(in_sec=1.0, out_sec=6.0, speed=2.0, stabilize=False),
            width=1080, height=1920, fps=30,
        )
        joined = " ".join(cmd)
        assert "trim=start=1.000:end=6.000" in joined
        assert "setpts=(PTS-STARTPTS)/2.0000" in joined
        assert "-vf" in cmd and "-af" in cmd
        assert "-loop" not in cmd and "anullsrc" not in joined

    def test_silent_video_gets_silent_audio_track(self):
        cmd = build_clip_normalize_command(
            "ffmpeg", source="in.mp4", output="out.mp4",
            clip=self._clip(stabilize=False), width=1080, height=1920, fps=30,
            source_has_audio=False,
        )
        joined = " ".join(cmd)
        assert "anullsrc" in joined and "-shortest" in cmd
        assert "-filter_complex" in cmd
        assert "trim=start=0.000:end=15.000" in joined  # 视频仍按计划窗口裁剪

    def test_estimate_uses_window_for_image(self):
        plan = normalize_plan(_plan(
            clips=[{"document_id": "i1", "in_sec": 0.0, "out_sec": 15.0,
                    "speed": 2.0, "source_kind": "image"}],
            transitions={"type": "none", "duration_sec": 0.0},
        ))
        assert plan["clips"][0]["source_kind"] == "image"
        # 变速对图片不生效：按窗口铺满 15s（不是 7.5s）
        assert estimate_output_seconds(plan) == pytest.approx(15.0, abs=0.01)

    def test_normalize_plan_drops_unknown_source_kind(self):
        plan = normalize_plan(_plan(
            clips=[{"document_id": "d1", "in_sec": 0, "out_sec": 2, "source_kind": "pdf"}]
        ))
        assert "source_kind" not in plan["clips"][0]

    def test_real_ffmpeg_image_clip_is_full_window_with_audio(self):
        """真实 ffmpeg：单张 PNG 归一后时长 == 计划窗口，且带音轨。"""
        import os
        import subprocess
        import tempfile

        from internal.core.vision.vision_invoke import _resolve_ffmpeg_exe, probe_duration_sec

        exe = _resolve_ffmpeg_exe()
        work = tempfile.mkdtemp(prefix="image-clip-test-")
        src_image = os.path.join(work, "card.png")
        subprocess.run(
            [exe, "-y", "-f", "lavfi", "-i", "color=c=white:s=320x480",
             "-frames:v", "1", "-update", "1", src_image],
            check=True, capture_output=True, timeout=120,
        )
        out_video = os.path.join(work, "out.mp4")
        cmd = build_clip_normalize_command(
            exe, source=src_image, output=out_video,
            clip=self._clip(out_sec=2.0, stabilize=False), width=320, height=480, fps=30,
            source_is_image=True, source_has_audio=False,
        )
        subprocess.run(cmd, check=True, capture_output=True, timeout=180)
        real_sec = probe_duration_sec(out_video)
        assert real_sec == pytest.approx(2.0, abs=0.2), f"图片应按窗口铺满 2s，实测 {real_sec:.2f}s"
        probe = subprocess.run([exe, "-i", out_video], capture_output=True, timeout=60)
        assert b"Audio:" in (probe.stderr or b""), "图片片段必须补静音音轨"


class TestMixedImageVideoAssembly:
    """混合「图片 + 视频」草稿：两段都能归一，装配总时长 = Σ段 − 转场重叠。"""

    def test_real_ffmpeg_mixed_assembly_duration(self):
        import os
        import subprocess
        import tempfile

        from internal.core.vision.vision_invoke import _resolve_ffmpeg_exe, probe_duration_sec

        exe = _resolve_ffmpeg_exe()
        work = tempfile.mkdtemp(prefix="mixed-assembly-test-")
        src_image = os.path.join(work, "card.png")
        src_video = os.path.join(work, "clip.mp4")
        subprocess.run(
            [exe, "-y", "-f", "lavfi", "-i", "color=c=white:s=320x480",
             "-frames:v", "1", "-update", "1", src_image],
            check=True, capture_output=True, timeout=120,
        )
        subprocess.run(
            [exe, "-y", "-f", "lavfi", "-i", "testsrc=duration=1:size=320x480:rate=30",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", src_video],
            check=True, capture_output=True, timeout=120,
        )
        image_norm = os.path.join(work, "img-norm.mp4")
        video_norm = os.path.join(work, "vid-norm.mp4")
        subprocess.run(
            build_clip_normalize_command(
                exe, source=src_image, output=image_norm,
                clip={"document_id": "i", "in_sec": 0.0, "out_sec": 1.0, "speed": 1.0,
                      "speed_curve": None, "interpolate": "none", "grade": "none",
                      "stabilize": False, "denoise": True, "gain_db": 0},
                width=320, height=480, fps=30,
                source_is_image=True, source_has_audio=False,
            ),
            check=True, capture_output=True, timeout=180,
        )
        subprocess.run(
            build_clip_normalize_command(
                exe, source=src_video, output=video_norm,
                clip={"document_id": "v", "in_sec": 0.0, "out_sec": 1.0, "speed": 1.0,
                      "speed_curve": None, "interpolate": "none", "grade": "none",
                      "stabilize": False, "denoise": False, "gain_db": 0},
                width=320, height=480, fps=30,
            ),
            check=True, capture_output=True, timeout=180,
        )
        image_sec, video_sec = probe_duration_sec(image_norm), probe_duration_sec(video_norm)
        assert image_sec == pytest.approx(1.0, abs=0.2)
        assert video_sec == pytest.approx(1.0, abs=0.2)

        plan = normalize_plan({
            "clips": [
                {"document_id": "i", "in_sec": 0.0, "out_sec": 1.0, "source_kind": "image"},
                {"document_id": "v", "in_sec": 0.0, "out_sec": 1.0, "source_kind": "video"},
            ],
            "transitions": {"type": "fade", "duration_sec": 0.2},
            "output": {"width": 320, "height": 480, "fps": 30},
        })
        assert estimate_output_seconds(plan) == pytest.approx(1.8, abs=0.01)
        out = os.path.join(work, "final.mp4")
        cmd = build_finish_command(
            exe, clip_paths=[image_norm, video_norm], clip_durations=[image_sec, video_sec],
            plan=plan, output=out,
        )
        subprocess.run(cmd, check=True, capture_output=True, timeout=240)
        final_sec = probe_duration_sec(out)
        assert final_sec == pytest.approx(1.8, abs=0.25), f"混合成片应约 1.8s，实测 {final_sec:.2f}s"

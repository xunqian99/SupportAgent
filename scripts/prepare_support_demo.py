"""Cut a five-minute, silent evidence excerpt without changing source timing."""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "output/playwright/support-bailian-recovery-fourth"
SEGMENTS = [(12, 97), (295, 365), (440, 495), (702, 792)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(exist_ok=False)
    source = SOURCE / "demo-full.webm"
    filters = [f"[0:v]trim=start={a}:end={b},setpts=PTS-STARTPTS[v{n}]" for n, (a, b) in enumerate(SEGMENTS)]
    filters.append("".join(f"[v{n}]" for n in range(len(SEGMENTS))) + "concat=n=4:v=1:a=0[v]")
    filters.append("[v]drawtext=fontfile='C\\:/Windows/Fonts/arial.ttf':text='EDITED REAL RECORDING  |  PARTIAL ANSWERS  |  NO VOICE':x=16:y=16:fontsize=20:fontcolor=white:box=1:boxcolor=black@0.7[out]")
    video = output / "support-agent-recovery-5min.mp4"
    command = [str(args.ffmpeg), "-hide_banner", "-nostdin", "-i", str(source), "-filter_complex", ";".join(filters),
               "-map", "[out]", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-pix_fmt", "yuv420p", "-r", "25", "-t", "300", "-movflags", "+faststart", str(video)]
    result = subprocess.run(command, capture_output=True, timeout=240, check=False)
    (output / "encoding.txt").write_bytes(result.stderr)
    if result.returncode:
        raise RuntimeError("demo_encoding_failed")
    probe = subprocess.run([str(args.ffmpeg), "-hide_banner", "-i", str(video)], capture_output=True, check=False)
    metadata = probe.stderr.decode("utf-8", errors="replace")
    if not re.search(r"Duration: 00:05:00\.00", metadata):
        raise RuntimeError("demo_duration_not_five_minutes")
    evidence = json.loads((SOURCE / "browser-evidence.json").read_text(encoding="utf-8"))
    downloads = json.loads((SOURCE / "download-verification.json").read_text(encoding="utf-8"))
    assert all(evidence["checks"].values()) and all(downloads["checks"].values())
    captions = [
        (0, 18, "个人项目 SupportAgent。真实百炼输出与浏览器恢复验收；画面已剪辑，无配音，不代表实时耗时。"),
        (18, 50, "供应商首段流被主动切断；原正文已持久化。接续使用同一个 run 的第二次 attempt，前后消息分开保留。"),
        (50, 85, "恢复答案终态为 partial。它证明草稿可恢复，不证明答案质量通过；原始失败和引用缺口均保留。"),
        (85, 115, "验收还实际切断 SSE 连接，并在刷新前核对自动重连使用 after_seq 和 Last-Event-ID。"),
        (115, 155, "引用抽屉逐条对照数据库保存的 quote；报告 Markdown / HTML 的七份正文已独立核对。"),
        (155, 185, "第二个问题在真实生成期间被取消。取消保留已经提交的正文，并在刷新后恢复终态。"),
        (185, 210, "同 run 接续与独立 retry 含义不同：retry 新建子 run，不将两次答案拼成一次成功。"),
        (210, 250, "重新尝试同样调用真实模型，结果仍为 partial；当前恢复链路和回答质量分别记录。"),
        (250, 280, "界面导出实际报告。证据目录保存模型请求、持久化事件、浏览器截图、下载原文与文件 hash。"),
        (280, 300, "本片仅展示恢复闭环。完整故障诊断、60题人审及正式质量指标仍以交付状态页为准。"),
    ]

    def stamp(seconds):
        return f"00:{seconds // 60:02}:{seconds % 60:02}.000"

    (output / "captions.vtt").write_text("WEBVTT\n\n" + "\n\n".join(
        f"{stamp(a)} --> {stamp(b)}\n{text}" for a, b, text in captions) + "\n", encoding="utf-8")
    (output / "README.md").write_text(
        "# 五分钟真实恢复验收剪辑\n\n时长：5:00。无配音，附中文字幕与讲解稿。保留片段内的原始播放速度；剪掉等待，不代表端到端耗时。"
        "恢复及retry答案均为partial，未包装为回答质量通过。\n\n"
        + "\n".join(f"- {stamp(a)}–{stamp(b)}：{text}" for a, b, text in captions)
        + "\n\n原录屏：output/playwright/support-bailian-recovery-fourth/demo-full.webm；详细原件和限制见同目录browser-evidence.json。\n",
        encoding="utf-8")
    (output / "index.html").write_text('''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>SupportAgent 五分钟恢复验收剪辑</title><style>body{margin:32px auto;max-width:1280px;font:16px/1.6 system-ui;background:#f5f7f5;color:#173f35}video{width:100%;background:#111}h1{font-size:26px}</style>
<h1>SupportAgent · 五分钟真实恢复验收剪辑</h1><p>真实百炼与浏览器录屏剪辑，原速、无配音。恢复和重新尝试均为 partial；不代表回答质量或正式评测通过。</p>
<video controls preload="metadata"><source src="support-agent-recovery-5min.mp4" type="video/mp4"><track kind="subtitles" src="captions.vtt" srclang="zh" label="中文讲解" default></video>
<p>详细讲解与剪辑区间见 README.md 和 manifest.json。素材只来自当前项目实际验收。</p></html>''', encoding="utf-8")
    manifest = {"schema_version": "support-demo-edit-v1", "duration_seconds": 300, "voiced": False,
                "source": str(source), "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "source_intervals_seconds": SEGMENTS, "playback_speed": 1,
                "resumed_answer_status": evidence["resumed_run_status"], "retry_answer_status": evidence["retry_run_status"],
                "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in output.iterdir() if p.is_file()}}
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "created_five_minute_silent_excerpt", "video": str(video), "duration_seconds": 300}))


if __name__ == "__main__":
    main()

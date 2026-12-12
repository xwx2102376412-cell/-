"""Timestamp-grounded course chapter segmentation & validation (Task G).

Never fabricates timestamps: every chapter ``start_ms`` and ``end_ms`` is derived strictly
from verified ``normalized_transcript.json`` segments and/or ``timeline.json`` shot windows.
"""

from __future__ import annotations

from .schema import format_ms_to_hms


def segment_chapters_deterministically(
    *,
    normalized_segments: list[dict[str, object]],
    timeline_shots: list[dict[str, object]],
    duration_ms: int,
    target_max_chapters: int = 6,
) -> list[dict[str, object]]:
    """Deterministically group timeline shots & aligned speech into real timestamped chapters."""
    if not timeline_shots and not normalized_segments:
        raise ValueError("Cannot build chapters from empty timeline and empty transcript.")

    if not timeline_shots:
        st_ms = int(normalized_segments[0]["start_ms"])
        en_ms = min(duration_ms, max(st_ms, int(normalized_segments[-1]["end_ms"])))
        excerpt = " ".join(str(s["normalized_text"]) for s in normalized_segments[:3])[:120]
        return [
            {
                "index": 1,
                "title": "第1章：核心内容梳理",
                "start_ms": st_ms,
                "end_ms": en_ms,
                "summary": f"基于原始时间戳字幕提取的章节内容：{excerpt}",
                "segment_ids": [int(s["segment_id"]) for s in normalized_segments],
                "shot_indices": [],
                "limitations": ["未检测到可用关键帧镜头切分，按连续语音时间轴归并。"],
            }
        ]

    # Group shots into <= target_max_chapters contiguous blocks based on real shot timestamps
    shot_count = len(timeline_shots)
    group_size = max(1, (shot_count + target_max_chapters - 1) // target_max_chapters)

    chapters_raw: list[dict[str, object]] = []
    for g_idx, offset in enumerate(range(0, shot_count, group_size), start=1):
        chunk = timeline_shots[offset : offset + group_size]
        st_ms = int(chunk[0]["timestamp_ms"])
        en_ms = min(duration_ms, max(st_ms, int(chunk[-1]["end_timestamp_ms"])))

        seg_ids: list[int] = []
        for sh in chunk:
            for sid in sh.get("speech_segment_indices") or []:
                if int(sid) not in seg_ids:
                    seg_ids.append(int(sid))

        if not seg_ids and normalized_segments:
            # Fallback overlap lookup by real timestamps
            for seg in normalized_segments:
                s_mid = (int(seg["start_ms"]) + int(seg["end_ms"])) // 2
                if st_ms <= s_mid <= en_ms:
                    seg_ids.append(int(seg["segment_id"]))

        lead_texts = [
            str(normalized_segments[sid]["normalized_text"]).strip()
            for sid in seg_ids[:4]
            if 0 <= sid < len(normalized_segments)
        ]
        lead_joined = "；".join(t for t in lead_texts if t)
        title_snippet = (lead_texts[0][:18].rstrip("，。！？,.!?") if lead_texts else f"画面片段 {format_ms_to_hms(st_ms)}")

        chapters_raw.append(
            {
                "index": g_idx,
                "title": f"第{g_idx}部分：{title_snippet}",
                "start_ms": st_ms,
                "end_ms": en_ms,
                "summary": lead_joined[:180] if lead_joined else f"时间区间 {format_ms_to_hms(st_ms)}–{format_ms_to_hms(en_ms)} 画面记录。",
                "segment_ids": seg_ids,
                "shot_indices": [int(sh["index"]) for sh in chunk],
                "limitations": ["本地确定性时间窗口切分结果（未使用云端大模型语义归纳）。"],
            }
        )

    return chapters_raw

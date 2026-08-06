"""
任务耗时明细：将 BabelDOC / Office 阶段映射为可读中文，并汇总分组。
"""
from __future__ import annotations

from typing import Any

# BabelDOC 原始 stage 名 → 中文
STAGE_LABELS_ZH: dict[str, str] = {
    "Parse PDF and Create Intermediate Representation": "解析 PDF 结构",
    "DetectScannedFile": "扫描件检测",
    "Parse Page Layout": "版面分析",
    "Parse Table": "表格解析",
    "Parse Paragraphs": "段落识别",
    "Parse Formulas and Styles": "公式与样式解析",
    "Automatic Term Extraction": "自动抽取术语",
    "Translate Paragraphs": "段落翻译",
    "Typesetting": "排版重排",
    "Add Fonts": "嵌入字体",
    "Generate drawing instructions": "生成绘制指令",
    "Subset font": "字体子集化",
    "Save PDF": "写出 PDF",
    # 自建阶段
    "upload": "文件上传",
    "save_upload": "保存上传文件",
    "parse_document": "解析文档内容",
    "translate_segments": "翻译文本片段",
    "write_output": "写入译文文件",
    "translate_embedded_images": "内嵌图片文字",
    "pipeline_overhead": "未归因残差",
    "setup_config": "任务配置准备",
    "stage_gap": "阶段切换间隙",
    "copy_output": "拷贝/落盘译文",
    "job_persist": "任务状态写盘",
}

# 分组：用于顶部摘要
GROUP_ORDER = ("upload", "format", "translate", "rebuild", "other")
GROUP_LABELS_ZH = {
    "upload": "上传",
    "format": "格式/版面处理",
    "translate": "翻译",
    "rebuild": "排版重建/写出",
    "other": "其他",
}

_FORMAT_KEYS = {
    "Parse PDF and Create Intermediate Representation",
    "DetectScannedFile",
    "Parse Page Layout",
    "Parse Table",
    "Parse Paragraphs",
    "Parse Formulas and Styles",
    "parse_document",
    "save_upload",
}
_TRANSLATE_KEYS = {
    "Automatic Term Extraction",
    "Translate Paragraphs",
    "translate_segments",
    "translate_embedded_images",
}
_REBUILD_KEYS = {
    "Typesetting",
    "Add Fonts",
    "Generate drawing instructions",
    "Subset font",
    "Save PDF",
    "write_output",
    "copy_output",
}
_UPLOAD_KEYS = {"upload"}
_OTHER_KEYS = {
    "pipeline_overhead",
    "setup_config",
    "stage_gap",
    "job_persist",
}


def label_for(stage: str) -> str:
    return STAGE_LABELS_ZH.get(stage, stage)


def group_for(stage: str) -> str:
    if stage in _UPLOAD_KEYS:
        return "upload"
    if stage in _FORMAT_KEYS:
        return "format"
    if stage in _TRANSLATE_KEYS:
        return "translate"
    if stage in _REBUILD_KEYS:
        return "rebuild"
    if stage in _OTHER_KEYS:
        return "other"
    return "other"


def build_breakdown(
    stages: dict[str, float] | None,
    *,
    extras: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """生成有序明细列表 [{key,label,group,group_label,seconds}]。"""
    merged: dict[str, float] = {}
    for src in (stages or {}, extras or {}):
        for k, v in src.items():
            try:
                sec = float(v)
            except (TypeError, ValueError):
                continue
            if sec < 0:
                continue
            merged[k] = merged.get(k, 0.0) + sec

    items: list[dict[str, Any]] = []
    for key, sec in merged.items():
        g = group_for(key)
        items.append({
            "key": key,
            "label": label_for(key),
            "group": g,
            "group_label": GROUP_LABELS_ZH.get(g, g),
            "seconds": round(sec, 2),
        })
    # 按分组顺序，组内按耗时降序
    group_rank = {g: i for i, g in enumerate(GROUP_ORDER)}
    items.sort(key=lambda x: (group_rank.get(x["group"], 99), -x["seconds"]))
    return items


def build_groups(breakdown: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """汇总分组耗时。"""
    sums: dict[str, float] = {}
    for it in breakdown:
        g = it["group"]
        sums[g] = sums.get(g, 0.0) + float(it["seconds"])
    out = []
    for g in GROUP_ORDER:
        if g in sums and sums[g] > 0:
            out.append({
                "group": g,
                "label": GROUP_LABELS_ZH[g],
                "seconds": round(sums[g], 2),
            })
    for g, sec in sums.items():
        if g not in GROUP_LABELS_ZH and sec > 0:
            out.append({"group": g, "label": g, "seconds": round(sec, 2)})
    return out


def enrich_timing(
    timing: dict[str, Any] | None,
    *,
    extras: dict[str, float] | None = None,
) -> dict[str, Any]:
    """补全 breakdown / groups / 中文标签。"""
    out = dict(timing or {})
    stages = dict(out.get("stages") or {})
    breakdown = build_breakdown(stages, extras=extras)
    out["stages"] = stages
    out["breakdown"] = breakdown
    out["groups"] = build_groups(breakdown)
    cur = out.get("current_stage")
    if cur:
        out["current_stage_label"] = label_for(str(cur))
    return out


def call_progress(
    progress_cb,
    pct: int | None,
    *,
    stage: str | None = None,
    stage_seconds: float | None = None,
    stages: dict[str, float] | None = None,
) -> None:
    """兼容旧签名 progress_cb(pct) 与新签名 progress_cb(pct, meta)。

    pct 为 None 时仅更新阶段元数据（由回调自行保留原进度）。
    """
    if not progress_cb:
        return
    meta: dict[str, Any] = {}
    if stage is not None:
        meta["stage"] = stage
        meta["stage_label"] = label_for(stage)
    if stage_seconds is not None:
        try:
            meta["stage_seconds"] = float(stage_seconds)
        except (TypeError, ValueError):
            pass
    if stages is not None:
        meta["stages"] = stages
    # 旧回调只接受 int；pct=None 时用 -1 占位，meta 中标记 keep_progress
    if pct is None:
        meta["keep_progress"] = True
        send_pct = -1
    else:
        send_pct = int(pct)
    try:
        if meta:
            progress_cb(send_pct, meta)
        else:
            progress_cb(send_pct)
    except TypeError:
        if send_pct >= 0:
            progress_cb(send_pct)
    except Exception:  # noqa: BLE001
        pass

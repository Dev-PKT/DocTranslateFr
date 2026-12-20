from __future__ import annotations

import html as html_lib
import statistics
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pymupdf as fitz  # PyMuPDF
from PIL import Image

from .font_utils import css_font_stack, find_ttf_path, parse_pdf_font_name
from .html_safe import sanitize_font_name, sanitize_hex_color, sanitize_html_fragment
from .models import PageModel, TextBox, TextRun
from .translator import runs_to_html, strip_html

RENDER_SCALE = 2.0  # 144 DPI crisp canvas preview
MAX_PAGE_PIXELS = 4_500_000  # Adaptive cap to prevent OOM on huge page MediaBoxes
DEFAULT_MAX_PDF_PAGES = 60  # Override via parse_pdf(..., max_pages=...)


def _int_color_to_hex(color_int: int) -> str:
    r = (color_int >> 16) & 0xFF
    g = (color_int >> 8) & 0xFF
    b = color_int & 0xFF
    return f"#{r:02x}{g:02x}{b:02x}"


def _sample_bg_color(img: Image.Image, bbox: Tuple[float, float, float, float], scale: float) -> Optional[str]:
    """Sample dominant corner/border pixel color behind a text box on the text-free background."""
    w, h = img.size
    x0 = max(0, min(w - 1, int(bbox[0] * scale)))
    y0 = max(0, min(h - 1, int(bbox[1] * scale)))
    x1 = max(0, min(w - 1, int(bbox[2] * scale)))
    y1 = max(0, min(h - 1, int(bbox[3] * scale)))
    if x1 <= x0 or y1 <= y0:
        return None
    pts = [
        (x0, y0),
        (x1, y0),
        (x0, y1),
        (x1, y1),
        ((x0 + x1) // 2, y0),
        ((x0 + x1) // 2, y1),
    ]
    pixels = []
    for px, py in pts:
        rgb = img.getpixel((px, py))
        if isinstance(rgb, int):
            pixels.append((rgb, rgb, rgb))
        else:
            pixels.append(rgb[:3])
    if not pixels:
        return None
    mr = int(statistics.median(p[0] for p in pixels))
    mg = int(statistics.median(p[1] for p in pixels))
    mb = int(statistics.median(p[2] for p in pixels))
    if mr > 246 and mg > 246 and mb > 246:
        return None
    return f"#{mr:02x}{mg:02x}{mb:02x}"


def _hex_brightness(hex_color: str) -> float:
    safe = sanitize_hex_color(hex_color, "#000000").lstrip("#")
    r, g, b = int(safe[0:2], 16), int(safe[2:4], 16), int(safe[4:6], 16)
    return 0.299 * r + 0.587 * g + 0.114 * b


def _split_line_spans_into_segments(line_spans: List[Dict], all_char_map: Optional[Dict] = None) -> List[List[Dict]]:
    """Split a visual horizontal line into separate column/badge segments wherever there is a
    large horizontal gap OR a dramatic style jump (e.g. '01' + title, or white pill + gray prose).
    Also handles PDFs that emit each tracked character as its own span (e.g. 'B','E','F','O','R','E').
    """
    valid = [s for s in line_spans if s.get("text", "") and s.get("bbox")]
    if not valid:
        return []
    valid.sort(key=lambda s: s["bbox"][0])

    # First pass: split into raw segments by column gap or strong style jump
    segments: List[List[Dict]] = []
    cur: List[Dict] = [valid[0]]

    for sp in valid[1:]:
        prev = cur[-1]
        prev_txt = prev.get("text", "")
        cur_txt = sp.get("text", "")
        prev_size = float(prev.get("size", 10.0))
        cur_size = float(sp.get("size", 10.0))
        ref_size = max(prev_size, cur_size, 6.0)
        gap = float(sp["bbox"][0]) - float(prev["bbox"][2])

        is_prev_ws = not prev_txt.strip()
        is_cur_ws = not cur_txt.strip()

        prev_fam, prev_nb, _ = parse_pdf_font_name(prev.get("font", ""))
        cur_fam, cur_nb, _ = parse_pdf_font_name(sp.get("font", ""))
        prev_bold = bool(int(prev.get("flags", 0)) & 16) or prev_nb
        cur_bold = bool(int(sp.get("flags", 0)) & 16) or cur_nb
        prev_bright = _hex_brightness(_int_color_to_hex(int(prev.get("color", 0))))
        cur_bright = _hex_brightness(_int_color_to_hex(int(sp.get("color", 0))))

        col_gap_threshold = max(12.0, ref_size * 1.9)
        style_gap_threshold = max(6.5, ref_size * 0.85)
        strong_style_change = (
            abs(prev_size - cur_size) >= 1.5
            or (prev_bold != cur_bold and abs(prev_bright - cur_bright) > 65)
            or (abs(prev_bright - cur_bright) > 130)
            or (prev_fam != cur_fam and gap > style_gap_threshold)
        )

        if gap > col_gap_threshold or (gap > style_gap_threshold and strong_style_change):
            if is_prev_ws and len(cur) > 1:
                cur.pop()
            if not is_cur_ws:
                segments.append(cur)
                cur = [sp]
            else:
                segments.append(cur)
                cur = []
        else:
            if not cur:
                cur = [sp]
            else:
                cur.append(sp)

    if cur:
        segments.append(cur)

    # Second pass: within each segment, distinguish letter tracking vs real word spaces!
    cleaned: List[List[Dict]] = []
    for seg in segments:
        while seg and not seg[0].get("text", "").strip():
            seg.pop(0)
        while seg and not seg[-1].get("text", "").strip():
            seg.pop()
        if not seg:
            continue

        # Measure gaps between consecutive spans
        span_gaps = []
        single_char_count = sum(1 for s in seg if len(s.get("text", "").strip()) == 1 and s.get("text", "").strip().isalpha())
        is_char_by_char = len(seg) >= 5 and single_char_count >= max(4, int(len(seg) * 0.6))
        for i in range(1, len(seg)):
            g = float(seg[i]["bbox"][0]) - float(seg[i - 1]["bbox"][2])
            ref_sz = max(float(seg[i - 1].get("size", 10.0)), float(seg[i].get("size", 10.0)), 6.0)
            if -ref_sz * 0.3 <= g <= ref_sz * 1.2:
                span_gaps.append(g)

        med_gap = statistics.median(span_gaps) if (is_char_by_char and span_gaps) else 0.0
        rebuilt: List[Dict] = []
        for i, sp in enumerate(seg):
            if i > 0:
                prev = seg[i - 1]
                prev_txt = prev.get("text", "")
                cur_txt = sp.get("text", "")
                ref_sz = max(float(prev.get("size", 10.0)), float(sp.get("size", 10.0)), 6.0)
                gap = float(sp["bbox"][0]) - float(prev["bbox"][2])
                # Skip inserting a space when two spans overlap (e.g. outlined logo stroke+fill layers)
                if gap < -ref_sz * 0.5:
                    rebuilt.append(sp)
                    continue
                is_amp_edge = prev_txt.strip() == "&" or cur_txt.strip() == "&"
                space_thresh = (
                    max(med_gap * 2.05, ref_sz * 0.34)
                    if is_char_by_char and med_gap > ref_sz * 0.1
                    else (ref_sz * 0.08 if is_amp_edge else max(ref_sz * 0.18, 1.5))
                )
                if (
                    prev_txt.strip()
                    and cur_txt.strip()
                    and not prev_txt.endswith((" ", "\t", "\n"))
                    and not cur_txt.startswith((" ", "\t", "\n"))
                    and gap > space_thresh
                ):
                    space_span = dict(prev)
                    space_span["text"] = " "
                    space_span["bbox"] = [prev["bbox"][2], prev["bbox"][1], sp["bbox"][0], prev["bbox"][3]]
                    space_span["_synthetic_space"] = True
                    rebuilt.append(space_span)
            if is_char_by_char and med_gap > float(sp.get("size", 10.0)) * 0.11:
                sp = dict(sp)
                sp["letter_spacing"] = round(med_gap, 2)
            rebuilt.append(sp)

        cleaned.append(rebuilt)
    return cleaned


def _reconstruct_tracked_spaces(chars: List[Dict], font_size: float) -> Tuple[str, float]:
    """Given PyMuPDF rawdict chars for a single span, handle BOTH:
    - Tracked text missing spaces ('BEFOREYOUDOWNLOAD' -> 'BEFORE YOU DOWNLOAD')
    - Tracked text where PyMuPDF synthesized narrow spaces between every letter ('B E F O R E' -> 'BEFORE')
    and estimate CSS letter-spacing in pt.
    """
    if not chars:
        return "", 0.0

    # Detect synthetic narrow spaces inserted by PyMuPDF between single tracked letters (e.g. 'B E F O R E')
    non_sp = [c for c in chars if c.get("c", "").strip()]
    sp_chars = [c for c in chars if not c.get("c", "").strip()]
    if len(non_sp) >= 2 and len(sp_chars) >= len(non_sp) - 1:
        sp_widths = [float(c["bbox"][2]) - float(c["bbox"][0]) for c in sp_chars]
        if sp_widths and statistics.median(sp_widths) < font_size * 0.24:
            # Collapse synthetic single-letter spaces into tracking and only keep real word gaps
            med_track = statistics.median(sp_widths)
            out = [non_sp[0].get("c", "")]
            for i in range(1, len(non_sp)):
                g = float(non_sp[i]["bbox"][0]) - float(non_sp[i - 1]["bbox"][2])
                if g > max(med_track * 2.05, font_size * 0.34):
                    out.append(" ")
                out.append(non_sp[i].get("c", ""))
            return "".join(out), round(med_track, 2)

    # Normal path: collect inter-character gaps for non-space adjacent characters
    char_gaps: List[float] = []
    for i in range(1, len(chars)):
        c0 = chars[i - 1]
        c1 = chars[i]
        t0 = c0.get("c", "")
        t1 = c1.get("c", "")
        if not t0.strip() or not t1.strip():
            continue
        gap = float(c1["bbox"][0]) - float(c0["bbox"][2])
        if -font_size * 0.3 <= gap <= font_size * 1.2:
            char_gaps.append(gap)

    median_gap = statistics.median(char_gaps) if char_gaps else 0.0
    space_threshold = max(font_size * 0.22, median_gap * 1.85 + font_size * 0.08)
    if median_gap > font_size * 0.14:
        space_threshold = max(median_gap * 1.65, font_size * 0.28)

    out_chars: List[str] = []
    for i, ch in enumerate(chars):
        t = ch.get("c", "")
        if i > 0 and t.strip():
            prev_ch = chars[i - 1]
            prev_t = prev_ch.get("c", "")
            if prev_t.strip():
                gap = float(ch["bbox"][0]) - float(prev_ch["bbox"][2])
                if gap > space_threshold:
                    out_chars.append(" ")
        out_chars.append(t)

    text = "".join(out_chars)
    while "  " in text:
        text = text.replace("  ", " ")
    letter_spacing = round(median_gap, 2) if median_gap > font_size * 0.11 else 0.0
    return text, letter_spacing


def _build_visual_segments(page: fitz.Page) -> Tuple[List[Dict], List[fitz.Rect], bool]:
    """Extract visually accurate horizontal segments using rawdict so:
    - Columns, badges, row numbers ('01'), headers/footers NEVER get merged into one box!
    - Wide-tracked uppercase text ('BEFORE YOU DOWNLOAD') keeps proper word spaces & tracking!
    """
    raw = page.get_text(
        "rawdict",
        flags=fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_PRESERVE_LIGATURES | fitz.TEXT_DEHYPHENATE,
    )

    all_spans: List[Dict] = []
    all_redact_rects: List[fitz.Rect] = []
    has_images = False

    for block in raw.get("blocks", []):
        btype = block.get("type", -1)
        if btype == 1:
            has_images = True
            continue
        if btype != 0:
            continue
        for ln in block.get("lines", []):
            # Skip rotated vertical text gently? Keep horizontal/near-horizontal together
            for sp in ln.get("spans", []):
                chars = sp.get("chars", [])
                if not chars:
                    continue
                size = float(sp.get("size", 11.0))
                txt, lspace = _reconstruct_tracked_spaces(chars, size)
                if not txt:
                    continue
                bb = sp.get("bbox")
                if not bb:
                    continue
                if txt.strip():
                    all_redact_rects.append(fitz.Rect(bb))
                span_copy = {
                    "text": txt,
                    "font": sp.get("font", ""),
                    "size": size,
                    "color": sp.get("color", 0),
                    "flags": sp.get("flags", 0),
                    "bbox": [float(v) for v in bb],
                    "letter_spacing": lspace,
                }
                all_spans.append(span_copy)

    if not all_spans:
        return [], all_redact_rects, has_images

    # Group spans onto true visual horizontal lines by baseline/vertical center overlap
    all_spans.sort(key=lambda s: ((s["bbox"][1] + s["bbox"][3]) * 0.5, s["bbox"][0]))
    visual_lines: List[List[Dict]] = []
    for sp in all_spans:
        if not sp["text"].strip():
            continue
        sy0, sy1 = sp["bbox"][1], sp["bbox"][3]
        scy = (sy0 + sy1) * 0.5
        sh = max(4.0, sy1 - sy0)
        placed = False
        # Compare against recent lines (usually the last 1-3 lines)
        for line in reversed(visual_lines[-6:]):
            lcy = statistics.median((x["bbox"][1] + x["bbox"][3]) * 0.5 for x in line)
            lh = statistics.median(max(4.0, x["bbox"][3] - x["bbox"][1]) for x in line)
            if abs(scy - lcy) <= max(sh, lh) * 0.42:
                line.append(sp)
                placed = True
                break
        if not placed:
            visual_lines.append([sp])

    # Split each visual line into independent horizontal column/badge segments
    segments: List[Dict] = []
    for line in visual_lines:
        for seg_spans in _split_line_spans_into_segments(line):
            x0 = min(s["bbox"][0] for s in seg_spans)
            y0 = min(s["bbox"][1] for s in seg_spans)
            x1 = max(s["bbox"][2] for s in seg_spans)
            y1 = max(s["bbox"][3] for s in seg_spans)
            redact_list = [
                [round(s["bbox"][0], 2), round(s["bbox"][1], 2), round(s["bbox"][2], 2), round(s["bbox"][3], 2)]
                for s in seg_spans
                if not s.get("_synthetic_space") and s.get("text", "").strip()
            ]
            # Dominant style of this segment
            runs: List[TextRun] = []
            lspaces: List[float] = []
            for s in seg_spans:
                fam, nb, ni = parse_pdf_font_name(s.get("font", ""))
                fl = int(s.get("flags", 0))
                is_b = bool(fl & 16) or nb
                is_i = bool(fl & 2) or ni
                sz = round(float(s.get("size", 11.0)), 1)
                col = _int_color_to_hex(int(s.get("color", 0)))
                if s.get("letter_spacing", 0) > 0:
                    lspaces.append(float(s["letter_spacing"]))
                if (
                    runs
                    and runs[-1].font == fam
                    and abs(runs[-1].size - sz) < 0.25
                    and runs[-1].color == col
                    and runs[-1].bold == is_b
                    and runs[-1].italic == is_i
                ):
                    runs[-1].text += s["text"]
                else:
                    runs.append(TextRun(text=s["text"], font=fam, size=sz, color=col, bold=is_b, italic=is_i))

            plain = "".join(r.text for r in runs).strip()
            if not plain:
                continue
            dom_font, dom_size, dom_color, dom_bold, dom_italic = _dominant_style(runs)
            avg_ls = round(statistics.median(lspaces), 2) if lspaces else 0.0

            segments.append(
                {
                    "bbox": [x0, y0, x1, y1],
                    "runs": runs,
                    "plain": plain,
                    "dom_font": dom_font,
                    "dom_size": dom_size,
                    "dom_color": dom_color,
                    "dom_bold": dom_bold,
                    "dom_italic": dom_italic,
                    "letter_spacing": avg_ls,
                    "redact_rects": redact_list,
                }
            )

    return segments, all_redact_rects, has_images


def _can_merge_vertical(top_seg: Dict, bot_seg: Dict) -> bool:
    """Only merge two consecutive visual line segments into ONE paragraph if they truly belong to
    the same paragraph/column — NEVER merge headings into body, badges into prose, or separate columns!
    """
    tb = top_seg["bbox"]
    bb = bot_seg["bbox"]
    ts = top_seg["dom_size"]
    bs = bot_seg["dom_size"]

    # Must be similar font size & same bold weight (stops heading+body merges!)
    if abs(ts - bs) > 0.9:
        return False
    if top_seg["dom_bold"] != bot_seg["dom_bold"]:
        return False
    # Must be same dominant font family
    if top_seg["dom_font"].lower() != bot_seg["dom_font"].lower():
        return False
    # Don't merge vastly different text colors (e.g. dark pill text vs light gray caption)
    if abs(_hex_brightness(top_seg["dom_color"]) - _hex_brightness(bot_seg["dom_color"])) > 45:
        return False
    # Don't merge ultra-tracked eyebrow headers with body text
    if (top_seg["letter_spacing"] > 0.6) != (bot_seg["letter_spacing"] > 0.6):
        return False

    # Normal line vertical spacing check
    v_gap = bb[1] - tb[3]
    if v_gap < -max(ts, bs) * 0.35:
        return False  # Overlapping or same line
    if v_gap > max(ts, bs) * 0.72:
        return False  # Too far apart (separate item/row/paragraph)

    # Horizontal alignment check: left-aligned OR centered OR right-aligned within same column
    left_diff = abs(tb[0] - bb[0])
    right_diff = abs(tb[2] - bb[2])
    center_diff = abs((tb[0] + tb[2]) * 0.5 - (bb[0] + bb[2]) * 0.5)
    aligned = left_diff < 5.0 or right_diff < 5.0 or (center_diff < 5.0 and tb[0] > 20)
    if not aligned:
        return False

    # Must overlap horizontally significantly (never merge across columns!)
    overlap = min(tb[2], bb[2]) - max(tb[0], bb[0])
    min_w = min(tb[2] - tb[0], bb[2] - bb[0])
    if min_w > 0 and overlap < min_w * 0.55:
        return False

    # Don't merge list numbers / very short standalone codes ('01', '02')
    if len(top_seg["plain"].strip()) <= 3 and top_seg["plain"].strip().isdigit():
        return False
    if len(bot_seg["plain"].strip()) <= 3 and bot_seg["plain"].strip().isdigit():
        return False

    return True


def _merge_vertical_paragraphs(segments: List[Dict]) -> List[List[Dict]]:
    """Group visually compatible consecutive line segments into clean paragraph boxes."""
    if not segments:
        return []

    # Sort top-to-bottom, left-to-right
    ordered = sorted(segments, key=lambda s: (round(s["bbox"][1], 1), round(s["bbox"][0], 1)))
    groups: List[List[Dict]] = []

    for seg in ordered:
        best_idx = -1
        best_dist = 1e9
        for g_idx, grp in enumerate(groups):
            last = grp[-1]
            if _can_merge_vertical(last, seg):
                dist = abs(seg["bbox"][1] - last["bbox"][3])
                if dist < best_dist:
                    best_dist = dist
                    best_idx = g_idx
        if best_idx >= 0:
            groups[best_idx].append(seg)
        else:
            groups.append([seg])

    return groups


def _detect_alignment(line_bboxes: List[List[float]], block_bbox: Tuple[float, float, float, float], page_width: float) -> str:
    if len(line_bboxes) < 2:
        bx0, _, bx1, _ = block_bbox
        bw = bx1 - bx0
        # Single short right-side label (e.g., 'HOW TO READ THIS', '2 / 9')
        if bx1 > page_width * 0.85 and bx0 > page_width * 0.55 and bw < page_width * 0.4:
            return "right"
        page_center = page_width / 2.0
        box_center = (bx0 + bx1) / 2.0
        if bw < page_width * 0.65 and abs(box_center - page_center) < page_width * 0.03 and bx0 > page_width * 0.16:
            return "center"
        return "left"

    lefts = [bb[0] for bb in line_bboxes]
    rights = [bb[2] for bb in line_bboxes]
    centers = [(bb[0] + bb[2]) / 2.0 for bb in line_bboxes]

    left_spread = max(lefts) - min(lefts)
    right_spread = max(rights) - min(rights)
    center_spread = max(centers) - min(centers)

    if len(line_bboxes) >= 3:
        non_last_rights = rights[:-1]
        if left_spread < 6.0 and (max(non_last_rights) - min(non_last_rights)) < 8.0 and (rights[-1] < max(non_last_rights) - 6.0):
            return "justify"
    if center_spread < 6.0 and left_spread > 10.0 and right_spread > 10.0:
        return "center"
    if right_spread < 6.0 and left_spread > 12.0:
        return "right"
    return "left"


def _compute_line_height(line_bboxes: List[List[float]], dominant_size: float) -> float:
    if len(line_bboxes) < 2 or dominant_size <= 0:
        return 1.2
    diffs = []
    for i in range(1, len(line_bboxes)):
        dy = line_bboxes[i][1] - line_bboxes[i - 1][1]
        if 0.85 * dominant_size <= dy <= 2.4 * dominant_size:
            diffs.append(dy / dominant_size)
    if not diffs:
        return 1.2
    return round(max(1.05, min(2.2, statistics.median(diffs))), 2)


def _dominant_style(runs: List[TextRun]) -> Tuple[str, float, str, bool, bool]:
    weights: Dict[Tuple, int] = {}
    for r in runs:
        w = len(r.text.strip())
        if w <= 0:
            continue
        key = (r.font, r.size, r.color, r.bold, r.italic)
        weights[key] = weights.get(key, 0) + w
    if not weights:
        return "Arial", 11.0, "#000000", False, False
    return max(weights.items(), key=lambda kv: kv[1])[0]


def _remove_text_from_page(page: fitz.Page, rects: List[fitz.Rect]) -> None:
    """Surgically strip text while keeping ALL images, gradients, shapes, and vector lines intact."""
    for r in rects:
        if r.is_empty or r.is_infinite:
            continue
        page.add_redact_annot(r, fill=False)
    if rects:
        page.apply_redactions(
            images=fitz.PDF_REDACT_IMAGE_NONE,
            graphics=fitz.PDF_REDACT_LINE_ART_NONE,
            text=fitz.PDF_REDACT_TEXT_REMOVE,
        )


def parse_pdf(pdf_path: Path, project_id: str, assets_dir: Path, max_pages: int = DEFAULT_MAX_PDF_PAGES) -> List[PageModel]:
    """Extract every page's clean background, original preview, and column-accurate TextBoxes."""
    try:
        doc = fitz.open(str(pdf_path))
    except Exception as exc:
        raise ValueError(f"Impossible d'ouvrir ce PDF (fichier corrompu ou format invalide) : {exc}") from exc

    if not doc.is_pdf:
        doc.close()
        raise ValueError("Ce fichier n'est pas un vrai document PDF.")
    if doc.needs_pass:
        doc.close()
        raise ValueError("Ce PDF est protégé par un mot de passe. Retirez la protection avant de l'importer.")
    if len(doc) == 0:
        doc.close()
        raise ValueError("Ce PDF ne contient aucune page.")
    if max_pages > 0 and len(doc) > max_pages:
        count = len(doc)
        doc.close()
        raise ValueError(f"Ce PDF contient {count} pages (limite : {max_pages} pages).")

    pages: List[PageModel] = []

    try:
        clean_doc = fitz.open(str(pdf_path))

        for p_idx in range(len(doc)):
            page = doc[p_idx]
            pw = float(page.rect.width)
            ph = float(page.rect.height)
            area = max(1.0, pw * ph)
            page_scale = min(RENDER_SCALE, (MAX_PAGE_PIXELS / area) ** 0.5)
            page_scale = max(0.5, page_scale)
            mat = fitz.Matrix(page_scale, page_scale)

            orig_fname = f"page_{p_idx}_orig.png"
            orig_pix = page.get_pixmap(matrix=mat, alpha=False)
            orig_pix.save(str(assets_dir / orig_fname))
            del orig_pix

            segments, all_redact_rects, has_images = _build_visual_segments(page)
            para_groups = _merge_vertical_paragraphs(segments)

            boxes: List[TextBox] = []
            total_chars = 0

            for g_idx, grp in enumerate(para_groups):
                line_bboxes = [s["bbox"] for s in grp]
                bx0 = min(bb[0] for bb in line_bboxes)
                by0 = min(bb[1] for bb in line_bboxes)
                bx1 = max(bb[2] for bb in line_bboxes)
                by1 = max(bb[3] for bb in line_bboxes)

                runs: List[TextRun] = []
                redact_rects: List[List[float]] = []
                lspaces: List[float] = []

                for i, seg in enumerate(grp):
                    redact_rects.extend(seg["redact_rects"])
                    if seg.get("letter_spacing", 0) > 0:
                        lspaces.append(float(seg["letter_spacing"]))
                    seg_runs = seg["runs"]
                    if i > 0:
                        prev_plain = grp[i - 1]["plain"].strip()
                        cur_plain = seg["plain"].strip()
                        prev_ends_hyphen = (
                            prev_plain.endswith("-")
                            and len(prev_plain) > 1
                            and prev_plain[-2].isalpha()
                            and cur_plain
                            and cur_plain[0].islower()
                        )
                        starts_bullet = cur_plain[:2] in ("• ", "- ", "– ", "— ", "* ", "· ")
                        if prev_ends_hyphen and runs:
                            runs[-1].text = runs[-1].text.rstrip()[:-1]
                        elif starts_bullet and runs:
                            runs.append(TextRun(text="\n", font=runs[-1].font, size=runs[-1].size, color=runs[-1].color, bold=runs[-1].bold, italic=runs[-1].italic))
                        elif runs and not runs[-1].text.endswith((" ", "\n")):
                            runs.append(TextRun(text=" ", font=runs[-1].font, size=runs[-1].size, color=runs[-1].color, bold=runs[-1].bold, italic=runs[-1].italic))

                    for r in seg_runs:
                        if (
                            runs
                            and not runs[-1].text.endswith("\n")
                            and runs[-1].font == r.font
                            and abs(runs[-1].size - r.size) < 0.25
                            and runs[-1].color == r.color
                            and runs[-1].bold == r.bold
                            and runs[-1].italic == r.italic
                        ):
                            runs[-1].text += r.text
                        else:
                            runs.append(TextRun(**r.model_dump()))

                if runs:
                    runs[0].text = runs[0].text.lstrip()
                    runs[-1].text = runs[-1].text.rstrip()
                plain = "".join(r.text for r in runs).strip()
                if not plain:
                    continue
                total_chars += len(plain)

                dom_font, dom_size, dom_color, dom_bold, dom_italic = _dominant_style(runs)
                align = _detect_alignment(line_bboxes, (bx0, by0, bx1, by1), pw)
                line_height = _compute_line_height(line_bboxes, dom_size)
                avg_ls = round(statistics.median(lspaces), 2) if lspaces else 0.0
                html_frag = runs_to_html(runs, base_font=dom_font, base_size=dom_size, base_color=dom_color)

                pad_x = 1.0
                pad_y = 0.5
                x = max(0.0, bx0 - pad_x)
                y = max(0.0, by0 - pad_y)
                w = max(12.0, (bx1 - bx0) + pad_x * 2)
                h = max(10.0, (by1 - by0) + pad_y * 2)

                boxes.append(
                    TextBox(
                        id=f"p{p_idx}_b{g_idx}",
                        page=p_idx,
                        x=round(x, 2),
                        y=round(y, 2),
                        w=round(w, 2),
                        h=round(h, 2),
                        orig_x=round(x, 2),
                        orig_y=round(y, 2),
                        orig_w=round(w, 2),
                        orig_h=round(h, 2),
                        original_text=plain,
                        original_runs=runs,
                        translated_text=None,
                        html=html_frag,
                        original_html=html_frag,
                        font=dom_font,
                        font_size=dom_size,
                        orig_font_size=dom_size,
                        color=dom_color,
                        bg_color=None,
                        bold=dom_bold,
                        italic=dom_italic,
                        underline=False,
                        align=align,  # type: ignore[arg-type]
                        line_height=line_height,
                        letter_spacing=avg_ls,
                        single_line=(len(grp) == 1 and "\n" not in plain),
                        kind="pdf_block",
                        redact_rects=redact_rects,
                    )
                )

            # Render clean text-free background FIRST so we can sample true bg brightness behind each box
            cpage = clean_doc[p_idx]
            _remove_text_from_page(cpage, all_redact_rects)
            bg_fname = f"page_{p_idx}_bg.png"
            bg_pix = cpage.get_pixmap(matrix=mat, alpha=False)
            bg_path = assets_dir / bg_fname
            bg_pix.save(str(bg_path))

            # Auto-detect stroked/outlined logos & invisible-fill wordmarks:
            # 1) Overlapping duplicate text spans at same coordinates (fill + stroke layers)
            # 2) Text fill color indistinguishable from background brightness behind the box
            bg_img = Image.open(str(bg_path)).convert("RGB")
            for box in boxes:
                is_layered_logo = False
                if len(box.redact_rects) >= 2:
                    for i in range(len(box.redact_rects)):
                        r1 = box.redact_rects[i]
                        cx1, cy1 = (r1[0] + r1[2]) * 0.5, (r1[1] + r1[3]) * 0.5
                        for j in range(i + 1, len(box.redact_rects)):
                            r2 = box.redact_rects[j]
                            cx2, cy2 = (r2[0] + r2[2]) * 0.5, (r2[1] + r2[3]) * 0.5
                            if abs(cx1 - cx2) < 8.0 and abs(cy1 - cy2) < 8.0 and abs((r1[2] - r1[0]) - (r2[2] - r2[0])) < 10.0:
                                is_layered_logo = True
                                break
                        if is_layered_logo:
                            break

                # Check background contrast
                bg_hex = _sample_bg_color(bg_img, (box.orig_x, box.orig_y, box.orig_x + box.orig_w, box.orig_y + box.orig_h), page_scale) or "#ffffff"
                low_contrast = abs(_hex_brightness(box.color) - _hex_brightness(bg_hex)) < 26.0

                if is_layered_logo or low_contrast:
                    box.keep_original = True
                    # Only deduplicate doubled wordmark string when actually layered (never truncate e.g. '100000')
                    if is_layered_logo and len(box.original_text) >= 6:
                        box.original_text = re.sub(r"([A-Za-z0-9]{3,})\1$", r"\1", box.original_text)

            bg_img.close()
            del bg_pix

            has_scanned_warning = has_images and total_chars < 15

            pages.append(
                PageModel(
                    index=p_idx,
                    width=round(pw, 2),
                    height=round(ph, 2),
                    bg_image=f"/api/projects/{project_id}/assets/{bg_fname}",
                    orig_image=f"/api/projects/{project_id}/assets/{orig_fname}",
                    boxes=boxes,
                    has_scanned_warning=has_scanned_warning,
                )
            )

        clean_doc.close()
    finally:
        doc.close()

    return pages


def _build_font_archive_and_css(boxes: List[TextBox]) -> Tuple[Optional[fitz.Archive], str]:
    archive = fitz.Archive()
    added_files = set()
    font_faces: List[str] = []
    seen = set()

    for fam in sorted({b.font for b in boxes if b.font}):
        safe_fam = sanitize_font_name(fam, "Arial")
        for bold in (False, True):
            for italic in (False, True):
                ttf = find_ttf_path(safe_fam, bold=bold, italic=italic)
                if not ttf or not ttf.exists():
                    continue
                if ttf.name not in added_files:
                    try:
                        archive.add(ttf.read_bytes(), ttf.name)
                        added_files.add(ttf.name)
                    except OSError:
                        continue
                key = (safe_fam.lower(), bold, italic)
                if key in seen:
                    continue
                seen.add(key)
                weight = "bold" if bold else "normal"
                style = "italic" if italic else "normal"
                font_faces.append(
                    f"@font-face {{ font-family: '{safe_fam}'; src: url('{ttf.name}'); font-weight: {weight}; font-style: {style}; }}"
                )
    return (archive if added_files else None), "\n".join(font_faces)


def _box_to_html_snippet(box: TextBox) -> str:
    content = (
        sanitize_html_fragment(box.html)
        if box.html
        else html_lib.escape(box.translated_text or box.original_text, quote=True).replace("\n", "<br>")
    )
    font_stack = css_font_stack(box.font)
    weight = "bold" if box.bold else "normal"
    style = "italic" if box.italic else "normal"
    decoration = "underline" if box.underline else "none"
    safe_color = sanitize_hex_color(box.color, "#000000")
    safe_bg = sanitize_hex_color(box.bg_color, "") if box.bg_color else ""
    bg_css = f"background-color: {safe_bg};" if safe_bg else ""
    align = box.align if box.align in ("left", "center", "right", "justify") else "left"
    wrap_css = "white-space: nowrap;" if box.single_line and "<br" not in content.lower() and "\n" not in content else ""
    return (
        f'<div style="font-family: {font_stack}; font-size: {box.font_size:.2f}pt; '
        f'color: {safe_color}; font-weight: {weight}; font-style: {style}; '
        f'text-decoration: {decoration}; text-align: {align}; '
        f'line-height: {box.line_height:.2f}; letter-spacing: {box.letter_spacing:.2f}pt; '
        f'margin: 0; padding: 0; {wrap_css} {bg_css}">{content}</div>'
    )


def _should_keep_untouched(box: TextBox) -> bool:
    if box.keep_original:
        return True
    if not box.visible:
        return False
    if box.status != "original":
        return False
    geom_same = (
        abs(box.x - box.orig_x) < 0.25
        and abs(box.y - box.orig_y) < 0.25
        and abs(box.w - box.orig_w) < 0.25
        and abs(box.h - box.orig_h) < 0.25
        and abs(box.font_size - box.orig_font_size) < 0.1
        and box.bg_color is None
    )
    return geom_same


def export_pdf(orig_pdf_path: Path, pages: List[PageModel], output_path: Path) -> Path:
    """Export final PDF keeping ALL original vector artwork, images, colors, and adding edited French boxes."""
    doc = fitz.open(str(orig_pdf_path))
    try:
        all_boxes = [b for p in pages for b in p.boxes if b.visible and not _should_keep_untouched(b)]
        archive, font_css = _build_font_archive_and_css(all_boxes)
        font_cache: Dict[str, str] = {}

        for p_model in pages:
            if p_model.index >= len(doc):
                continue
            page = doc[p_model.index]

            redact_rects: List[fitz.Rect] = []
            for box in p_model.boxes:
                if _should_keep_untouched(box):
                    continue
                if box.redact_rects:
                    for rr in box.redact_rects:
                        redact_rects.append(fitz.Rect(rr))
                else:
                    redact_rects.append(fitz.Rect(box.orig_x, box.orig_y, box.orig_x + box.orig_w, box.orig_y + box.orig_h))
            _remove_text_from_page(page, redact_rects)

            for box in p_model.boxes:
                if not box.visible or _should_keep_untouched(box):
                    continue
                rect = fitz.Rect(box.x, box.y, box.x + max(8.0, box.w), box.y + max(8.0, box.h))

                if box.bg_color:
                    safe_bg = sanitize_hex_color(box.bg_color, "")
                    if safe_bg:
                        hex_c = safe_bg.lstrip("#")
                        rgb = tuple(int(hex_c[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
                        page.draw_rect(rect, color=None, fill=rgb, overlay=True)

                snippet = _box_to_html_snippet(box)
                expanded = fitz.Rect(rect.x0, rect.y0, rect.x1 + 2.0, rect.y1 + max(2.0, box.font_size * 0.35))

                try:
                    spare, scale = page.insert_htmlbox(
                        expanded,
                        snippet,
                        css=font_css,
                        archive=archive,
                        scale_low=0.5,
                        overlay=True,
                    )
                    if spare < 0 and scale == 0:
                        _fallback_insert_text(page, expanded, box, font_cache)
                except Exception:
                    _fallback_insert_text(page, expanded, box, font_cache)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(output_path), garbage=3, deflate=True)
    finally:
        doc.close()

    return output_path


def _fallback_insert_text(page: fitz.Page, rect: fitz.Rect, box: TextBox, font_cache: Optional[Dict[str, str]] = None) -> None:
    plain = strip_html(box.html) if box.html else (box.translated_text or box.original_text)
    safe_c = sanitize_hex_color(box.color, "#000000").lstrip("#")
    rgb = tuple(int(safe_c[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    align_map = {
        "left": fitz.TEXT_ALIGN_LEFT,
        "center": fitz.TEXT_ALIGN_CENTER,
        "right": fitz.TEXT_ALIGN_RIGHT,
        "justify": fitz.TEXT_ALIGN_JUSTIFY,
    }
    ttf = find_ttf_path(box.font, bold=box.bold, italic=box.italic)
    if ttf:
        key = str(ttf)
        if font_cache is not None and key in font_cache:
            fontname = font_cache[key]
        else:
            fontname = f"fb_{len(font_cache) if font_cache is not None else 0}"
            page.insert_font(fontname=fontname, fontfile=key)
            if font_cache is not None:
                font_cache[key] = fontname
    else:
        fontname = "helv"
    page.insert_textbox(
        rect,
        plain,
        fontsize=box.font_size,
        fontname=fontname,
        color=rgb,
        align=align_map.get(box.align, fitz.TEXT_ALIGN_LEFT),
        overlay=True,
    )

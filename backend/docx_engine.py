from __future__ import annotations

import io
import math
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from docx.text.paragraph import Paragraph
from PIL import Image

from .html_safe import sanitize_font_name, sanitize_hex_color
from .models import ImageElement, PageModel, TextBox, TextRun
from .translator import html_to_runs, runs_to_html

_ALLOWED_RASTER_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"})
_MAX_ZIP_ENTRIES = 1000
_MAX_ZIP_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MB
_MAX_ZIP_RATIO = 100
_MAX_SINGLE_IMAGE_BYTES = 15 * 1024 * 1024  # 15 MB


def _validate_docx_zip(docx_path: Path) -> None:
    """Guard against ZIP bombs before python-docx extracts or parses XML/media."""
    with zipfile.ZipFile(str(docx_path), "r") as zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ZIP_ENTRIES:
            raise ValueError("Document Word invalide (trop de fichiers internes).")
        total_uncompressed = 0
        total_compressed = 0
        for info in infos:
            total_uncompressed += max(0, info.file_size)
            total_compressed += max(0, info.compress_size)
            if total_uncompressed > _MAX_ZIP_UNCOMPRESSED_BYTES:
                raise ValueError("Document Word trop volumineux une fois décompressé (limite : 100 Mo).")
        if total_compressed > 0 and (total_uncompressed / total_compressed) > _MAX_ZIP_RATIO and total_uncompressed > 10 * 1024 * 1024:
            raise ValueError("Archive Word suspecte (ratio de compression anormal).")

DEFAULT_PAGE_W = 595.28  # A4 pt
DEFAULT_PAGE_H = 841.89  # A4 pt

WD_ALIGN_TO_CSS = {
    WD_ALIGN_PARAGRAPH.LEFT: "left",
    WD_ALIGN_PARAGRAPH.CENTER: "center",
    WD_ALIGN_PARAGRAPH.RIGHT: "right",
    WD_ALIGN_PARAGRAPH.JUSTIFY: "justify",
    WD_ALIGN_PARAGRAPH.DISTRIBUTE: "justify",
}
CSS_TO_WD_ALIGN = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
}


def _emu_to_pt(val) -> float:
    if val is None:
        return 0.0
    try:
        return float(val.pt)
    except AttributeError:
        return float(val) / 12700.0


def _rgb_to_hex(color_obj) -> Optional[str]:
    try:
        if color_obj and color_obj.rgb:
            return f"#{str(color_obj.rgb).lower()}"
    except Exception:
        pass
    return None


def _hex_to_rgb(hex_color: str) -> Optional[RGBColor]:
    h = (hex_color or "").strip().lstrip("#")
    if len(h) == 6:
        try:
            return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
        except ValueError:
            return None
    return None


def _resolve_paragraph_defaults(para: Paragraph, doc: Document) -> Tuple[str, float, str, bool, bool]:
    """Resolve inherited style font, size, color, bold, italic for a DOCX paragraph."""
    font = "Calibri"
    size = 11.0
    color = "#000000"
    bold = False
    italic = False

    # Walk style chain
    style = para.style
    seen = set()
    font_set = size_set = color_set = bold_set = italic_set = False
    while style is not None and id(style) not in seen:
        seen.add(id(style))
        sf = getattr(style, "font", None)
        if sf is not None:
            if not font_set and sf.name:
                font = sanitize_font_name(sf.name)
                font_set = True
            if not size_set and sf.size:
                size = round(float(sf.size.pt), 1)
                size_set = True
            if not color_set:
                c = _rgb_to_hex(sf.color)
                if c:
                    color = c
                    color_set = True
            if not bold_set and sf.bold is not None:
                bold = bool(sf.bold)
                bold_set = True
            if not italic_set and sf.italic is not None:
                italic = bool(sf.italic)
                italic_set = True
        style = getattr(style, "base_style", None)

    return font, size, color, bold, italic


def _extract_runs(para: Paragraph, doc: Document) -> Tuple[List[TextRun], str, str, float, str, bool, bool, bool]:
    p_font, p_size, p_color, p_bold, p_italic = _resolve_paragraph_defaults(para, doc)
    runs: List[TextRun] = []

    for r in para.runs:
        if not r.text:
            continue
        rf = r.font
        fam = rf.name or p_font
        size = round(float(rf.size.pt), 1) if rf.size else p_size
        color = _rgb_to_hex(rf.color) or p_color
        bold = bool(rf.bold) if rf.bold is not None else p_bold
        italic = bool(rf.italic) if rf.italic is not None else p_italic
        underline = bool(rf.underline) if rf.underline is not None else False
        runs.append(
            TextRun(
                text=r.text,
                font=fam,
                size=size,
                color=color,
                bold=bold,
                italic=italic,
                underline=underline,
            )
        )

    plain = "".join(r.text for r in runs)
    # Dominant style
    if runs:
        longest = max(runs, key=lambda x: len(x.text.strip()) or 0)
        dom_font = longest.font
        dom_size = longest.size
        dom_color = longest.color
        dom_bold = all(r.bold for r in runs if r.text.strip())
        dom_italic = all(r.italic for r in runs if r.text.strip())
        dom_underline = all(r.underline for r in runs if r.text.strip())
    else:
        dom_font, dom_size, dom_color = p_font, p_size, p_color
        dom_bold, dom_italic, dom_underline = p_bold, p_italic, False

    return runs, plain, dom_font, dom_size, dom_color, dom_bold, dom_italic, dom_underline


def _estimate_box_height(text: str, width_pt: float, font_size: float, line_height: float = 1.25) -> float:
    if not text.strip():
        return font_size * line_height + 4
    avg_char_w = max(3.5, font_size * 0.50)
    chars_per_line = max(12, int(width_pt / avg_char_w))
    total_lines = 0
    for para_line in text.split("\n"):
        total_lines += max(1, math.ceil(max(1, len(para_line)) / chars_per_line))
    return round(total_lines * font_size * line_height + 6.0, 1)


def _extract_embedded_images(doc: Document, project_id: str, assets_dir: Path) -> Dict[str, str]:
    """Save validated raster images from word/media/* into project assets and map rId -> URL."""
    rid_to_url: Dict[str, str] = {}
    img_idx = 0
    for rel_id, rel in doc.part.rels.items():
        if "image" not in rel.reltype:
            continue
        try:
            part = rel.target_part
            ext = Path(str(part.partname)).suffix.lower()
            if ext not in _ALLOWED_RASTER_EXTS:
                continue
            blob = part.blob
            if not blob or len(blob) > _MAX_SINGLE_IMAGE_BYTES:
                continue
            # Verify actual raster image header via Pillow (blocks SVG/HTML disguised as PNG)
            with Image.open(io.BytesIO(blob)) as im:
                im.verify()
            fname = f"docx_img_{img_idx}{ext}"
            img_idx += 1
            (assets_dir / fname).write_bytes(blob)
            rid_to_url[rel_id] = f"/api/projects/{project_id}/assets/{fname}"
        except Exception:
            continue
    return rid_to_url


def _paragraph_image_rids(para: Paragraph) -> List[str]:
    """Return relationship IDs of inline/anchored images inside a paragraph."""
    rids: List[str] = []
    for blip in para._element.findall(".//" + qn("a:blip")):
        rid = blip.get(qn("r:embed"))
        if rid:
            rids.append(rid)
    return rids


def _get_cell_shading(cell) -> Optional[str]:
    tcPr = cell._tc.tcPr
    if tcPr is None:
        return None
    shd = tcPr.find(qn("w:shd"))
    if shd is None:
        return None
    fill = (shd.get(qn("w:fill")) or "").strip()
    if fill and fill.lower() not in ("auto", "ffffff"):
        safe = sanitize_hex_color(f"#{fill}", "")
        return safe or None
    return None


def _iter_body_items(doc: Document):
    """Yield ('p', index, Paragraph) or ('t', index, Table) in exact document body order."""
    p_idx = 0
    t_idx = 0
    body = doc.element.body
    para_map = {p._element: p for p in doc.paragraphs}
    tbl_map = {t._element: t for t in doc.tables}
    for child in body.iterchildren():
        if child in para_map:
            yield ("p", p_idx, para_map[child])
            p_idx += 1
        elif child in tbl_map:
            yield ("t", t_idx, tbl_map[child])
            t_idx += 1


def parse_docx(docx_path: Path, project_id: str, assets_dir: Path) -> List[PageModel]:
    """Parse a DOCX document into visual canvas pages while keeping exact source_ref links for lossless XML export."""
    _validate_docx_zip(docx_path)
    doc = Document(str(docx_path))

    # Page geometry from first section
    if doc.sections:
        sec = doc.sections[0]
        pw = _emu_to_pt(sec.page_width) or DEFAULT_PAGE_W
        ph = _emu_to_pt(sec.page_height) or DEFAULT_PAGE_H
        ml = _emu_to_pt(sec.left_margin) or 56.0
        mr = _emu_to_pt(sec.right_margin) or 56.0
        mt = _emu_to_pt(sec.top_margin) or 56.0
        mb = _emu_to_pt(sec.bottom_margin) or 56.0
    else:
        pw, ph, ml, mr, mt, mb = DEFAULT_PAGE_W, DEFAULT_PAGE_H, 56.0, 56.0, 56.0, 56.0

    content_w = max(180.0, pw - ml - mr)
    max_y = ph - mb

    rid_to_url = _extract_embedded_images(doc, project_id, assets_dir)

    pages: List[PageModel] = [PageModel(index=0, width=round(pw, 2), height=round(ph, 2), boxes=[], images=[])]
    cur_page = 0
    cur_y = mt

    def new_page():
        nonlocal cur_page, cur_y
        cur_page += 1
        cur_y = mt
        pages.append(PageModel(index=cur_page, width=round(pw, 2), height=round(ph, 2), boxes=[], images=[]))

    # Header boxes (placed at top margin of page 0)
    if doc.sections:
        hdr = doc.sections[0].header
        hdr_y = max(14.0, mt * 0.35)
        for hp_idx, hp in enumerate(hdr.paragraphs):
            runs, plain, fam, size, color, bold, italic, underline = _extract_runs(hp, doc)
            if not plain.strip():
                continue
            h_est = _estimate_box_height(plain, content_w, size, 1.2)
            align = WD_ALIGN_TO_CSS.get(hp.alignment, "left")
            html_frag = runs_to_html(runs, base_font=fam, base_size=size, base_color=color)
            pages[0].boxes.append(
                TextBox(
                    id=f"hdr_0_p{hp_idx}",
                    page=0,
                    x=round(ml, 2),
                    y=round(hdr_y, 2),
                    w=round(content_w, 2),
                    h=round(h_est, 2),
                    orig_x=round(ml, 2),
                    orig_y=round(hdr_y, 2),
                    orig_w=round(content_w, 2),
                    orig_h=round(h_est, 2),
                    original_text=plain,
                    original_runs=runs,
                    html=html_frag,
                    original_html=html_frag,
                    font=fam,
                    font_size=size,
                    orig_font_size=size,
                    color=color,
                    bold=bold,
                    italic=italic,
                    underline=underline,
                    align=align,  # type: ignore[arg-type]
                    line_height=1.2,
                    kind="docx_header",
                    source_ref=f"hdr:0:p:{hp_idx}",
                )
            )
            hdr_y += h_est + 2.0

    # Body elements (paragraphs & tables in exact order)
    for kind, idx, elem in _iter_body_items(doc):
        if kind == "p":
            para: Paragraph = elem
            # Embedded images inside paragraph
            img_rids = _paragraph_image_rids(para)
            for ir_i, rid in enumerate(img_rids):
                if rid in rid_to_url:
                    img_h = min(220.0, max_y - mt - 20.0)
                    if cur_y + img_h > max_y and pages[cur_page].boxes:
                        new_page()
                    pages[cur_page].images.append(
                        ImageElement(
                            id=f"img_p{idx}_{ir_i}",
                            page=cur_page,
                            x=round(ml, 2),
                            y=round(cur_y, 2),
                            w=round(min(content_w, img_h * 1.45), 2),
                            h=round(img_h, 2),
                            src=rid_to_url[rid],
                        )
                    )
                    cur_y += img_h + 10.0

            runs, plain, fam, size, color, bold, italic, underline = _extract_runs(para, doc)
            if not plain.strip():
                cur_y += size * 0.65
                if cur_y > max_y:
                    new_page()
                continue

            # Explicit spacing
            sp_before = _emu_to_pt(para.paragraph_format.space_before)
            sp_after = _emu_to_pt(para.paragraph_format.space_after) or 6.0
            cur_y += min(sp_before, 36.0)

            h_est = _estimate_box_height(plain, content_w, size, 1.25)
            if cur_y + h_est > max_y and (pages[cur_page].boxes or pages[cur_page].images):
                new_page()

            align = WD_ALIGN_TO_CSS.get(para.alignment, "left")
            html_frag = runs_to_html(runs, base_font=fam, base_size=size, base_color=color)
            pages[cur_page].boxes.append(
                TextBox(
                    id=f"docx_p{idx}",
                    page=cur_page,
                    x=round(ml, 2),
                    y=round(cur_y, 2),
                    w=round(content_w, 2),
                    h=round(h_est, 2),
                    orig_x=round(ml, 2),
                    orig_y=round(cur_y, 2),
                    orig_w=round(content_w, 2),
                    orig_h=round(h_est, 2),
                    original_text=plain,
                    original_runs=runs,
                    html=html_frag,
                    original_html=html_frag,
                    font=fam,
                    font_size=size,
                    orig_font_size=size,
                    color=color,
                    bold=bold,
                    italic=italic,
                    underline=underline,
                    align=align,  # type: ignore[arg-type]
                    line_height=1.25,
                    kind="docx_paragraph",
                    source_ref=f"body:p:{idx}",
                )
            )
            cur_y += h_est + min(sp_after, 24.0)

        elif kind == "t":
            tbl = elem
            num_cols = max((len(r.cells) for r in tbl.rows), default=1)
            col_w = content_w / max(1, num_cols)
            for r_idx, row in enumerate(tbl.rows):
                row_h = 20.0
                row_start_y = cur_y
                if row_start_y + 30.0 > max_y and pages[cur_page].boxes:
                    new_page()
                    row_start_y = cur_y

                seen_tcs = set()
                for c_idx, cell in enumerate(row.cells):
                    if id(cell._tc) in seen_tcs:
                        continue
                    seen_tcs.add(id(cell._tc))
                    cell_x = ml + c_idx * col_w
                    cell_y = row_start_y
                    bg_color = _get_cell_shading(cell)
                    for cp_idx, cp in enumerate(cell.paragraphs):
                        runs, plain, fam, size, color, bold, italic, underline = _extract_runs(cp, doc)
                        if not plain.strip():
                            continue
                        h_est = _estimate_box_height(plain, col_w - 8.0, size, 1.2)
                        align = WD_ALIGN_TO_CSS.get(cp.alignment, "left")
                        html_frag = runs_to_html(runs, base_font=fam, base_size=size, base_color=color)
                        pages[cur_page].boxes.append(
                            TextBox(
                                id=f"docx_t{idx}_r{r_idx}_c{c_idx}_p{cp_idx}",
                                page=cur_page,
                                x=round(cell_x + 3.0, 2),
                                y=round(cell_y + 2.0, 2),
                                w=round(max(24.0, col_w - 6.0), 2),
                                h=round(h_est, 2),
                                orig_x=round(cell_x + 3.0, 2),
                                orig_y=round(cell_y + 2.0, 2),
                                orig_w=round(max(24.0, col_w - 6.0), 2),
                                orig_h=round(h_est, 2),
                                original_text=plain,
                                original_runs=runs,
                                html=html_frag,
                                original_html=html_frag,
                                font=fam,
                                font_size=size,
                                orig_font_size=size,
                                color=color,
                                bg_color=bg_color,
                                bold=bold,
                                italic=italic,
                                underline=underline,
                                align=align,  # type: ignore[arg-type]
                                line_height=1.2,
                                kind="docx_cell",
                                source_ref=f"body:t:{idx}:r:{r_idx}:c:{c_idx}:p:{cp_idx}",
                            )
                        )
                        cell_y += h_est + 3.0
                    row_h = max(row_h, cell_y - row_start_y + 4.0)
                cur_y = row_start_y + row_h
            cur_y += 10.0

    # Footer boxes (placed at bottom of last page or page 0)
    if doc.sections:
        ftr = doc.sections[0].footer
        ftr_y = ph - max(28.0, mb * 0.65)
        for fp_idx, fp in enumerate(ftr.paragraphs):
            runs, plain, fam, size, color, bold, italic, underline = _extract_runs(fp, doc)
            if not plain.strip():
                continue
            h_est = _estimate_box_height(plain, content_w, size, 1.2)
            align = WD_ALIGN_TO_CSS.get(fp.alignment, "left")
            html_frag = runs_to_html(runs, base_font=fam, base_size=size, base_color=color)
            pages[0].boxes.append(
                TextBox(
                    id=f"ftr_0_p{fp_idx}",
                    page=0,
                    x=round(ml, 2),
                    y=round(ftr_y, 2),
                    w=round(content_w, 2),
                    h=round(h_est, 2),
                    orig_x=round(ml, 2),
                    orig_y=round(ftr_y, 2),
                    orig_w=round(content_w, 2),
                    orig_h=round(h_est, 2),
                    original_text=plain,
                    original_runs=runs,
                    html=html_frag,
                    original_html=html_frag,
                    font=fam,
                    font_size=size,
                    orig_font_size=size,
                    color=color,
                    bold=bold,
                    italic=italic,
                    underline=underline,
                    align=align,  # type: ignore[arg-type]
                    line_height=1.2,
                    kind="docx_footer",
                    source_ref=f"ftr:0:p:{fp_idx}",
                )
            )
            ftr_y += h_est + 2.0

    return pages


def _resolve_paragraph_by_ref(doc: Document, source_ref: str) -> Optional[Paragraph]:
    parts = source_ref.split(":")
    try:
        if parts[0] == "body" and parts[1] == "p":
            return doc.paragraphs[int(parts[2])]
        if parts[0] == "body" and parts[1] == "t":
            t_idx, r_idx, c_idx, p_idx = int(parts[3]), int(parts[5]), int(parts[7]), int(parts[9])
            return doc.tables[t_idx].rows[r_idx].cells[c_idx].paragraphs[p_idx]
        if parts[0] == "hdr":
            return doc.sections[int(parts[1])].header.paragraphs[int(parts[3])]
        if parts[0] == "ftr":
            return doc.sections[int(parts[1])].footer.paragraphs[int(parts[3])]
    except (IndexError, ValueError):
        return None
    return None


def _apply_box_to_paragraph(para: Paragraph, box: TextBox) -> None:
    """Replace text inside an existing DOCX paragraph while keeping XML structure & inline run styles intact."""
    # Only touch paragraphs that were actually translated, edited, or hidden (never touch keep_original!)
    if box.keep_original:
        return
    if box.status == "original" and box.visible:
        return

    # Save paragraph alignment override
    if box.align in CSS_TO_WD_ALIGN:
        para.alignment = CSS_TO_WD_ALIGN[box.align]

    # Parse edited HTML back into styled runs
    if not box.visible:
        new_runs: List[TextRun] = []
    elif box.html:
        new_runs = html_to_runs(
            box.html,
            fallback_font=box.font,
            fallback_size=box.font_size,
            fallback_color=box.color,
            base_bold=box.bold,
            base_italic=box.italic,
            base_underline=box.underline,
        )
    else:
        txt = box.translated_text if box.translated_text is not None else box.original_text
        new_runs = [
            TextRun(
                text=txt,
                font=box.font,
                size=box.font_size,
                color=box.color,
                bold=box.bold,
                italic=box.italic,
                underline=box.underline,
            )
        ]

    # Clear existing text runs WITHOUT deleting embedded drawings/images (<w:drawing>, <w:pict>)
    p_elem = para._element
    for r_elem in list(p_elem.findall(qn("w:r"))):
        has_media = (
            r_elem.find(".//" + qn("w:drawing")) is not None
            or r_elem.find(".//" + qn("w:pict")) is not None
            or r_elem.find(".//" + qn("w:object")) is not None
        )
        if not has_media:
            p_elem.remove(r_elem)

    # Re-insert translated runs with exact formatting
    for tr in new_runs:
        if not tr.text:
            continue
        run = para.add_run(tr.text)
        run.font.name = tr.font or box.font
        run.font.size = Pt(max(4.0, tr.size or box.font_size))
        run.bold = tr.bold
        run.italic = tr.italic
        run.underline = tr.underline
        rgb = _hex_to_rgb(tr.color or box.color)
        if rgb is not None:
            run.font.color.rgb = rgb


def _index_doc_paragraphs(doc: Document) -> Dict[str, Paragraph]:
    """Pre-index all DOCX paragraphs once for O(N) lossless export."""
    idx: Dict[str, Paragraph] = {}
    for p_i, para in enumerate(doc.paragraphs):
        idx[f"body:p:{p_i}"] = para
    for t_i, table in enumerate(doc.tables):
        for r_i, row in enumerate(table.rows):
            for c_i, cell in enumerate(row.cells):
                for p_i, para in enumerate(cell.paragraphs):
                    idx[f"body:t:{t_i}:r:{r_i}:c:{c_i}:p:{p_i}"] = para
    for s_i, sec in enumerate(doc.sections):
        for p_i, para in enumerate(sec.header.paragraphs):
            idx[f"hdr:{s_i}:p:{p_i}"] = para
        for p_i, para in enumerate(sec.footer.paragraphs):
            idx[f"ftr:{s_i}:p:{p_i}"] = para
    return idx


def export_docx(orig_docx_path: Path, pages: List[PageModel], output_path: Path) -> Path:
    """Losslessly patch the original DOCX XML with all translated/edited text boxes."""
    _validate_docx_zip(orig_docx_path)
    doc = Document(str(orig_docx_path))
    para_index = _index_doc_paragraphs(doc)
    for p_model in pages:
        for box in p_model.boxes:
            if not box.source_ref:
                continue
            para = para_index.get(box.source_ref)
            if para is None:
                continue
            _apply_box_to_paragraph(para, box)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return output_path


def export_docx_to_pdf(orig_docx_path: Path, pages: List[PageModel], output_pdf_path: Path, assets_dir: Path) -> Path:
    """Convert edited DOCX to PDF using LibreOffice if available, else direct PyMuPDF rendering."""
    with tempfile.TemporaryDirectory(prefix="dtfr_docx_") as tmpdir:
        tmp_dir_path = Path(tmpdir)
        patched_docx = tmp_dir_path / "document.docx"
        export_docx(orig_docx_path, pages, patched_docx)

        # 1. Try LibreOffice (headless) inside an isolated temp dir (avoids concurrent collisions)
        soffice = shutil.which("soffice") or shutil.which("libreoffice")
        if not soffice:
            lo_win = Path(r"C:\Program Files\LibreOffice\program\soffice.exe")
            if lo_win.exists():
                soffice = str(lo_win)
        if soffice:
            try:
                res = subprocess.run(
                    [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(tmp_dir_path), str(patched_docx)],
                    capture_output=True,
                    timeout=60,
                )
                generated = tmp_dir_path / "document.pdf"
                if res.returncode == 0 and generated.exists():
                    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(generated), str(output_pdf_path))
                    return output_pdf_path
            except Exception:
                pass

    # 2. Fallback: high-fidelity PDF built directly from the visual canvas pages using PyMuPDF
    import pymupdf as fitz
    from .pdf_engine import _box_to_html_snippet, _build_font_archive_and_css, _fallback_insert_text

    pdf = fitz.open()
    try:
        all_boxes = [b for p in pages for b in p.boxes if b.visible]
        archive, font_css = _build_font_archive_and_css(all_boxes)
        font_cache: Dict[str, str] = {}

        for p_model in pages:
            page = pdf.new_page(width=p_model.width, height=p_model.height)
            # Draw embedded images
            for img in p_model.images:
                fname = Path(img.src).name
                img_path = assets_dir / fname
                if img_path.exists():
                    rect = fitz.Rect(img.x, img.y, img.x + img.w, img.y + img.h)
                    page.insert_image(rect, filename=str(img_path), keep_proportion=True)
            # Draw editable text boxes
            for box in p_model.boxes:
                if not box.visible:
                    continue
                rect = fitz.Rect(box.x, box.y, box.x + max(8.0, box.w), box.y + max(8.0, box.h + 6.0))
                if box.bg_color:
                    safe_bg = sanitize_hex_color(box.bg_color, "")
                    if safe_bg:
                        hex_c = safe_bg.lstrip("#")
                        rgb = tuple(int(hex_c[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
                        page.draw_rect(rect, color=None, fill=rgb, overlay=True)
                snippet = _box_to_html_snippet(box)
                try:
                    page.insert_htmlbox(rect, snippet, css=font_css, archive=archive, scale_low=0.55, overlay=True)
                except Exception:
                    _fallback_insert_text(page, rect, box, font_cache)
        output_pdf_path.parent.mkdir(parents=True, exist_ok=True)
        pdf.save(str(output_pdf_path), deflate=True)
    finally:
        pdf.close()

    return output_pdf_path

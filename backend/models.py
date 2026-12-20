from __future__ import annotations

from typing import List, Literal, Optional
from pydantic import BaseModel, Field


class TextRun(BaseModel):
    text: str = ""
    font: str = "Arial"
    size: float = 11.0
    color: str = "#000000"
    bold: bool = False
    italic: bool = False
    underline: bool = False
    highlight: Optional[str] = None


class TextBox(BaseModel):
    id: str
    page: int = 0
    # Geometry in document points (PDF pt: 72 pt = 1 inch)
    x: float
    y: float
    w: float
    h: float
    # Original geometry for reset
    orig_x: float
    orig_y: float
    orig_w: float
    orig_h: float

    # Original and current editable content
    original_text: str
    original_runs: List[TextRun] = Field(default_factory=list)
    translated_text: Optional[str] = None
    # HTML fragment preserving inline bold/italic/underline/color spans
    html: str = ""
    original_html: str = ""

    # Dominant / box-level styling
    font: str = "Arial"
    font_size: float = 11.0
    orig_font_size: float = 11.0
    color: str = "#000000"
    bg_color: Optional[str] = None  # None = transparent
    bold: bool = False
    italic: bool = False
    underline: bool = False
    align: Literal["left", "center", "right", "justify"] = "left"
    line_height: float = 1.2
    letter_spacing: float = 0.0
    opacity: float = 1.0
    rotation: float = 0.0

    # State & metadata
    kind: Literal["pdf_block", "docx_paragraph", "docx_cell", "docx_header", "docx_footer"] = "pdf_block"
    source_ref: Optional[str] = None  # e.g. DOCX path "body:p:3" or "body:t:0:r:1:c:2:p:0"
    visible: bool = True
    locked: bool = False
    keep_original: bool = False
    single_line: bool = False
    status: Literal["original", "translated", "edited"] = "original"
    # PDF redaction rects (exact original span bboxes so background text is cleanly removed)
    redact_rects: List[List[float]] = Field(default_factory=list)


class ImageElement(BaseModel):
    """Used primarily for DOCX visual canvas preview."""
    id: str
    page: int = 0
    x: float
    y: float
    w: float
    h: float
    src: str  # API URL


class PageModel(BaseModel):
    index: int
    width: float  # pt
    height: float  # pt
    bg_image: Optional[str] = None       # Text-free clean background image URL
    orig_image: Optional[str] = None     # Original untouched rendered page URL
    boxes: List[TextBox] = Field(default_factory=list)
    images: List[ImageElement] = Field(default_factory=list)
    has_scanned_warning: bool = False


class ProjectMeta(BaseModel):
    id: str
    filename: str
    file_type: Literal["pdf", "docx"]
    page_count: int
    created_at: str
    updated_at: str
    source_lang: str = "auto"
    target_lang: str = "fr"


class ProjectModel(BaseModel):
    id: str
    filename: str
    file_type: Literal["pdf", "docx"]
    created_at: str
    updated_at: str
    source_lang: str = "auto"
    target_lang: str = "fr"
    pages: List[PageModel] = Field(default_factory=list)
    available_fonts: List[str] = Field(default_factory=list)


class TranslationSettings(BaseModel):
    source_lang: str = Field(default="auto", max_length=16)
    tone: Literal["faithful", "professional", "concise"] = "faithful"
    preserve_inline_styles: bool = True


class AIProviderPayload(BaseModel):
    id: str = Field(default="", max_length=64)
    preset: str = Field(default="custom", max_length=32)
    name: str = Field(max_length=80)
    base_url: str = Field(default="", max_length=300)
    api_key: str = Field(max_length=512)
    model: str = Field(default="", max_length=140)
    enabled: bool = True
    is_free_tier: bool = True


class TranslateRequest(BaseModel):
    settings: TranslationSettings
    providers: List[AIProviderPayload] = Field(default_factory=list, max_length=20)
    box_ids: Optional[List[str]] = Field(default=None, max_length=5000)
    page_index: Optional[int] = Field(default=None, ge=0, le=500)
    only_untranslated: bool = False


class BulkKeepOriginalRequest(BaseModel):
    box_ids: List[str] = Field(max_length=5000)
    keep: bool = True


class BulkMoveItem(BaseModel):
    id: str = Field(max_length=64)
    x: float = Field(ge=0.0, le=20000.0)
    y: float = Field(ge=0.0, le=20000.0)


class BulkMoveRequest(BaseModel):
    items: List[BulkMoveItem] = Field(max_length=5000)


class UpdateBoxRequest(BaseModel):
    x: Optional[float] = Field(default=None, ge=0.0, le=20000.0)
    y: Optional[float] = Field(default=None, ge=0.0, le=20000.0)
    w: Optional[float] = Field(default=None, ge=1.0, le=20000.0)
    h: Optional[float] = Field(default=None, ge=1.0, le=20000.0)
    html: Optional[str] = Field(default=None, max_length=200_000)
    translated_text: Optional[str] = Field(default=None, max_length=100_000)
    font: Optional[str] = Field(default=None, max_length=64)
    font_size: Optional[float] = Field(default=None, ge=2.0, le=200.0)
    color: Optional[str] = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    bg_color: Optional[str] = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    clear_bg_color: bool = False
    bold: Optional[bool] = None
    italic: Optional[bool] = None
    underline: Optional[bool] = None
    align: Optional[Literal["left", "center", "right", "justify"]] = None
    line_height: Optional[float] = Field(default=None, ge=0.5, le=5.0)
    letter_spacing: Optional[float] = Field(default=None, ge=-5.0, le=30.0)
    visible: Optional[bool] = None
    keep_original: Optional[bool] = None
    status: Optional[Literal["original", "translated", "edited"]] = None

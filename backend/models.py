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
    provider: Literal["cloud"] = "cloud"
    source_lang: str = "auto"
    tone: Literal["faithful", "professional", "concise"] = "faithful"
    preserve_inline_styles: bool = True
    auto_fit: bool = True

class AddAIProviderRequest(BaseModel):
    preset: str = "custom"
    name: str
    base_url: str = ""
    api_key: str
    model: str = ""
    enabled: bool = True
    is_free_tier: bool = True


class UpdateAIProviderRequest(BaseModel):
    name: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None
    enabled: Optional[bool] = None
    is_free_tier: Optional[bool] = None


class ReorderAIProvidersRequest(BaseModel):
    ordered_ids: List[str]


class SaveAIConfigOptionsRequest(BaseModel):
    fallback_to_native: Optional[bool] = None
    batch_size: Optional[int] = None


class AIProviderPayload(BaseModel):
    id: str = ""
    preset: str = "custom"
    name: str
    base_url: str = ""
    api_key: str
    model: str = ""
    enabled: bool = True
    is_free_tier: bool = True


class TranslateRequest(BaseModel):
    settings: TranslationSettings
    providers: List[AIProviderPayload] = Field(default_factory=list)
    box_ids: Optional[List[str]] = None
    page_index: Optional[int] = None
    only_untranslated: bool = False


class BulkKeepOriginalRequest(BaseModel):
    box_ids: List[str]
    keep: bool = True


class BulkMoveItem(BaseModel):
    id: str
    x: float
    y: float


class BulkMoveRequest(BaseModel):
    items: List[BulkMoveItem]


class UpdateBoxRequest(BaseModel):
    x: Optional[float] = None
    y: Optional[float] = None
    w: Optional[float] = None
    h: Optional[float] = None
    html: Optional[str] = None
    translated_text: Optional[str] = None
    font: Optional[str] = None
    font_size: Optional[float] = None
    color: Optional[str] = None
    bg_color: Optional[str] = None
    clear_bg_color: bool = False
    bold: Optional[bool] = None
    italic: Optional[bool] = None
    underline: Optional[bool] = None
    align: Optional[Literal["left", "center", "right", "justify"]] = None
    line_height: Optional[float] = None
    letter_spacing: Optional[float] = None
    visible: Optional[bool] = None
    locked: Optional[bool] = None
    keep_original: Optional[bool] = None
    status: Optional[Literal["original", "translated", "edited"]] = None

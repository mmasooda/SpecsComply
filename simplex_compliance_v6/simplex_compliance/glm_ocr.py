from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .atomizer import atomize_paragraph
from .db import Database
from .models import ParagraphRecord, SourceDocument, SourcePage, TextUnitRecord
from .util import new_id, normalize_space, sha256_file, json_dumps

logger = logging.getLogger(__name__)


@dataclass
class OCRBlock:
    text: str
    bbox: Optional[list[float]] = None
    block_id: Optional[str] = None


@dataclass
class OCRPage:
    page_no: int
    text: str
    markdown: Optional[str] = None
    image_path: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    blocks: list[OCRBlock] = field(default_factory=list)


@dataclass
class OCRDocument:
    title: str
    pages: list[OCRPage]


@dataclass
class ResolvedOCRInput:
    document: OCRDocument
    source_path: str
    artifact_path: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)
    page_metadata: list[dict[str, Any]] = field(default_factory=list)


OCR_ARTIFACT_SUFFIXES = {'.json', '.md', '.markdown', '.txt'}
IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp', '.webp'}


class GLMOCRRunner:
    def __init__(self, command: str | None = None):
        self.command = command or 'glm-ocr'

    def run(self, pdf_path: str | Path, output_path: str | Path, fmt: str = 'json') -> Path:
        output_path = Path(output_path)
        cmd = [self.command, str(pdf_path), '--output', str(output_path), '--format', fmt]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f'GLM-OCR command failed: {proc.stderr.strip() or proc.stdout.strip()}')
        return output_path


class MistralOCRClient:
    """Primary OCR client using Mistral OCR-3 API.

    Sends PDF files as base64 data URIs, receives per-page markdown with
    image bounding boxes and page dimensions. ~1s per page, $2/1000 pages.
    """

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        endpoint: str | None = None,
        timeout_sec: float = 120,
        output_dir: str | Path | None = None,
    ):
        self.api_key = api_key or os.getenv('MISTRAL_API_KEY') or self._load_api_key()
        if not self.api_key:
            raise ValueError('Mistral API key required: set MISTRAL_API_KEY env var or provide api_key')
        self.model = model or os.getenv('MISTRAL_OCR_MODEL', 'mistral-ocr-latest')
        self.endpoint = endpoint or 'https://api.mistral.ai/v1/ocr'
        self.timeout_sec = timeout_sec
        cache_dir = output_dir or os.getenv('SIMPLEX_OCR_CACHE_DIR') or (Path.cwd() / '.simplex_ocr_cache')
        self.output_dir = Path(cache_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _load_api_key() -> str | None:
        key_file = Path('/mnt/c/old_pc/simplexdata/Mistral.txt')
        if key_file.exists():
            # File may have multiple keys (Mistral + Gemini) — find the Mistral line
            for line in key_file.read_text().strip().split('\n'):
                if 'mistral' in line.lower() and line.strip():
                    return line.strip().split()[-1]
        return None

    def run(self, source: str | Path, title: str | None = None) -> ResolvedOCRInput:
        path = Path(source)
        if _is_ocr_artifact(path):
            doc = load_glm_ocr_output(path, title=title)
            return ResolvedOCRInput(document=doc, source_path=str(path), artifact_path=str(path), metadata={'source_mode': 'artifact'})
        if path.suffix.lower() != '.pdf':
            raise ValueError(f'MistralOCRClient only accepts PDF files, got: {path}')

        # Check cache first
        cache_key = sha256_file(path)[:16]
        cache_path = self.output_dir / f'{path.stem}-{cache_key}.mistral.json'
        if cache_path.exists():
            logger.info('Mistral OCR cache hit: %s', path.name)
            return self._parse_cached(cache_path, source_path=str(path), title=title or path.stem)

        # Base64 encode and send to Mistral
        logger.info('Sending to Mistral OCR: %s', path.name)
        pdf_b64 = base64.standard_b64encode(path.read_bytes()).decode('ascii')
        data_uri = f'data:application/pdf;base64,{pdf_b64}'

        payload = {
            'model': self.model,
            'document': {
                'type': 'document_url',
                'document_url': data_uri,
            },
            'include_image_base64': False,
        }

        body = json.dumps(payload).encode('utf-8')
        req = urllib.request.Request(
            self.endpoint,
            data=body,
            headers={
                'Authorization': f'Bearer {self.api_key}',
                'Content-Type': 'application/json',
                'Accept': 'application/json',
            },
            method='POST',
        )

        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                raw = resp.read().decode('utf-8')
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode('utf-8', errors='replace')[:500]
            raise RuntimeError(f'Mistral OCR failed for {path.name}: HTTP {exc.code} {detail}') from exc

        result = json.loads(raw)

        # Cache the raw response
        cache_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')

        return self._parse_response(result, source_path=str(path), cache_path=cache_path, title=title or path.stem)

    def _parse_cached(self, cache_path: Path, source_path: str, title: str) -> ResolvedOCRInput:
        result = json.loads(cache_path.read_text(encoding='utf-8'))
        return self._parse_response(result, source_path=source_path, cache_path=cache_path, title=title)

    def _parse_response(self, result: dict, source_path: str, cache_path: Path, title: str) -> ResolvedOCRInput:
        pages: list[OCRPage] = []
        page_metadata: list[dict] = []

        for page_data in result.get('pages', []):
            page_no = page_data.get('index', 0) + 1  # Mistral uses 0-indexed
            markdown = page_data.get('markdown', '')
            dims = page_data.get('dimensions', {})
            images = page_data.get('images', [])

            pages.append(OCRPage(
                page_no=page_no,
                text=markdown,
                markdown=markdown,
                image_path=None,
                width=dims.get('width'),
                height=dims.get('height'),
                blocks=[],
            ))

            page_metadata.append({
                'ocr_engine': 'mistral',
                'model': result.get('model', self.model),
                'page_index': page_data.get('index'),
                'dimensions': dims,
                'image_count': len(images),
                'images': [
                    {
                        'id': img.get('id'),
                        'top_left_x': img.get('top_left_x'),
                        'top_left_y': img.get('top_left_y'),
                        'bottom_right_x': img.get('bottom_right_x'),
                        'bottom_right_y': img.get('bottom_right_y'),
                    }
                    for img in images
                ],
            })

        doc = OCRDocument(title=title, pages=pages)
        usage = result.get('usage_info', {})

        return ResolvedOCRInput(
            document=doc,
            source_path=source_path,
            artifact_path=str(cache_path),
            metadata={
                'source_mode': 'mistral_ocr',
                'ocr_engine': 'mistral',
                'model': result.get('model', self.model),
                'pages_processed': usage.get('pages_processed', len(pages)),
                'ocr_artifact_path': str(cache_path),
            },
            page_metadata=page_metadata,
        )


class ComboOCRServiceClient:
    def __init__(
        self,
        endpoint: str | None = None,
        strategy: str | None = None,
        max_tokens: int | None = None,
        deepseek_timeout_sec: float | None = None,
        timeout_sec: float | None = None,
        output_dir: str | Path | None = None,
        batch_mode: bool = False,
    ):
        self.endpoint = endpoint or os.getenv('SIMPLEX_COMBO_OCR_URL', 'http://127.0.0.1:5002/ocr')
        self.batch_mode = batch_mode
        if batch_mode:
            # Batch KB builds: shorter timeouts, fewer retries
            self.strategy = strategy or os.getenv('SIMPLEX_COMBO_OCR_STRATEGY', 'hybrid')
            self.max_tokens = int(max_tokens or os.getenv('SIMPLEX_COMBO_OCR_MAX_TOKENS', '2048'))
            self.deepseek_timeout_sec = deepseek_timeout_sec or os.getenv('SIMPLEX_COMBO_DEEPSEEK_TIMEOUT_SEC') or '90'
            self.timeout_sec = float(timeout_sec or os.getenv('SIMPLEX_COMBO_OCR_TIMEOUT_SEC', '120'))
            self.max_retries = int(os.getenv('SIMPLEX_COMBO_OCR_RETRIES', '2'))
            self.fallback_strategy = 'table_refine'  # GLM-only fallback on DeepSeek timeout
        else:
            self.strategy = strategy or os.getenv('SIMPLEX_COMBO_OCR_STRATEGY', 'hybrid')
            self.max_tokens = int(max_tokens or os.getenv('SIMPLEX_COMBO_OCR_MAX_TOKENS', '2048'))
            self.deepseek_timeout_sec = deepseek_timeout_sec or os.getenv('SIMPLEX_COMBO_DEEPSEEK_TIMEOUT_SEC')
            self.timeout_sec = float(timeout_sec or os.getenv('SIMPLEX_COMBO_OCR_TIMEOUT_SEC', '600'))
            self.max_retries = int(os.getenv('SIMPLEX_COMBO_OCR_RETRIES', '3'))
            self.fallback_strategy = None
        cache_dir = output_dir or os.getenv('SIMPLEX_OCR_CACHE_DIR') or (Path.cwd() / '.simplex_ocr_cache')
        self.output_dir = Path(cache_dir)

    def run(self, source: str | Path, title: str | None = None) -> ResolvedOCRInput:
        path = Path(source)
        if path.is_dir():
            return self._run_directory(path, title=title)
        if _is_ocr_artifact(path):
            doc = load_glm_ocr_output(path, title=title)
            return ResolvedOCRInput(document=doc, source_path=str(path), artifact_path=str(path), metadata={'source_mode': 'artifact'})
        if path.suffix.lower() == '.pdf':
            rendered_dir = self._render_pdf_to_images(path)
            resolved = self._run_directory(rendered_dir, title=title or path.stem)
            resolved.source_path = str(path)
            resolved.metadata = {**resolved.metadata, 'source_mode': 'pdf_rendered_pages', 'rendered_pages_dir': str(rendered_dir)}
            return resolved
        if path.suffix.lower() not in IMAGE_SUFFIXES:
            raise ValueError(f'Unsupported OCR input: {path}')
        payload = self._submit_file(path)
        artifact_path = self._write_payload(path, payload)
        doc = _document_from_combo_payload(payload, title=title or path.stem, image_path=str(path))
        return ResolvedOCRInput(
            document=doc,
            source_path=str(path),
            artifact_path=str(artifact_path),
            metadata=_payload_metadata(payload, artifact_path),
            page_metadata=[_page_metadata_from_payload(payload)],
        )

    def _render_pdf_to_images(self, pdf_path: Path) -> Path:
        render_dir = self.output_dir / f'{_artifact_stem(pdf_path)}-pages'
        render_dir.mkdir(parents=True, exist_ok=True)
        prefix = render_dir / 'page'
        cmd = ['pdftoppm', '-png', '-r', os.getenv('SIMPLEX_PDF_RENDER_DPI', '200'), str(pdf_path), str(prefix)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f'pdftoppm failed for {pdf_path}: {proc.stderr.strip() or proc.stdout.strip()}')
        if not any(render_dir.glob('page-*.png')):
            raise RuntimeError(f'pdftoppm produced no page images for {pdf_path}')
        return render_dir

    def _run_directory(self, directory: Path, title: str | None = None) -> ResolvedOCRInput:
        images = sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES)
        if not images:
            raise ValueError(f'No page images found in directory: {directory}')
        artifact_path = self.output_dir / f'{_artifact_stem(directory)}.combined.json'
        if artifact_path.exists():
            try:
                cached = json.loads(artifact_path.read_text(encoding='utf-8'))
                if isinstance(cached, dict) and isinstance(cached.get('pages'), list) and len(cached['pages']) == len(images):
                    doc = load_glm_ocr_output(artifact_path, title=title or directory.name)
                    return ResolvedOCRInput(
                        document=doc,
                        source_path=str(directory),
                        artifact_path=str(artifact_path),
                        metadata={'source_mode': 'combo_directory_cache', 'page_count': len(images), 'ocr_artifact_path': str(artifact_path)},
                        page_metadata=[page.get('metadata') or {} for page in cached['pages']],
                    )
            except Exception:
                pass
        pages: list[dict[str, Any]] = []
        page_meta: list[dict[str, Any]] = []
        page_errors = 0
        for page_no, image in enumerate(images, start=1):
            page_cache = self.output_dir / f'{_artifact_stem(image)}.{self.strategy}.json'
            if page_cache.exists():
                payload = json.loads(page_cache.read_text(encoding='utf-8'))
            else:
                try:
                    payload = self._submit_file(image)
                    self._write_payload(image, payload)
                except Exception as page_exc:
                    if not self.batch_mode:
                        raise  # In interactive mode, propagate immediately
                    # In batch mode: create error placeholder and continue to next page
                    page_errors += 1
                    payload = {
                        'hybrid_markdown': f'[OCR_PAGE_ERROR page={page_no} file={image.name}: {page_exc}]',
                        'ocr_error': str(page_exc),
                        'page_no': page_no,
                    }
                    self._write_payload(image, payload)
            page = _combo_payload_to_page_dict(payload, page_no=page_no, image_path=str(image))
            pages.append(page)
            page_meta.append(_page_metadata_from_payload(payload))
        combined = {'title': title or directory.name, 'pages': pages, 'source_mode': 'combo_directory'}
        artifact_path = self._write_combined_payload(directory, combined)
        doc = load_glm_ocr_output(artifact_path, title=title or directory.name)
        return ResolvedOCRInput(
            document=doc,
            source_path=str(directory),
            artifact_path=str(artifact_path),
            metadata={'source_mode': 'combo_directory', 'page_count': len(pages), 'ocr_artifact_path': str(artifact_path)},
            page_metadata=page_meta,
        )

    def _submit_file(self, path: Path, strategy_override: str | None = None) -> dict[str, Any]:
        strategy = strategy_override or self.strategy
        boundary = f'----simplex-{uuid.uuid4().hex}'
        mime_type = mimetypes.guess_type(str(path))[0] or 'application/octet-stream'
        fields = [('strategy', strategy), ('max_tokens', str(self.max_tokens))]
        if self.deepseek_timeout_sec:
            fields.append(('deepseek_timeout_sec', str(self.deepseek_timeout_sec)))
        body = _encode_multipart(fields, 'file', path.name, path.read_bytes(), mime_type, boundary)
        last_exc = None
        for attempt in range(1, self.max_retries + 1):
            request = urllib.request.Request(
                self.endpoint,
                data=body,
                headers={'Content-Type': f'multipart/form-data; boundary={boundary}', 'Accept': 'application/json'},
                method='POST',
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_sec) as response:
                    raw = response.read().decode('utf-8')
                break
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode('utf-8', errors='replace')
                raise RuntimeError(f'Combo OCR request failed for {path}: HTTP {exc.code} {detail}') from exc
            except TimeoutError as exc:
                last_exc = exc
            except urllib.error.URLError as exc:
                last_exc = exc
            if attempt < self.max_retries:
                time.sleep(min(10, attempt * 2))
        else:
            # All retries exhausted with primary strategy — try GLM-only fallback if available
            if self.fallback_strategy and strategy != self.fallback_strategy:
                # Fallback uses shorter timeout and single attempt
                saved_timeout = self.timeout_sec
                saved_retries = self.max_retries
                try:
                    self.timeout_sec = min(60, saved_timeout)
                    self.max_retries = 1
                    return self._submit_file(path, strategy_override=self.fallback_strategy)
                except Exception:
                    pass  # Fallback also failed; raise original error
                finally:
                    self.timeout_sec = saved_timeout
                    self.max_retries = saved_retries
            reason = getattr(last_exc, 'reason', str(last_exc))
            raise RuntimeError(f'Combo OCR request failed for {path}: {reason}') from last_exc
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f'Combo OCR returned non-JSON response for {path}: {raw[:500]}') from exc
        if not isinstance(payload, dict):
            raise RuntimeError(f'Combo OCR returned unexpected payload type for {path}: {type(payload).__name__}')
        return payload

    def _write_payload(self, source_path: Path, payload: dict[str, Any]) -> Path:
        stem = _artifact_stem(source_path)
        out = self.output_dir / f'{stem}.{self.strategy}.json'
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        return out

    def _write_combined_payload(self, source_path: Path, payload: dict[str, Any]) -> Path:
        stem = _artifact_stem(source_path)
        out = self.output_dir / f'{stem}.combined.json'
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        return out


def load_glm_ocr_output(path: str | Path, title: Optional[str] = None) -> OCRDocument:
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix == '.json':
        return _load_glm_json(p, title=title)
    if suffix in {'.md', '.markdown', '.txt'}:
        return _load_glm_markdown(p, title=title)
    raise ValueError(f'Unsupported GLM-OCR output format: {p}')


def ingest_glm_ocr_output(db: Database, project_id: str, path: str | Path, title: Optional[str] = None, doc_kind: str = 'project_spec', ocr_client: 'ComboOCRServiceClient | None' = None, mistral_client: 'MistralOCRClient | None' = None) -> str:
    resolved = resolve_ocr_input(path, title=title, client=ocr_client, mistral_client=mistral_client)
    doc = resolved.document
    source_path = resolved.source_path
    mime_type, _ = mimetypes.guess_type(str(source_path))
    sha256 = sha256_file(source_path) if Path(source_path).is_file() else None
    with db.transaction():
        # Clean up any partial ingest from a prior failed run (same sha256 or source_path)
        _cleanup_prior_partial_ingest(db, project_id, source_path, sha256)
        src_doc = SourceDocument(
            id=new_id('doc'),
            project_id=project_id,
            doc_kind=doc_kind,
            title=doc.title,
            source_path=source_path,
            mime_type=mime_type,
            sha256=sha256,
            metadata_json=json_dumps({'ocr': resolved.metadata}) if resolved.metadata else '{}',
        )
        db.insert_record('source_documents', src_doc)

        repeated_headers, repeated_footers = _find_repeated_headers_footers(doc.pages)
        sort_key = 1
        section_path = None
        for idx, page in enumerate(doc.pages):
            cleaned_text = _strip_repeated_lines(page.text, repeated_headers, repeated_footers)
            page_id = new_id('page')
            page_meta = resolved.page_metadata[idx] if idx < len(resolved.page_metadata) else {}
            db.insert_record('source_pages', SourcePage(id=page_id, document_id=src_doc.id, page_no=page.page_no, image_path=page.image_path, width=page.width, height=page.height, ocr_text=cleaned_text, markdown=page.markdown or cleaned_text, metadata_json=json_dumps(page_meta) if page_meta else '{}'))
            for para_ref, para_text, bbox, block_ids, section_path in extract_paragraphs_from_page(cleaned_text, page.blocks, section_path):
                para = ParagraphRecord(
                    id=new_id('para'),
                    project_id=project_id,
                    document_id=src_doc.id,
                    page_id=page_id,
                    section_path=section_path,
                    paragraph_ref=para_ref,
                    text=para_text,
                    source_kind=doc_kind,
                    sort_key=sort_key,
                    raw_bbox=json_dumps(bbox) if bbox else None,
                    source_block_ids=json_dumps(block_ids) if block_ids else None,
                )
                db.insert_record('paragraphs', para)
                db.insert_record(
                    'text_units',
                    TextUnitRecord(
                        id=new_id('tu'),
                        project_id=project_id,
                        document_id=src_doc.id,
                        page_id=page_id,
                        chunk_id=None,
                        paragraph_id=para.id,
                        unit_kind='paragraph',
                        text=para_text,
                        token_estimate=max(1, len(re.findall(r'\S+', para_text))),
                        metadata_json=json_dumps({'source_kind': doc_kind, 'section_path': section_path}),
                    ),
                )
                for atom in atomize_paragraph(project_id, para.id, para.text):
                    db.insert_record('requirement_atoms', atom)
                sort_key += 1
    return src_doc.id


def resolve_ocr_input(path: str | Path, title: Optional[str] = None, client: ComboOCRServiceClient | None = None, mistral_client: MistralOCRClient | None = None) -> ResolvedOCRInput:
    input_path = Path(path)
    if _is_ocr_artifact(input_path):
        doc = load_glm_ocr_output(input_path, title=title)
        metadata = {'source_mode': 'artifact', 'ocr_artifact_path': str(input_path)}
        page_metadata = []
        if input_path.suffix.lower() == '.json':
            try:
                raw = json.loads(input_path.read_text(encoding='utf-8'))
                if isinstance(raw, dict) and isinstance(raw.get('pages'), list):
                    page_metadata = [_page_metadata_from_payload(page) for page in raw['pages']]
                elif isinstance(raw, dict) and _looks_like_combo_payload(raw):
                    page_metadata = [_page_metadata_from_payload(raw)]
            except Exception:
                page_metadata = []
        return ResolvedOCRInput(document=doc, source_path=str(input_path), artifact_path=str(input_path), metadata=metadata, page_metadata=page_metadata)

    # Primary: Mistral OCR for PDF files (fast, high quality, no timeouts)
    if input_path.suffix.lower() == '.pdf' and mistral_client is not None:
        try:
            return mistral_client.run(input_path, title=title)
        except Exception as exc:
            logger.warning('Mistral OCR failed for %s (%s), falling back to combo OCR', input_path.name, exc)

    # Fallback: Combo OCR (local DeepSeek + GLM hybrid)
    combo = client or ComboOCRServiceClient()
    return combo.run(input_path, title=title)


def extract_paragraphs_from_page(text: str, blocks: list[OCRBlock], incoming_section: str | None = None):
    raw_lines = [ln.rstrip() for ln in text.splitlines()]
    section_path = incoming_section
    buffer: list[str] = []
    para_ref: str | None = None
    block_ids: list[str] = []
    buffer_bbox: list[list[float]] = []

    def flush():
        nonlocal buffer, para_ref, block_ids, buffer_bbox
        if not buffer:
            return None
        para_text = normalize_space(' '.join(x.strip() for x in buffer if x.strip()))
        if not para_text:
            buffer, para_ref, block_ids, buffer_bbox = [], None, [], []
            return None
        bbox = None
        if buffer_bbox:
            xs = [b[0] for b in buffer_bbox]
            ys = [b[1] for b in buffer_bbox]
            xe = [b[2] for b in buffer_bbox]
            ye = [b[3] for b in buffer_bbox]
            bbox = [min(xs), min(ys), max(xe), max(ye)]
        result = (para_ref, para_text, bbox, list(block_ids), section_path)
        buffer, para_ref, block_ids, buffer_bbox = [], None, [], []
        return result

    for idx, line in enumerate(raw_lines):
        clean = re.sub(r'\s+', ' ', line).strip()
        if not clean:
            flushed = flush()
            if flushed:
                yield flushed
            continue
        block = blocks[idx] if idx < len(blocks) else None
        if _is_heading(clean):
            flushed = flush()
            if flushed:
                yield flushed
            section_path = clean
            continue
        if _is_list_or_numbered(clean):
            flushed = flush()
            if flushed:
                yield flushed
            ref, content = _split_reference(clean)
            para_ref = ref
            buffer = [content]
            if block and block.block_id:
                block_ids.append(block.block_id)
            if block and block.bbox:
                buffer_bbox.append(block.bbox)
            flushed = flush()
            if flushed:
                yield flushed
            continue
        if not buffer:
            ref, content = _split_reference(clean)
            para_ref = ref
            buffer.append(content)
        else:
            buffer.append(clean)
        if block and block.block_id:
            block_ids.append(block.block_id)
        if block and block.bbox:
            buffer_bbox.append(block.bbox)
    flushed = flush()
    if flushed:
        yield flushed


def _cleanup_prior_partial_ingest(db: Database, project_id: str, source_path: str, sha256: str | None) -> None:
    """Remove a prior partial document ingest (same sha256 or source_path).

    All child tables use ON DELETE CASCADE, so deleting from source_documents
    automatically removes source_pages, paragraphs, kb_chunks, text_units,
    visual_evidence, visual_anchors, and product_facts.
    """
    old_ids = []
    if sha256:
        rows = db.query(
            'SELECT id FROM source_documents WHERE project_id = ? AND sha256 = ?',
            (project_id, sha256),
        )
        old_ids.extend(row['id'] for row in rows)
    rows = db.query(
        'SELECT id FROM source_documents WHERE project_id = ? AND source_path = ?',
        (project_id, source_path),
    )
    old_ids.extend(row['id'] for row in rows)
    old_ids = list(set(old_ids))
    for doc_id in old_ids:
        db.execute('DELETE FROM source_documents WHERE id = ?', (doc_id,))


def _load_glm_json(path: Path, title: Optional[str] = None) -> OCRDocument:
    data = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(data, dict) and _looks_like_combo_payload(data):
        return _document_from_combo_payload(data, title=title or data.get('title') or path.stem, image_path=data.get('image_path'))
    pages_raw = data.get('pages') if isinstance(data, dict) else data
    if not isinstance(pages_raw, list):
        raise ValueError('GLM-OCR JSON must be a page list or object containing pages')
    pages: list[OCRPage] = []
    for idx, page in enumerate(pages_raw, start=1):
        if isinstance(page, dict) and _looks_like_combo_payload(page):
            pages.append(_combo_payload_to_page(page, idx))
            continue
        page_no = int(page.get('page_no') or page.get('page') or page.get('page_index') or idx)
        text = page.get('markdown') or page.get('text') or ''
        blocks: list[OCRBlock] = []
        for b_idx, blk in enumerate(page.get('blocks', []) or page.get('layout_blocks', []) or [], start=1):
            blocks.append(OCRBlock(text=blk.get('text') or blk.get('markdown') or '', bbox=blk.get('bbox') or blk.get('box'), block_id=str(blk.get('id') or f'b{page_no}_{b_idx}')))
        pages.append(OCRPage(page_no=page_no, text=text, markdown=page.get('markdown') or text, image_path=page.get('image_path'), width=page.get('width'), height=page.get('height'), blocks=blocks))
    return OCRDocument(title=title or (data.get('title') if isinstance(data, dict) else None) or path.stem, pages=pages)


def _load_glm_markdown(path: Path, title: Optional[str] = None) -> OCRDocument:
    raw = path.read_text(encoding='utf-8')
    page_chunks = re.split(r'(?im)^\s*(?:<page[: ]\s*\d+>|<!--\s*page\s*:\s*\d+\s*-->|page\s+\d+\s*/\s*\d+)\s*$', raw)
    if len(page_chunks) <= 1:
        page_chunks = raw.split('\f')
    chunks = [c.strip() for c in page_chunks if c and c.strip()] or [raw]
    pages = [OCRPage(page_no=idx, text=chunk, markdown=chunk) for idx, chunk in enumerate(chunks, start=1)]
    return OCRDocument(title=title or path.stem, pages=pages)


def _find_repeated_headers_footers(pages: list[OCRPage]) -> tuple[set[str], set[str]]:
    from collections import Counter
    firsts, lasts = Counter(), Counter()
    for page in pages:
        lines = [ln.strip() for ln in page.text.splitlines() if ln.strip()]
        if lines:
            firsts[lines[0]] += 1
            lasts[lines[-1]] += 1
    threshold = max(2, len(pages) // 2)
    repeated_headers = {ln for ln, count in firsts.items() if count >= threshold}
    repeated_footers = {ln for ln, count in lasts.items() if count >= threshold}
    return repeated_headers, repeated_footers


def _strip_repeated_lines(text: str, headers: set[str], footers: set[str]) -> str:
    lines = [ln.rstrip() for ln in text.splitlines()]
    if lines and lines[0].strip() in headers:
        lines = lines[1:]
    if lines and lines[-1].strip() in footers:
        lines = lines[:-1]
    return '\n'.join(lines)


def _is_heading(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.startswith('#'):
        return True
    if _is_list_or_numbered(stripped):
        return False
    if len(stripped) > 120:
        return False
    return bool(re.match(r'^(?:[A-Z0-9 .()\-_/]{4,}|PART\s+\d+|SECTION\s+\d+|\d+\.\d+)', stripped))


def _is_list_or_numbered(line: str) -> bool:
    return bool(re.match(r'^(?:[-*•]|\d+[\.)]|[A-Z]\.)\s+', line.strip()))


def _split_reference(line: str) -> tuple[str | None, str]:
    m = re.match(r'^((?:\d+[\.)]|[A-Z]\.))\s+(.*)$', line.strip())
    if m:
        return m.group(1), m.group(2)
    return None, line.strip()


def _encode_multipart(fields: list[tuple[str, str]], file_field: str, filename: str, content: bytes, mime_type: str, boundary: str) -> bytes:
    body = bytearray()
    for name, value in fields:
        body.extend(f'--{boundary}\r\n'.encode('utf-8'))
        body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode('utf-8'))
        body.extend(value.encode('utf-8'))
        body.extend(b'\r\n')
    body.extend(f'--{boundary}\r\n'.encode('utf-8'))
    body.extend(f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'.encode('utf-8'))
    body.extend(f'Content-Type: {mime_type}\r\n\r\n'.encode('utf-8'))
    body.extend(content)
    body.extend(b'\r\n')
    body.extend(f'--{boundary}--\r\n'.encode('utf-8'))
    return bytes(body)


def _artifact_stem(path: Path) -> str:
    suffix = ''
    if path.exists() and path.is_file():
        suffix = sha256_file(path)[:12]
    elif path.exists() and path.is_dir():
        suffix = re.sub(r'[^a-zA-Z0-9]+', '-', path.name).strip('-') or 'directory'
    else:
        suffix = uuid.uuid4().hex[:12]
    safe_stem = re.sub(r'[^a-zA-Z0-9._-]+', '_', path.stem or path.name or 'ocr')
    return f'{safe_stem}-{suffix}'


def _is_ocr_artifact(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in OCR_ARTIFACT_SUFFIXES


def _looks_like_combo_payload(payload: dict[str, Any]) -> bool:
    return any(key in payload for key in ('hybrid_markdown', 'page_markdown', 'tables', 'figures', 'merge_stats'))


def _document_from_combo_payload(payload: dict[str, Any], title: str, image_path: str | None = None) -> OCRDocument:
    return OCRDocument(title=title, pages=[_combo_payload_to_page(payload, 1, image_path=image_path)])


def _combo_payload_to_page(payload: dict[str, Any], page_no: int, image_path: str | None = None) -> OCRPage:
    markdown = payload.get('hybrid_markdown') or payload.get('page_markdown') or payload.get('markdown') or payload.get('text') or ''
    return OCRPage(
        page_no=int(payload.get('page_no') or payload.get('page') or page_no),
        text=markdown,
        markdown=markdown,
        image_path=image_path or payload.get('image_path'),
        width=payload.get('width'),
        height=payload.get('height'),
        blocks=[],
    )


def _combo_payload_to_page_dict(payload: dict[str, Any], page_no: int, image_path: str) -> dict[str, Any]:
    markdown = payload.get('hybrid_markdown') or payload.get('page_markdown') or payload.get('markdown') or payload.get('text') or ''
    return {
        'page_no': page_no,
        'markdown': markdown,
        'text': markdown,
        'image_path': image_path,
        'width': payload.get('width'),
        'height': payload.get('height'),
        'metadata': _page_metadata_from_payload(payload),
    }


def _payload_metadata(payload: dict[str, Any], artifact_path: Path) -> dict[str, Any]:
    meta = {'ocr_artifact_path': str(artifact_path)}
    for key in ('strategy', 'base_engine', 'merge_stats'):
        if key in payload:
            meta[key] = payload[key]
    if 'tables' in payload:
        meta['table_count'] = len(payload.get('tables') or [])
    if 'figures' in payload:
        meta['figure_count'] = len(payload.get('figures') or [])
    return meta


def _page_metadata_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if isinstance(payload.get('metadata'), dict):
        return payload['metadata']
    meta: dict[str, Any] = {}
    for key in ('strategy', 'base_engine', 'merge_stats', 'deepseek'):
        if key in payload:
            meta[key] = payload[key]
    if 'tables' in payload:
        meta['table_count'] = len(payload.get('tables') or [])
    if 'figures' in payload:
        meta['figure_count'] = len(payload.get('figures') or [])
    if 'detected_tables' in payload:
        meta['detected_table_count'] = len(payload.get('detected_tables') or [])
    return meta

"""Simplex Compliance Engine — FastAPI REST API with user approval workflow.

Flow:
  1. Register company → company created (active)
  2. Register user under company → status=pending, email sent to super-admin
  3. Super-admin approves/rejects → email sent to user
  4. Approved user can: create projects, invite users, upload specs/BOQ, run compliance
  5. Super-admin can: manage all companies, users, view all projects
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import Optional

from .auth import create_access_token, hash_password, verify_password, get_current_user
from .email_service import notify_admin_new_user, notify_user_approved, notify_user_rejected

_pg = None
_neo4j = None
_store = None
_api_keys = None

app = FastAPI(title='Simplex Compliance Engine', version='2.0.0')
app.add_middleware(CORSMiddleware, allow_origins=['*'], allow_credentials=True, allow_methods=['*'], allow_headers=['*'])

_static_dir = Path(__file__).parent / 'static'
if _static_dir.exists():
    app.mount('/static', StaticFiles(directory=str(_static_dir)), name='static')


@app.get('/')
async def serve_frontend():
    return FileResponse(str(_static_dir / 'index.html'))


def _get_pg():
    global _pg
    if _pg is None:
        from ..backends.pg_database import PgDatabase
        _pg = PgDatabase()
    return _pg


def _get_neo4j():
    global _neo4j
    if _neo4j is None:
        from ..backends.neo4j_graph import Neo4jGraph
        _neo4j = Neo4jGraph()
    return _neo4j


def _get_api_keys():
    global _api_keys
    if _api_keys is None:
        _api_keys = {}
        # Read from environment first (production), then local file (dev)
        _api_keys['mistral'] = os.getenv('MISTRAL_API_KEY', '')
        _api_keys['grok'] = os.getenv('GROK_API_KEY', '')
        if not _api_keys['mistral']:
            key_file = Path('/mnt/c/old_pc/simplexdata/Mistral.txt')
            if key_file.exists():
                for line in key_file.read_text().strip().split('\n'):
                    line = line.strip()
                    if not line:
                        continue
                    if 'mistral' in line.lower():
                        _api_keys['mistral'] = line.split()[-1]
                    elif 'grok' in line.lower() or 'xai' in line.lower():
                        _api_keys['grok'] = line.split()[-1]
    return _api_keys


def _require_approved(user: dict):
    """Ensure user is approved before allowing access."""
    pg = _get_pg()
    u = pg.query_one('SELECT status FROM users WHERE user_id = %s', (user['user_id'],))
    if not u or u['status'] != 'approved':
        raise HTTPException(status_code=403, detail='Account pending approval. Please wait for admin to approve your registration.')


def _require_admin(user: dict):
    """Require super_admin or admin role."""
    if user['role'] not in ('super_admin', 'admin'):
        raise HTTPException(status_code=403, detail='Admin access required')


# ============================================================
# Health
# ============================================================
@app.get('/api/health')
async def health():
    return {'status': 'ok', 'service': 'simplex-compliance-engine', 'version': '2.0.0'}


# ============================================================
# Company Registration
# ============================================================
class RegisterCompanyRequest(BaseModel):
    name: str
    slug: str
    contact_email: str
    contact_phone: str = ''
    address: str = ''
    country: str = ''


@app.post('/api/companies/register')
async def register_company(req: RegisterCompanyRequest):
    pg = _get_pg()
    existing = pg.query_one('SELECT organisation_id FROM organisations WHERE slug = %s', (req.slug,))
    if existing:
        raise HTTPException(status_code=400, detail='Company slug already registered')

    org_id = str(uuid.uuid4())
    pg.execute(
        'INSERT INTO organisations (organisation_id, name, slug, contact_email, contact_phone, address, country, status) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
        (org_id, req.name, req.slug, req.contact_email, req.contact_phone, req.address, req.country, 'active'),
    )
    return {'organisation_id': org_id, 'name': req.name, 'slug': req.slug, 'status': 'active'}


@app.get('/api/companies')
async def list_companies():
    """Public: list registered companies for user registration dropdown."""
    pg = _get_pg()
    orgs = pg.query("SELECT organisation_id, name, slug FROM organisations WHERE status = 'active' ORDER BY name")
    return [dict(o) for o in orgs]


# ============================================================
# User Registration + Approval
# ============================================================
class RegisterUserRequest(BaseModel):
    email: str
    password: str
    full_name: str
    organisation_id: str


@app.post('/api/auth/register')
async def register_user(req: RegisterUserRequest):
    pg = _get_pg()

    # Verify company exists
    org = pg.query_one('SELECT name FROM organisations WHERE organisation_id = %s', (req.organisation_id,))
    if not org:
        raise HTTPException(status_code=400, detail='Company not found')

    # Check duplicate
    existing = pg.query_one('SELECT user_id FROM users WHERE email = %s', (req.email,))
    if existing:
        raise HTTPException(status_code=400, detail='Email already registered')

    user_id = str(uuid.uuid4())
    pg.execute(
        'INSERT INTO users (user_id, organisation_id, email, hashed_password, full_name, role, status) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s)',
        (user_id, req.organisation_id, req.email, hash_password(req.password), req.full_name, 'engineer', 'pending'),
    )

    # Notify super-admin
    notify_admin_new_user(req.email, req.full_name, org['name'], user_id)

    # Log notification
    pg.execute(
        'INSERT INTO email_notifications (recipient_email, subject, body, notification_type, related_user_id, related_org_id, status) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s)',
        ('mmasooda@gmail.com', f'New user: {req.full_name}', f'User {req.email} from {org["name"]} awaiting approval',
         'new_user_registration', user_id, req.organisation_id, 'sent'),
    )

    return {'user_id': user_id, 'email': req.email, 'status': 'pending',
            'message': 'Registration submitted. You will receive an email once your account is approved by the administrator.'}


@app.post('/api/auth/login')
async def login(form_data: OAuth2PasswordRequestForm = Depends()):
    pg = _get_pg()
    user = pg.query_one('SELECT * FROM users WHERE email = %s', (form_data.username,))
    if not user or not verify_password(form_data.password, user['hashed_password']):
        raise HTTPException(status_code=401, detail='Invalid credentials')

    if user['status'] == 'pending':
        raise HTTPException(status_code=403, detail='Account pending approval. Please wait for admin confirmation.')
    if user['status'] == 'rejected':
        raise HTTPException(status_code=403, detail='Account has been rejected. Contact administrator.')

    token = create_access_token(str(user['user_id']), str(user['organisation_id']), user['role'], user['email'])
    return {'access_token': token, 'token_type': 'bearer', 'role': user['role'], 'status': user['status']}


@app.get('/api/auth/me')
async def get_me(user: dict = Depends(get_current_user)):
    pg = _get_pg()
    u = pg.query_one('SELECT email, full_name, role, status FROM users WHERE user_id = %s', (user['user_id'],))
    org = pg.query_one('SELECT name, slug FROM organisations WHERE organisation_id = %s', (user['org_id'],))
    return {**user, 'full_name': u['full_name'] if u else '', 'user_status': u['status'] if u else '',
            'org_name': org['name'] if org else '', 'org_slug': org['slug'] if org else ''}


# ============================================================
# Super-Admin: User Approval
# ============================================================
@app.get('/api/admin/pending-users')
async def list_pending_users(user: dict = Depends(get_current_user)):
    _require_admin(user)
    pg = _get_pg()
    users = pg.query(
        'SELECT u.user_id, u.email, u.full_name, u.role, u.status, u.created_at, o.name AS org_name '
        'FROM users u JOIN organisations o ON o.organisation_id = u.organisation_id '
        "WHERE u.status = 'pending' ORDER BY u.created_at DESC"
    )
    return [dict(u) for u in users]


@app.get('/api/admin/all-users')
async def list_all_users(user: dict = Depends(get_current_user)):
    _require_admin(user)
    pg = _get_pg()
    users = pg.query(
        'SELECT u.user_id, u.email, u.full_name, u.role, u.status, u.created_at, o.name AS org_name '
        'FROM users u JOIN organisations o ON o.organisation_id = u.organisation_id '
        'ORDER BY u.created_at DESC'
    )
    return [dict(u) for u in users]


class ApproveUserRequest(BaseModel):
    action: str  # 'approve' or 'reject'
    reason: str = ''


@app.put('/api/admin/users/{user_id}/approve')
async def approve_reject_user(user_id: str, req: ApproveUserRequest, user: dict = Depends(get_current_user)):
    _require_admin(user)
    pg = _get_pg()

    target = pg.query_one('SELECT * FROM users WHERE user_id = %s', (user_id,))
    if not target:
        raise HTTPException(status_code=404, detail='User not found')

    if req.action == 'approve':
        pg.execute(
            'UPDATE users SET status = %s, approved_by = %s, approved_at = NOW() WHERE user_id = %s',
            ('approved', user['user_id'], user_id),
        )
        notify_user_approved(target['email'], target['full_name'])
        return {'status': 'approved', 'user_id': user_id}

    elif req.action == 'reject':
        pg.execute(
            'UPDATE users SET status = %s, rejection_reason = %s WHERE user_id = %s',
            ('rejected', req.reason, user_id),
        )
        notify_user_rejected(target['email'], target['full_name'], req.reason)
        return {'status': 'rejected', 'user_id': user_id}

    raise HTTPException(status_code=400, detail='Action must be approve or reject')


@app.get('/api/admin/companies')
async def admin_list_companies(user: dict = Depends(get_current_user)):
    _require_admin(user)
    pg = _get_pg()
    orgs = pg.query(
        'SELECT o.*, (SELECT COUNT(*) FROM users u WHERE u.organisation_id = o.organisation_id) AS user_count, '
        '(SELECT COUNT(*) FROM projects p WHERE p.organisation_id = o.organisation_id) AS project_count '
        'FROM organisations o ORDER BY o.created_at DESC'
    )
    return [dict(o) for o in orgs]


# ============================================================
# User Management (by approved users within their org)
# ============================================================
class InviteUserRequest(BaseModel):
    email: str
    full_name: str
    role: str = 'engineer'


@app.post('/api/users/invite')
async def invite_user(req: InviteUserRequest, user: dict = Depends(get_current_user)):
    _require_approved(user)
    pg = _get_pg()

    # Only admin/super_admin can invite
    u = pg.query_one('SELECT role FROM users WHERE user_id = %s', (user['user_id'],))
    if u['role'] not in ('super_admin', 'admin', 'engineer'):
        raise HTTPException(status_code=403, detail='Cannot invite users')

    existing = pg.query_one('SELECT user_id FROM users WHERE email = %s', (req.email,))
    if existing:
        raise HTTPException(status_code=400, detail='Email already registered')

    # Create user as approved (invited by existing approved user)
    new_id = str(uuid.uuid4())
    temp_password = uuid.uuid4().hex[:12]
    pg.execute(
        'INSERT INTO users (user_id, organisation_id, email, hashed_password, full_name, role, status, approved_by, approved_at) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s,%s, NOW())',
        (new_id, user['org_id'], req.email, hash_password(temp_password), req.full_name, req.role, 'approved', user['user_id']),
    )
    return {'user_id': new_id, 'email': req.email, 'temp_password': temp_password, 'status': 'approved'}


# ============================================================
# Projects (approved users only)
# ============================================================
class CreateProjectRequest(BaseModel):
    name: str
    scope_of_work: str = 'SCOPE_1'
    description: str = ''


@app.post('/api/projects')
async def create_project(req: CreateProjectRequest, user: dict = Depends(get_current_user)):
    _require_approved(user)
    pg = _get_pg()
    project_id = str(uuid.uuid4())
    pg.execute(
        'INSERT INTO projects (project_id, organisation_id, name, scope_of_work, description) VALUES (%s,%s,%s,%s,%s)',
        (project_id, user['org_id'], req.name, req.scope_of_work, req.description),
    )
    return {'project_id': project_id, 'name': req.name, 'scope_of_work': req.scope_of_work}


@app.get('/api/projects')
async def list_projects(user: dict = Depends(get_current_user)):
    _require_approved(user)
    pg = _get_pg()
    projects = pg.query(
        'SELECT project_id, name, scope_of_work, locked_panel_family, locked_protocol, status, created_at '
        'FROM projects WHERE organisation_id = %s ORDER BY created_at DESC', (user['org_id'],),
    )
    return [dict(p) for p in projects]


@app.get('/api/projects/{project_id}')
async def get_project(project_id: str, user: dict = Depends(get_current_user)):
    _require_approved(user)
    pg = _get_pg()
    project = pg.query_one('SELECT * FROM projects WHERE project_id = %s AND organisation_id = %s', (project_id, user['org_id']))
    if not project:
        raise HTTPException(status_code=404, detail='Project not found')
    docs = pg.query_one('SELECT COUNT(*) AS c FROM source_documents WHERE project_id = %s', (project_id,))
    atoms = pg.query_one('SELECT COUNT(*) AS c FROM clause_atoms WHERE project_id = %s', (project_id,))
    boq = pg.query_one('SELECT COUNT(*) AS c FROM boq_items WHERE project_id = %s', (project_id,))
    runs = pg.query(
        'SELECT run_id, scope_of_work, status, total_atoms, comply_count, partial_count, '
        'not_comply_count, by_others_count, insufficient_count, created_at '
        'FROM verdict_runs WHERE project_id = %s ORDER BY created_at DESC', (project_id,),
    )
    return {**dict(project), 'document_count': docs['c'], 'atom_count': atoms['c'],
            'boq_item_count': boq['c'], 'evaluation_runs': [dict(r) for r in runs]}


# ============================================================
# File Upload + Compliance
# ============================================================
@app.post('/api/projects/{project_id}/spec')
async def upload_spec(project_id: str, file: UploadFile = File(...), user: dict = Depends(get_current_user)):
    _require_approved(user)
    pg = _get_pg()
    keys = _get_api_keys()
    with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name
    try:
        from ..backends.spec_ingestion import ingest_consultant_spec
        return ingest_consultant_spec(pg_db=pg, mistral_api_key=keys['mistral'], spec_pdf_path=tmp_path,
                                       project_id=project_id, org_id=user['org_id'])
    finally:
        os.unlink(tmp_path)


@app.post('/api/projects/{project_id}/boq')
async def upload_boq(project_id: str, file: UploadFile = File(...), user: dict = Depends(get_current_user)):
    _require_approved(user)
    pg = _get_pg()
    keys = _get_api_keys()
    with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name
    try:
        from ..backends.boq_import import import_boq_pdf
        return import_boq_pdf(pg_db=pg, mistral_api_key=keys['mistral'], boq_pdf_path=tmp_path,
                               project_id=project_id, org_id=user['org_id'])
    finally:
        os.unlink(tmp_path)


@app.post('/api/projects/{project_id}/evaluate')
async def run_evaluation(project_id: str, user: dict = Depends(get_current_user)):
    """Run compliance evaluation using Grok API for intelligent verdicting."""
    _require_approved(user)
    pg = _get_pg()
    keys = _get_api_keys()
    grok_key = keys.get('grok')
    if not grok_key:
        raise HTTPException(status_code=500, detail='Grok API key not configured')
    from ..backends.grok_compliance import run_grok_compliance
    return run_grok_compliance(pg, project_id, user['org_id'], grok_key)


@app.get('/api/projects/{project_id}/verdicts')
async def get_verdicts(project_id: str, run_id: str = None, user: dict = Depends(get_current_user)):
    _require_approved(user)
    pg = _get_pg()
    if not run_id:
        latest = pg.query_one('SELECT run_id FROM verdict_runs WHERE project_id = %s ORDER BY created_at DESC LIMIT 1', (project_id,))
        if not latest:
            return {'verdicts': [], 'summary': None}
        run_id = str(latest['run_id'])
    verdicts = pg.query(
        'SELECT vr.verdict_id, vr.verdict, vr.statement, vr.confidence, vr.evidence, '
        'vr.scope_decision, vr.review_status, vr.reviewer_verdict, vr.reviewer_note, '
        'sp.paragraph_ref, sp.text AS paragraph_text, '
        'ca.text AS atom_text, ca.axis_a, ca.axis_b, ca.axis_c, ca.axis_d '
        'FROM verdict_records vr JOIN spec_paragraphs sp ON sp.paragraph_id = vr.paragraph_id '
        'LEFT JOIN clause_atoms ca ON ca.atom_id = vr.atom_id '
        'WHERE vr.run_id = %s ORDER BY sp.sort_key, ca.ordinal', (run_id,),
    )
    summary = pg.query_one('SELECT * FROM verdict_runs WHERE run_id = %s', (run_id,))
    return {'run_id': run_id, 'summary': dict(summary) if summary else None, 'verdicts': [dict(v) for v in verdicts]}


class FeedbackRequest(BaseModel):
    reviewer_verdict: str
    reviewer_note: str = ''


@app.put('/api/projects/{project_id}/verdicts/{verdict_id}/feedback')
async def submit_feedback(project_id: str, verdict_id: str, req: FeedbackRequest, user: dict = Depends(get_current_user)):
    _require_approved(user)
    pg = _get_pg()
    pg.execute(
        'UPDATE verdict_records SET reviewer_user_id = %s, reviewer_verdict = %s, reviewer_note = %s, review_status = %s WHERE verdict_id = %s',
        (user['user_id'], req.reviewer_verdict, req.reviewer_note, 'overridden', verdict_id),
    )
    return {'status': 'updated', 'verdict_id': verdict_id}


@app.get('/api/projects/{project_id}/boq')
async def get_boq(project_id: str, user: dict = Depends(get_current_user)):
    _require_approved(user)
    pg = _get_pg()
    return [dict(i) for i in pg.query('SELECT * FROM boq_items WHERE project_id = %s ORDER BY line_no', (project_id,))]


# ============================================================
# Excel Download
# ============================================================
@app.get('/api/projects/{project_id}/download-excel')
async def download_excel(project_id: str, user: dict = Depends(get_current_user)):
    """Download compliance statement as Excel file."""
    _require_approved(user)
    pg = _get_pg()
    from ..backends.grok_compliance import generate_compliance_excel_from_db
    excel_path = generate_compliance_excel_from_db(pg, project_id, user['org_id'])
    if not excel_path:
        raise HTTPException(status_code=404, detail='No compliance results found. Run evaluation first.')
    return FileResponse(
        excel_path,
        media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        filename=f'compliance_statement_{project_id[:8]}.xlsx',
    )


# ============================================================
# Technical Submittal
# ============================================================
class SubmittalRequest(BaseModel):
    standby_hours: float = 24.0
    alarm_minutes: float = 5.0


@app.post('/api/projects/{project_id}/submittal')
async def prepare_submittal(project_id: str, req: SubmittalRequest = SubmittalRequest(),
                            user: dict = Depends(get_current_user)):
    """Prepare technical submittal: battery calc + datasheet package."""
    _require_approved(user)
    pg = _get_pg()
    from ..backends.object_store import ObjectStore
    store = ObjectStore()
    from ..backends.technical_submittal import prepare_technical_submittal
    return prepare_technical_submittal(pg, store, project_id, user['org_id'],
                                        req.standby_hours, req.alarm_minutes)


@app.get('/api/projects/{project_id}/battery')
async def get_battery_calc(project_id: str, user: dict = Depends(get_current_user)):
    """Get latest battery calculation for a project."""
    _require_approved(user)
    pg = _get_pg()
    calc = pg.query_one(
        'SELECT * FROM battery_calculations WHERE project_id = %s ORDER BY created_at DESC LIMIT 1',
        (project_id,),
    )
    if not calc:
        return {'error': 'No battery calculation found. Run submittal first.'}
    result = dict(calc)
    if isinstance(result.get('device_breakdown'), str):
        result['device_breakdown'] = json.loads(result['device_breakdown'])
    return result


@app.get('/api/projects/{project_id}/download-battery-excel')
async def download_battery_excel(project_id: str, user: dict = Depends(get_current_user)):
    """Download battery calculation Excel from MinIO."""
    _require_approved(user)
    from ..backends.object_store import ObjectStore
    store = ObjectStore()
    battery_key = f'submittals/{project_id}/battery_calculation.xlsx'
    try:
        tmp = tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False)
        tmp.close()
        store.get_file('simplex-kb', battery_key, tmp.name)
        return FileResponse(
            tmp.name,
            media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            filename=f'battery_calculation_{project_id[:8]}.xlsx',
        )
    except Exception:
        raise HTTPException(status_code=404, detail='Battery calculation not found. Run Technical Submittal first.')


@app.get('/api/projects/{project_id}/submittal-info')
async def get_submittal_info(project_id: str, user: dict = Depends(get_current_user)):
    """Get latest technical submittal info for download links."""
    _require_approved(user)
    pg = _get_pg()
    submittal = pg.query_one(
        'SELECT submittal_id, title, status, datasheet_keys, metadata '
        'FROM technical_submittals WHERE project_id = %s ORDER BY created_at DESC LIMIT 1',
        (project_id,),
    )
    if not submittal:
        return {'exists': False}
    ds_keys = submittal['datasheet_keys']
    if isinstance(ds_keys, str):
        ds_keys = json.loads(ds_keys)
    meta = submittal['metadata']
    if isinstance(meta, str):
        meta = json.loads(meta)
    return {
        'exists': True,
        'submittal_id': str(submittal['submittal_id']),
        'title': submittal['title'],
        'datasheets': ds_keys,
        'metadata': meta,
    }


MAX_DATASHEET_PAGES = 30  # Skip oversized PDFs (installation manuals, sample submittals)


@app.get('/api/projects/{project_id}/download-submittal')
async def download_submittal_pdf(project_id: str, user: dict = Depends(get_current_user)):
    """Download technical submittal as a single combined PDF.

    Combines: cover page + compliance statement + battery calculation + all datasheets.
    Skips oversized PDFs (>MAX_DATASHEET_PAGES pages) which are likely installation
    manuals or sample submittals rather than individual product datasheets.
    """
    _require_approved(user)
    pg = _get_pg()
    submittal = pg.query_one(
        'SELECT submittal_id, datasheet_keys, metadata FROM technical_submittals '
        'WHERE project_id = %s ORDER BY created_at DESC LIMIT 1',
        (project_id,),
    )
    if not submittal:
        raise HTTPException(status_code=404, detail='No submittal found. Run Technical Submittal first.')

    ds_keys = submittal['datasheet_keys']
    if isinstance(ds_keys, str):
        ds_keys = json.loads(ds_keys)
    meta = submittal['metadata']
    if isinstance(meta, str):
        meta = json.loads(meta)

    project = pg.query_one('SELECT name, locked_panel_family, locked_protocol FROM projects WHERE project_id = %s', (project_id,))

    from ..backends.object_store import ObjectStore
    from pypdf import PdfReader, PdfWriter
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.lib.units import inch, cm
    import io

    store = ObjectStore()
    writer = PdfWriter()
    tmp_files = []  # Track temp files for cleanup

    project_name = project['name'] if project else 'Project'
    panel = (project.get('locked_panel_family') or 'N/A') if project else 'N/A'
    protocol = (project.get('locked_protocol') or 'N/A') if project else 'N/A'

    # --- 1. Cover Page ---
    try:
        cover_buf = io.BytesIO()
        c = rl_canvas.Canvas(cover_buf, pagesize=A4)
        w, h = A4

        # Title block
        c.setFont('Helvetica-Bold', 28)
        c.drawCentredString(w / 2, h - 3 * inch, 'TECHNICAL SUBMITTAL')

        c.setFont('Helvetica', 16)
        c.drawCentredString(w / 2, h - 4 * inch, project_name)

        c.setFont('Helvetica', 12)
        c.drawCentredString(w / 2, h - 4.8 * inch,
                            f'Panel: {panel}  |  Protocol: {protocol}')

        ds_found = sum(1 for d in ds_keys if d.get('minio_key'))
        c.drawCentredString(w / 2, h - 5.4 * inch,
                            f'Datasheets: {ds_found} found  |  Total Parts: {len(ds_keys)}')

        # Table of contents
        c.setFont('Helvetica-Bold', 14)
        c.drawString(2 * cm, h - 7 * inch, 'Contents:')
        c.setFont('Helvetica', 11)
        toc_y = h - 7.6 * inch
        toc_items = ['1. Specification Compliance Statement',
                     '2. Battery Calculation',
                     '3. Product Datasheets']
        for item in toc_items:
            c.drawString(3 * cm, toc_y, item)
            toc_y -= 0.5 * cm

        c.setFont('Helvetica', 9)
        c.drawCentredString(w / 2, 2 * cm, 'Generated by Simplex Compliance Engine')

        c.showPage()
        c.save()
        cover_buf.seek(0)
        cover_reader = PdfReader(cover_buf)
        for page in cover_reader.pages:
            writer.add_page(page)
    except Exception as exc:
        logger.warning('Cover page generation failed: %s', exc)

    # --- 2. Compliance Statement (Excel → PDF via reportlab) ---
    try:
        from ..backends.grok_compliance import generate_compliance_excel_from_db
        compliance_path = generate_compliance_excel_from_db(pg, project_id, user['org_id'])
        if compliance_path:
            # Create a PDF page noting that compliance Excel is a separate download
            comp_buf = io.BytesIO()
            c = rl_canvas.Canvas(comp_buf, pagesize=A4)
            w, h = A4
            c.setFont('Helvetica-Bold', 18)
            c.drawCentredString(w / 2, h - 2 * inch, 'SPECIFICATION COMPLIANCE STATEMENT')
            c.setFont('Helvetica', 12)
            c.drawCentredString(w / 2, h - 3 * inch, project_name)
            c.drawCentredString(w / 2, h - 3.5 * inch,
                                f'Panel: {panel}  |  Protocol: {protocol}')
            c.setFont('Helvetica', 11)
            c.drawCentredString(w / 2, h - 4.5 * inch,
                                'The full compliance matrix is available as a separate Excel download.')
            c.drawCentredString(w / 2, h - 5 * inch,
                                'Use the "Download Compliance Excel" button on the project page.')
            c.showPage()
            c.save()
            comp_buf.seek(0)
            comp_reader = PdfReader(comp_buf)
            for page in comp_reader.pages:
                writer.add_page(page)
            Path(compliance_path).unlink(missing_ok=True)
    except Exception as exc:
        logger.warning('Compliance section failed: %s', exc)

    # --- 3. Battery Calculation (Excel → PDF placeholder) ---
    try:
        bat_buf = io.BytesIO()
        c = rl_canvas.Canvas(bat_buf, pagesize=A4)
        w, h = A4
        c.setFont('Helvetica-Bold', 18)
        c.drawCentredString(w / 2, h - 2 * inch, 'BATTERY CALCULATION')
        c.setFont('Helvetica', 12)
        c.drawCentredString(w / 2, h - 3 * inch, project_name)
        c.setFont('Helvetica', 11)
        c.drawCentredString(w / 2, h - 4 * inch,
                            'The full battery calculation is available as a separate Excel download.')
        c.drawCentredString(w / 2, h - 4.5 * inch,
                            'Use the "Download Battery Calculation" button on the project page.')
        c.showPage()
        c.save()
        bat_buf.seek(0)
        bat_reader = PdfReader(bat_buf)
        for page in bat_reader.pages:
            writer.add_page(page)
    except Exception as exc:
        logger.warning('Battery section failed: %s', exc)

    # --- 4. Datasheets (individual product PDFs combined) ---
    ds_count = 0
    for ds in ds_keys:
        if not ds.get('minio_key'):
            continue
        bucket = ds.get('bucket', 'simplex-source-docs')
        try:
            tmp_pdf = tempfile.NamedTemporaryFile(suffix='.pdf', delete=False)
            tmp_pdf.close()
            tmp_files.append(tmp_pdf.name)
            store.get_file(bucket, ds['minio_key'], tmp_pdf.name)

            reader = PdfReader(tmp_pdf.name)
            num_pages = len(reader.pages)

            # Skip oversized PDFs (installation manuals, sample submittals)
            if num_pages > MAX_DATASHEET_PAGES:
                logger.info('Skipping oversized PDF: %s (%d pages) for part %s',
                            ds['title'], num_pages, ds['part_number'])
                continue

            # Add a separator page before each datasheet
            sep_buf = io.BytesIO()
            c = rl_canvas.Canvas(sep_buf, pagesize=A4)
            w, h = A4
            c.setFont('Helvetica-Bold', 16)
            c.drawCentredString(w / 2, h - 3 * inch,
                                f'DATASHEET: {ds["part_number"]}')
            c.setFont('Helvetica', 12)
            c.drawCentredString(w / 2, h - 3.6 * inch,
                                ds.get('description', '')[:80])
            c.setFont('Helvetica', 10)
            c.drawCentredString(w / 2, h - 4.2 * inch,
                                f'Source: {ds["title"]}  ({num_pages} pages)')
            c.showPage()
            c.save()
            sep_buf.seek(0)
            sep_reader = PdfReader(sep_buf)
            writer.add_page(sep_reader.pages[0])

            # Add all pages from the datasheet
            for page in reader.pages:
                writer.add_page(page)
            ds_count += 1

        except Exception as exc:
            logger.warning('Failed to include datasheet %s for %s: %s',
                           ds.get('minio_key'), ds['part_number'], exc)

    if ds_count == 0 and len(writer.pages) <= 1:
        for f in tmp_files:
            Path(f).unlink(missing_ok=True)
        raise HTTPException(status_code=404, detail='No datasheets found to bundle.')

    # Write combined PDF
    tmp_out = tempfile.NamedTemporaryFile(suffix='.pdf', delete=False)
    tmp_out.close()
    with open(tmp_out.name, 'wb') as f:
        writer.write(f)

    # Cleanup temp files
    for f in tmp_files:
        Path(f).unlink(missing_ok=True)

    safe_name = project_name.replace(' ', '_')[:30]
    return FileResponse(
        tmp_out.name,
        media_type='application/pdf',
        filename=f'Technical_Submittal_{safe_name}.pdf',
    )


@app.post('/api/admin/extract-electrical')
async def extract_electrical(user: dict = Depends(get_current_user)):
    """Admin: Extract electrical data from KB datasheets."""
    _require_admin(user)
    pg = _get_pg()
    keys = _get_api_keys()
    from ..backends.electrical_extractor import extract_electrical_from_kb
    return extract_electrical_from_kb(pg, user['org_id'], grok_key=keys.get('grok'))

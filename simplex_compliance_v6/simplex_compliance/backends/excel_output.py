"""Excel output v2: Hierarchical spec compliance statement.

Format: industry-standard with section hierarchy preserved.
- Section headings as merged header rows
- Each paragraph in its own row (no merging/truncation)
- Sub-items as indented rows under parent
- Full text preserved (no truncation)
"""
from __future__ import annotations

import logging
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side

logger = logging.getLogger(__name__)

FILLS = {
    'COMPLY': PatternFill(start_color='D1FAE5', end_color='D1FAE5', fill_type='solid'),
    'PARTIAL_CONDITIONAL': PatternFill(start_color='DBEAFE', end_color='DBEAFE', fill_type='solid'),
    'NOT_COMPLY': PatternFill(start_color='FEE2E2', end_color='FEE2E2', fill_type='solid'),
    'BY_OTHERS_OUT_OF_SCOPE': PatternFill(start_color='F3F4F6', end_color='F3F4F6', fill_type='solid'),
    'INSUFFICIENT_EVIDENCE': PatternFill(start_color='FEF3C7', end_color='FEF3C7', fill_type='solid'),
    'NOT_APPLICABLE': PatternFill(start_color='F9FAFB', end_color='F9FAFB', fill_type='solid'),
}

VERDICT_LABELS = {
    'COMPLY': 'COMPLY',
    'PARTIAL_CONDITIONAL': 'PARTIAL / CONDITIONAL',
    'NOT_COMPLY': 'NOT COMPLY',
    'BY_OTHERS_OUT_OF_SCOPE': 'BY OTHERS / NOT IN SCOPE',
    'INSUFFICIENT_EVIDENCE': 'INSUFFICIENT EVIDENCE',
    'NOT_APPLICABLE': 'NOT APPLICABLE',
}


def generate_compliance_excel(
    paragraph_verdicts: list[dict],
    output_path: str | Path,
    project_name: str = '',
    scope_of_work: str = '',
    panel_family: str = '',
    protocol: str = '',
    sections: list[dict] | None = None,
) -> Path:
    output_path = Path(output_path)
    wb = Workbook()
    ws = wb.active
    ws.title = 'Compliance Statement'

    thin = Border(left=Side(style='thin'), right=Side(style='thin'),
                  top=Side(style='thin'), bottom=Side(style='thin'))
    wrap = Alignment(wrap_text=True, vertical='top')
    header_font = Font(bold=True, size=11, color='FFFFFF')
    header_fill = PatternFill(start_color='1A365D', end_color='1A365D', fill_type='solid')
    section_fill = PatternFill(start_color='E2E8F0', end_color='E2E8F0', fill_type='solid')
    section_font = Font(bold=True, size=10, color='1A365D')

    # Title
    ws.merge_cells('A1:F1')
    ws['A1'] = f'SPEC COMPLIANCE STATEMENT — {project_name}'
    ws['A1'].font = Font(bold=True, size=14, color='1A365D')
    ws['A2'] = f'Scope: {scope_of_work} | Panel: {panel_family or "—"} | Protocol: {protocol or "—"}'
    ws['A2'].font = Font(size=10, italic=True)

    # Summary
    comply = sum(1 for v in paragraph_verdicts if v['overall_verdict'] == 'COMPLY')
    partial = sum(1 for v in paragraph_verdicts if v['overall_verdict'] == 'PARTIAL_CONDITIONAL')
    by_others = sum(1 for v in paragraph_verdicts if v['overall_verdict'] == 'BY_OTHERS_OUT_OF_SCOPE')
    insuff = sum(1 for v in paragraph_verdicts if v['overall_verdict'] == 'INSUFFICIENT_EVIDENCE')
    not_comply = sum(1 for v in paragraph_verdicts if v['overall_verdict'] == 'NOT_COMPLY')
    ws['A4'] = f'Total: {len(paragraph_verdicts)} | Comply: {comply} | Partial: {partial} | By Others: {by_others} | Insufficient: {insuff} | Not Comply: {not_comply}'
    ws['A4'].font = Font(size=10, bold=True)

    # Headers
    headers = ['Ref', 'Specification Requirement', 'Verdict', 'Compliance Statement', 'Confidence', 'Review']
    row = 6
    for col, h in enumerate(headers, 1):
        cell = ws.cell(row=row, column=col, value=h)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center', vertical='center')
        cell.border = thin

    ws.column_dimensions['A'].width = 8
    ws.column_dimensions['B'].width = 70
    ws.column_dimensions['C'].width = 20
    ws.column_dimensions['D'].width = 60
    ws.column_dimensions['E'].width = 10
    ws.column_dimensions['F'].width = 12

    # Build section lookup for hierarchy
    section_titles = {}
    if sections:
        for sec in sections:
            section_titles[sec.get('key') or sec.get('section_id')] = sec.get('title', '')

    # Data rows
    row = 7
    last_section = None

    for pv in paragraph_verdicts:
        # Insert section header row if section changed
        sec_key = pv.get('section_key')
        if sec_key and sec_key != last_section and sec_key in section_titles:
            last_section = sec_key
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
            cell = ws.cell(row=row, column=1, value=section_titles[sec_key])
            cell.font = section_font
            cell.fill = section_fill
            cell.alignment = Alignment(vertical='center')
            cell.border = thin
            ws.row_dimensions[row].height = 22
            row += 1

        verdict = pv['overall_verdict']
        fill = FILLS.get(verdict, PatternFill())
        label = VERDICT_LABELS.get(verdict, verdict)

        # Ref with indentation based on depth
        ref = pv.get('paragraph_ref') or '—'
        depth = pv.get('depth', 0)
        indent = '    ' * depth

        ws.cell(row=row, column=1, value=ref).border = thin
        ws.cell(row=row, column=1).alignment = Alignment(vertical='top')

        # Full text — NO truncation
        text_cell = ws.cell(row=row, column=2, value=indent + pv['paragraph_text'])
        text_cell.alignment = wrap
        text_cell.border = thin

        verdict_cell = ws.cell(row=row, column=3, value=label)
        verdict_cell.fill = fill
        verdict_cell.font = Font(bold=True, size=9)
        verdict_cell.alignment = Alignment(horizontal='center', vertical='top', wrap_text=True)
        verdict_cell.border = thin

        statement_cell = ws.cell(row=row, column=4, value=pv['statement'])
        statement_cell.alignment = wrap
        statement_cell.border = thin
        statement_cell.fill = fill

        ws.cell(row=row, column=5, value=f'{pv["confidence"]:.0%}').border = thin
        ws.cell(row=row, column=5).alignment = Alignment(horizontal='center', vertical='top')

        review_cell = ws.cell(row=row, column=6, value='REVIEW' if pv['needs_review'] else 'OK')
        review_cell.border = thin
        if pv['needs_review']:
            review_cell.font = Font(bold=True, color='92400E')
            review_cell.fill = PatternFill(start_color='FEF3C7', end_color='FEF3C7', fill_type='solid')

        # Row height based on text
        lines = max(3, len(pv['paragraph_text']) // 90 + 1)
        ws.row_dimensions[row].height = min(300, lines * 15)
        row += 1

    ws.freeze_panes = 'A7'
    ws.auto_filter.ref = f'A6:F{row - 1}'

    wb.save(output_path)
    logger.info('Excel saved: %s (%d rows)', output_path, len(paragraph_verdicts))
    return output_path

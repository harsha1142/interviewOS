"""
PDF transcript generator — creates a formatted interview report PDF for HR download.
Uses reportlab (pure Python, no system dependencies).
"""

import os
from datetime import datetime, timezone
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    HRFlowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

TMP_BASE = Path("/tmp/interviewos")

# ── Colour palette ─────────────────────────────────────────────────────────────
_BRAND_BLUE   = colors.HexColor("#4F7EF7")
_DARK         = colors.HexColor("#0F172A")
_MUTED        = colors.HexColor("#64748B")
_SUCCESS      = colors.HexColor("#16A34A")
_WARN         = colors.HexColor("#CA8A04")
_DANGER       = colors.HexColor("#DC2626")
_LIGHT_BG     = colors.HexColor("#F8FAFC")
_BORDER       = colors.HexColor("#E2E8F0")

# ── Recommendation colours ─────────────────────────────────────────────────────
_REC_COLORS = {
    "Proceed": _SUCCESS,
    "Review":  _WARN,
    "Reject":  _DANGER,
}


def generate_transcript_pdf(session_id: str, report: dict) -> Path:
    """
    Generate a formatted PDF transcript from the completed report dict.
    Saves to /tmp/interviewos/{session_id}/transcript.pdf
    Returns the path.
    """
    out_dir = TMP_BASE / session_id
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = out_dir / "transcript.pdf"

    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=A4,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=2 * cm,
        bottomMargin=2 * cm,
        title=f"Interview Report — {report.get('candidate_name', '')}",
        author="InterviewOS",
    )

    styles = _build_styles()
    story  = []

    # ── Header ────────────────────────────────────────────────────────────────
    story += _build_header(report, styles)

    # ── Scores ────────────────────────────────────────────────────────────────
    story += _build_scores(report, styles)

    # ── Transcript ────────────────────────────────────────────────────────────
    story += _build_transcript(report, styles)

    # ── Proctoring ────────────────────────────────────────────────────────────
    story += _build_proctoring(report, styles)

    # ── AI Summary ────────────────────────────────────────────────────────────
    story += _build_summary(report, styles)

    doc.build(story)
    return pdf_path


# ── Style definitions ──────────────────────────────────────────────────────────

def _build_styles() -> dict:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle(
            "title", fontSize=22, textColor=_DARK,
            fontName="Helvetica-Bold", spaceAfter=4,
        ),
        "subtitle": ParagraphStyle(
            "subtitle", fontSize=11, textColor=_MUTED,
            fontName="Helvetica", spaceAfter=2,
        ),
        "section": ParagraphStyle(
            "section", fontSize=13, textColor=_BRAND_BLUE,
            fontName="Helvetica-Bold", spaceBefore=16, spaceAfter=8,
        ),
        "body": ParagraphStyle(
            "body", fontSize=10, textColor=_DARK,
            fontName="Helvetica", spaceAfter=4, leading=15,
        ),
        "alex": ParagraphStyle(
            "alex", fontSize=10, textColor=_BRAND_BLUE,
            fontName="Helvetica-Bold", spaceAfter=2,
        ),
        "candidate": ParagraphStyle(
            "candidate", fontSize=10, textColor=_DARK,
            fontName="Helvetica", spaceAfter=8, leading=15, leftIndent=12,
        ),
        "muted": ParagraphStyle(
            "muted", fontSize=9, textColor=_MUTED,
            fontName="Helvetica", spaceAfter=2,
        ),
        "rec": ParagraphStyle(
            "rec", fontSize=14, fontName="Helvetica-Bold", spaceAfter=0,
        ),
    }


# ── Section builders ───────────────────────────────────────────────────────────

def _build_header(report: dict, styles: dict) -> list:
    story = []

    story.append(Paragraph("InterviewOS", styles["title"]))
    story.append(Paragraph("AI-Powered Interview Report", styles["subtitle"]))
    story.append(HRFlowable(width="100%", thickness=2, color=_BRAND_BLUE, spaceAfter=12))

    # Candidate info table
    duration = report.get("duration_seconds")
    duration_str = _fmt_duration(duration) if duration else "—"

    rec   = report.get("scores", {}).get("overall_recommendation", "—")
    rec_color = _REC_COLORS.get(rec, _MUTED)

    info_data = [
        ["Candidate",    report.get("candidate_name", "—"),
         "Role",         report.get("job_title", "—")],
        ["Date",         report.get("interview_date", "—"),
         "Duration",     duration_str],
        ["Questions",    str(report.get("questions_completed", "—")),
         "Status",       report.get("status", "—").capitalize()],
    ]

    info_table = Table(info_data, colWidths=[3.5*cm, 6*cm, 3*cm, 5*cm])
    info_table.setStyle(TableStyle([
        ("FONTNAME",    (0, 0), (-1, -1), "Helvetica"),
        ("FONTNAME",    (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME",    (2, 0), (2, -1), "Helvetica-Bold"),
        ("FONTSIZE",    (0, 0), (-1, -1), 10),
        ("TEXTCOLOR",   (0, 0), (0, -1), _MUTED),
        ("TEXTCOLOR",   (2, 0), (2, -1), _MUTED),
        ("TEXTCOLOR",   (1, 0), (1, -1), _DARK),
        ("TEXTCOLOR",   (3, 0), (3, -1), _DARK),
        ("ROWBACKGROUNDS", (0, 0), (-1, -1), [_LIGHT_BG, colors.white]),
        ("TOPPADDING",  (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(info_table)

    # Recommendation badge
    story.append(Spacer(1, 12))
    rec_label = f"Overall Recommendation: {rec}"
    rec_para = Paragraph(f'<font color="#{_hex(rec_color)}">{rec_label}</font>', styles["rec"])
    story.append(rec_para)
    story.append(Spacer(1, 4))

    reason = report.get("scores", {}).get("recommendation_reason", "")
    if reason:
        story.append(Paragraph(reason, styles["muted"]))

    return story


def _build_scores(report: dict, styles: dict) -> list:
    story = []
    scores = report.get("scores", {})
    if not scores:
        return story

    story.append(Paragraph("Scores", styles["section"]))

    data = [
        ["Metric", "Score", "Metric", "Score"],
        ["Fluency",       f"{scores.get('fluency_score', '—')}/100",
         "Confidence",    f"{scores.get('confidence_score', '—')}/100 ({scores.get('confidence_label', '—')})"],
        ["Coherence",     f"{scores.get('coherence_score', '—')}/100",
         "Answer Depth",  scores.get("answer_depth", "—")],
        ["Stress Level",  scores.get("stress_level", "—"),
         "Engagement",    scores.get("engagement_level", "—")],
    ]

    t = Table(data, colWidths=[4*cm, 5*cm, 4*cm, 5*cm])
    t.setStyle(TableStyle([
        ("BACKGROUND",  (0, 0), (-1, 0), _BRAND_BLUE),
        ("TEXTCOLOR",   (0, 0), (-1, 0), colors.white),
        ("FONTNAME",    (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME",    (0, 1), (-1, -1), "Helvetica"),
        ("FONTNAME",    (0, 1), (0, -1), "Helvetica-Bold"),
        ("FONTNAME",    (2, 1), (2, -1), "Helvetica-Bold"),
        ("FONTSIZE",    (0, 0), (-1, -1), 10),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [_LIGHT_BG, colors.white]),
        ("GRID",        (0, 0), (-1, -1), 0.5, _BORDER),
        ("TOPPADDING",  (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("ALIGN",       (0, 0), (-1, 0), "CENTER"),
    ]))
    story.append(t)
    return story


def _build_transcript(report: dict, styles: dict) -> list:
    story = []
    transcript = report.get("transcript", [])
    if not transcript:
        return story

    story.append(Paragraph("Interview Transcript", styles["section"]))

    for entry in transcript:
        speaker   = entry.get("speaker", "")
        text      = entry.get("text", "").strip()
        timestamp = entry.get("timestamp", "")
        if not text:
            continue

        if speaker == "ai":
            label = f"[{timestamp}]  Alex (Interviewer)"
            story.append(Paragraph(label, styles["alex"]))
            story.append(Paragraph(text, styles["body"]))
        else:
            label = f"[{timestamp}]  Candidate"
            story.append(Paragraph(label, styles["muted"]))
            story.append(Paragraph(text, styles["candidate"]))

    return story


def _build_proctoring(report: dict, styles: dict) -> list:
    story = []
    proctoring = report.get("proctoring", {})
    if not proctoring:
        return story

    story.append(Paragraph("Proctoring Summary", styles["section"]))

    data = [
        ["Tab Switches", str(proctoring.get("tab_switches", 0)),
         "Face Violations", str(proctoring.get("face_violations", 0))],
        ["Total Warnings", str(proctoring.get("warnings_issued", 0)),
         "Terminated", "Yes" if report.get("termination", {}).get("terminated") else "No"],
    ]

    t = Table(data, colWidths=[4.5*cm, 3.5*cm, 4.5*cm, 3.5*cm])
    t.setStyle(TableStyle([
        ("FONTNAME",    (0, 0), (-1, -1), "Helvetica"),
        ("FONTNAME",    (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME",    (2, 0), (2, -1), "Helvetica-Bold"),
        ("FONTSIZE",    (0, 0), (-1, -1), 10),
        ("ROWBACKGROUNDS", (0, 0), (-1, -1), [_LIGHT_BG, colors.white]),
        ("GRID",        (0, 0), (-1, -1), 0.5, _BORDER),
        ("TOPPADDING",  (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(t)

    # Violation log
    violations = proctoring.get("violation_log", [])
    if violations:
        story.append(Spacer(1, 8))
        story.append(Paragraph("Violation Log:", styles["muted"]))
        for v in violations:
            story.append(Paragraph(
                f"  Warning {v.get('warning_number', '')}: "
                f"{v.get('type', '')} at {v.get('timestamp', '')}",
                styles["muted"],
            ))

    return story


def _build_summary(report: dict, styles: dict) -> list:
    story = []
    scores  = report.get("scores", {})
    summary = scores.get("summary", "")
    if not summary:
        return story

    story.append(Paragraph("AI Assessment Summary", styles["section"]))
    story.append(Paragraph(summary, styles["body"]))

    # Struggle log
    struggle_log = scores.get("struggle_log", [])
    if struggle_log:
        story.append(Spacer(1, 6))
        story.append(Paragraph("Areas of difficulty:", styles["muted"]))
        for s in struggle_log:
            story.append(Paragraph(
                f"  Question {s.get('question_number', '')}: "
                f"reached tier {s.get('tier_reached', '')} of follow-up",
                styles["muted"],
            ))

    story.append(Spacer(1, 20))
    story.append(HRFlowable(width="100%", thickness=1, color=_BORDER))
    story.append(Spacer(1, 6))
    story.append(Paragraph(
        f"Generated by InterviewOS on {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        styles["muted"],
    ))

    return story


# ── Helpers ────────────────────────────────────────────────────────────────────

def _fmt_duration(seconds: int) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h {m:02d}m {s:02d}s"
    return f"{m}m {s:02d}s"


def _hex(color: colors.HexColor) -> str:
    """Extract hex string from a reportlab HexColor."""
    hex_val = color.hexval()
    return hex_val.lstrip("#").lstrip("0x")

"""Deterministic local DOCX rendering of an existing verified tailored resume."""
from __future__ import annotations

import io
import os
import re
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED


def _employer_resume(markdown: str, verified_summary: str, verified_qualifications: list[str] | None = None) -> str:
    """Keep confirmed resume content while omitting internal tailoring guidance."""
    output: list[str] = []
    skip = False
    for line in markdown.splitlines():
        if line.startswith("## "):
            skip = line in {"## Summary", "## Suggested Emphasis"}
            if line == "## Summary" and verified_summary.strip():
                output.extend([line, "", verified_summary.strip(), ""])
            if not skip:
                output.append(line)
            continue
        if not skip:
            output.append(line)
    if verified_qualifications:
        output.extend(["", "## Additional Qualifications", "", *[f"- {item.removesuffix('; names not specified in source')}" for item in verified_qualifications]])
    return "\n".join(output).strip() + "\n"


def render_docx(text: str) -> bytes:
    """Encode plain paragraphs without macros, links, remote assets, or inferred text."""
    paragraphs = []
    for line in text.splitlines():
        if not line.strip():
            continue
        heading = line.startswith("#")
        line = line.lstrip("# ") if heading else line
        date_line = re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?\s*[–-]\s*(?:\d{4}(?:-\d{2}(?:-\d{2})?)?|present)", line.strip(), re.I)
        keep_next = '<w:keepNext/>' if heading or date_line else ''
        spacing = '<w:spacing w:before="120" w:after="80"/>' if heading else '<w:spacing w:after="80"/>'
        props = f'<w:pPr>{keep_next}{spacing}</w:pPr>'
        run_props = '<w:rPr><w:b/></w:rPr>' if heading else ''
        paragraphs.append(f'<w:p>{props}<w:r>{run_props}<w:t xml:space="preserve">{escape(line)}</w:t></w:r></w:p>')
    document = '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + ''.join(paragraphs) + '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1080" w:right="1080" w:bottom="1080" w:left="1080"/></w:sectPr></w:body></w:document>'
    entries = {
        '[Content_Types].xml': '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        '_rels/.rels': '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        'word/document.xml': document,
    }
    output = io.BytesIO()
    with ZipFile(output, 'w') as archive:
        for name, value in entries.items():
            entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            archive.writestr(entry, value.encode('utf-8'))
    return output.getvalue()


def prepare_resume_document(job_id: int) -> Path:
    """Create a DOCX from a ready package and verified identity facts.

    Existing user documents are preserved and returned unchanged. New output is
    created exclusively at ``resume.docx`` so concurrent clients cannot overwrite it.
    """
    # Step 1: Require current review readiness and an existing package before reading facts.
    import jobpipe.core.persistence as db
    import jobpipe.applicant.profile as applicant_profile
    from jobpipe.applicant.models import SECTIONS
    from jobpipe.preparation.package import existing_package
    from jobpipe.preparation.readiness import get_application_readiness
    job = dict(db.get_job(job_id))
    readiness = get_application_readiness(job_id)
    if readiness['submission_readiness'] != 'ready_for_human_review':
        raise ValueError('Verified, current application materials are required before resume rendering')
    paths = existing_package(job)
    if paths is None:
        raise ValueError('Application package is missing')
    # Step 2: Render only verified profile values and retain the profile revision for freshness.
    profile = applicant_profile.get_applicant_profile(list(SECTIONS))
    values = applicant_profile.verified_values(profile)
    identity = [str(values[k]['value']) for k in ('identity.name', 'contact.email') if k in values]
    if len(identity) != 2:
        raise ValueError('Verified name and email are required for the resume document')
    summary = str(values.get('identity.summary', {}).get('value') or '')
    qualifications = values.get('qualifications.credentials', {}).get('value') or []
    text = '\n'.join(identity) + '\n\n' + _employer_resume(paths.resume_tailored_md.read_text(encoding='utf-8'), summary, qualifications)
    content = render_docx(text)
    # Step 3: Preserve valid user artifacts; create the generated file with exclusive linking.
    destination = paths.directory / 'resume.docx'
    # Preserve user-supplied artifacts; the executor validates their bytes and binds them to review.
    for name in ('resume.pdf', 'resume.doc', 'resume.docx'):
        candidate = paths.directory / name
        if candidate.is_symlink():
            raise ValueError('Resume artifact must not be a symlink')
        if candidate.exists():
            from jobpipe.application.execution import _valid_document
            if not candidate.is_file() or not _valid_document(candidate):
                raise ValueError('Existing resume artifact is invalid; inspect it locally')
            return candidate
    if applicant_profile.state()['revision'] != profile['revision']:
        raise ValueError('Applicant facts changed during resume rendering')
    # Exclusive creation never overwrites a competing client or user document.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=paths.directory, prefix='.resume-', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination

"""PDF resume -> LaTeX -> the normal JobPilot flow."""
import asyncio
from pathlib import Path

import pymupdf
import pytest

from app import pdf_import, pipeline, storage
from app.config import settings
from app.latex.compile import check_safe, compile_pdf
from app.latex.extract import extract_blocks
from app.llm.mock import mock_pdf_to_resume
from app.llm.router import ModelRouter
from app.schemas import ImportedResume

FIX = Path(__file__).parent / "fixtures"


class FakeRedis:
    def __init__(self):
        self.d = {}

    async def get(self, k):
        return self.d.get(k)

    async def set(self, k, v, ex=None):
        self.d[k] = v.encode() if isinstance(v, str) else v


@pytest.fixture(scope="module")
def jake_pdf() -> bytes:
    res = compile_pdf((FIX / "jake_resume.tex").read_text())
    assert res.ok
    return res.pdf


def word_style_pdf() -> bytes:
    """A resume laid out like a Word/Canva export: Helvetica, big name, bold headings, • bullets."""
    doc = pymupdf.open()
    page = doc.new_page()
    y = 60
    def put(text, size=10, bold=False):
        nonlocal y
        page.insert_text((50, y), text, fontsize=size, fontname="hebo" if bold else "helv")
        y += size + 6
    put("Ananya Iyer", 22, True)
    put("ananya@example.com | linkedin.com/in/ananya-iyer | Pune")
    put("PROFESSIONAL SUMMARY", 13, True)
    put("Data analyst with 2 years of experience in SQL dashboards and A/B testing.")
    put("EXPERIENCE", 13, True)
    put("Zeta Retail | Data Analyst", 10, True)
    put("Jul 2023 - Present")
    put("• Built 14 Power BI dashboards used by 40 store managers")
    put("• Cut weekly reporting time by 60% with automated SQL pipelines & Python")
    put("SKILLS", 13, True)
    put("Tools: SQL, Python, Power BI, Excel")
    put("CERTIFICATIONS", 13, True)
    put("Google Data Analytics Certificate (2023)")
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(50, 70, 300, 82),
                      "uri": "https://www.linkedin.com/in/ananya-iyer"})
    return doc.tobytes()


def test_read_pdf_marks_layout(jake_pdf):
    d = pdf_import.read_pdf(jake_pdf)
    assert d["marked"].startswith("# Gogulakrishnan G") and "## Projects" in d["marked"]
    assert "https://github.com/gogul098" in d["links"] and d["pages"] == 1


def test_roundtrip_jake_pdf_back_to_latex(jake_pdf):
    d = pdf_import.read_pdf(jake_pdf)
    resume = ImportedResume(**mock_pdf_to_resume(d["marked"], d["links"]))
    tex = pdf_import.render_jake(resume)
    check_safe(tex)
    res = compile_pdf(tex)
    assert res.ok, res.log
    blocks = extract_blocks(tex)
    orig = extract_blocks((FIX / "jake_resume.tex").read_text())
    assert [b.kind for b in blocks] == [b.kind for b in orig]               # summary + same bullets
    assert blocks[1].context.startswith("PlanForge") and "PyTorch" in blocks[1].context
    assert "0.747 mean IoU" in blocks[1].text                                 # wrapped bullet rejoined
    f = pdf_import.fidelity(resume, d["text"])
    assert f["coverage"] >= 95 and f["new_numbers"] == []
    assert r"\href{https://github.com/gogul098}" in tex


def test_word_style_pdf():
    d = pdf_import.read_pdf(word_style_pdf())
    assert "## PROFESSIONAL SUMMARY" in d["marked"] and d["marked"].startswith("# Ananya Iyer")
    resume = ImportedResume(**mock_pdf_to_resume(d["marked"], d["links"]))
    assert [s.kind for s in resume.sections] == ["summary", "entries", "skills", "list"]
    tex = pdf_import.render_jake(resume)
    res = compile_pdf(tex)
    assert res.ok, res.log
    assert r"60\% with automated SQL pipelines \& Python" in tex                # escaped, not broken
    assert r"\href{https://www.linkedin.com/in/ananya-iyer}" in tex
    assert r"\resumeSubheading{Zeta Retail}{Jul 2023 - Present}{Data Analyst}{}" in tex
    assert len([b for b in extract_blocks(tex) if b.kind == "bullet"]) == 3  # 2 jobs bullets + certification


def test_bullet_glyphs_normalised():
    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(6):
        page.insert_text((50, 60 + 14 * i), "Filler text so the page counts as a text PDF, line " + str(i), fontsize=10)
    for i, g in enumerate(["- Item one", "* Item two", "\u2013 Item three"]):
        page.insert_text((50, 160 + 15 * i), g, fontsize=10)
    marked = pdf_import.read_pdf(doc.tobytes())["marked"]
    assert all(f"\u2022 Item {n}" in marked for n in ("one", "two", "three"))


def test_render_escapes_everything():
    nasty = ImportedResume(name="A & B_C", contact=[{"text": "x@y.io", "url": "javascript:alert(1)"}],
                           sections=[{"title": "Summary", "kind": "summary",
                                      "text": r"100% \input{/etc/passwd} $5 #1 ~ ^ {} \write18"}])
    tex = pdf_import.render_jake(nasty)
    check_safe(tex)                                         # no live \input / \write18 survives
    assert "javascript:" not in tex and r"\href{mailto:x@y.io}" in tex
    assert compile_pdf(tex).ok


def test_fidelity_flags_made_up_numbers():
    r = ImportedResume(sections=[{"title": "Experience", "kind": "entries",
                                  "entries": [{"title": "Zeta", "bullets": ["Grew revenue by 45%"]}]}])
    f = pdf_import.fidelity(r, "Zeta\nGrew revenue a lot\nAlso led the analytics guild")
    assert f["new_numbers"] == ["45"] and f["coverage"] < 80 and "analytics" in f["missing"]


def test_scanned_or_bad_pdf():
    doc = pymupdf.open()
    doc.new_page().draw_rect(pymupdf.Rect(50, 50, 300, 300), fill=(0, 0, 0))
    with pytest.raises(pdf_import.ScannedPDF):
        pdf_import.read_pdf(doc.tobytes())
    with pytest.raises(ValueError):
        pdf_import.read_pdf(b"%PDF-1.4 garbage")


def _router():
    return ModelRouter(FakeRedis(), None)


async def _noop(stage, msg):
    pass


def test_analyze_from_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "ROOT", tmp_path)
    monkeypatch.setattr(settings, "llm_mock", True)
    storage.write("me", "p1", "source.pdf", word_style_pdf())
    asyncio.run(pipeline.analyze(_router(), "me", "p1", "Data Analyst\nMust have: SQL, Python, Docker.", _noop))
    a = storage.read_json("me", "p1", "analysis.json")
    assert a["imported"]["coverage"] >= 95 and a["imported"]["sections"][0] == "PROFESSIONAL SUMMARY"
    assert "Docker" in a["missing_skills"] and a["score_before"]["total"] > 0
    assert storage.read("me", "p1", "original.tex").startswith(b"%----")


def test_recommend_reads_pdf_text_without_converting(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "ROOT", tmp_path)
    monkeypatch.setattr(settings, "llm_mock", True)
    monkeypatch.setattr(settings, "jobs_mock", True)
    storage.write("me", "p2", "source.pdf", word_style_pdf())
    asyncio.run(pipeline.recommend(_router(), "me", "p2", "", False, _noop, None))
    rec = storage.read_json("me", "p2", "recommend.json")
    assert rec["jobs"] and storage.read("me", "p2", "original.tex") is None


def test_pdf_job_is_visible_to_the_api_before_conversion(tmp_path, monkeypatch):
    from app import main
    monkeypatch.setattr(storage, "ROOT", tmp_path)
    storage.write("me", "p3", "source.pdf", word_style_pdf())
    main._check_job("me", "p3")          # progress events must work while the PDF is being converted

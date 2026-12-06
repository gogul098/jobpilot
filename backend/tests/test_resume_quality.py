"""Real rewrites (no keyword stuffing), skills added to the Skills section, and the humanizer."""
import asyncio
from pathlib import Path

import pytest

from app import humanize, pipeline, storage
from app.ats.score import pdf_facts
from app.config import settings
from app.guard import added_terms, check_style
from app.latex.apply import apply_revisions
from app.latex.compile import compile_pdf
from app.latex.skills import choose_line, find_skill_lines, skill_inserts
from app.llm.router import ModelRouter
from app.schemas import JDProfile, Skill

FIX = Path(__file__).parent / "fixtures"
JAKE = (FIX / "jake_resume.tex").read_text()
JD = JDProfile(title="ML Engineer", hard_skills=[Skill(name="PyTorch"), Skill(name="Docker"), Skill(name="FastAPI"),
                                                 Skill(name="Kubernetes"), Skill(name="AWS")],
               keywords=["computer vision"])


class FakeRedis:
    def __init__(self):
        self.d = {}

    async def get(self, k):
        return self.d.get(k)

    async def set(self, k, v, ex=None):
        self.d[k] = v.encode() if isinstance(v, str) else v


# ---------------- style guard ----------------

ORIG = "Trained a segmentation model on 5K floor plans, reaching 0.74 mean IoU."


@pytest.mark.parametrize("new,bad", [
    ("Trained a segmentation model on 5K floor plans, reaching 0.74 mean IoU, using PyTorch.", "tacks"),
    ("Trained a segmentation model on 5K floor plans, reaching 0.74 mean IoU and leveraging Docker", "tacks"),
    ("Trained a PyTorch computer vision model with Docker and FastAPI on 5K floor plans (0.74 mean IoU).", "packs"),
    ("Built a model on 5K plans reaching 0.74 mean IoU with tools including PyTorch, Docker and FastAPI", "packs"),
    ("Trained a PyTorch U-Net for computer vision segmentation of 5K floor plans, reaching 0.74 mean IoU.", None),
    ("Reached 0.74 mean IoU on 5K floor plans with a PyTorch segmentation model served behind FastAPI.", None),
])
def test_style_guard(new, bad):
    why = check_style(new, ORIG, added_terms(ORIG, new, JD), "bullet")
    assert (why is None) if bad is None else (bad in why)


def test_keyword_list_tail_is_rejected():
    jd = JDProfile(title="x", hard_skills=[Skill(name="Docker"), Skill(name="AWS")])
    orig = "Deployed the service for 3 teams."
    new = "Shipped the service to 3 teams with Redis, Docker and AWS"
    assert "list of keywords" in check_style(new, orig, added_terms(orig, new, jd))


def test_summary_may_carry_more_terms():
    s_orig = "Student who likes building things."
    s_new = "ML student who trains PyTorch computer vision models and serves them with FastAPI and Docker."
    assert check_style(s_new, s_orig, added_terms(s_orig, s_new, JD), "summary") is None


def test_tool_must_be_in_the_projects_stack():
    from app.guard import check_context
    ctx = "PlanForge | PyTorch, YOLO11, FastAPI | 2026"
    assert check_context(["PyTorch"], ORIG, ctx, JD) is None
    assert "doesn't list it" in check_context(["Docker"], ORIG, ctx, JD)
    assert check_context(["Docker"], ORIG, ctx, JD, confirmed=["Docker"]) is None   # user vouched for it
    assert check_context(["Docker"], ORIG, "", JD) is None                          # no heading to check
    assert check_context(["computer vision"], ORIG, ctx, JD) is None                # phrases aren't tools


# ---------------- humanizer ----------------

@pytest.mark.parametrize("text,expected", [
    ("Leveraged PyTorch to seamlessly train models in order to cut errors by 30%.",
     "Applied PyTorch to train models to cut errors by 30%."),
    ("Spearheaded a team of 4 — utilizing Docker for a wide range of services.",
     "Led a team of 4, using Docker for many services."),
    ("Successfully built a dashboard showcasing 12 KPIs.", "Built a dashboard showing 12 KPIs."),
    ("Furthermore, played a key role in migrating 3 services.", "Helped with migrating 3 services."),
])
def test_humanize_clean(text, expected):
    out, n = humanize.clean(text)
    assert out == expected and n > 0


def test_clean_keeps_numbers_and_tools():
    text = "Fine-tuned Llama-3.2-3B with QLoRA on 2x A100 GPUs, 0.635 micro-F1."
    assert humanize.clean(text) == (text, 0)


def test_tells_and_openers():
    assert humanize.tells("A robust, innovative system — not only fast but also cheap") == \
        ["innovative", "robust", "not only ... but also", "em dash"]
    assert humanize.repeated_openers(["Built a", "Built b", "built c", "Led d"]) == ["built"]


# ---------------- Skills section ----------------

def test_skill_lines_jake():
    lines = find_skill_lines(JAKE)
    assert [l.label for l in lines] == ["Languages", "ML", "Tools"]
    assert choose_line("Kubernetes", lines).label == "Tools"
    assert choose_line("TypeScript", lines).label == "Languages"
    assert choose_line("LangGraph", lines).label == "ML"
    assert choose_line("Kubernetes", lines, hint="ml").label == "ML"     # the model's hint wins


LAYOUTS = {
    "colon_inside": r"\section{Skills}" "\n" r"\textbf{Languages:} Python, SQL \\" "\n" r"\textbf{Tools:} Git, Docker." "\n",
    "colon_after": r"\section{Technical Skills}" "\n" r"\textbf{Languages}: Python, SQL\\" "\n" r"\textbf{Tools}: Git" "\n",
    "cvskill": r"\section{Skills}" "\n" r"\cvskill{Languages}{Python, SQL}" "\n" r"\cvskill{Tools}{Git, Docker}" "\n",
    "plain_items": r"\section{Skills}\begin{itemize}" "\n" r"\item Python, SQL, Git" "\n" r"\end{itemize}" "\n",
}


@pytest.mark.parametrize("name", LAYOUTS)
def test_skill_insert_layouts(name):
    tex = r"\documentclass{article}\begin{document}" + LAYOUTS[name] + r"\section{Projects}x\end{document}"
    new = apply_revisions(tex, [], {}, inserts=skill_inserts(tex, {"Kubernetes": "", "C++": "", "Git": ""}))
    texts = [l.text for l in find_skill_lines(new)]
    joined = " | ".join(texts)
    assert "Kubernetes" in joined and "C++" in joined
    assert joined.count("Git") == 1                     # already listed: not added twice
    if name != "plain_items":
        assert "C++" in texts[0] and "Kubernetes" in texts[-1]
    assert new.count(r"\section{Projects}") == 1 and "Docker., Kubernetes" not in new


def test_skill_insert_compiles_and_lands_in_pdf():
    new = apply_revisions(JAKE, [], {}, inserts=skill_inserts(JAKE, {"Kubernetes": "Tools", "C#": "Languages"}))
    res = compile_pdf(new)
    assert res.ok, res.log
    text = " ".join(pdf_facts(res.pdf)["text"].split())
    assert "Docker, Git, FastAPI, Azure, Kubernetes" in text and "Python, SQL, Java, C#" in text


# ---------------- whole flow ----------------

def test_suggest_and_apply_with_confirmed_skill(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "ROOT", tmp_path)
    monkeypatch.setattr(settings, "llm_mock", True)
    monkeypatch.setattr(settings, "humanize", True)
    redis = FakeRedis()
    router = ModelRouter(redis, None)

    async def progress(stage, msg):
        stages.append(stage)

    stages = []
    storage.write("me", "j1", "original.tex", JAKE)
    jd_text = "ML Engineer\nMust have: Python, PyTorch, Docker, Kubernetes, AWS."
    asyncio.run(pipeline.analyze(router, "me", "j1", jd_text, progress))
    a = storage.read_json("me", "j1", "analysis.json")
    assert "Kubernetes" in a["missing_skills"] and "humanize" in stages

    asyncio.run(pipeline.suggest(router, "me", "j1", ["Kubernetes"], progress))
    a = storage.read_json("me", "j1", "analysis.json")
    assert [s["skill"] for s in a["skill_adds"]] == ["Kubernetes"]
    assert a["skill_adds"][0]["category"] == "Tools" and a["skill_adds"][0]["gain"] > 0
    why = [r["rejected_because"] for r in a["rejected"]]
    assert any("tacks" in w for w in why)                                       # lazy tail blocked
    assert any("Docker, but that project's stack" in w for w in why)            # tool not in the project
    for s in a["suggestions"]:
        assert not s["tells"] and "everag" not in s["new"]
    assert a["humanizer"]["llm"] is True

    edits = {s["id"]: s["new"] for s in a["suggestions"]} | {"skill:Kubernetes": "Tools"}
    out = asyncio.run(pipeline.apply("me", "j1", edits, progress))
    tex = storage.read("me", "j1", "revised.tex").decode()
    assert "Azure, Kubernetes}" in tex
    res = storage.read_json("me", "j1", "result.json")
    assert "skill:Kubernetes" in res["applied"] and out["score_after"] >= a["score_before"]["total"]

"""Trusted versioned skill manifest. Instructions are included only on a match."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Skill:
    name: str
    trigger: str
    requires: tuple[str, ...]
    instructions: str
    version: int = 1


SEARCH = "mcp.nexus.web_search"
EXTRACT = "mcp.nexus.web_extract"
SAVE = "workspace.artifact"
CODE = "sandbox.run"
REGISTRY = (
    Skill(
        "deep-research",
        r"deep research|research and compare|بحث معمق|بحث عميق|ابحث وقارن",
        (SEARCH, EXTRACT),
        "Split the question into independent queries. Batch searches. Rank primary sources by relevance and date. Extract key pages. Compare findings, note discrepancies, search gaps, cite evidence IDs [S1].",
    ),
    Skill(
        "data-analysis",
        r"data analysis|analy[sz]e data|تحليل البيانات|حلل البيانات",
        (CODE,),
        "Use sandbox.run on user provided data only. Check missing values, units and row counts. Verify calculations before summarizing.",
    ),
    Skill(
        "document",
        r"\b(report|document|docx|pdf)\b|تقرير|مستند",
        (SAVE,),
        "For a requested file, save the actual report with a .docx, .md or .pdf suffix via workspace.artifact. Include methods, findings and evidence.",
    ),
    Skill(
        "presentation",
        r"slides|presentation|pptx|عرض تقديمي|شرائح",
        (SAVE,),
        "For requested slides call workspace.artifact with title ending .pptx and one # heading per slide. Supply concise supporting lines.",
    ),
    Skill(
        "coding",
        r"\b(code|debug|program|python script)\b|برمجة|سكربت|كود",
        (CODE,),
        "Use sandbox.run for requested checks. Check exit status and tests. Do not request credentials or network access.",
    ),
    Skill(
        "spreadsheet",
        r"spreadsheet|excel|xlsx|csv|اكسل|إكسل",
        (SAVE,),
        "Validate columns and totals. Supply CSV text with a header and literal values to workspace.artifact with title ending .xlsx or .csv.",
    ),
    Skill(
        "academic",
        r"academic research|literature review|بحث أكاديمي|دراسة علمية",
        (SEARCH, EXTRACT),
        "Search primary articles and extract methods and limitations. Separate preprints from peer reviewed work. Cite verified source IDs and never invent identifiers.",
    ),
)


def select_skills(prompt, catalog):
    return [
        {"name": s.name, "version": s.version, "requires": s.requires, "instructions": s.instructions}
        for s in REGISTRY
        if set(s.requires) <= catalog.keys() and re.search(s.trigger, prompt, re.I)
    ][:4]

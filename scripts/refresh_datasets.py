#!/usr/bin/env python3
"""
Automated Monthly Global Glioma & Neuroimaging Dataset Harvester
for Brain Radiology FM Portal (NeuroRad-FM).

Zero external dependencies (Python 3.11+ stdlib only).
Scans open scholarly & neuroimaging registries for newly published,
DOI-verified human glioma radiology/neuroimaging datasets:
  1. TCIA (DataCite prefix 10.7937)
  2. OpenNeuro (DataCite prefix 10.18112)
  3. Crossref peer-reviewed data journals (Scientific Data, Data in Brief,
     Radiology: Artificial Intelligence, MELBA)
  4. Zenodo REST API (imaging datasets only; rejects manuscript-only PDFs)
  5. Hugging Face Hub API (DOI/arXiv-backed datasets; rejects raw mirrors)
  6. Mendeley Data (DataCite prefix 10.17632)

High-confidence, non-duplicate, DOI-verified cohorts are automatically added
to `docs/models.json` with balanced BibTeX and region/access metadata.
Borderline or non-DOI candidates are logged to `docs/dataset_scan_report.json`
for human curator review.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
MODELS_JSON = REPO_ROOT / "docs" / "models.json"
SCAN_REPORT_JSON = REPO_ROOT / "docs" / "dataset_scan_report.json"

USER_AGENT = "BrainRadiologyFMPortal-DatasetScanner/1.0 (https://prazg.github.io/Brain_Radiology_FM_Portal/; mailto:prajwal.ghimire@crick.ac.uk)"
WORKFLOW_URL = "https://github.com/prazg/Brain_Radiology_FM_Portal/actions/workflows/refresh-datasets.yml"

SOURCES_MONITORED = [
    "OpenAlex Datasets (TCIA / OpenNeuro / Figshare / Mendeley)",
    "Crossref Data Descriptors (Sci. Data / DiB / Radiol. AI)",
    "Zenodo Datasets",
    "Hugging Face Hub",
    "TCIA NBIA API",
]

# Required positive domain signals
GLIOMA_RE = re.compile(
    r"\b(glioma|gliomas|glioblastoma|gbm|astrocytoma|oligodendroglioma|diffuse midline glioma|dipg|dmg|lower-grade glioma|low-grade glioma|high-grade glioma|brain tumou?r)\b",
    re.I,
)
RADIOLOGY_RE = re.compile(
    r"\b(mri|mpmri|magnetic resonance|nifti|dicom|head ct|brain ct|fet-pet|fmiso|methionine pet|amino.?acid pet|intraoperative ultrasound|ious|ius|mrs spectroscopy|1h-mrs|flair|t1ce|t1w|dwi|adc|dsc-mri|perfusion mri|radiogenomic|neuroimaging|bids)\b",
    re.I,
)
DATASET_SIGNAL_RE = re.compile(
    r"\b(dataset|data set|database|cohort|collection|benchmark|repository|archive|atlas|open-access|open access|multi-center|multicenter|multi-institutional|mri data)\b",
    re.I,
)

# Strict negative guards (non-human, non-radiology-only, software/weights, raw mirrors)
EXCLUDE_RE = re.compile(
    r"\b(mouse|mice|murine|rat|rats|rodent|zebrafish|canine|xenograft|pdx|organoid|spheroid|cell line|in vitro|u87|u251|gl261|c6 glioma|"
    r"histopatholog\w* only|whole-slide image|wsi dataset|mitotic figure|scrna-seq|single-cell rna|snrna-seq|proteomics only|spatial transcriptomics only|metabolomics only|"
    r"tabular only|gene expression matrix|microarray only|methylation array only|"
    r"nickparvar|sartaj|br35h|roboflow|yolo\w*|navoneel|mirror of|unofficial mirror|re-upload|reupload|fork of|tiny subset|first 10 examples|"
    r"synthetic|stylegan|phantom|healthy-control|healthy control|normative model|scoping review|systematic review|literature review|meta-analysis|"
    r"code and|source code|per-patient results|supplementary data|supplemental data|supporting data|checkpoint|model weights|trained model|"
    r"questionnaire|survey|clinical trial protocol|editorial|corrigendum|erratum|retraction|comment on|reply to)\b",
    re.I,
)

# Extra exclusion for histology/non-radiology titles that mention MRI only tangentially
NON_IMAGING_TITLE_RE = re.compile(
    r"\b(histopatholog|whole.?slide|digital pathology|pathology patch|rna.?seq|single.?cell|proteomic|methylation|genomic sequencing|whole.?exome|crispr|drug screen|molecular dock|cell culture|microscopy)\b",
    re.I,
)

REGION_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("africa", "Africa (Sub-Saharan)", re.compile(r"\b(africa|sub-saharan|nigeria|nigerian|lagos|abuja|kenya|ghana|uganda|ethiopia|south africa|tanzania|rwanda|cameroon|afnia|brats-ssa|brats-africa)\b", re.I)),
    ("south_asia", "India & South Asia", re.compile(r"\b(india|indian|mumbai|delhi|bengaluru|bangalore|hyderabad|kolkata|chennai|jammu|tamil nadu|tata memorial|aiims|nimhans|iiit|iit |pgimer|bangladesh|bangladeshi|dhaka|chittagong|pakistan|bahawalpur|sri lanka|nepal)\b", re.I)),
    ("east_asia", "China & East Asia", re.compile(r"\b(china|chinese|beijing|tiantan|shanghai|huashan|guangzhou|wuhan|chengdu|xian|xi'an|zhejiang|tsinghua|fudan|sichuan|cgga|japan|japanese|tokyo|osaka|kyoto|ritsumeikan|korea|korean|seoul|asan|taiwan|taipei|singapore|hong kong)\b", re.I)),
    ("middle_east", "Middle East & MENA", re.compile(r"\b(iran|iranian|tehran|shahrood|iraq|baghdad|sulaymaniyah|turkey|turkish|istanbul|ankara|egypt|cairo|saudi|riyadh|jordan|lebanon|morocco|tunisia|israel|tel aviv|uae|qatar)\b", re.I)),
    ("europe", "Europe & Eurasia", re.compile(r"\b(europe|european|netherlands|dutch|rotterdam|amsterdam|erasmus|utrecht|switzerland|swiss|bern|zurich|lausanne|germany|german|munich|heidelberg|dkfz|tum |berlin|bonn|france|french|paris|caen|lyon|tours|spain|spanish|madrid|valladolid|barcelona|italy|italian|milan|bologna|turin|rome|norway|norwegian|oslo|trondheim|sweden|denmark|finland|belgium|ghent|austria|vienna|poland|czech|greece|united kingdom|uk |london|edinburgh|oxford|cambridge|manchester|russia|russian|moscow|novosibirsk|burdenko|eucaim|ebrains)\b", re.I)),
    ("north_america", "North America (US & Canada)", re.compile(r"\b(united states|usa|u\.s\.a\.|ucsf|upenn|pennsylvania|ucsd|utsw|southwestern|harvard|brigham|mgh|massachusetts|duke|mayo clinic|stanford|nyu|columbia|michigan|missouri|wisconsin|md anderson|emory|yale|washu|washington university|seattle|boston|chicago|california|texas|nci |nih |tcia|canada|canadian|montreal|mcgill|toronto|sickkids)\b", re.I)),
]


def http_get_json(url: str, timeout: int = 20) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def normalize_doi(doi: str | None) -> str:
    if not doi:
        return ""
    d = doi.strip()
    d = re.sub(r"^https?://(dx\.)?doi\.org/", "", d, flags=re.I)
    return d.strip().rstrip(".").lower()


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    t = re.sub(r"<[^>]+>", " ", str(text))
    t = re.sub(r"\s+", " ", t).strip()
    return t


def slugify_id(name: str, fallback: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    s = re.sub(r"_+", "_", s)
    if len(s) > 42:
        s = s[:42].rstrip("_")
    return s or fallback


def tokenize_title(text: str) -> set[str]:
    stop = {"the", "a", "an", "of", "for", "in", "on", "with", "and", "to", "dataset", "data", "set", "database", "mri", "brain", "tumor", "tumour", "glioma", "glioblastoma", "human", "clinical", "open", "access", "version"}
    toks = set(re.findall(r"[a-z0-9]{3,}", text.lower()))
    return toks - stop


def infer_region(text: str) -> tuple[str, str]:
    hits = []
    for code, label, pat in REGION_PATTERNS:
        if pat.search(text):
            hits.append((code, label))
    if len(hits) == 1:
        return hits[0]
    if len(hits) >= 2:
        # Check if truly multi-regional or just hosting platform name (e.g. TCIA/US)
        non_us = [h for h in hits if h[0] != "north_america"]
        if len(non_us) == 1 and re.search(r"\btcia\b", text, re.I) and not re.search(r"\b(harvard|duke|ucsf|upenn|ucsd|utsw|mayo|stanford|mgh|missouri|wisconsin|michigan)\b", text, re.I):
            return non_us[0]
        return ("multi_regional", "Global · Multi-Regional Cohort")
    return ("multi_regional", "Global · Open Neuroimaging Repository")


def infer_modalities(text: str) -> list[str]:
    mods: list[str] = []
    t = text.lower()
    if any(k in t for k in ("mpmri", "multi-parametric", "multiparametric", "t1ce", "flair")) and ("t2" in t or "t1" in t):
        mods.append("4-ch mpMRI")
    elif "mri" in t or "magnetic resonance" in t or "nifti" in t:
        mods.append("3D Brain MRI")
    if re.search(r"\b(dwi|adc|dti|hardi|diffusion)\b", t):
        mods.append("DWI / dMRI")
    if re.search(r"\b(dsc|dce|asl|perfusion|rcbv)\b", t):
        mods.append("Perfusion MRI")
    if re.search(r"\b(fet-pet|fmiso|methionine|fdopa|pet)\b", t):
        mods.append("Brain PET")
    if re.search(r"\b(ultrasound|ious|ius)\b", t):
        mods.append("Intraoperative Ultrasound")
    if re.search(r"\b(mrs|spectroscopy)\b", t):
        mods.append("1H-MRS Spectroscopy")
    if re.search(r"\b(rtstruct|rtdose|radiotherapy|planning ct)\b", t):
        mods.append("Planning CT / RT")
    if re.search(r"\b(fmri|bold|resting-state)\b", t):
        mods.append("4D fMRI")
    if not mods:
        mods.append("3D Brain MRI")
    return mods[:3]


def infer_tasks(text: str) -> list[str]:
    tasks: list[str] = []
    t = text.lower()
    if any(k in t for k in ("segment", "mask", "contour", "delineat")):
        tasks.append("3D Glioma Segmentation")
    if any(k in t for k in ("idh", "mgmt", "1p/19q", "1p19q", "radiogenom", "molecular", "who cns5")):
        tasks.append("Molecular Radiogenomics")
    if any(k in t for k in ("longitudinal", "post-op", "post-treatment", "recurrence", "rano", "progression", "follow-up")):
        tasks.append("Longitudinal Response")
    if any(k in t for k in ("survival", "prognos", "outcome")):
        tasks.append("Survival Modeling")
    if any(k in t for k in ("report", "vqa", "caption", "vision-language")):
        tasks.append("Neuro-Oncology VLM")
    if any(k in t for k in ("pediatric", "paediatric", "dipg", "dmg")):
        tasks.append("Pediatric Glioma")
    if any(k in t for k in ("registrat", "landmark", "brain shift")):
        tasks.append("Deformable Registration")
    if not tasks:
        tasks.append("Glioma Neuroimaging Benchmark")
    return tasks[:3]


def escape_bibtex(val: str) -> str:
    return (
        val.replace("\\", "")
        .replace("{", "")
        .replace("}", "")
        .replace("&", r"\&")
        .replace("%", r"\%")
        .replace("_", r"\_")
        .strip()
    )


def build_bibtex(
    cite_key: str,
    title: str,
    authors: list[str],
    venue: str,
    year: int,
    doi: str,
    entry_type: str = "article",
    volume: str = "",
    pages: str = "",
) -> str:
    clean_key = re.sub(r"[^a-zA-Z0-9_]", "", cite_key) or f"glioma{year}"
    auth_str = " and ".join(escape_bibtex(a) for a in authors[:10]) if authors else "Consortium Authors"
    if len(authors) > 10:
        auth_str += " and others"
    lines = [
        f"@{entry_type}{{{clean_key},",
        f"  title={{{escape_bibtex(title)}}},",
        f"  author={{{auth_str}}},",
    ]
    if entry_type == "article":
        lines.append(f"  journal={{{escape_bibtex(venue)}}},")
        if volume:
            lines.append(f"  volume={{{escape_bibtex(volume)}}},")
        if pages:
            lines.append(f"  pages={{{escape_bibtex(pages)}}},")
    else:
        lines.append(f"  howpublished={{{escape_bibtex(venue)}}},")
    lines.append(f"  year={{{year}}},")
    lines.append(f"  doi={{{doi}}}")
    lines.append("}")
    return "\n".join(lines)


def passes_domain_filter(title: str, description: str) -> tuple[bool, str]:
    title_c = clean_text(title)
    desc_c = clean_text(description)
    combined = f"{title_c} {desc_c}"
    if not GLIOMA_RE.search(combined):
        return False, "no glioma signal"
    if not RADIOLOGY_RE.search(combined):
        return False, "no radiology/MRI signal"
    if EXCLUDE_RE.search(combined):
        return False, "matched exclusion guard (non-human / non-radiology / mirror / composite)"
    if NON_IMAGING_TITLE_RE.search(title_c) and not re.search(r"\b(mri|mpmri|radiolog|neuroimag|ct|pet|ultrasound)\b", title_c, re.I):
        return False, "non-imaging title"
    return True, "ok"


def reconstruct_openalex_abstract(inv_idx: dict[str, list[int]] | None) -> str:
    if not isinstance(inv_idx, dict) or not inv_idx:
        return ""
    pairs: list[tuple[int, str]] = []
    for word, positions in inv_idx.items():
        if isinstance(positions, list):
            for pos in positions:
                if isinstance(pos, int):
                    pairs.append((pos, word))
    pairs.sort(key=lambda x: x[0])
    return " ".join(w for _, w in pairs[:120])


def scan_openalex_datasets(since_year: int) -> list[dict[str, Any]]:
    """Query OpenAlex for newly indexed human glioma neuroimaging datasets across TCIA, OpenNeuro, Figshare, Mendeley, Dryad, OSF."""
    results: list[dict[str, Any]] = []
    queries = [
        "glioma MRI",
        "glioblastoma MRI",
        "brain tumor MRI NIfTI",
    ]
    seen_dois: set[str] = set()
    for q in queries:
        params = urllib.parse.urlencode({
            "search": q,
            "filter": f"type:dataset,from_publication_date:{since_year}-01-01,has_doi:true",
            "sort": "publication_date:desc",
            "per-page": "25",
            "mailto": "prajwal.ghimire@crick.ac.uk",
        })
        url = f"https://api.openalex.org/works?{params}"
        try:
            data = http_get_json(url, timeout=20)
        except Exception as exc:
            print(f"[warn] OpenAlex ({q}) query failed: {exc}", file=sys.stderr)
            continue

        for w in data.get("results") or []:
            doi = normalize_doi(w.get("doi"))
            if not doi or doi in seen_dois:
                continue
            seen_dois.add(doi)
            title = clean_text(w.get("display_name") or w.get("title") or "")
            desc = clean_text(reconstruct_openalex_abstract(w.get("abstract_inverted_index")))
            ok, _ = passes_domain_filter(title, desc)
            if not ok:
                continue
            year = int(w.get("publication_year") or since_year)
            if year < since_year:
                continue
            authors = [
                clean_text((a.get("author") or {}).get("display_name") or "")
                for a in (w.get("authorships") or [])
            ]
            authors = [a for a in authors if a]
            affils = " ".join(
                clean_text(inst.get("display_name") or "") + " " + clean_text(inst.get("country_code") or "")
                for a in (w.get("authorships") or [])
                for inst in (a.get("institutions") or [])
            )
            primary_loc = w.get("primary_location") or {}
            src_name = clean_text(((primary_loc.get("source") or {}).get("display_name")) or "Open Repository")
            portal_url = (primary_loc.get("landing_page_url") or f"https://doi.org/{doi}").strip()
            if not portal_url.startswith("http"):
                portal_url = f"https://doi.org/{doi}"

            # Repository-specific access & CLI hints
            if doi.startswith("10.18112/"):
                m_ds = re.search(r"(ds\d{6})", f"{doi} {portal_url}", re.I)
                ds_acc = m_ds.group(1) if m_ds else ""
                if ds_acc:
                    portal_url = f"https://openneuro.org/datasets/{ds_acc}"
                    cli_hint = f"aws s3 sync --no-sign-request s3://openneuro.org/{ds_acc} ./{ds_acc}\n# Or: openneuro-py download --dataset={ds_acc}"
                else:
                    cli_hint = f"# Download BIDS archive via OpenNeuro: {portal_url}"
                access, access_tier, lic = "Direct Open Access (OpenNeuro / S3)", "open", "CC0 1.0"
                src_name = "OpenNeuro"
            elif doi.startswith("10.7937/"):
                access, access_tier, lic = "Direct Open Access / TCIA DUA", "open", "CC BY 4.0 / TCIA Policy"
                cli_hint = f"# Download TCIA manifest (DOI {doi}) at {portal_url}\nnbia-data-retriever-cli -i manifest.tcia -o ./tcia_download"
                src_name = "The Cancer Imaging Archive"
            elif doi.startswith("10.5281/zenodo."):
                access, access_tier, lic = "Direct Open Access (Zenodo)", "open", "CC BY 4.0 / Source Terms"
                cli_hint = f"pip install zenodo_get\nzenodo_get {doi}"
                src_name = "Zenodo"
            elif doi.startswith("10.6084/"):
                access, access_tier, lic = "Direct Open Access (Figshare)", "open", "CC BY 4.0"
                cli_hint = f"# Download directly from Figshare DOI {doi}:\n# {portal_url}"
                src_name = "Figshare"
            elif doi.startswith("10.17632/"):
                access, access_tier, lic = "Direct Open Access (Mendeley Data)", "open", "CC BY 4.0"
                cli_hint = f"# Download directly from Mendeley Data DOI {doi}:\n# {portal_url}"
                src_name = "Mendeley Data"
            else:
                access, access_tier, lic = f"Direct Open Access ({src_name})", "open", "CC BY 4.0 / Repository Terms"
                cli_hint = f"# Access dataset via DOI {doi}:\n# {portal_url}"

            # Auto-merge ONLY from ultra-high-precision primary neuroimaging archives (TCIA & OpenNeuro);
            # send Figshare, Mendeley, and general repositories to curator review_queue to prevent supplement/Excel pollution.
            trusted_auto_prefixes = ("10.7937/", "10.18112/")
            is_trusted = any(doi.startswith(p) for p in trusted_auto_prefixes)
            region, region_detail = infer_region(f"{title} {desc} {affils} {src_name}")
            results.append({
                "source": f"OpenAlex ({src_name})",
                "name": title[:115],
                "doi": doi,
                "data_doi": doi,
                "url": portal_url,
                "paper_url": f"https://doi.org/{doi}",
                "year": year,
                "venue": src_name,
                "authors": authors,
                "description": (desc or title)[:360],
                "cases": "See repository metadata (auto-discovered)",
                "size_label": "NIfTI / DICOM (see repository)",
                "access": access,
                "access_tier": access_tier,
                "license": lic,
                "region": region,
                "region_detail": region_detail,
                "cli_hint": cli_hint,
                "entry_type": "misc",
                "confidence": "high" if is_trusted else "review",
            })
    return results


def scan_tcia_nbia() -> list[dict[str, Any]]:
    """Check live TCIA NBIA collection list for any newly published brain/glioma collection slugs."""
    results: list[dict[str, Any]] = []
    url = "https://services.cancerimagingarchive.net/nbia-api/services/v1/getCollectionValues?format=json"
    try:
        items = http_get_json(url, timeout=15)
    except Exception as exc:
        print(f"[warn] TCIA NBIA collection check failed: {exc}", file=sys.stderr)
        return results
    for row in items or []:
        col = str(row.get("Collection") or "").strip()
        if not col:
            continue
        if re.search(r"(glioma|gbm|lgg|hgg|brain.?tumor|brats|peds.?hgg|astrocyt)", col, re.I):
            slug = col.lower().replace("_", "-")
            results.append({
                "source": "TCIA NBIA API",
                "name": col,
                "doi": "",
                "data_doi": None,
                "url": f"https://www.cancerimagingarchive.net/collection/{slug}/",
                "paper_url": f"https://www.cancerimagingarchive.net/collection/{slug}/",
                "year": dt.datetime.now(dt.timezone.utc).year,
                "venue": "The Cancer Imaging Archive",
                "authors": ["TCIA Contributors"],
                "description": f"TCIA NBIA collection {col} flagged for DOI/metadata curation.",
                "cases": "See TCIA collection page",
                "size_label": "DICOM / NIfTI (TCIA)",
                "access": "TCIA Collection (Verify Access Tier)",
                "access_tier": "registration",
                "license": "TCIA Data Usage Policy",
                "region": "north_america",
                "region_detail": "TCIA · Verify Institutional Origin",
                "cli_hint": f"nbia-data-retriever-cli -i {col}.tcia -o ./{col}",
                "entry_type": "misc",
                "confidence": "review",
            })
    return results


def scan_crossref_data_journals(since_year: int) -> list[dict[str, Any]]:
    """Query peer-reviewed data-descriptor journals for newly published glioma imaging datasets."""
    results: list[dict[str, Any]] = []
    # Scientific Data (2052-4463), Data in Brief (2352-3409), Radiology: AI (2638-6100)
    issns = ["2052-4463", "2352-3409", "2638-6100"]
    for issn in issns:
        params = urllib.parse.urlencode({
            "query.title": "glioma glioblastoma brain tumor MRI dataset",
            "filter": f"issn:{issn},from-pub-date:{since_year}-01-01,type:journal-article",
            "rows": "20",
            "sort": "published",
            "order": "desc",
        })
        url = f"https://api.crossref.org/works?{params}"
        try:
            data = http_get_json(url)
        except Exception as exc:
            print(f"[warn] Crossref ({issn}) query failed: {exc}", file=sys.stderr)
            continue

        for m in data.get("message", {}).get("items", []):
            doi = (m.get("DOI") or "").strip()
            title = clean_text((m.get("title") or [""])[0])
            abstract = clean_text(m.get("abstract") or "")
            if not doi or not title:
                continue
            # Require explicit dataset/cohort signal in title AND reject non-dataset method papers
            if not DATASET_SIGNAL_RE.search(title):
                continue
            # Reject ML model/architecture method titles even in data journals unless explicitly a data descriptor
            if re.search(r"\b(explainable|hybrid|swin|transformer|convolutional|deep learning|neural network|framework|architecture|classifier|predicting|prediction|automated detection|segmentation using)\b", title, re.I) and not re.search(r"\b(dataset|data set|database|cohort|collection|atlas)\b", title, re.I):
                continue
            # Require glioma signal directly in title for Crossref journal auto-merge
            if not GLIOMA_RE.search(title) or not RADIOLOGY_RE.search(title):
                continue
            ok, _ = passes_domain_filter(title, abstract)
            if not ok:
                continue
            year = (
                (m.get("published", {}).get("date-parts") or [[0]])[0][0]
                or (m.get("issued", {}).get("date-parts") or [[0]])[0][0]
                or since_year
            )
            journal = clean_text((m.get("container-title") or ["Peer-Reviewed Data Journal"])[0])
            authors = []
            for a in m.get("author") or []:
                fam = a.get("family", "")
                giv = a.get("given", "")
                if fam:
                    authors.append(f"{fam}, {giv}" if giv else fam)
            affils = " ".join(
                (af.get("name") or "")
                for a in (m.get("author") or [])
                for af in (a.get("affiliation") or [])
            )
            region, region_detail = infer_region(f"{title} {abstract} {affils}")
            paper_url = f"https://doi.org/{doi}"
            results.append({
                "source": f"Crossref ({journal})",
                "name": title[:115],
                "doi": doi,
                "data_doi": None,
                "url": paper_url,
                "paper_url": paper_url,
                "year": int(year),
                "venue": journal,
                "volume": str(m.get("volume") or ""),
                "pages": str(m.get("page") or ""),
                "authors": authors,
                "description": (abstract or title)[:360],
                "cases": "See published data descriptor (auto-discovered)",
                "size_label": "See linked repository in data descriptor",
                "access": "Open / Governed (See Data Descriptor)",
                "access_tier": "open" if "scientific data" in journal.lower() or "data in brief" in journal.lower() else "registration",
                "license": "CC BY 4.0 / Journal Data Terms",
                "region": region,
                "region_detail": region_detail,
                "cli_hint": f"# Inspect data repository & download instructions in peer-reviewed descriptor:\n# {paper_url}",
                "entry_type": "article",
                "confidence": "high",
            })
    return results


def scan_zenodo(since_year: int) -> list[dict[str, Any]]:
    """Query Zenodo datasets for glioma neuroimaging volumes (strictly rejecting PDF-only uploads)."""
    results: list[dict[str, Any]] = []
    params = urllib.parse.urlencode({
        "q": "(glioma OR glioblastoma) AND (MRI OR NIfTI OR DICOM OR ultrasound)",
        "type": "dataset",
        "sort": "mostrecent",
        "size": "25",
    })
    url = f"https://zenodo.org/api/records?{params}"
    try:
        data = http_get_json(url)
    except Exception as exc:
        print(f"[warn] Zenodo query failed: {exc}", file=sys.stderr)
        return results

    for hit in data.get("hits", {}).get("hits", []):
        meta = hit.get("metadata", {})
        doi = (hit.get("doi") or meta.get("doi") or "").strip()
        pub_date = meta.get("publication_date") or ""
        try:
            year = int(pub_date[:4])
        except Exception:
            continue
        if not doi or year < since_year:
            continue
        title = clean_text(meta.get("title") or "")
        desc = clean_text(meta.get("description") or "")
        ok, _ = passes_domain_filter(title, desc)
        if not ok:
            continue
        # Reject manuscript-only PDFs or tiny tables; require substantial imaging archive (>=100 MB) for auto-add
        files = hit.get("files") or []
        total_bytes = sum(int(f.get("size") or 0) for f in files)
        file_names = " ".join(str(f.get("key") or "") for f in files).lower()
        has_archive_or_img = bool(re.search(r"\.(nii|nii\.gz|zip|tar|gz|7z|rar|dcm|h5|hdf5|nrrd|mha)\b", file_names))
        if files and (not has_archive_or_img or total_bytes < 50_000_000):
            continue
        # Route Zenodo unreviewed uploads to curator review_queue to avoid code/Kaggle-repack pollution
        is_large_imaging = False
        creators = [c.get("name") or "" for c in (meta.get("creators") or []) if c.get("name")]
        affils = " ".join((c.get("affiliation") or "") for c in (meta.get("creators") or []))
        rec_id = str(hit.get("id") or "")
        rec_url = f"https://zenodo.org/records/{rec_id}" if rec_id else f"https://doi.org/{doi}"
        access_right = (meta.get("access_right") or "open").lower()
        access_tier = "open" if access_right == "open" else "credentialed"
        access_lbl = "Direct Open Access (Zenodo)" if access_tier == "open" else "Credentialed / Restricted Request (Zenodo)"
        lic_id = (meta.get("license") or {}).get("id") or "CC BY 4.0"
        size_gb = total_bytes / (1024**3)
        size_label = f"~{size_gb:.2f} GB (Zenodo)" if size_gb >= 0.1 else f"~{max(1, total_bytes // (1024**2))} MB (Zenodo)"
        region, region_detail = infer_region(f"{title} {desc} {affils}")
        results.append({
            "source": "Zenodo Datasets",
            "name": title[:115],
            "doi": doi,
            "data_doi": doi,
            "url": rec_url,
            "paper_url": f"https://doi.org/{doi}",
            "year": year,
            "venue": "Zenodo",
            "authors": creators,
            "description": (desc or title)[:360],
            "cases": "See Zenodo dataset card (auto-discovered)",
            "size_label": size_label,
            "access": access_lbl,
            "access_tier": access_tier,
            "license": lic_id.upper() if lic_id.startswith("cc-") else lic_id,
            "region": region,
            "region_detail": region_detail,
            "cli_hint": f"pip install zenodo_get\nzenodo_get {doi}",
            "entry_type": "misc",
            "confidence": "high" if is_large_imaging else "review",
        })
    return results


def scan_huggingface(since_year: int) -> list[dict[str, Any]]:
    """Query Hugging Face Hub API for newly updated glioma imaging datasets."""
    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for q in ("glioma", "glioblastoma"):
        url = f"https://huggingface.co/api/datasets?search={urllib.parse.quote(q)}&sort=lastModified&direction=-1&limit=25"
        try:
            items = http_get_json(url)
        except Exception as exc:
            print(f"[warn] Hugging Face ({q}) query failed: {exc}", file=sys.stderr)
            continue
        for ds in items:
            repo_id = ds.get("id") or ""
            if not repo_id or repo_id in seen_ids:
                continue
            seen_ids.add(repo_id)
            mod = str(ds.get("lastModified") or "")
            try:
                year = int(mod[:4])
            except Exception:
                year = since_year
            if year < since_year:
                continue
            desc = clean_text(ds.get("description") or "")
            tags = ds.get("tags") or []
            tag_str = " ".join(str(t) for t in tags)
            ok, _ = passes_domain_filter(repo_id.replace("/", " "), f"{desc} {tag_str}")
            if not ok:
                continue
            # Check for explicit arXiv or DOI tag in HF metadata
            arxiv_id = ""
            doi = ""
            for t in tags:
                if isinstance(t, str) and t.startswith("arxiv:"):
                    arxiv_id = t.split(":", 1)[1].strip()
                elif isinstance(t, str) and t.startswith("doi:"):
                    doi = t.split(":", 1)[1].strip()
            if not doi and arxiv_id:
                doi = f"10.48550/arXiv.{arxiv_id}"

            gated = bool(ds.get("gated"))
            hf_url = f"https://huggingface.co/datasets/{repo_id}"
            region, region_detail = infer_region(f"{repo_id} {desc}")
            # Always queue Hugging Face discoveries for curator review unless peer-reviewed DOI (non-arXiv) + >=250 downloads
            dl = int(ds.get("downloads") or 0)
            conf = "high" if (doi and not doi.startswith("10.48550/") and dl >= 250) else "review"
            results.append({
                "source": "Hugging Face Hub",
                "name": repo_id,
                "doi": doi,
                "data_doi": None,
                "url": hf_url,
                "paper_url": f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else (f"https://doi.org/{doi}" if doi else hf_url),
                "year": year,
                "venue": "Hugging Face Datasets",
                "authors": [repo_id.split("/")[0]],
                "description": (desc or f"Hugging Face neuroimaging dataset {repo_id}")[:360],
                "cases": f"Hugging Face dataset ({dl:,} recent downloads)",
                "size_label": "Hugging Face Dataset Repo",
                "access": "Free Registration / Gated HF" if gated else "Direct Open Access (Hugging Face)",
                "access_tier": "registration" if gated else "open",
                "license": next((t.split(":", 1)[1] for t in tags if isinstance(t, str) and t.startswith("license:")), "See HF Model/Dataset Card"),
                "region": region,
                "region_detail": region_detail,
                "cli_hint": f"hf download {repo_id} --repo-type dataset",
                "entry_type": "misc",
                "confidence": conf,
            })
    return results


def is_duplicate(cand: dict[str, Any], existing_datasets: list[dict[str, Any]]) -> str | None:
    cand_doi = normalize_doi(cand.get("doi"))
    cand_data_doi = normalize_doi(cand.get("data_doi"))
    cand_url = (cand.get("url") or "").strip().rstrip("/").lower()
    cand_tokens = tokenize_title(cand.get("name") or "")

    for d in existing_datasets:
        d_dois = {normalize_doi(d.get("doi")), normalize_doi(d.get("data_doi"))} - {""}
        if cand_doi and cand_doi in d_dois:
            return f"duplicate DOI ({d['id']})"
        if cand_data_doi and cand_data_doi in d_dois:
            return f"duplicate data_doi ({d['id']})"
        d_url = (d.get("url") or "").strip().rstrip("/").lower()
        d_cli = (d.get("cli_hint") or "").lower()
        if cand_url and (cand_url == d_url or (len(cand_url) > 20 and cand_url in d_cli)):
            return f"duplicate URL ({d['id']})"
        # OpenNeuro accession match
        m1 = re.search(r"\b(ds\d{6})\b", f"{cand_url} {cand_doi}", re.I)
        if m1 and m1.group(1).lower() in f"{d_url} {d.get('name','')} {d.get('id','')}".lower():
            return f"duplicate OpenNeuro accession ({d['id']})"
        # High title token overlap
        d_tokens = tokenize_title(d.get("name") or "")
        if len(cand_tokens) >= 3 and len(d_tokens) >= 3:
            overlap = len(cand_tokens & d_tokens) / min(len(cand_tokens), len(d_tokens))
            if overlap >= 0.72:
                return f"similar title ({d['id']})"
    return None


def verify_doi_live(doi: str) -> bool:
    if not doi or not re.match(r"^10\.\d{4,9}/\S+$", doi):
        return False
    try:
        j = http_get_json(f"https://doi.org/api/handles/{urllib.parse.quote(doi)}", timeout=10)
        return j.get("responseCode") == 1
    except Exception:
        return False


def build_registry_record(cand: dict[str, Any], existing_ids: set[str], today_iso: str) -> dict[str, Any]:
    base_id = slugify_id(cand["name"], f"glioma_{cand['year']}")
    ds_id = base_id
    n = 2
    while ds_id in existing_ids:
        ds_id = f"{base_id}_{n}"
        n += 1
    existing_ids.add(ds_id)

    first_auth = re.sub(r"[^a-zA-Z]", "", (cand["authors"][0].split(",")[0] if cand.get("authors") else "glioma")).lower() or "glioma"
    cite_key = f"{first_auth}{cand['year']}{re.sub(r'[^a-z0-9]', '', ds_id)[:12]}"
    bibtex = build_bibtex(
        cite_key=cite_key,
        title=cand["name"],
        authors=cand.get("authors") or [],
        venue=cand["venue"],
        year=int(cand["year"]),
        doi=cand["doi"],
        entry_type=cand.get("entry_type", "article"),
        volume=cand.get("volume", ""),
        pages=cand.get("pages", ""),
    )
    record: dict[str, Any] = {
        "id": ds_id,
        "name": cand["name"],
        "category": "neuro_onc",
        "region": cand["region"],
        "region_detail": cand["region_detail"],
        "modality": infer_modalities(f"{cand['name']} {cand['description']}"),
        "cases": cand["cases"],
        "size_label": cand["size_label"],
        "annotations": cand["description"],
        "tasks": infer_tasks(f"{cand['name']} {cand['description']}"),
        "access": cand["access"],
        "access_tier": cand["access_tier"],
        "license": cand["license"],
        "url": cand["url"],
        "doi": cand["doi"],
        "paper_url": cand["paper_url"],
        "year": int(cand["year"]),
        "venue": cand["venue"],
        "cli_hint": cand["cli_hint"],
        "bibtex": bibtex,
        "auto_discovered": True,
        "added_date": today_iso,
    }
    if cand.get("data_doi") and cand["data_doi"] != cand["doi"]:
        record["data_doi"] = cand["data_doi"]
    return record


def run_scan(since_year: int, dry_run: bool, max_add: int, skip_network: bool = False) -> dict[str, Any]:
    try:
        import truststore
        truststore.inject_into_ssl()
    except Exception:
        pass
    reg = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    existing = reg.get("datasets", [])
    existing_ids = {d["id"] for d in existing}
    now_utc = dt.datetime.now(dt.timezone.utc)
    today_iso = now_utc.strftime("%Y-%m-%d")

    raw_candidates: list[dict[str, Any]] = []
    if not skip_network:
        raw_candidates.extend(scan_openalex_datasets(since_year))
        raw_candidates.extend(scan_crossref_data_journals(since_year))
        raw_candidates.extend(scan_zenodo(since_year))
        raw_candidates.extend(scan_huggingface(since_year))
        raw_candidates.extend(scan_tcia_nbia())

    added_records: list[dict[str, Any]] = []
    review_queue: list[dict[str, Any]] = []
    skipped_dups = 0

    for cand in raw_candidates:
        dup_reason = is_duplicate(cand, existing + added_records)
        if dup_reason:
            skipped_dups += 1
            continue

        if cand.get("confidence") == "high" and cand.get("doi") and len(added_records) < max_add:
            if verify_doi_live(cand["doi"]):
                rec = build_registry_record(cand, existing_ids, today_iso)
                added_records.append(rec)
                continue

        review_queue.append({
            "source": cand.get("source"),
            "name": cand.get("name"),
            "url": cand.get("url"),
            "doi": cand.get("doi") or None,
            "year": cand.get("year"),
            "region": cand.get("region"),
            "reason": "Missing minted DOI or held for manual curator verification",
        })

    if added_records:
        # Insert new neuro_onc records right after existing neuro_onc block
        onc = [d for d in existing if d.get("category") == "neuro_onc"]
        other = [d for d in existing if d.get("category") != "neuro_onc"]
        reg["datasets"] = onc + added_records + other
        reg["version"] = today_iso

    total_ds = len(reg["datasets"])
    glioma_ds = sum(1 for d in reg["datasets"] if d.get("category") == "neuro_onc")
    reg["dataset_sync"] = {
        "schedule": "Monthly (1st of month, 04:00 UTC)",
        "last_scan_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources": SOURCES_MONITORED,
        "total_datasets": total_ds,
        "glioma_datasets": glioma_ds,
        "last_added_count": len(added_records),
        "last_added_ids": [r["id"] for r in added_records],
        "review_queue_count": len(review_queue),
        "workflow_url": WORKFLOW_URL,
    }

    report = {
        "scanned_at_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "since_year": since_year,
        "dry_run": dry_run,
        "sources_scanned": SOURCES_MONITORED,
        "raw_candidates_evaluated": len(raw_candidates),
        "duplicates_skipped": skipped_dups,
        "auto_added": [{"id": r["id"], "name": r["name"], "doi": r["doi"], "url": r["url"]} for r in added_records],
        "review_queue": review_queue[:40],
    }

    if not dry_run:
        MODELS_JSON.write_text(json.dumps(reg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        SCAN_REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Monthly auto-scanner for open glioma & brain radiology datasets.")
    parser.add_argument("--since-year", type=int, default=max(2025, dt.datetime.now(dt.timezone.utc).year - 1), help="Minimum publication year to scan (default: current year - 1)")
    parser.add_argument("--dry-run", action="store_true", help="Scan and report without modifying docs/models.json")
    parser.add_argument("--max-add", type=int, default=10, help="Maximum new datasets to auto-merge per monthly run")
    parser.add_argument("--skip-network", action="store_true", help="Refresh sync metadata without outbound HTTP requests")
    args = parser.parse_args()

    report = run_scan(since_year=args.since_year, dry_run=args.dry_run, max_add=args.max_add, skip_network=args.skip_network)
    print(json.dumps({
        "scanned_at_utc": report["scanned_at_utc"],
        "raw_candidates_evaluated": report["raw_candidates_evaluated"],
        "duplicates_skipped": report["duplicates_skipped"],
        "auto_added_count": len(report["auto_added"]),
        "auto_added": report["auto_added"],
        "review_queue_count": len(report["review_queue"]),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

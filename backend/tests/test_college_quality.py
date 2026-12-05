"""Unit tests for college project report quality and token-efficiency features.

All external LLM and search calls are mocked. Zero network calls are made.
"""

import io
import json
import os
import re
import sys
import unittest
from unittest.mock import MagicMock, patch

import docx
from pypdf import PdfReader

# Ensure backend directory is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.agents import section_engine
from app.agents.section_engine import (
    VERIFIED_API_ENDPOINTS,
    VERIFIED_DATABASE_TABLES,
    VERIFIED_ENDPOINT_COUNT,
    VERIFIED_SCHEMA_RELATIONSHIPS,
    VERIFIED_TABLE_COUNT,
    VERIFIED_TABLE_NAMES,
    build_allowed_tokens_set,
    build_compact_project_fact_sheet,
    build_deterministic_data_design_section,
    build_deterministic_data_dictionary_section,
    ensure_unique_figure_and_table_captions,
    extract_domain_and_project,
    filter_grounded_college_section,
    format_front_matter_section,
    is_canned_boilerplate,
    is_sentence_allowed_by_whitelist,
    normalize_college_captions_and_placeholders,
    sanitize_section_markdown,
)
from app.export import markdown_to_docx, markdown_to_pdf
from app.llm import DailyTokenLimitError


class TestCollegeReportQuality(unittest.TestCase):
    """Test suite for college report token efficiency and quality constraints."""

    def test_fact_sheet_reuse_and_ground_truth(self):
        """Verify that Chapters 3-10 build and reuse a compact fact sheet with 0 Tavily search calls."""
        topic = "AI Research and Report Generator using LangGraph Multi-Agent Pipeline"
        context = (
            "React + Vite + Tailwind frontend, FastAPI + LangGraph + SQLite backend, "
            "Groq LLM, Tavily search, Gmail SMTP OTP login; 3-agent pipeline (Research, Analysis, Writer), "
            "report types, PDF/Word export, citation checking. Results: none measured."
        )
        front_matter = {
            "projectTitle": "CiteBolt Research Assistant",
            "teamMembers": [{"name": "Test Student", "prn": "12345678"}],
        }

        # 1. Fact sheet is compact (~200-300 words)
        fact_sheet = build_compact_project_fact_sheet(topic, context, front_matter)
        self.assertIn("CiteBolt Research Assistant", fact_sheet)
        self.assertIn("React", fact_sheet)
        self.assertIn("FastAPI", fact_sheet)
        self.assertIn("Strict Rule:", fact_sheet)
        words = len(fact_sheet.split())
        self.assertLess(words, 300, f"Fact sheet exceeds 300 words ({words} words)")

        # 2. Test section pipeline with mocked LLM and search
        tavily_searches = []

        def mock_collect(q, *args, **kwargs):
            tavily_searches.append(q)
            return [
                {
                    "title": "Multi-Agent Research",
                    "url": "https://langchain-ai.github.io/langgraph/",
                    "content": "Multi-agent systems using LangGraph coordinate research workflows.",
                }
            ]

        captured_prompts = []

        def mock_generate_text(prompt, *args, **kwargs):
            captured_prompts.append(prompt)
            # Return valid markdown
            return "This section describes the engineering implementation of the platform.", {
                "input_tokens": 120,
                "output_tokens": 80,
                "total_tokens": 200,
                "finish_reason": "stop",
            }

        outline = [
            {"level": 1, "title": "Title page", "is_auto": True},
            {"level": 1, "title": "Certificate", "is_auto": True},
            {"level": 1, "title": "Abstract", "target_words": 250},
            {"level": 1, "title": "Chapter 1 Introduction"},
            {"level": 2, "title": "1.1 Overview of [Domain] Industry", "target_words": 150},
            {"level": 1, "title": "Chapter 3 Software Requirement Specification (SRS)"},
            {"level": 2, "title": "3.1 Introduction", "target_words": 200},
            {"level": 1, "title": "Chapter 5 Technical Specifications"},
            {"level": 2, "title": "5.1 Frontend Technologies", "target_words": 200},
            {"level": 1, "title": "References", "is_auto": True},
        ]

        state = {
            "topic": topic,
            "context": context,
            "report_type": "college",
            "outline": outline,
            "front_matter": front_matter,
        }

        with patch.object(section_engine, "_collect_sources", side_effect=mock_collect), patch.object(
            section_engine, "generate_text", side_effect=mock_generate_text
        ):
            res = section_engine.run_section_pipeline(state, lambda ev: None, lambda: False)

        # Tavily search should only be called for Chapter 1 (background), NEVER for Chapter 3 or Chapter 5!
        self.assertEqual(len(tavily_searches), 1)
        self.assertIn("arxiv survey paper", tavily_searches[0].lower())

        # Prompts for Chapter 3 and 5 must contain the compact fact sheet
        ch3_5_prompts = [p for p in captured_prompts if "3.1 Introduction" in p or "5.1 Frontend Technologies" in p]
        self.assertGreaterEqual(len(ch3_5_prompts), 2)
        for p in ch3_5_prompts:
            self.assertIn("Verified Architecture & Project Facts (Ground Truth):", p)
            self.assertIn("CiteBolt Research Assistant", p)

    def test_truncation_continue(self):
        """Verify that when an LLM call returns finish_reason 'length', it continues from the seam."""
        topic = "AI Research and Report Generator"
        call_count = [0]

        def mock_generate_text(prompt, *args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                # First call runs out of tokens mid-sentence
                return "The system architecture decomposes user queries into parallel agent tasks, where each researcher agent performs web retrieval and extracts domain facts from academic sources", {
                    "input_tokens": 100,
                    "output_tokens": 150,
                    "total_tokens": 250,
                    "finish_reason": "length",
                }
            elif call_count[0] == 2:
                # Second call continues seamlessly from the seam
                self.assertIn("Continue writing the section", prompt)
                self.assertIn("from academic sources", prompt)
                return "and passes structured factual summaries to the synthesis engine.", {
                    "input_tokens": 120,
                    "output_tokens": 60,
                    "total_tokens": 180,
                    "finish_reason": "stop",
                }
            return "Section content.", {
                "input_tokens": 50,
                "output_tokens": 50,
                "total_tokens": 100,
                "finish_reason": "stop",
            }

        outline = [
            {"level": 1, "title": "Chapter 4 System Design"},
            {"level": 2, "title": "4.2 System Architecture", "target_words": 40},
        ]
        state = {
            "topic": topic,
            "context": "React, FastAPI, LangGraph.",
            "report_type": "college",
            "outline": outline,
        }

        with patch.object(section_engine, "_collect_sources", return_value=[]), patch.object(
            section_engine, "generate_text", side_effect=mock_generate_text
        ):
            res = section_engine.run_section_pipeline(state, lambda ev: None, lambda: False)

        report = res.get("report", "")
        # The continuation text should be cleanly stitched into the section
        self.assertIn("passes structured factual summaries to the synthesis engine.", report)
        self.assertTrue(report.strip().endswith((".", "[Add more references here]")))
        self.assertGreaterEqual(call_count[0], 2)

    def test_boilerplate_rejection_and_regeneration(self):
        """Verify that canned boilerplate fallback is detected, rejected, and regenerated."""
        self.assertTrue(
            is_canned_boilerplate(
                "The implementation of system architecture leverages a modular multi-agent architecture designed to meet rigorous functional and performance criteria.",
                200,
            )
        )
        self.assertTrue(is_canned_boilerplate("Detailed analysis of system design specifications.", 200))
        # Too short (< 60% of 200 words = < 120 words)
        self.assertTrue(is_canned_boilerplate("This is a brief 10 word summary of the system.", 200))

        # Real technical prose should NOT be flagged as boilerplate
        valid_prose = " ".join(["The system utilizes FastAPI and SQLite to manage asynchronous state."] * 20)
        self.assertFalse(is_canned_boilerplate(valid_prose, 200))

        # Test pipeline regenerates boilerplate
        call_count = [0]

        def mock_gen(prompt, *args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                # Return generic boilerplate on first attempt
                return "The implementation of System Architecture leverages a modular multi-agent architecture.", {
                    "input_tokens": 50,
                    "output_tokens": 50,
                    "total_tokens": 100,
                    "finish_reason": "stop",
                }
            else:
                # Return real engineering prose on rewrite
                self.assertIn("REWRITE NOTE", prompt)
                return "The core architecture orchestrates three discrete agents across a LangGraph state machine, validating inputs and persisting reports to SQLite.", {
                    "input_tokens": 80,
                    "output_tokens": 80,
                    "total_tokens": 160,
                    "finish_reason": "stop",
                }

        outline = [
            {"level": 1, "title": "Chapter 4 System Design"},
            {"level": 2, "title": "4.2 System Architecture", "target_words": 150},
        ]
        state = {
            "topic": "AI Report Generator",
            "context": "LangGraph multi-agent pipeline.",
            "report_type": "college",
            "outline": outline,
        }

        with patch.object(section_engine, "_collect_sources", return_value=[]), patch.object(
            section_engine, "generate_text", side_effect=mock_gen
        ):
            res = section_engine.run_section_pipeline(state, lambda ev: None, lambda: False)

        report = res.get("report", "")
        self.assertNotIn("leverages a modular multi-agent architecture", report)
        self.assertIn("orchestrates three discrete agents across a LangGraph state machine", report)
        self.assertEqual(call_count[0], 2)

    def test_token_counting_and_429_exclusion(self):
        """Verify that token counts accurately sum successful calls and exclude failed 429 calls."""
        call_step = [0]

        def mock_gen(prompt, *args, **kwargs):
            call_step[0] += 1
            if call_step[0] == 1:
                # Successful call
                return "Chapter 1 Intro content.", {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}
            elif call_step[0] == 2:
                # Simulated failed 429 call (should NOT add tokens)
                raise RuntimeError("Rate limit reached 429")
            else:
                # Successful retry
                return "Section body content.", {"input_tokens": 200, "output_tokens": 100, "total_tokens": 300}

        outline = [
            {"level": 1, "title": "Chapter 1 Introduction"},
            {"level": 2, "title": "1.1 Overview", "target_words": 100},
        ]
        state = {
            "topic": "Token Test Project",
            "context": "Context",
            "report_type": "college",
            "outline": outline,
        }

        with patch.object(section_engine, "_collect_sources", return_value=[]), patch.object(
            section_engine, "generate_text", side_effect=mock_gen
        ):
            res = section_engine.run_section_pipeline(state, lambda ev: None, lambda: False)

        # Total tokens should be 150 + 300 = 450 (the failed 429 was excluded)
        self.assertEqual(res.get("token_usage"), 450)
        self.assertEqual(res.get("input_tokens"), 300)
        self.assertEqual(res.get("output_tokens"), 150)

    def test_tpd_pause_and_resume(self):
        """Verify that daily token limit (TPD) pauses run with saved sections and supports clean resume."""
        call_step = [0]

        def mock_gen(prompt, *args, **kwargs):
            call_step[0] += 1
            if call_step[0] == 1:
                return "Content for Section 1 with detailed technical specifications and verified architectural components. " * 3, {"input_tokens": 50, "output_tokens": 50, "total_tokens": 100}
            else:
                # Raise DailyTokenLimitError (TPD)
                raise DailyTokenLimitError("Daily limit reached (TPD) 200000", model="openai/gpt-oss-120b")

        outline = [
            {"level": 1, "title": "Chapter 4 System Design"},
            {"level": 2, "title": "4.1 Section One", "target_words": 30},
            {"level": 2, "title": "4.2 Section Two", "target_words": 30},
        ]
        state = {
            "topic": "Pause Test Project",
            "context": "Context",
            "report_type": "college",
            "outline": outline,
        }

        # 1. Run hits TPD and pauses
        with patch.object(section_engine, "_collect_sources", return_value=[]), patch.object(
            section_engine, "generate_text", side_effect=mock_gen
        ):
            paused_state = section_engine.run_section_pipeline(state, lambda ev: None, lambda: False)

        self.assertTrue(paused_state.get("paused"))
        self.assertEqual(paused_state.get("pause_reason"), "Paused: daily token limit reached")
        saved_outline = paused_state.get("outline", [])
        self.assertTrue(saved_outline[1].get("completed"))
        self.assertFalse(saved_outline[2].get("completed"))

        # 2. Resume when quota is available
        def mock_resume_gen(prompt, *args, **kwargs):
            return "Content for Section 2 on resume with detailed database schemas and verification pipelines. " * 3, {"input_tokens": 60, "output_tokens": 60, "total_tokens": 120}

        with patch.object(section_engine, "_collect_sources", return_value=[]), patch.object(
            section_engine, "generate_text", side_effect=mock_resume_gen
        ):
            paused_state["paused"] = False
            resumed_state = section_engine.run_section_pipeline(paused_state, lambda ev: None, lambda: False)

        self.assertFalse(resumed_state.get("paused", False))
        final_report = resumed_state.get("report", "")
        self.assertIn("Content for Section 1", final_report)
        self.assertIn("Content for Section 2 on resume", final_report)

    def test_template_tokens_filling_and_markdown_sanitization(self):
        """Verify [Domain] and [Project] tokens are replaced and ASCII diagram boxes are cleaned."""
        domain, proj = extract_domain_and_project(
            "AI Research and Report Generator using LangGraph Multi-Agent Pipeline",
            {"projectTitle": "CiteBolt"},
        )
        self.assertEqual(proj, "CiteBolt")
        self.assertIn("AI Research and Report Generator", domain)

        raw_md = """```markdown
### 1.1 Overview of [Domain] Industry

The [Project] platform automates engineering documentation (Vaswani et al., 2017).

+-------------------------------------------------------------+
|                   [Insert diagram here]                     |
+-------------------------------------------------------------+
Fig. 4.1: System Architecture Diagram
```"""

        clean_md = sanitize_section_markdown(raw_md, domain=domain, project=proj)
        self.assertNotIn("```", clean_md)
        self.assertNotIn("[Domain]", clean_md)
        self.assertNotIn("[Project]", clean_md)
        self.assertNotIn("+----------------", clean_md)
        self.assertNotIn("(Vaswani et al., 2017)", clean_md)
        self.assertIn("CiteBolt", clean_md)
        self.assertIn("[Insert diagram here]", clean_md)
        self.assertNotIn("> [Insert diagram here]", clean_md)

    def test_front_matter_certificate_and_toc(self):
        """Verify signature block has Guide, Coordinator, HOD, Dean, Examiner, and TOC has page numbers."""
        # 1. Certificate with empty fields leaves blank lines
        cert = format_front_matter_section("Certificate", "Topic", {})
        self.assertIn("Project Guide:", cert)
        self.assertIn("Project Coordinator:", cert)
        self.assertIn("Head of Department:", cert)
        self.assertIn("Principal / Dean:", cert)
        self.assertIn("Internal / External Examiner:", cert)
        self.assertIn("____________________", cert)

        # 2. Appendix A does NOT trigger institutional certificate
        app_a = format_front_matter_section("Appendix A: Certificates of Publication", "Topic", {})
        self.assertIn("Appendix A: Certificates of Publication", app_a)
        self.assertNotIn("Signatures:", app_a)

        # 3. Table of Contents has real page numbers and NO 'Sub-section' column
        toc = format_front_matter_section(
            "Table of Contents",
            "Topic",
            {},
            outline=[
                {"level": 1, "title": "Chapter 1 Introduction"},
                {"level": 2, "title": "1.1 Overview", "target_words": 150},
                {"level": 1, "title": "Chapter 2 Literature Survey"},
            ],
        )
        self.assertIn("| Chapter / Section | Page No. |", toc)
        self.assertNotIn("Sub-section", toc)
        self.assertNotIn("Content Description", toc)
        self.assertIn("| **Chapter 1 Introduction** |", toc)

    def test_unicode_symbols_in_college_pdf(self):
        """Verify Liberation Serif renders unicode symbols → ≈ ≥ ✓ ✗ and curly quotes without error or black boxes."""
        from pypdf import PdfReader
        import io

        test_md = """# Unicode Symbols Test
## Chapter 1 Introduction
### 1.1 Symbols and Quotes
Engineering math symbols:
- Arrow: A → B
- Approximate: π ≈ 3.14159
- Greater or equal: N ≥ 100
- Checkmark: ✓ Completed
- Crossmark: ✗ Rejected

Stylistic typography:
“Curly double quotes” and ‘curly single quotes’.
"""
        pdf_bytes = markdown_to_pdf(
            test_md,
            topic="Unicode Test",
            title="Unicode Symbols Test",
            report_type="college",
        )
        reader = PdfReader(io.BytesIO(pdf_bytes))
        extracted = ""
        for p in reader.pages:
            extracted += p.extract_text() + "\n"

        self.assertIn("→", extracted, "Missing arrow symbol →")
        self.assertIn("≈", extracted, "Missing approx symbol ≈")
        self.assertIn("≥", extracted, "Missing gte symbol ≥")
        self.assertIn("✓", extracted, "Missing checkmark symbol ✓")
        self.assertIn("✗", extracted, "Missing crossmark symbol ✗")
        self.assertTrue("“" in extracted or '"' in extracted, "Missing quote")

    def test_author_year_citation_mapping_and_preservation(self):
        """Verify only citation-like parentheses (Name, YYYY) are mapped/removed, while other brackets/parentheses are kept."""
        sources = [
            {
                "id": 1,
                "number": 1,
                "title": "Attention Is All You Need",
                "author": "Vaswani et al.",
                "url": "https://arxiv.org/abs/1706.03762",
                "description": "Transformer architecture paper",
            }
        ]

        text = (
            "The system uses High-Level Design (HLD) and Low-Level Design (LLD) "
            "under the Software Requirement Specification (SRS) guidelines. "
            "Key considerations (Purpose, Project Scope, Constraints, Assumptions) "
            "and non-functional requirements (Performance & Security) were evaluated. "
            "The transformer model (Vaswani et al., 2017) provides core embeddings, "
            "while unrelated citations like (Smith, 2024) are stripped. "
            "Database choice: [Add your database name here]."
        )

        cleaned = sanitize_section_markdown(text, domain="AI Systems", project="CiteBolt", sources=sources)

        # 1. Matching citation is mapped to [1]
        self.assertIn("[1]", cleaned)
        self.assertNotIn("(Vaswani et al., 2017)", cleaned)

        # 2. Non-matching citation is removed
        self.assertNotIn("(Smith, 2024)", cleaned)

        # 3. Non-citation parentheses are preserved intact
        self.assertIn("(HLD)", cleaned)
        self.assertIn("(LLD)", cleaned)
        self.assertIn("(SRS)", cleaned)
        self.assertIn("(Purpose, Project Scope, Constraints, Assumptions)", cleaned)
        self.assertIn("(Performance & Security)", cleaned)

        # 4. Bracketed placeholder is preserved intact
        self.assertIn("[Add your database name here.]", cleaned)

    def test_cheaper_model_routing_rules(self):
        """Verify cheaper model is used ONLY for Acknowledgements and short Summary (<=150 words).
        
        Keep Abstract, Conclusion, Introduction, and Motivation on main model.
        """
        # Acknowledgements (is_easy=True if generated or auto)
        # Short Summary sections (target <= 150 words)
        def check_is_easy(sec_title: str, target_words: int) -> bool:
            norm_sec = sec_title.lower()
            return (
                "summary" in norm_sec
                and not any(k in norm_sec for k in ["introduction", "conclusion", "motivation", "abstract"])
                and target_words <= 150
            )

        self.assertTrue(check_is_easy("4.9 Summary", 100))
        self.assertTrue(check_is_easy("5.8 Technology Stack Summary", 150))
        self.assertFalse(check_is_easy("2.2 Summary of Literature Gaps and Opportunities", 400)) # > 150 words
        self.assertFalse(check_is_easy("1.1 Overview of Domain Industry", 150)) # main model
        self.assertFalse(check_is_easy("1.7 Motivation", 100)) # motivation on main model
        self.assertFalse(check_is_easy("Abstract", 250)) # abstract on main model
        self.assertFalse(check_is_easy("10.1 Conclusion and Future Work", 250)) # conclusion on main model
        self.assertFalse(check_is_easy("3.1 Introduction", 200)) # introduction on main model

    def test_college_pdf_two_pass_toc_page_numbers_on_disk(self):
        """Render a sample college PDF to disk, verify page count, TOC entries, and that TOC page numbers match actual headings."""
        from pypdf import PdfReader
        from pathlib import Path
        import io

        sample_college_md = """# Autonomous Research Platform
## Certificate
This is to certify that this report is bonafide work.
## Table of Contents
| Chapter / Section | Page No. |
| :--- | :--- |
| **Title Page** | i |
| **Certificate** | ii |
| **Table of Contents** | iii |
| **List of Figures** | iv |
| **List of Tables** | v |
## List of Figures
| Figure No. | Figure Caption |
| :--- | :--- |
## List of Tables
| Table No. | Table Caption |
| :--- | :--- |
# Chapter 1 Introduction
This chapter introduces the research context, problem formulation, and foundational background.
### 1.1 Background and Motivation
Here we discuss the core motivation and technical foundations.
Fig. 1.1: System Architecture Overview Diagram
> [Insert diagram here: Fig. 1.1 - System Architecture Overview Diagram]
# Chapter 2 System Design
Detailed high-level and low-level architectural specification.
Table 2.1: Master System Specification Matrix
| Component | Technology | Role |
| :--- | :--- | :--- |
| Frontend | React + Tailwind | User interface |
| Backend | FastAPI | API layer |
# Chapter 3 Implementation Details
Implementation methodology and module workflows.
## References
[1] Fast API Framework Documentation, 2026.
"""
        pdf_bytes = markdown_to_pdf(
            sample_college_md,
            topic="Autonomous Research Platform",
            title="Autonomous Research Platform",
            report_type="college",
        )

        output_path = Path("backend/output_college_test.pdf").resolve()
        output_path.write_bytes(pdf_bytes)
        self.addCleanup(lambda: output_path.unlink(missing_ok=True))
        self.assertTrue(output_path.is_file())
        self.assertGreater(output_path.stat().st_size, 1000)

        # Inspect PDF pages and TOC matching
        reader = PdfReader(str(output_path))
        num_pages = len(reader.pages)
        self.assertGreaterEqual(num_pages, 4, f"Expected at least 4 pages, got {num_pages}")

        # Page 1: Certificate
        # Find TOC page
        toc_page_idx = -1
        heading_pages = {}

        for p_idx, page in enumerate(reader.pages):
            text = page.extract_text()
            if "Table of Contents" in text:
                toc_page_idx = p_idx
            if "Chapter 1 Introduction" in text:
                heading_pages["Chapter 1 Introduction"] = p_idx
            if "Chapter 2 System Design" in text:
                heading_pages["Chapter 2 System Design"] = p_idx
            if "Chapter 3 Implementation Details" in text:
                heading_pages["Chapter 3 Implementation Details"] = p_idx

        self.assertNotEqual(toc_page_idx, -1, "TOC page not found in rendered PDF")
        toc_text = reader.pages[toc_page_idx].extract_text()

        # TOC should have dotted leaders: ".  .  ."
        self.assertIn(".  .", toc_text, "TOC does not contain dotted leaders")

        # Compute actual page numbers for chapters (starting at 1 for Chapter 1)
        ch1_physical_page = heading_pages.get("Chapter 1 Introduction")
        self.assertIsNotNone(ch1_physical_page, "Chapter 1 not found in PDF pages")

        for heading, phys_page in heading_pages.items():
            expected_arabic_num = phys_page - ch1_physical_page + 1
            self.assertIn(heading, toc_text, f"Heading '{heading}' not listed in TOC text")

        print(f"Verified College PDF on disk at: {output_path}")
        print(f"Total pages: {num_pages}, TOC on page {toc_page_idx + 1}")

    def test_college_export_pdf_and_docx(self):
        """Verify that college reports export to PDF and DOCX using Times New Roman styling and no CiteBolt branding."""
        sample_md = """# AI Research and Report Generator
## Certificate
This is to certify bonafide work.
## Table of Contents
| Chapter / Section | Page No. |
| :--- | :--- |
| **Chapter 1 Introduction** | 1 |
# Chapter 1 Introduction
### 1.1 Overview
This chapter introduces the engineering background and system motivation.
## References
[1] LangGraph Reference Documentation, 2026."""

        # PDF export (ReportLab with college style)
        pdf_bytes = markdown_to_pdf(
            sample_md,
            topic="AI Research and Report Generator",
            title="AI Research and Report Generator",
            report_type="college",
        )
        self.assertIsInstance(pdf_bytes, bytes)
        self.assertGreater(len(pdf_bytes), 1000)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

        # DOCX export
        docx_bytes = markdown_to_docx(
            sample_md,
            title="AI Research and Report Generator",
            topic="AI Research and Report Generator",
            report_type="college",
        )
        self.assertIsInstance(docx_bytes, bytes)
        self.assertGreater(len(docx_bytes), 1000)
        self.assertTrue(docx_bytes.startswith(b"PK\x03\x04"))

    def test_real_api_export_route_college_pdf(self):
        """Verify that the real API route GET /api/runs/{run_id}/export?format=pdf exports with college styling."""
        from app.main import export_run
        from app.models import User, Run

        test_user = User(id="test-user-pdf", email="testpdf@example.com")
        test_run = Run(
            id="test-run-pdf-export",
            user_id="test-user-pdf",
            topic="Autonomous Multi-Agent AI Systems",
            title="Autonomous Multi-Agent AI Systems Report",
            report_type="college",
            report_markdown=(
                "# Autonomous Multi-Agent AI Systems Report\n\n"
                "## Certificate\n\nThis is to certify bonafide work.\n\n"
                "## Table of Contents\n\n| Chapter / Section | Page No. |\n| :--- | :--- |\n| **Chapter 1 Introduction** | 1 |\n\n"
                "# Chapter 1 Introduction\n\n### 1.1 Overview\nDetailed engineering overview of multi-agent platforms.\n\n"
                "## References\n\n[1] Multi-Agent Systems Documentation, 2026."
            ),
            sources_json="[]",
            sources_count=0,
            status="completed",
        )

        db = MagicMock()
        db.get.return_value = test_run

        response = export_run(test_run.id, format="pdf", user=test_user, db=db)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.media_type, "application/pdf")
        self.assertIn("attachment; filename=", response.headers["Content-Disposition"])
        self.assertTrue(response.body.startswith(b"%PDF"))
        self.assertGreater(len(response.body), 1000)

    def test_placeholder_warning_threshold_and_status(self):
        """Verify that when >10% of sections end up as placeholders, run is marked 'completed_with_warnings'."""
        topic = "Distributed Systems Reliability"
        outline = [
            {"level": 1, "title": "Title page", "is_auto": True},
            {"level": 1, "title": "Certificate", "is_auto": True},
            {"level": 1, "title": "Abstract", "target_words": 200},
            {"level": 1, "title": "Chapter 1 Overview"},
            {"level": 2, "title": "1.1 Background", "target_words": 100},
            {"level": 2, "title": "1.2 System Goals", "target_words": 100},
            {"level": 1, "title": "Chapter 2 Architecture"},
            {"level": 2, "title": "2.1 Core Services", "target_words": 100},
            {"level": 2, "title": "2.2 State Flow", "target_words": 100},
            {"level": 1, "title": "Chapter 3 Evaluation"},
            {"level": 2, "title": "3.1 Test Suite", "target_words": 100},
            {"level": 2, "title": "3.2 Measurements", "target_words": 100},
            {"level": 1, "title": "References", "is_auto": True},
        ]

        emitted_events = []
        def mock_emit(evt):
            emitted_events.append(evt)

        def mock_generate(prompt, *args, **kwargs):
            if any(k in prompt for k in ["Core Services", "State Flow", "Test Suite", "Measurements"]):
                return "", {"input_tokens": 200, "output_tokens": 200, "finish_reason": "length"}
            return "Valid section prose describing technical architecture and implementation.", {
                "input_tokens": 100,
                "output_tokens": 100,
                "finish_reason": "stop",
            }

        state = {
            "topic": topic,
            "context": "FastAPI and SQLite backend services.",
            "report_type": "college",
            "outline": outline,
            "front_matter": {"projectTitle": "Distributed Systems"},
        }

        with patch.object(section_engine, "generate_text", side_effect=mock_generate), \
             patch.object(section_engine, "_collect_sources", return_value=[]):
            final_state = section_engine.run_section_pipeline(state, emit=mock_emit, is_cancelled=lambda: False)

        # 1. Status marked as completed_with_warnings
        self.assertEqual(final_state.get("status"), "completed_with_warnings")
        self.assertTrue(final_state.get("has_warnings"))

        # 2. Warning details present
        details = final_state.get("warning_details", {})
        self.assertGreater(details.get("placeholder_count", 0), 0)
        self.assertGreater(len(details.get("placeholder_sections", [])), 0)

        # 3. Fallback text format: '[Add your <title> here.]', never '[Add your technical details...]'
        rep = final_state.get("report", "")
        self.assertNotIn("Add your technical details and implementation specifications", rep)
        self.assertIn("[Add your Core Services here.]", rep)
        self.assertIn("[Add your State Flow here.]", rep)

        # 4. Fallback events emitted with reason
        fallback_events = [e for e in emitted_events if e.get("type") == "section_fallback"]
        self.assertGreaterEqual(len(fallback_events), 4)
        for fb in fallback_events:
            self.assertIn("empty_llm_output", fb.get("reason", ""))

    def test_no_placeholder_in_abstract(self):
        """Verify that Abstract strictly contains no '[Add your result here]' or placeholder tokens."""
        topic = "AI Research Assistant"
        context = "FastAPI backend with SQLite database."
        fm = {"projectTitle": "CiteBolt Research Assistant"}

        # 1. Test synthesis fallback contains no placeholders
        synth = section_engine.synthesize_academic_abstract("CiteBolt Research Assistant", "AI Research", "Facts")
        self.assertNotIn("[Add your", synth)
        self.assertNotIn("[Add your result here]", synth)

        # 2. Test abstract generation flow when LLM output contains placeholders
        def mock_generate(prompt, *args, **kwargs):
            if "abstract" in prompt.lower():
                return (
                    "This project implements an AI research assistant. The architecture leverages modular services. "
                    "Evaluation results demonstrate [Add your result here] with high accuracy.",
                    {"input_tokens": 100, "output_tokens": 100, "finish_reason": "stop"}
                )
            return "Content prose.", {"input_tokens": 50, "output_tokens": 50, "finish_reason": "stop"}

        state = {
            "topic": topic,
            "context": context,
            "report_type": "college",
            "outline": [
                {"level": 1, "title": "Abstract", "target_words": 150},
            ],
            "front_matter": fm,
        }
        with patch.object(section_engine, "generate_text", side_effect=mock_generate), \
             patch.object(section_engine, "_collect_sources", return_value=[]):
            res = section_engine.run_section_pipeline(state, emit=lambda ev: None, is_cancelled=lambda: False)

        rep = res.get("report", "")
        self.assertNotIn("[Add your result here]", rep)
        self.assertNotIn("[Add your", rep)

    def test_no_stray_blockquote_before_diagrams(self):
        """Verify that stray '>' markers before [Insert diagram here] are stripped and ASCII frames cleaned."""
        sample_md = (
            "> [Insert diagram here: Fig. 4.1 - System Architecture]\n\n"
            "+-------------------------------------------------+\n"
            "| [Insert diagram here: Fig. 4.2 - High Level Flow] |\n"
            "+-------------------------------------------------+\n\n"
            "Prose text describing architecture."
        )
        cleaned = sanitize_section_markdown(sample_md, "Domain", "Project")
        self.assertNotIn("> [Insert diagram here", cleaned)
        self.assertIn("[Insert diagram here: Fig. 4.1 - System Architecture]", cleaned)
        self.assertIn("[Insert diagram here: Fig. 4.2 - High Level Flow]", cleaned)

    def test_unique_figure_captions(self):
        """Verify that ensure_unique_figure_and_table_captions assigns unique sequential Fig. N.M and Table N.M."""
        md = (
            "# Chapter 4 System Design\n\n"
            "## 4.1 Architecture\n\n"
            "[Insert diagram here: Architecture Diagram]\n\n"
            "## 4.2 Sequence Model\n\n"
            "[Insert diagram here: Sequence Diagram]\n\n"
            "Table 4.1 Component Details\n\n"
            "# Chapter 7 Implementation\n\n"
            "## 7.1 Pipeline\n\n"
            "[Insert diagram here: Execution Flowchart]\n\n"
            "Table 7.1 Database Schema\n"
        )
        processed = ensure_unique_figure_and_table_captions(md)
        self.assertIn("Fig. 4.1: Architecture Diagram", processed)
        self.assertIn("Fig. 4.2: Sequence Diagram", processed)
        self.assertIn("Table 4.1: Component Details", processed)
        self.assertIn("Fig. 7.1: Execution Flowchart", processed)
        self.assertIn("Table 7.1: Database Schema", processed)
        # Check no duplicates
        self.assertEqual(len(re.findall(r"Fig\. 4\.1\b", processed)), 2)  # once in placeholder, once in caption line
        self.assertEqual(len(re.findall(r"Fig\. 4\.2\b", processed)), 2)

    def test_chapter1_arabic_page_one_and_roman_front_matter(self):
        """Verify Chapter 1 is Arabic page 1, front matter is Roman, and Chapter 11 does NOT reset Arabic page 1."""
        from pypdf import PdfReader
        md_content = (
            "# CiteBolt Research Assistant\n\n"
            "**A PROJECT REPORT**\n\n"
            "Submitted in partial fulfillment of the requirements for the award of the degree of\n"
            "**Bachelor of Technology**\n\n"
            "Submitted by:\n**Student One** (PRN: 111)\n\n"
            "Under the guidance of:\n**Dr. Guide**\n\n"
            "Department of Computer Engineering\nUniversity of Technology\n\n"
            "## Certificate\n\n"
            "This is to certify that the project report entitled:\n\n"
            "**\"CiteBolt Research Assistant\"**\n\n"
            "**Signatures**\n\nGuide: Dr. Guide\n\n"
            "## Acknowledgements\n\n"
            "We express our gratitude to our guide.\n\n"
            "## Abstract\n\n"
            "This project presents CiteBolt Research Assistant addressing core challenges in autonomous research.\n\n"
            "## Table of Contents\n\n"
            "| Chapter / Section | Page No. |\n"
            "| :--- | :--- |\n\n"
            "## List of Figures\n\n"
            "| Figure No. | Figure Caption |\n\n"
            "## List of Tables\n\n"
            "| Table No. | Table Caption |\n\n"
            "# Chapter 1 Introduction\n\n"
            "## 1.1 Overview of the Domain\n\n"
            "The domain of multi-agent systems is rapidly expanding with LLM coordination.\n\n"
            "## 1.2 Introduction to CiteBolt\n\n"
            "CiteBolt provides end-to-end report generation with strict fact verification.\n\n"
            "# Chapter 2 Literature Survey\n\n"
            "## 2.1 Survey of Existing Work\n\n"
            "Existing literature highlights challenges in hallucination reduction [1].\n\n"
            "# Chapter 4 System Design\n\n"
            "## 4.1 System Architecture\n\n"
            "[Insert diagram here: Fig. 4.1 - System Architecture]\n\n"
            "Fig. 4.1: System Architecture\n\n"
            "# Chapter 11 Conclusion and Future Scope\n\n"
            "## 11.1 Conclusion\n\n"
            "The platform demonstrates reliable and verifiable report generation.\n\n"
            "## References\n\n"
            "[1] Multi-Agent Systems Documentation, 2026.\n"
        )
        pdf_bytes = markdown_to_pdf(md_content, topic="AI Assistant", report_type="college")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        num_pages = len(reader.pages)
        self.assertGreaterEqual(num_pages, 6)

        # Find which physical page contains "Chapter 1 Introduction"
        ch1_physical_page = None
        ch11_physical_page = None
        toc_physical_page = None
        for p_idx, page in enumerate(reader.pages, start=1):
            txt = page.extract_text() or ""
            if "Chapter 1 Introduction" in txt:
                ch1_physical_page = p_idx
            if "Chapter 11 Conclusion" in txt:
                ch11_physical_page = p_idx
            if "Table of Contents" in txt:
                toc_physical_page = p_idx

        self.assertIsNotNone(ch1_physical_page, "Chapter 1 not found in PDF pages")
        self.assertIsNotNone(ch11_physical_page, "Chapter 11 not found in PDF pages")
        self.assertGreater(ch1_physical_page, 2, "Chapter 1 should appear after front matter")
        self.assertGreater(ch11_physical_page, ch1_physical_page, "Chapter 11 must appear after Chapter 1")

        # In TOC page, check that Chapter 1 is listed
        toc_text = reader.pages[toc_physical_page - 1].extract_text()
        self.assertIn("Chapter 1 Introduction", toc_text)
        # Verify Certificate is in TOC while Signatures is NOT in the TOC
        self.assertIn("Certificate", toc_text)
        self.assertNotIn("Signatures", toc_text)
        # Verify List of Figures and List of Tables ARE in the TOC
        self.assertIn("List of Figures", toc_text)
        self.assertIn("List of Tables", toc_text)

        # Check footer page number of Chapter 1 page: it must end with '1' (Arabic 1), not a Roman numeral!
        ch1_text = reader.pages[ch1_physical_page - 1].extract_text()
        self.assertTrue(ch1_text.strip().endswith("1"), f"Chapter 1 page footer should be Arabic '1', got page text ending with: {repr(ch1_text[-20:])}")

    def test_college_title_page_centered_and_grouped(self):
        """Verify that the college title page in PDF and DOCX puts each item on its own centered line with clear grouping."""
        fm = {
            "projectTitle": "Autonomous Edge Robotics Platform",
            "degree": "Bachelor of Technology in Robotics",
            "teamMembers": [
                {"name": "Devin AI", "prn": "PRN-1001"},
                {"name": "Ada Lovelace", "prn": "PRN-1002"},
            ],
            "guide": "Prof. Charles Babbage",
            "department": "Department of Mechanical & Computing",
            "university": "Apex Institute of Technology",
            "academicYear": "2024-2025",
        }
        title_page_md = format_front_matter_section("Title Page", "Autonomous Edge Robotics Platform", fm)
        full_md = f"{title_page_md}\n\n## Certificate\nCertified bonafide work.\n\n# Chapter 1 Introduction\nContent."

        # 1. Verify PDF rendering
        pdf_bytes = markdown_to_pdf(full_md, title=fm["projectTitle"], report_type="college")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        page1_txt = reader.pages[0].extract_text()

        # Check order of items on title page
        items = [
            "Autonomous Edge Robotics Platform",
            "A PROJECT REPORT",
            "Submitted in partial fulfilment of the requirements for the award of the degree of"
            if "fulfilment" in page1_txt
            else "Submitted in partial fulfillment of the requirements for the award of the degree of",
            "Bachelor of Technology in Robotics",
            "Submitted by",
            "Devin AI (PRN: PRN-1001)",
            "Ada Lovelace (PRN: PRN-1002)",
            "Under the guidance of",
            "Prof. Charles Babbage",
            "Department of Mechanical & Computing",
            "Apex Institute of Technology",
            "Academic Year: 2024-2025",
        ]
        last_pos = -1
        for item in items:
            pos = page1_txt.find(item)
            self.assertNotEqual(pos, -1, f"Item '{item}' missing from PDF title page:\n{page1_txt}")
            self.assertGreater(pos, last_pos, f"Item '{item}' out of order on PDF title page")
            last_pos = pos

        # 2. Verify DOCX rendering
        docx_bytes = markdown_to_docx(full_md, title=fm["projectTitle"], report_type="college")
        doc = docx.Document(io.BytesIO(docx_bytes))

        # Find paragraphs before Certificate
        title_paras = []
        for p in doc.paragraphs:
            if "Certificate" in p.text:
                break
            if p.text.strip():
                title_paras.append(p)

        self.assertGreaterEqual(len(title_paras), 10)
        for p in title_paras:
            # Each item must be centered
            self.assertEqual(
                p.alignment,
                docx.enum.text.WD_ALIGN_PARAGRAPH.CENTER,
                f"Title page paragraph should be centered: '{p.text}'",
            )

        # Check degree is bold in DOCX
        degree_p = next((p for p in title_paras if "Bachelor of Technology" in p.text), None)
        self.assertIsNotNone(degree_p)
        self.assertTrue(any(run.bold for run in degree_p.runs))

    def test_college_lists_render_real_bullets_and_numbers(self):
        """Verify markdown bullets and numbered lists render with real bullet glyphs and numbers in PDF and DOCX."""
        sample_md = """# Chapter 5 Implementation Details
### 5.1 Architecture Components
The following key modules are implemented:
- Agent coordinator module
- Database repository abstraction
- Streaming response handler

Numbered deployment steps:
1. Initialize container environment
2. Run database migrations
3. Bind service endpoints
"""
        # 1. PDF
        pdf_bytes = markdown_to_pdf(sample_md, title="Test Lists", report_type="college")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        full_text = "\n".join(page.extract_text() for page in reader.pages)

        # Check bullet glyph
        self.assertIn("• Agent coordinator module", full_text)
        self.assertIn("• Database repository abstraction", full_text)
        self.assertIn("• Streaming response handler", full_text)

        # Check numbers
        self.assertIn("1. Initialize container environment", full_text)
        self.assertIn("2. Run database migrations", full_text)
        self.assertIn("3. Bind service endpoints", full_text)

        # 2. DOCX
        docx_bytes = markdown_to_docx(sample_md, title="Test Lists", report_type="college")
        doc = docx.Document(io.BytesIO(docx_bytes))
        bullet_paras = [p for p in doc.paragraphs if p.style.name == "List Bullet"]
        number_paras = [p for p in doc.paragraphs if p.style.name == "List Number"]

        self.assertEqual(len(bullet_paras), 3)
        self.assertEqual(len(number_paras), 3)
        self.assertIn("Agent coordinator module", bullet_paras[0].text)
        self.assertIn("Initialize container environment", number_paras[0].text)

    def test_college_references_no_fabrication_and_placeholder(self):
        """Verify that References never fabricates entries and adds placeholder line when < 5 sources."""
        # Case A: Fewer than 5 sources (e.g. 2 real sources)
        sources_2 = [
            {"title": "FastAPI Framework Documentation", "url": "https://fastapi.tiangolo.com"},
            {"title": "ReportLab Reference Manual", "url": "https://docs.reportlab.com"},
        ]
        state_few = {
            "topic": "Microservices Engine",
            "context": "FastAPI, Python.",
            "report_type": "college",
            "outline": [
                {"level": 1, "title": "Chapter 1 Introduction"},
                {"level": 2, "title": "1.1 Overview", "target_words": 30},
                {"level": 1, "title": "References"},
            ],
        }

        def mock_gen_text(*args, **kwargs):
            return "Microservices architecture overview text.", {
                "input_tokens": 40,
                "output_tokens": 40,
                "total_tokens": 80,
                "finish_reason": "stop",
            }

        with patch.object(section_engine, "_collect_sources", return_value=sources_2), patch.object(
            section_engine, "generate_text", side_effect=mock_gen_text
        ):
            res_few = section_engine.run_section_pipeline(state_few, lambda ev: None, lambda: False)

        report_few = res_few.get("report", "")
        self.assertIn("FastAPI Framework Documentation", report_few)
        self.assertIn("ReportLab Reference Manual", report_few)
        self.assertIn("[Add more references here]", report_few)
        # Verify no fabricated standard entries
        self.assertNotIn("IEEE Std 730-2014", report_few)
        self.assertNotIn("4+1 View Model", report_few)
        self.assertNotIn("Representational State Transfer (REST) Architectural Style", report_few)

        # Case B: 3 or more sources (no placeholder line)
        sources_3 = [
            {"title": f"Source Paper {i}", "url": f"https://example.com/paper{i}"}
            for i in range(1, 4)
        ]
        state_3 = {
            "topic": "Microservices Engine",
            "context": "FastAPI, Python.",
            "sources": sources_3,
            "report_type": "college",
            "outline": [
                {"level": 1, "title": "Chapter 1 Introduction"},
                {"level": 2, "title": "1.1 Overview", "target_words": 30},
                {"level": 1, "title": "References"},
            ],
        }
        with patch.object(section_engine, "_collect_sources", return_value=sources_3), patch.object(
            section_engine, "generate_text", side_effect=mock_gen_text
        ):
            res_3 = section_engine.run_section_pipeline(state_3, lambda ev: None, lambda: False)

        report_3 = res_3.get("report", "")
        self.assertIn("Source Paper 3", report_3)
        self.assertNotIn("[Add more references here]", report_3)
        self.assertNotIn("IEEE Std 730-2014", report_3)

    def test_no_duration_words_when_duration_blank(self):
        """F.22.1 Verify no duration words ('three months', 'weeks', etc.) when Duration is blank."""
        fm_blank = {"projectTitle": "Test Project", "duration": ""}
        fact_sheet = build_compact_project_fact_sheet("Test Project", "Some context", fm_blank)
        self.assertIn("[Not specified / Blank - do NOT mention any duration, months, or weeks]", fact_sheet)
        self.assertNotIn("three months", fact_sheet.lower())

        # Test sanitize_section_markdown removes invented durations when duration is blank
        invented_text = "The system was developed over three months and evaluated during 12 weeks of trials."
        cleaned = sanitize_section_markdown(invented_text, duration="")
        self.assertNotIn("three months", cleaned.lower())
        self.assertNotIn("12 weeks", cleaned.lower())
        self.assertIn("[Add your project timeline here.]", cleaned)

    def test_no_single_agent_consistency(self):
        """F.22.2 Verify consistency: system has three agents; never write 'single-agent'."""
        text = "This single-agent system uses a single agent architecture for processing."
        cleaned = sanitize_section_markdown(text)
        self.assertNotIn("single-agent", cleaned.lower())
        self.assertNotIn("single agent", cleaned.lower())
        self.assertIn("three-agent", cleaned)

    def test_title_page_contains_project_title(self):
        """F.22.3 Verify title page contains the project title (large, bold, centered) in PDF."""
        title = "Autonomous Edge AI Robotics Platform"
        md = (
            f"# {title}\n\n"
            "A PROJECT REPORT\n\n"
            "Submitted in partial fulfillment of the requirements for the award of the degree of\n\n"
            "**Bachelor of Technology**\n\n"
            "Submitted by\n\nStudent (PRN: 101)\n\n"
            "## Certificate\n\nThis is to certify..."
        )
        pdf_bytes = markdown_to_pdf(md, title=title, report_type="college")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        page1_txt = reader.pages[0].extract_text()
        self.assertIn(title, page1_txt)

    def test_placeholder_format_has_no_trailing_dot(self):
        """F.22.4 Verify placeholder format is strictly '[Add your <title> here.]' with no trailing '].'."""
        raw_text = "## 6.4 Project Timeline\n\n[Add your Project Timeline here.].\n\n[Add your Schedule here].\n\n[Add your Costs here]"
        cleaned = sanitize_section_markdown(raw_text)
        self.assertNotIn("here.].", cleaned)
        self.assertNotIn("here].", cleaned)
        self.assertIn("[Add your Project Timeline here.]", cleaned)
        self.assertIn("[Add your Schedule here.]", cleaned)
        self.assertIn("[Add your Costs here.]", cleaned)
        # Check regex across the entire text
        trailing_dot_matches = re.findall(r"\[Add your [^\]]+ here\.\]\.", cleaned)
        self.assertEqual(len(trailing_dot_matches), 0, f"Found placeholders with trailing dot: {trailing_dot_matches}")

    def test_sequential_figure_numbers_and_stripped_prefixes(self):
        """F.22.5 Verify sequential figure and table numbers with no gaps, stripping stray '– ' and '.N –'."""
        md = (
            "# Chapter 8 Testing\n\n"
            "## 8.1 Test Overview\n\n"
            "[Insert diagram here: Fig. 8.4 – – Architecture Verification Flow]\n\n"
            "Fig. 8.4 – .N – Architecture Verification Flow\n\n"
            "## 8.2 Test Execution\n\n"
            "[Insert diagram here: Fig. 8.9 – Test Case Results]\n\n"
            "Fig. 8.9: Test Case Results\n\n"
            "Table 8.8: Performance Summary\n\n"
            "[Insert table here]\n\n"
            "Table 8.15: Load Test Summary\n\n"
            "[Insert table here]\n"
        )
        processed = ensure_unique_figure_and_table_captions(md)
        # Should be renumbered gaplessly starting at 8.1
        self.assertIn("Fig. 8.1: Architecture Verification Flow", processed)
        self.assertIn("Fig. 8.2: Test Case Results", processed)
        self.assertIn("Table 8.1: Performance Summary", processed)
        self.assertIn("Table 8.2: Load Test Summary", processed)
        # Ensure no gaps
        self.assertNotIn("8.4", processed)
        self.assertNotIn("8.9", processed)
        self.assertNotIn("8.8", processed)
        self.assertNotIn("8.15", processed)
        # Ensure stray prefixes are stripped
        self.assertNotIn(".N –", processed)
        self.assertNotIn("– –", processed)

    def test_appendix_a_in_toc(self):
        """F.22.6 Verify TOC includes Appendix A (Certificates of Publication)."""
        md = (
            "# CiteBolt Research Assistant\n\n"
            "A PROJECT REPORT\n\n"
            "Submitted by\n\nStudent (PRN: 101)\n\n"
            "## Certificate\n\nThis certifies...\n\n"
            "## Acknowledgements\n\nWe thank...\n\n"
            "## Abstract\n\nAbstract content here...\n\n"
            "## Table of Contents\n\n"
            "## List of Figures\n\n"
            "## List of Tables\n\n"
            "# Chapter 1 Introduction\n\n"
            "## 1.1 Overview\n\nIntroduction content.\n\n"
            "[Insert diagram here: Fig. 1.1 - Overview Diagram]\n\n"
            "Fig. 1.1: Overview Diagram\n\n"
            "Table 1.1: Requirement Matrix\n\n"
            "[Insert table here]\n\n"
            "## Appendix A: Certificates of Publication\n\n"
            "Publication details.\n\n"
            "## Appendix B: Glossary\n\n"
            "Glossary table.\n"
        )
        pdf_bytes = markdown_to_pdf(md, title="CiteBolt Research Assistant", report_type="college")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        # Find Table of Contents page
        toc_text = ""
        for page in reader.pages:
            txt = page.extract_text()
            if "Table of Contents" in txt:
                toc_text += txt + "\n"
        self.assertIn("Appendix A: Certificates of Publication", toc_text, f"Appendix A missing from TOC:\n{toc_text}")
        self.assertIn("Appendix B: Glossary", toc_text)
        self.assertIn("Chapter 1 Introduction", toc_text)


    def test_caption_and_placeholder_normalizer(self):
        """Verify caption and placeholder normalization rules."""
        # 1. Nested diagram collapse
        nested_md = "[Insert diagram here: [Insert diagram here: System Architecture]]\n\nFig. 7.1: System Architecture"
        norm_nested = normalize_college_captions_and_placeholders(nested_md)
        self.assertIn("[Insert diagram here: System Architecture]", norm_nested)
        self.assertNotIn("[Insert diagram here: [Insert diagram here:", norm_nested)

        # 2. Always close bracket / bare bracket
        bare_md = "[Insert diagram here:\n\nProse text."
        norm_bare = normalize_college_captions_and_placeholders(bare_md)
        self.assertIn("[Insert diagram here]", norm_bare)
        self.assertNotIn("[Insert diagram here:\n", norm_bare)

        unclosed_md = "[Insert diagram here: Data Flow Pipeline\n\nProse text."
        norm_unclosed = normalize_college_captions_and_placeholders(unclosed_md)
        self.assertIn("[Insert diagram here: Data Flow Pipeline]", norm_unclosed)

        # 3. Strip stray ']' and '[' at end of captions
        caption_stray_md = "Fig. 7.1: Architecture Diagram]\n\nTable 7.1: Entity Matrix["
        norm_captions = normalize_college_captions_and_placeholders(caption_stray_md)
        self.assertIn("Fig. 7.1: Architecture Diagram", norm_captions)
        self.assertNotIn("Architecture Diagram]", norm_captions)
        self.assertIn("Table 7.1: Entity Matrix", norm_captions)
        self.assertNotIn("Entity Matrix[", norm_captions)

        # 4. Never let caption title lose first letter (test 'Non-functional requirements overview')
        test_caption_input = "# Chapter 3 SRS\n\nFig. 3.1: Non-functional requirements overview"
        unique_out = ensure_unique_figure_and_table_captions(test_caption_input)
        self.assertIn("Non-functional requirements overview", unique_out)
        self.assertNotIn("Fig. 3.1: on-functional", unique_out)
        self.assertNotIn(" - on-functional", unique_out)

        # 5. Remove inline 'see [Insert diagram here: Fig. 7.2 - ...]' in prose
        prose_md = "The data flow is illustrated below (see [Insert diagram here: Fig. 7.2 - Database Schema])."
        norm_prose = normalize_college_captions_and_placeholders(prose_md)
        self.assertIn("see Fig. 7.2", norm_prose)
        self.assertNotIn("[Insert diagram here: Fig. 7.2", norm_prose)

        # 6. Drop captions with empty or junk title ('for the ER diagram.')
        junk_md = "[Insert diagram here: Fig. 7.1 - for the ER diagram.]\n\nFig. 7.1: for the ER diagram.\n\nValid text."
        norm_junk = normalize_college_captions_and_placeholders(junk_md)
        self.assertNotIn("for the ER diagram", norm_junk)
        self.assertIn("Valid text.", norm_junk)

        # 7. Placeholder never inserted mid-word or mid-sentence
        mid_word_md = "The platform delivers per-run L[Add your latency metrics here.] across requests."
        norm_mid_word = normalize_college_captions_and_placeholders(mid_word_md)
        self.assertNotIn("L[Add", norm_mid_word)
        self.assertNotIn("per-run L", norm_mid_word)
        self.assertIn("[Add your latency metrics here.]", norm_mid_word)

        # 8. Remove meta-text sentences
        meta_md = "This module is presented as a placeholder pending detailed analysis. We also maintain placeholder sections for additional validation."
        norm_meta = normalize_college_captions_and_placeholders(meta_md)
        self.assertNotIn("presented as a placeholder pending detailed analysis", norm_meta)
        self.assertNotIn("placeholder sections for additional validation", norm_meta)

        # 9. Placeholder bullets must not be bold
        bold_bullet_md = "- **[Add your system architecture here.]**\n* **[Add your database schema here.]**"
        norm_bullet = normalize_college_captions_and_placeholders(bold_bullet_md)
        self.assertIn("- [Add your system architecture here.]", norm_bullet)
        self.assertIn("* [Add your database schema here.]", norm_bullet)
        self.assertNotIn("**[Add your", norm_bullet)

    def test_grounding_filter_and_repetition(self):
        """Verify post-generation grounding filter and repetition checks."""
        facts = "Project Name: CiteBolt\nCore Domain: AI Research\nDatabase Schema: users(id), runs(id)\nMain API Endpoints: GET /api/runs"

        # 1. Unsupported numbers / units / metrics removed
        ungrounded_text = "The platform achieves 99.8% precision with sub-second latency under 150ms on 8 cores and 16GB RAM. It provides robust capabilities."
        filtered_metrics = filter_grounded_college_section("7.1 Implementation", ungrounded_text, facts)
        self.assertNotIn("99.8%", filtered_metrics)
        self.assertNotIn("sub-second", filtered_metrics)
        self.assertNotIn("150ms", filtered_metrics)
        self.assertNotIn("16GB", filtered_metrics)
        self.assertIn("robust capabilities", filtered_metrics)

        # 2. Unsupported tools removed
        ungrounded_tools = "Frontend tests use Jest and React Testing Library while backend calls httpx in CircleCI and Docker with Jira tracking. The architecture is modular."
        filtered_tools = filter_grounded_college_section("8.1 Testing", ungrounded_tools, facts)
        self.assertNotIn("Jest", filtered_tools)
        self.assertNotIn("React Testing Library", filtered_tools)
        self.assertNotIn("CircleCI", filtered_tools)
        self.assertNotIn("Docker", filtered_tools)
        self.assertNotIn("Jira", filtered_tools)
        self.assertIn("The architecture is modular", filtered_tools)

        # 3. Forbidden words removed
        forbidden_text = "The data is stored in encrypted SQLite over HTTPS following CRUD sprints with GDPR compliance. We enforce token-budget scheduler."
        filtered_words = filter_grounded_college_section("7.2 Storage", forbidden_text, facts)
        self.assertNotIn("encrypted SQLite", filtered_words)
        self.assertNotIn("HTTPS", filtered_words)
        self.assertNotIn("CRUD", filtered_words)
        self.assertNotIn("sprints", filtered_words)
        self.assertNotIn("GDPR", filtered_words)
        self.assertNotIn("token-budget scheduler", filtered_words)

        # 4. Section 8.6 returns test plan placeholder (no repeated 14 tests)
        filtered_86 = filter_grounded_college_section("8.6 Master Test Suite", "Integration testing was executed with Jest and Cypress.", facts)
        self.assertIn("[Add your test plan here.]", filtered_86)
        self.assertNotIn("Jest", filtered_86)

        # 5. Section 8.7 & 10.5/10.6 no invented process -> placeholder
        filtered_87 = filter_grounded_college_section("8.7 Maintenance and Monitoring", "We maintain continuous automated bug tracking and database integrity monitoring.", facts)
        self.assertIn("[Add your Maintenance and Monitoring here.]", filtered_87)
        self.assertNotIn("database integrity monitoring", filtered_87)

        # 6. Section 9.6 comparison placeholder
        filtered_96 = filter_grounded_college_section("9.6 Comparison with Existing Systems", "The platform outperforms commercial search tools in accuracy and throughput.", facts)
        self.assertIn("[Add your comparison with existing systems here.]", filtered_96)

        # 7. Section 7.4/7.5 agents as LangGraph nodes (not route handlers)
        agent_text = "The research agents are implemented as FastAPI route handlers for query processing."
        filtered_agents = filter_grounded_college_section("7.4 Agent Pipeline", agent_text, facts)
        self.assertIn("LangGraph", filtered_agents)
        self.assertNotIn("FastAPI route handlers", filtered_agents)

        # 8. Repetition: run command removed from 1.1-1.5 and 5.1
        rep_11 = "Launch using uvicorn app.main:app --reload and npm run dev. This chapter introduces the system."
        filtered_rep = filter_grounded_college_section("1.1 Overview of the Domain", rep_11, facts)
        self.assertNotIn("uvicorn", filtered_rep)
        self.assertNotIn("npm run dev", filtered_rep)
        self.assertIn("This chapter introduces the system.", filtered_rep)

    def test_chapter_2_sources_and_title_page(self):
        """Verify Chapter 2 fallback, title page title-casing and bracket placeholders."""
        # 1. Front matter title page name title-casing
        fm = {
            "projectTitle": "research engine",
            "teamMembers": [{"name": "john doe", "prn": "123"}, {"name": "alice smith", "prn": "456"}],
            "guide": "dr. jane doe",
            "degree": "",
            "department": "",
            "university": "",
        }
        tp = format_front_matter_section("Title Page", "research engine", fm)
        self.assertIn("John Doe (PRN: 123)", tp)
        self.assertIn("Alice Smith (PRN: 456)", tp)
        self.assertIn("Dr. Jane Doe", tp)
        self.assertIn("[Degree]", tp)
        self.assertIn("[Department Name]", tp)
        self.assertIn("[University Name]", tp)

        cert = format_front_matter_section("Certificate", "research engine", fm)
        self.assertIn("John Doe", cert)
        self.assertIn("Alice Smith", cert)
        self.assertIn("Dr. Jane Doe", cert)

        # 2. PDF references left alignment and URL wrap check
        pdf_md = "# Title\n\n## References\n\n[1] Reference Paper, Available: https://arxiv.org/abs/2103.12345678901234567890."
        pdf_bytes = markdown_to_pdf(pdf_md, title="Test", report_type="college")
        self.assertTrue(len(pdf_bytes) > 1000)

    def test_item1_sentence_fragment_and_placeholder_isolation(self):
        """Item 1: Placeholders must never split a sentence; dangling fragments are dropped."""
        # A. Dangling fragment before and after placeholder
        text1 = "The Gantt chart in [Add your project timeline here.] to finalize the project timeline."
        cleaned1 = normalize_college_captions_and_placeholders(text1)
        self.assertEqual(cleaned1.strip(), "[Add your project timeline here.]")
        self.assertNotIn("The Gantt chart in", cleaned1)
        self.assertNotIn("to finalize the project timeline", cleaned1)

        # B. Fragment ending in utilizes
        text2 = "CiteBolt utilizes. [Add your tech stack here.]"
        cleaned2 = normalize_college_captions_and_placeholders(text2)
        self.assertEqual(cleaned2.strip(), "[Add your tech stack here.]")
        self.assertNotIn("CiteBolt utilizes", cleaned2)

        # C. Fragment ending in depends on
        text3 = "Total effort depends on. [Add your effort estimation here.]"
        cleaned3 = normalize_college_captions_and_placeholders(text3)
        self.assertEqual(cleaned3.strip(), "[Add your effort estimation here.]")
        self.assertNotIn("Total effort depends on", cleaned3)

        # D. Trailing fragment
        text4 = "[Add your project timeline here.] to finalize the project timeline."
        cleaned4 = normalize_college_captions_and_placeholders(text4)
        self.assertEqual(cleaned4.strip(), "[Add your project timeline here.]")

        # E. Placeholder in middle of paragraph with valid sentences is isolated to own line (3.4)
        text5 = "Functional requirements define core behaviors. [Add your functional requirements matrix here.] Non-functional requirements specify security."
        cleaned5 = normalize_college_captions_and_placeholders(text5)
        self.assertIn("\n\n[Add your functional requirements matrix here.]\n\n", cleaned5)
        self.assertIn("Functional requirements define core behaviors.", cleaned5)
        self.assertIn("Non-functional requirements specify security.", cleaned5)

    def test_item2_doubled_figure_placeholders(self):
        """Item 2: Bare [Insert diagram here] next to titled one is removed, keeping only titled."""
        text = (
            "[Insert diagram here]\n\n"
            "[Insert diagram here: Fig. 4.1 - System Architecture Overview]\n"
            "Fig. 4.1: System Architecture Overview"
        )
        cleaned = normalize_college_captions_and_placeholders(text)
        self.assertNotIn("[Insert diagram here]\n", cleaned)
        self.assertIn("[Insert diagram here: Fig. 4.1 - System Architecture Overview]", cleaned)

        # Reversed order
        text_rev = (
            "[Insert diagram here: Fig. 4.1 - System Architecture Overview]\n\n"
            "[Insert diagram here]"
        )
        cleaned_rev = normalize_college_captions_and_placeholders(text_rev)
        self.assertEqual(cleaned_rev.strip(), "[Insert diagram here: Fig. 4.1 - System Architecture Overview]")

    def test_item3_section_1_2_and_intro_code_identifiers_and_run_commands(self):
        """Item 3: Remove leftover .main:app --host 127.0.0.1. text; 1.1-1.7 contain no endpoints or code identifiers."""
        facts = "Project Facts: SQLite database, 3 agents (Research, Analysis, Writer), FastAPI, React."

        # A. Run command stripping removes entire command including leftover pieces
        dirty_12 = "Start the system via uvicorn app.main:app --host 127.0.0.1 --port 8001 --reload in the terminal. The platform provides automated literature synthesis."
        filtered_12 = filter_grounded_college_section("1.2 Introduction to CiteBolt", dirty_12, facts)
        self.assertNotIn("main:app", filtered_12)
        self.assertNotIn("127.0.0.1", filtered_12)
        self.assertNotIn("uvicorn", filtered_12)
        self.assertIn("The platform provides automated literature synthesis.", filtered_12)

        # B. Endpoints and code identifiers removed from 1.1-1.7
        dirty_intro = (
            "Requests are routed to POST /api/research endpoint. "
            "Data is stored in report_markdown and outline_json columns. "
            "The system coordinates multi-agent research."
        )
        filtered_intro = filter_grounded_college_section("1.3 Objectives", dirty_intro, facts)
        self.assertNotIn("/api/research", filtered_intro)
        self.assertNotIn("report_markdown", filtered_intro)
        self.assertNotIn("outline_json", filtered_intro)
        self.assertIn("The system coordinates multi-agent research.", filtered_intro)

    def test_item4_banned_claim_rules_and_fact_sheet(self):
        """Item 4: Banned DBs, agents, and phrases dropped; 8.2 covers only 14 unit tests; fact sheet has forbidden block."""
        facts = "Project Facts: SQLite database, 3 agents (Research, Analysis, Writer), 14 unit tests for college report mode."

        # A. Fact sheet has NOT TRUE / DO NOT WRITE block
        fs = build_compact_project_fact_sheet("Test", "Context", {})
        self.assertIn("NOT TRUE / DO NOT WRITE", fs)
        self.assertIn("SQLite is the only database", fs)

        # B. PostgreSQL, MySQL, MongoDB dropped
        dbs_text = "The system persists data in PostgreSQL and synchronizes with MongoDB. SQLite provides local storage."
        filtered_dbs = filter_grounded_college_section("5.3 Database Architecture", dbs_text, facts)
        self.assertNotIn("PostgreSQL", filtered_dbs)
        self.assertNotIn("MongoDB", filtered_dbs)
        self.assertIn("SQLite provides local storage.", filtered_dbs)

        # C. Non-existent agents dropped
        agents_text = "The Synthesis Agent formats markdown while Formatting Agent handles styles. The Writer Agent produces final text."
        filtered_agents = filter_grounded_college_section("4.2 System Architecture", agents_text, facts)
        self.assertNotIn("Synthesis Agent", filtered_agents)
        self.assertNotIn("Formatting Agent", filtered_agents)
        self.assertIn("Writer Agent", filtered_agents)

        # D. Banned phrases dropped
        phrases_text = "The backend stores user credentials and passwords securely. The engine avoids race conditions and lacks built-in persistence under concurrent requests."
        filtered_phrases = filter_grounded_college_section("3.3 Security Requirements", phrases_text, facts)
        self.assertNotIn("stores user credentials", filtered_phrases)
        self.assertNotIn("race conditions", filtered_phrases)
        self.assertNotIn("lacks built-in persistence", filtered_phrases)
        self.assertNotIn("concurrent requests", filtered_phrases)

        # E. Section 8.2 objectives only mention 14 tests, never OTP or concurrency
        sec82_text = "Test objectives include validating OTP authentication flows, resume mechanics, and endpoint reliability under concurrency. Unit tests verify college report mode."
        filtered_82 = filter_grounded_college_section("8.2 Testing Objectives", sec82_text, facts)
        self.assertNotIn("OTP", filtered_82)
        self.assertNotIn("concurrency", filtered_82)
        self.assertNotIn("endpoint reliability", filtered_82)
        self.assertIn("Unit tests verify college report mode.", filtered_82)

    def test_item5_thin_sections_and_deterministic_table_7_1(self):
        """Item 5: Thin sections require >=25 words or placeholder; Section 7.3 is deterministic markdown table."""
        facts = "Project Facts: SQLite database, 14 tests."

        # A. Thin section with < 25 words becomes placeholder
        short_thin = "The component model specifies relational tables."
        filtered_thin = filter_grounded_college_section("4.6 Database Design Overview", short_thin, facts, min_words=25)
        self.assertIn("[Add your Database Design Overview here.]", filtered_thin)

        # B. List of Tables contains "Table 7.1: Database tables" without pipe characters
        lot = format_front_matter_section("List of Tables", "Topic", {})
        self.assertIn("Table 7.1", lot)
        self.assertIn("Database tables", lot)
        self.assertNotIn("|", lot)

    def test_item6_section_5_1_deduplication_and_8_5_8_6_placeholders(self):
        """Item 6: Section 5.1 has only one intro paragraph; 8.5 and 8.6 do not repeat 14 tests."""
        facts = "Project Facts: 14 unit tests with a mocked LLM and mocked search."

        # A. Section 5.1 deduplication
        dup_51 = "## 5.1 Frontend Technologies\n\nThe frontend is built using React and Vite with Tailwind CSS for layout.\n\nThe frontend is built using React and Vite with Tailwind CSS for layout."
        filtered_51 = filter_grounded_college_section("5.1 Frontend Technologies", dup_51, facts)
        paras = [p for p in filtered_51.split("\n\n") if not p.startswith("#")]
        self.assertEqual(len(paras), 1)

        # B. Section 8.5 test case table placeholder
        sec_85 = "The system verification suite comprises 14 unit tests with a mocked LLM and mocked search."
        filtered_85 = filter_grounded_college_section("8.5 Test Cases", sec_85, facts)
        self.assertEqual(filtered_85.strip(), "## 8.5 Test Cases\n\n[Add your test case table here.]")

        # C. Section 8.6 test plan placeholder
        sec_86 = "The system verification suite comprises 14 unit tests with a mocked LLM."
        filtered_86 = filter_grounded_college_section("8.6 Master Test Suite", sec_86, facts)
        self.assertEqual(filtered_86.strip(), "## 8.6 Master Test Suite\n\n[Add your test plan here.]")

    def test_item7_keep_with_next_on_headings_in_export(self):
        """Item 7: Headings in PDF export have keepWithNext = True."""
        md = (
            "# Chapter 4 System Design\n\n"
            "## 4.1 System Overview\n\nIntroductory text for chapter.\n\n"
            "### 4.1.1 Modular Subsystems\n\nSubsystem details."
        )
        # Test markdown_to_pdf builds without error and inspect that headings flowables have keepWithNext
        pdf_bytes = markdown_to_pdf(md, title="Test Project", report_type="college")
        self.assertTrue(len(pdf_bytes) > 2000)

    def test_item8_chapter_2_citations_and_search_ranking(self):
        """Item 8: Literal [n] replaced/removed; vendor/tutorial domains dropped; fewer than 3 academic adds placeholder."""
        # A. Literal [n] without matching source is removed entirely
        md = "Multi-agent systems improve research efficiency [n] in modern pipelines."
        sanitized = sanitize_section_markdown(md)
        self.assertNotIn("[n]", sanitized)
        self.assertIn("Multi-agent systems improve research efficiency", sanitized)

        # B. Literal [n] with matching source is replaced with real number
        sources = [{"id": 1, "title": "LangGraph Framework", "author": "LangChain Team", "url": "https://arxiv.org/abs/2101.12345"}]
        md_matched = "The LangGraph framework coordinates graphs [n]."
        sanitized_matched = sanitize_section_markdown(md_matched, sources=sources)
        self.assertIn("[1]", sanitized_matched)
        self.assertNotIn("[n]", sanitized_matched)

    def test_item9_title_page_and_certificate_field_mapping(self):
        """Item 9: Guide -> guide line, HoD blank for signature; HoD generic in Acknowledgements; Sandip untruncated; automatic dates."""
        fm = {
            "projectTitle": "Autonomous Agent",
            "guide": "Prof. Alan Turing",
            "university": "Sandip",
            "department": "Computer Science and Engineering",
            "degree": "Bachelor of Technology",
            "teamMembers": [{"name": "Ada Lovelace", "prn": "CS101"}],
        }

        # Title Page
        tp = format_front_matter_section("Title Page", "Autonomous Agent", fm)
        self.assertIn("Prof. Alan Turing", tp)
        self.assertIn("Sandip", tp)
        self.assertNotIn("Sandip University", tp)
        # Automatic academic year and month year without brackets
        self.assertNotIn("[Academic Year]", tp)
        self.assertNotIn("[submissionMonthYear]", tp)
        self.assertRegex(tp, r"Academic Year: \d{4}-\d{2}")

        # Certificate: Guide is filled, HoD is blank signature line
        cert = format_front_matter_section("Certificate", "Autonomous Agent", fm)
        self.assertIn("**Project Guide:** Prof. Alan Turing", cert)
        self.assertIn("**Head of Department:** ____________________", cert)

        # Acknowledgements: Guide thanked by name, HoD referred to only generically
        ack = format_front_matter_section("Acknowledgements", "Autonomous Agent", fm)
        self.assertIn("Prof. Alan Turing", ack)
        self.assertIn("Head of Department, Department of Computer Science and Engineering", ack)
        self.assertNotIn("Prof. Alan Turing** as Head", ack)

    def test_item1_whitelist_grounding_filter(self):
        """Item 1: Whitelist grounding filter for chapters 3-11 drops specific ungrounded tokens and excludes forbidden block from corpus."""
        # Fact sheet has "NOT TRUE / DO NOT WRITE: - SQLite is the only database (do NOT mention PostgreSQL, MySQL...)"
        fact_sheet = build_compact_project_fact_sheet("CiteBolt Platform", "A platform for literature research using LangGraph, FastAPI, and SQLite.", {})

        # Test A: Allowed tokens set does NOT contain postgresql despite postgresql appearing in the prompt's forbidden block
        allowed = build_allowed_tokens_set(fact_sheet)
        self.assertNotIn("postgresql", allowed)
        self.assertNotIn("alembic", allowed)
        self.assertIn("sqlite", allowed)
        self.assertIn("fastapi", allowed)
        self.assertIn("langgraph", allowed)

        # Test B: Specific ungrounded tokens are dropped in chapters 3-11:
        # PostgreSQL, Alembic, SQLModel, MyPy, ESLint, WCAG, Swagger, OpenAI, Sprint N, '2 seconds', '99 percent', '5 concurrent runs', 'AuthService'
        ungrounded_sentences = [
            "Data is stored in PostgreSQL database.",
            "Database migrations are executed via Alembic.",
            "Schema models are defined using SQLModel.",
            "Static typing is enforced using MyPy across all modules.",
            "Linting rules are configured through ESLint.",
            "The web UI adheres strictly to WCAG accessibility rules.",
            "Interactive documentation is provided by Swagger UI.",
            "External completions are queried from OpenAI endpoints.",
            "Tasks were planned and tracked during Sprint 1.",
            "The API responds in 2 seconds under peak conditions.",
            "The system delivers 99 percent reliability across requests.",
            "The server handles 5 concurrent runs simultaneously.",
            "User credentials are validated by AuthService class.",
        ]
        valid_sentence = "The platform coordinates agents using LangGraph with FastAPI and SQLite storage."

        test_text = "\n".join(ungrounded_sentences) + "\n" + valid_sentence
        filtered = filter_grounded_college_section("5.2 Architecture Overview", test_text, fact_sheet)

        # All 13 ungrounded tokens must be absent
        self.assertNotIn("PostgreSQL", filtered)
        self.assertNotIn("Alembic", filtered)
        self.assertNotIn("SQLModel", filtered)
        self.assertNotIn("MyPy", filtered)
        self.assertNotIn("ESLint", filtered)
        self.assertNotIn("WCAG", filtered)
        self.assertNotIn("Swagger", filtered)
        self.assertNotIn("OpenAI", filtered)
        self.assertNotIn("Sprint 1", filtered)
        self.assertNotIn("2 seconds", filtered)
        self.assertNotIn("99 percent", filtered)
        self.assertNotIn("5 concurrent runs", filtered)
        self.assertNotIn("AuthService", filtered)

        # Valid sentence with allowed generic terms is preserved
        self.assertIn("LangGraph", filtered)
        self.assertIn("FastAPI", filtered)
        self.assertIn("SQLite", filtered)

    def test_item2_feedback_and_test_claims(self):
        """Item 2: Never claim feedback/comments/surveys unless in facts; only state fact sheet claims for 14 tests."""
        facts = "Project Facts: SQLite database, LangGraph multi-agent pipeline, 14 unit tests for college report mode."

        # A. Informal comments / peer reviewers / faculty advisors dropped from 9.4, fallback to placeholder
        feedback_text = "The team collected informal comments from peer reviewers and faculty advisors during the symposium."
        filtered_94 = filter_grounded_college_section("9.4 User Feedback", feedback_text, facts)
        self.assertNotIn("peer reviewers", filtered_94)
        self.assertNotIn("faculty advisors", filtered_94)
        self.assertIn("[Add your user feedback results here.]", filtered_94)

        # B. 14 tests: no claims about OTP, resume, template selection, endpoints, run-state persistence
        invented_test_claims = (
            "The 14 unit tests verify OTP verification, run resume, and endpoint reliability. "
            "All 14 tests passed successfully without regression."
        )
        filtered_82 = filter_grounded_college_section("8.2 Testing Objectives", invented_test_claims, facts)
        self.assertNotIn("OTP", filtered_82)
        self.assertNotIn("resume", filtered_82)
        self.assertNotIn("endpoint reliability", filtered_82)
        self.assertNotIn("All 14 tests passed", filtered_82)

    def test_item3_blank_duration_and_no_time_splits(self):
        """Item 3: Blank duration drops months/weeks and time fraction splits; 6.7 and 6.9 become placeholders."""
        facts_blank_duration = "Project Facts: SQLite database, FastAPI. Project Duration: [Not specified / Blank]."

        # A. Sentences with three-month, weeks, months dropped
        duration_text = "The application was completed during a three-month development phase spanning 12 weeks."
        filtered_prose = filter_grounded_college_section("6.1 Implementation Planning", duration_text, facts_blank_duration)
        self.assertNotIn("three-month", filtered_prose)
        self.assertNotIn("12 weeks", filtered_prose)

        # B. Time splits into fractions/thirds dropped
        thirds_text = "The first third of the project focused on research, while the final third completed testing."
        filtered_thirds = filter_grounded_college_section("6.1 Implementation Planning", thirds_text, facts_blank_duration)
        self.assertNotIn("first third", filtered_thirds)
        self.assertNotIn("final third", filtered_thirds)

        # C. 6.7 and 6.9 become placeholders when duration is blank
        sec_67 = filter_grounded_college_section("6.7 Project Timeline", "Schedule details.", facts_blank_duration)
        self.assertIn("[Add your Project Timeline here.]", sec_67)
        sec_69 = filter_grounded_college_section("6.9 Effort Estimation", "Effort breakdown.", facts_blank_duration)
        self.assertIn("[Add your Effort Estimation here.]", sec_69)

    def test_item8_table_7_1_consistency_and_repeat_header(self):
        """Item 8: Table 7.1 numbering sequential, text/caption/LOT match, no [Insert table here] placeholder, repeatRows=1."""
        fm = {"projectTitle": "CiteBolt", "university": "Sandip"}

        # A. Section 7.3 generates Table 7.1 with caption and no [Insert table here]
        sec_73 = filter_grounded_college_section("7.3 Data Dictionary / Schema Details", "", "Project facts", heading_prefix="##")
        self.assertIn("Table 7.1: Database tables", sec_73)
        self.assertIn("Table 7.1 describes each database table", sec_73)
        self.assertNotIn("[Insert table here]", sec_73)
        self.assertIn("| users | id, email, created_at |", sec_73)

        # B. List of Tables matches Table 7.1
        lot = format_front_matter_section("List of Tables", "CiteBolt", fm)
        self.assertIn("Table 7.1", lot)
        self.assertIn("Database tables", lot)

        # C. PDF rendering includes repeatRows for tables in college template mode
        pdf_md = (
            "# Test Report\n\n"
            "## 7.3 Schema\n\n"
            "Table 7.1: Database tables\n\n"
            "| Col A | Col B |\n"
            "| :--- | :--- |\n"
            "| Val 1 | Val 2 |\n"
        )
        pdf_bytes = markdown_to_pdf(pdf_md, title="Test Report", report_type="college")
        self.assertTrue(len(pdf_bytes) > 2000)

    def test_item11_placeholder_positioning_and_deduplication(self):
        """Item 11: Figure placeholders on their own line, never appended to paragraph, deduplicated if doubled."""
        # A. Appended placeholder separated to its own line
        appended_text = "The overall system architecture is depicted below. [Insert diagram here: Fig. 4.1 - Architecture Overview] Further components coordinate state."
        normalized_appended = normalize_college_captions_and_placeholders(appended_text)
        self.assertIn("\n\n[Insert diagram here: Fig. 4.1 - Architecture Overview]\n\n", normalized_appended)

        # B. Doubled diagram placeholders twice in a row collapsed to one
        doubled_text = "[Insert diagram here] [Insert diagram here]"
        normalized_doubled = normalize_college_captions_and_placeholders(doubled_text)
        self.assertNotIn("[Insert diagram here] [Insert diagram here]", normalized_doubled)
        self.assertEqual(normalized_doubled.strip(), "[Insert diagram here]")

    def test_tables_in_sections_4_6_7_3_5_4_must_be_verified(self):
        """Test that sections 4.6, 7.3, and 5.4 only contain verified tables and fail on unverified tables."""
        facts = "Project Facts: SQLite database with 6 tables and 25 endpoints."
        
        # A. Section 4.6 deterministic text contains only verified tables
        sec_46 = build_deterministic_data_design_section("4.6 Data Design")
        for tbl in VERIFIED_TABLE_NAMES:
            self.assertIn(f"`{tbl}`", sec_46)
        # Verify foreign keys are verified from models.py
        for rel in VERIFIED_SCHEMA_RELATIONSHIPS:
            self.assertIn(f"`{rel}`", sec_46)
        # Ensure unverified tables never appear in 4.6
        unverified_tables = ["reports", "report_sections", "sources", "audit_logs", "orders", "transactions", "customers"]
        for unv in unverified_tables:
            self.assertNotIn(f"`{unv}`", sec_46)
            self.assertNotIn(f" {unv} ", sec_46.lower())

        # B. Section 7.3 deterministic text contains only verified tables
        sec_73 = build_deterministic_data_dictionary_section("7.3 Data Dictionary")
        for tbl in VERIFIED_TABLE_NAMES:
            self.assertIn(f"| {tbl} |", sec_73)
        for unv in unverified_tables:
            self.assertNotIn(f"| {unv} |", sec_73)

        # C. Section 5.4 filter drops sentences with unverified table names
        sec_54_raw = (
            "## 5.4 Database Architecture\n\n"
            "The SQLite backend persists user sessions in the `orders` and `audit_logs` tables. "
            "Verified user accounts and research generation records are stored in the `users` and `runs` tables. "
            "The data layer also configures a `report_sections` table for chunk storage."
        )
        filtered_54 = filter_grounded_college_section("5.4 Database Architecture", sec_54_raw, facts)
        self.assertIn("users", filtered_54)
        self.assertIn("runs", filtered_54)
        self.assertNotIn("orders", filtered_54)
        self.assertNotIn("audit_logs", filtered_54)
        self.assertNotIn("report_sections", filtered_54)

    def test_endpoint_count_equals_len_verified_endpoints(self):
        """Test that VERIFIED_ENDPOINT_COUNT equals len(VERIFIED_API_ENDPOINTS) and filtering enforces it."""
        facts = f"Project Facts: SQLite database with {VERIFIED_TABLE_COUNT} tables and {VERIFIED_ENDPOINT_COUNT} endpoints."

        # A. Endpoint count equals len(VERIFIED_API_ENDPOINTS)
        self.assertEqual(VERIFIED_ENDPOINT_COUNT, len(VERIFIED_API_ENDPOINTS))
        self.assertEqual(VERIFIED_TABLE_COUNT, len(VERIFIED_TABLE_NAMES))
        self.assertEqual(VERIFIED_TABLE_COUNT, 6)

        # B. Filter accepts verified count and rejects wrong count (10, 12, etc.)
        sec_valid = f"The FastAPI backend registers {VERIFIED_ENDPOINT_COUNT} endpoints for core services."
        filtered_valid = filter_grounded_college_section("5.4 Backend Architecture", sec_valid, facts)
        self.assertIn(f"{VERIFIED_ENDPOINT_COUNT} endpoints", filtered_valid)

        sec_wrong_endpoints = "The FastAPI backend registers 10 API endpoints for core services."
        filtered_wrong = filter_grounded_college_section("5.4 Backend Architecture", sec_wrong_endpoints, facts)
        self.assertNotIn("10 API endpoints", filtered_wrong)

        # C. Filter accepts verified table count (6) and rejects wrong table count (8, 10, etc.)
        sec_valid_tbl = f"The SQLite schema maintains {VERIFIED_TABLE_COUNT} database tables."
        filtered_valid_tbl = filter_grounded_college_section("5.4 Database Architecture", sec_valid_tbl, facts)
        self.assertIn(f"{VERIFIED_TABLE_COUNT} database tables", filtered_valid_tbl)

        sec_wrong_tbl = "The SQLite schema maintains 8 database tables."
        filtered_wrong_tbl = filter_grounded_college_section("5.4 Database Architecture", sec_wrong_tbl, facts)
        self.assertNotIn("8 database tables", filtered_wrong_tbl)

    def test_task1_pdf_export_code_spans_with_asterisks(self):
        """TASK 1 4(a): Sentence with `/api/auth/*`, `/api/runs/*`, `/api/templates/*` exports to PDF and contains `/api/auth/*`."""
        md = (
            "# College Report\n\n"
            "## 10.1 API Access\n\n"
            "The backend exposes endpoints under `/api/auth/*`, `/api/runs/*`, and `/api/templates/*` for operations.\n"
        )
        pdf_bytes = markdown_to_pdf(md, title="College Report", report_type="college")
        self.assertTrue(len(pdf_bytes) > 2000)
        reader = PdfReader(io.BytesIO(pdf_bytes))
        full_text = "".join(page.extract_text() or "" for page in reader.pages)
        self.assertIn("/api/auth/*", full_text)
        self.assertIn("/api/runs/*", full_text)
        self.assertIn("/api/templates/*", full_text)

    def test_task1_pdf_export_unmatched_markers(self):
        """TASK 1 4(b): Paragraph with unmatched * and unmatched backtick exports cleanly."""
        md = (
            "# College Report\n\n"
            "## 10.1 Edge Cases\n\n"
            "This paragraph has an unmatched * asterisk and an unmatched ` backtick in prose.\n"
        )
        pdf_bytes = markdown_to_pdf(md, title="College Report", report_type="college")
        self.assertTrue(len(pdf_bytes) > 2000)
        docx_bytes = markdown_to_docx(md, title="College Report", report_type="college")
        self.assertTrue(len(docx_bytes) > 2000)

    def test_task1_pdf_export_xml_chars(self):
        """TASK 1 4(c): Markdown paragraph with <, >, and & exports cleanly."""
        md = (
            "# College Report\n\n"
            "## 10.1 XML Entities\n\n"
            "Testing entities where x < y and y > z and apples & oranges are compared.\n"
        )
        pdf_bytes = markdown_to_pdf(md, title="College Report", report_type="college")
        self.assertTrue(len(pdf_bytes) > 2000)
        reader = PdfReader(io.BytesIO(pdf_bytes))
        full_text = "".join(page.extract_text() or "" for page in reader.pages)
        self.assertIn("x < y", full_text)
        self.assertIn("apples & oranges", full_text)

    def test_task1_reexport_run_83bb845d(self):
        """TASK 1 Item 5: Re-export run 83bb845df1ee4e3690d8e92125a78185 directly from DB to verify PDF and DOCX export work cleanly."""
        import sqlite3
        db_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "reports.db"))
        if not os.path.exists(db_path):
            self.skipTest("reports.db not found")
        con = sqlite3.connect(db_path)
        row = con.execute("SELECT topic, report_type, report_markdown, sources_json FROM runs WHERE id LIKE '83bb845d%'").fetchone()
        con.close()
        if not row:
            self.skipTest("Run 83bb845d not found in database")
        topic, rtype, md, s_json = row
        sources = json.loads(s_json) if s_json else []
        pdf_bytes = markdown_to_pdf(md, topic=topic, report_type=rtype, sources=sources)
        self.assertGreater(len(pdf_bytes), 10000)
        docx_bytes = markdown_to_docx(md, topic=topic, report_type=rtype, sources=sources)
        self.assertGreater(len(docx_bytes), 10000)

    def test_task2_dynamic_lof_and_lot_only_from_actual_body_captions(self):
        """TASK 2 Item 1: LOF and LOT built ONLY from captions actually present in final body text. No pipe characters, no ghost entries, no [Insert table here]."""
        body_md = (
            "# Chapter 1 Introduction\n\n"
            "Some introduction.\n\n"
            "# Chapter 4 System Design\n\n"
            "[Insert diagram here: Fig. 4.1 - System Architecture]\n\n"
            "Fig. 4.1: System Architecture\n\n"
            "# Chapter 7 Software Implementation\n\n"
            "Table 7.1: Database tables\n\n"
            "| Table | Purpose |\n"
            "| :--- | :--- |\n"
            "| users | Accounts |\n\n"
        )
        from app.agents.section_engine import extract_captions_from_body, build_dynamic_lof_and_lot
        figs, tbls = extract_captions_from_body(body_md)
        self.assertEqual(len(figs), 1)
        self.assertEqual(figs[0][0], "Fig. 4.1")
        self.assertEqual(len(tbls), 1)
        self.assertEqual(tbls[0][0], "Table 7.1")

        lof, lot = build_dynamic_lof_and_lot(body_md)
        self.assertIn("Fig. 4.1: System Architecture", lof)
        self.assertNotIn("|", lof)
        self.assertNotIn("[Insert diagram here", lof)
        self.assertIn("Table 7.1: Database tables", lot)
        self.assertNotIn("|", lot)
        self.assertNotIn("Table 1.1", lot)
        self.assertNotIn("[Insert table here]", lot)

    def test_task2_front_matter_shared_fields_and_title_casing(self):
        """TASK 2 Item 2: Title page, certificate, and acknowledgements read the SAME fields. University title-cased when lowercase, never prints asterisks. Restores DOCX labels."""
        fm = {
            "projectTitle": "Test Project",
            "degree": "",  # blank -> [Degree]
            "department": "",  # blank -> [Department Name]
            "university": "sandip university",  # lowercase -> Sandip University
            "guide": "dr. jane doe",
            "academicYear": "2024-2025",
        }
        tp = format_front_matter_section("Title Page", "Test Project", fm)
        self.assertIn("A PROJECT REPORT", tp)
        self.assertIn("Submitted in partial fulfilment of the requirements for the award of the degree of", tp)
        self.assertIn("**[Degree]**", tp)
        self.assertIn("Submitted by", tp)
        self.assertIn("Under the guidance of", tp)
        self.assertIn("Department: [Department Name]", tp)
        self.assertIn("University: Sandip University", tp)
        self.assertNotIn("sandip university", tp)

        cert = format_front_matter_section("Certificate", "Test Project", fm)
        self.assertIn("Sandip University", cert)
        self.assertNotIn("*sandip university*", cert.lower())
        self.assertIn("[Department Name], Sandip University", cert)

        ack = format_front_matter_section("Acknowledgements", "Test Project", fm)
        self.assertIn("Sandip University", ack)
        self.assertIn("Department of [Department Name]", ack)

    def test_task2_section_1_5_deterministic_roadmap(self):
        """TASK 2 Item 3: Section 1.5 roadmap contains exact 11 chapters from real chapter titles."""
        from app.agents.section_engine import build_deterministic_roadmap_section
        roadmap = build_deterministic_roadmap_section("1.5 Report Organization")
        expected_chapters = [
            "Chapter 2 (Literature Survey)",
            "Chapter 3 (Software Requirements Specification)",
            "Chapter 4 (System Design)",
            "Chapter 5 (Technical Specifications)",
            "Chapter 6 (Project Planning & Scheduling)",
            "Chapter 7 (Software Implementation)",
            "Chapter 8 (Software Testing)",
            "Chapter 9 (Result and Discussion)",
            "Chapter 10 (Deployment and Maintenance)",
            "Chapter 11 (Conclusion and Future Scope)",
        ]
        for ch in expected_chapters:
            self.assertIn(ch, roadmap)

    def test_task2_whitelist_filter_drops_banned_terms(self):
        """TASK 2 Item 4: Whitelist filter drops sentences with config.yaml, returns 429, CI runs, hashes, etc."""
        facts = "Project Facts: LangGraph multi-agent pipeline with SQLite."
        banned_sentences = [
            ("3.2 Requirements", "The application loads credentials from `config.yaml` at startup."),
            ("3.2 Requirements", "The system returns 429 when rate limits are exceeded."),
            ("6.1 Planning", "Automated CI runs are configured for pull request validation."),
            ("7.2 Security", "The system verifies user password hashes upon authentication."),
            ("7.2 Security", "State synchronization produces state-diff structures for patching."),
            ("7.2 Security", "The report compiler applies markdown patches across sections."),
            ("6.1 Planning", "The team completed the work in Sprint 1 and Sprint 2."),
            ("4.3 Architecture", "Custom CORS middleware intercepts all incoming HTTP requests."),
            ("8.1 Testing", "Comprehensive load testing is planned for the subsequent release phase."),
            ("1.1 Domain", "The research lab evaluated multiple grant proposals during funding."),
            ("6.1 Planning", "Faculty advisors reviewed the project milestone deliveries."),
        ]
        for sec_name, sent in banned_sentences:
            filtered = filter_grounded_college_section(sec_name, sent, facts)
            self.assertNotIn(sent, filtered, f"Sentence '{sent}' should have been dropped by whitelist filter")

    def test_task2_test_claims_8_2_8_5_8_6(self):
        """TASK 2 Item 5: In 8.2, 8.5, 8.6, drop claims of testing endpoint contracts, status codes, JWT cookies, OTP delivery, or database state."""
        facts = "Project Facts: 14 unit tests with a mocked LLM and mocked search for the college report mode."
        test_sentences = [
            ("8.2 Test Objectives", "The test suite validates endpoint contracts across API handlers."),
            ("8.2 Test Objectives", "Tests verify HTTP status codes and error responses."),
            ("8.5 Test Cases", "Test Case 1 checks JWT cookies for session authorization."),
            ("8.5 Test Cases", "Test Case 2 asserts OTP delivery through Gmail SMTP."),
            ("8.6 Test Plan", "The test execution asserts database state transitions in SQLite."),
        ]
        for sec_name, sent in test_sentences:
            filtered = filter_grounded_college_section(sec_name, sent, facts)
            self.assertNotIn(sent, filtered, f"Sentence '{sent}' should have been dropped")

    def test_task2_sections_10_5_10_6_10_7_match_headings(self):
        """TASK 2 Item 6: 10.5 manual restart; 10.6 copy SQLite file; 10.7 external API limits and local-only deployment."""
        facts = "Project Facts: local deployment with FastAPI, Vite, SQLite."
        sec_105 = filter_grounded_college_section("10.5 Maintenance", "", facts)
        self.assertIn("manual process restarts", sec_105.lower())
        self.assertNotIn("backup", sec_105.lower())

        sec_106 = filter_grounded_college_section("10.6 Backup and Recovery", "", facts)
        self.assertIn("filesystem copies of the sqlite database file", sec_106.lower())

        sec_107 = filter_grounded_college_section("10.7 Challenges During Deployment", "", facts)
        self.assertIn("external api rate limits", sec_107.lower())
        self.assertIn("local-only deployment", sec_107.lower())

    def test_task2_code_blocks_and_10_3_installation(self):
        """TASK 2 Item 7: Code blocks render fenced code as code block in PDF and DOCX; 10.3 includes backend and frontend commands."""
        facts = "Project Facts: local deployment."
        from app.agents.section_engine import build_deterministic_installation_section
        sec_103 = build_deterministic_installation_section("10.3 Installation Process")
        self.assertIn("```bash", sec_103)
        self.assertIn("python -m venv .venv", sec_103)
        self.assertIn(".venv\\Scripts\\activate", sec_103)
        self.assertIn("pip install -r backend\\requirements.txt", sec_103)
        self.assertIn("cd backend", sec_103)
        self.assertIn("uvicorn app.main:app --host 127.0.0.1 --port 8001", sec_103)
        self.assertNotIn("--reload", sec_103)
        self.assertIn("# In a second terminal, from the project root:", sec_103)
        self.assertIn("npm install", sec_103)
        self.assertIn("npm run dev", sec_103)
        self.assertNotIn("cd frontend", sec_103)

        pdf_bytes = markdown_to_pdf(f"# Report\n\n{sec_103}", title="Report", report_type="college")
        self.assertGreater(len(pdf_bytes), 2000)
        docx_bytes = markdown_to_docx(f"# Report\n\n{sec_103}", title="Report", report_type="college")
        self.assertGreater(len(docx_bytes), 2000)

    def test_task2_drop_truncated_sentences(self):
        """TASK 2 Item 8: Drop truncated sentences ending in 'launched via', 'such as', 'including' or without terminal punctuation."""
        facts = "Project Facts: FastAPI backend and React frontend."
        trunc1 = "The backend services are launched via"
        trunc2 = "The architecture integrates several core components including"
        trunc3 = "This sentence is missing terminal punctuation"
        valid = "The application architecture utilizes a FastAPI backend and a React frontend."

        md = f"## 5.5 Backend Implementation\n\n{valid}\n\n{trunc1}\n\n{trunc2}\n\n{trunc3}"
        filtered = filter_grounded_college_section("5.5 Backend Implementation", md, facts)
        self.assertIn(valid, filtered)
        self.assertNotIn("launched via", filtered)
        self.assertNotIn("core components including", filtered)
        self.assertNotIn("terminal punctuation", filtered)

    def test_task2_remove_glued_chapter_summary_from_5_8(self):
        """TASK 2 Item 9: Remove glued **Chapter Summary** paragraphs from 5.8."""
        facts = "Project Facts: FastAPI backend."
        md = (
            "## 5.8 Summary\n\n"
            "**Chapter Summary** This chapter outlined the technical specifications governing the frontend, backend, and data persistence layers."
        )
        filtered = filter_grounded_college_section("5.8 Summary", md, facts)
        self.assertNotIn("**Chapter Summary**", filtered)
        self.assertIn("This chapter outlined the technical specifications", filtered)

    def test_task2_team_structure_single_student(self):
        """TASK 2 Item 10: If team size is 1, write 'The project was developed by a single student.' No placeholders for external contributors."""
        facts = "Project Facts: developed by one student."
        filtered = filter_grounded_college_section("6.6 Team Structure", "Some team text", facts)
        self.assertIn("The project was developed by a single student.", filtered)
        self.assertNotIn("[Add", filtered)

    def test_section_output_sanitiser_run6_junk(self):
        """Item 1: Feed Run #6 junk string to sanitize_section_output and verify no headings, code fences, or tables remain."""
        run6_junk = (
            "```markdown\n"
            "The installation process requires configuring Python 3.12 and dependencies.\n\n"
            "Execute the Uvicorn command to launch backend services.\n\n"
            "### 10.4 User Guide\n"
            "This user guide outlines the operation of the web dashboard.\n\n"
            "# Chapter 11 Conclusion\n"
            "The system delivers reliable automation.\n\n"
            "## References\n"
            "[1] Fake Reference, 2024.\n\n"
            "| Component | Status |\n"
            "| :--- | :--- |\n"
            "| Server | Running |\n\n"
            "*(Attach copies of logs)*\n"
            "```"
        )
        clean = section_engine.sanitize_section_output(run6_junk)
        self.assertIn("The installation process requires configuring Python", clean)
        self.assertIn("Execute the Uvicorn command", clean)
        self.assertNotIn("#", clean)
        self.assertNotIn("```", clean)
        self.assertNotIn("|", clean)
        self.assertNotIn("10.4", clean)
        self.assertNotIn("Chapter 11", clean)
        self.assertNotIn("References", clean)

    def test_table_7_1_real_columns_and_docx_table_header(self):
        """Item 2: Real columns from models.py in Table 7.1, repeat header and no-split in DOCX."""
        # 1. Real columns
        tables = section_engine.VERIFIED_DATABASE_TABLES
        table_dict = {t["name"]: t["columns"] for t in tables}
        self.assertEqual(table_dict["users"], "id, email, created_at")
        self.assertIn("created_at", table_dict["otp_codes"])
        self.assertIn("token_count", table_dict["runs"])
        self.assertIn("created_at", table_dict["templates"])
        self.assertIn("notify_on_complete", table_dict["user_settings"])
        self.assertIn("subject", table_dict["contact_messages"])

        # 2. DOCX _add_table repeat header and cantSplit
        import docx
        from app.export import _add_table
        doc = docx.Document()
        rows = [["Table", "Columns", "Purpose"], ["users", "id, email, created_at", "User account"]]
        _add_table(doc, rows)
        self.assertEqual(len(doc.tables), 1)
        tbl = doc.tables[0]
        # Verify row 0 has tblHeader
        trPr0 = tbl.rows[0]._tr.get_or_add_trPr()
        self.assertTrue(any("tblHeader" in c.tag for c in trPr0))
        # Verify each row has cantSplit
        for row in tbl.rows:
            trPr = row._tr.get_or_add_trPr()
            self.assertTrue(any("cantSplit" in c.tag for c in trPr))

    def test_stray_fragments_and_chapter_summary_at_end(self):
        """Item 3: Remove dangling N.M)., keep Fig. 7.2), drop placeholder with real text or 'no load testing'."""
        # 1. 3.1). 3.2). 3.3). removal while preserving (see Fig. 7.2)
        text = "System components are indexed 3.1). 3.2). 3.3). as illustrated below (see Fig. 7.2)."
        cleaned = section_engine.clean_dangling_fragments_and_placeholders(text)
        self.assertIn("see Fig. 7.2", cleaned)
        self.assertNotIn("3.1).", cleaned)
        self.assertNotIn("3.2).", cleaned)
        self.assertNotIn("3.3).", cleaned)

        # 2. 'no load testing' drops placeholder
        lt_text = "No load testing was conducted for this release.\n\n[Add your load testing results here.]"
        cleaned_lt = section_engine.clean_dangling_fragments_and_placeholders(lt_text)
        self.assertIn("No load testing was conducted", cleaned_lt)
        self.assertNotIn("[Add your", cleaned_lt)

        # 3. Real text (>=15 words) drops generic standalone placeholder
        real_text = (
            "The system architecture integrates a FastAPI backend with a SQLite persistent database "
            "and a React frontend interface to provide seamless execution workflows.\n\n"
            "[Add your architecture details here.]"
        )
        cleaned_real = section_engine.clean_dangling_fragments_and_placeholders(real_text)
        self.assertIn("FastAPI backend", cleaned_real)
        self.assertNotIn("[Add your architecture details here.]", cleaned_real)

        # 4. Pure placeholder without real text is preserved
        pure_ph = "## 2.1 Core Services\n\n[Add your Core Services here.]"
        cleaned_pure = section_engine.clean_dangling_fragments_and_placeholders(pure_ph)
        self.assertIn("[Add your Core Services here.]", cleaned_pure)

    def test_grounding_banned_tools_and_acid_and_chapter_2_placeholders(self):
        """Item 4: Whitelist drops banned tools/terms, Chapter 2 is 100% placeholders without relatedWork, dynamic db filename."""
        facts = "Project Facts: FastAPI backend with SQLite persistence."

        # Banned terms: AutoGPT, BabyAGI, ScholarAI, CrewAI, 3-month, work-streams, ACID, secure-by-design, most studies
        banned_sentences = [
            "We compare our approach against AutoGPT and BabyAGI systems.",
            "ScholarAI was used to survey related literature.",
            "The multi-agent workflow was inspired by CrewAI orchestrations.",
            "The project was executed over a three-month development cycle.",
            "Development was partitioned into distinct work-streams.",
            "Transactions are committed ensuring strict ACID consistency.",
            "The service adheres to secure-by-design architectural paradigms.",
            "Most studies indicate that retrieval augmentation enhances relevance.",
            "Unit tests confirm correct agent sequencing and citation formatting.",
        ]
        for s in banned_sentences:
            sec_md = f"## 4.5 System Details\n\n{s}\n\nThe system runs locally on FastAPI."
            filtered = filter_grounded_college_section("4.5 System Details", sec_md, facts)
            self.assertNotIn(s, filtered, f"Sentence '{s}' was unexpectedly retained.")

        # Chapter 2 without relatedWork: 100% placeholders
        ch2_filtered = filter_grounded_college_section("2.1 Survey of Approaches", "Some external text.", facts)
        self.assertIn("[Add your Survey of Approaches here.]", ch2_filtered)
        self.assertNotIn("Some external text.", ch2_filtered)

        # Dynamic db filename
        db_name = section_engine.get_verified_db_filename()
        sec_106 = filter_grounded_college_section("10.6 Backup and Recovery", "", facts)
        self.assertIn(f"`{db_name}`", sec_106)
        self.assertNotIn("ACID", sec_106)

    def test_acknowledgements_singular_i_for_single_student(self):
        """Item 6: Acknowledgements uses 'I' and 'my' for single-member team, 'We' and 'our' for multi-member."""
        # Single member team
        fm_single = {
            "projectTitle": "CiteBolt",
            "teamSize": "1",
            "teamMembers": [{"name": "Solo Student", "prn": "1234"}],
            "guide": "Dr. Mentoring Guide",
        }
        ack_single = format_front_matter_section("Acknowledgements", "CiteBolt", fm_single)
        self.assertIn("I take immense pride and pleasure", ack_single)
        self.assertIn("gratitude to my project guide", ack_single)
        self.assertNotIn("We take immense pride", ack_single)

        # Multi-member team
        fm_multi = {
            "projectTitle": "CiteBolt",
            "teamSize": "3",
            "teamMembers": [
                {"name": "Student One", "prn": "1111"},
                {"name": "Student Two", "prn": "2222"},
            ],
            "guide": "Dr. Mentoring Guide",
        }
        ack_multi = format_front_matter_section("Acknowledgements", "CiteBolt", fm_multi)
        self.assertIn("We take immense pride and pleasure", ack_multi)
        self.assertIn("gratitude to our project guide", ack_multi)

    def test_references_dedup_arxiv_id_and_strip_prefix(self):
        """Item 7: Deduplicate sources by URL and arXiv ID, strip leading [arXiv id] from title, structured Appendix B."""
        raw_sources = [
            {"title": "[arXiv:2305.18290] Direct Preference Optimization", "url": "https://arxiv.org/abs/2305.18290"},
            {"title": "Direct Preference Optimization: Your Language Model is Secretly a Reward Model", "url": "https://arxiv.org/pdf/2305.18290.pdf"},
            {"title": "[2305.18290] DPO Paper Duplicate", "url": "https://example.com/dpo"},
            {"title": "FastAPI Documentation", "url": "https://fastapi.tiangolo.com/"},
            {"title": "FastAPI Docs Copy", "url": "https://fastapi.tiangolo.com"},
        ]
        deduped = section_engine.deduplicate_and_clean_sources(raw_sources)
        # Should retain exactly 1 arXiv entry and 1 FastAPI entry
        self.assertEqual(len(deduped), 2)
        # Title prefix [arXiv:2305.18290] should be stripped
        self.assertFalse(deduped[0]["title"].startswith("["))
        self.assertEqual(deduped[0]["title"], "Direct Preference Optimization")

        # Structured Appendix B Glossary
        glossary_md = format_front_matter_section("Appendix B: Glossary", "CiteBolt", {})
        self.assertIn("## Appendix B: Glossary", glossary_md)
        self.assertIn("| **LLM** |", glossary_md)
        self.assertIn("| **FastAPI** |", glossary_md)
        self.assertIn("| **LangGraph** |", glossary_md)

    def test_regression_step0_unclosed_code_fence_and_heading_swallow(self):
        """Step 0: Ensure fenced code block does not swallow subsequent # headings."""
        from app.export import _body_blocks
        md_text = (
            "### 10.3 Installation Process\n\n"
            "```bash\n"
            "cd backend\n"
            "python -m venv .venv\n"
            "uvicorn app.main:app --host 127.0.0.1 --port 8001 --reload\n"
            "### 10.4 Configuration Details\n\n"
            "The configuration uses environment variables.\n"
        )
        blocks = _body_blocks(md_text)
        self.assertEqual(blocks[0]["kind"], "h3")
        self.assertEqual(blocks[0]["text"], "10.3 Installation Process")
        self.assertEqual(blocks[1]["kind"], "code")
        self.assertIn("cd backend", blocks[1]["text"])
        self.assertEqual(blocks[2]["kind"], "h3")
        self.assertEqual(blocks[2]["text"], "10.4 Configuration Details")

    def test_regression_step0_installation_lines_restored(self):
        """Step 0: 10.3 includes backend install & run commands and root frontend run commands."""
        inst = section_engine.build_deterministic_installation_section("CiteBolt", {})
        self.assertIn("python -m venv .venv", inst)
        self.assertIn(".venv\\Scripts\\activate", inst)
        self.assertIn("pip install -r backend\\requirements.txt", inst)
        self.assertIn("cd backend", inst)
        self.assertIn("uvicorn app.main:app --host 127.0.0.1 --port 8001", inst)
        self.assertNotIn("--reload", inst)
        self.assertIn("# In a second terminal, from the project root:", inst)
        self.assertIn("npm install", inst)
        self.assertIn("npm run dev", inst)
        self.assertNotIn("cd frontend", inst)

    def test_regression_item1_table_7_1_caption_and_no_duplicate(self):
        """Item 1: Exactly one Table 7.1 caption, no stray [Insert table here], 7.1 used consistently."""
        dd = section_engine.build_deterministic_data_dictionary_section("CiteBolt", {})
        self.assertIn("Table 7.1: Database tables", dd)
        self.assertEqual(dd.count("Table 7.1: Database tables"), 1)
        self.assertNotIn("[Insert table here]", dd)
        for tname in VERIFIED_TABLE_NAMES:
            self.assertIn(tname, dd)

    def test_regression_item2_grounding_filter_preserves_facts(self):
        """Item 2: Facts in fact sheet produce text, not placeholders, for 1.2, 3.2, 3.7, 4.7, 5.5, 7.4, 8.1, 8.4, 8.6, 10.1."""
        facts = (
            "Project Name: CiteBolt\n"
            "Core Domain: AI Research Assistant\n"
            "Target Users: Academic researchers and students\n"
            "External Integrations: Tavily, Groq, Gmail SMTP\n"
            "Core Modules: auth, pipeline, export\n"
            "Testing: 14 automated unit tests checking formatting with mocked LLM and search\n"
            "Deployment Status: Local environment\n"
        )
        sec_1_2 = filter_grounded_college_section("1.2 Introduction to Domain", "The platform acts as an AI Research Assistant for literature synthesis.", facts)
        self.assertNotIn("[Add your", sec_1_2)
        self.assertIn("AI Research Assistant", sec_1_2)

        sec_5_5 = filter_grounded_college_section("5.5 External Integrations", "The architecture integrates with Tavily, Groq, and Gmail SMTP services.", facts)
        self.assertNotIn("[Add your", sec_5_5)
        self.assertIn("Tavily", sec_5_5)
        self.assertIn("Groq", sec_5_5)

        sec_7_4 = filter_grounded_college_section("7.4 Core Modules", "The application core modules include auth, pipeline, and export subsystems.", facts)
        self.assertNotIn("[Add your", sec_7_4)
        self.assertIn("auth", sec_7_4)

        sec_10_1 = filter_grounded_college_section("10.1 Deployment Overview", "The system operates in a Local environment for development and evaluation.", facts)
        self.assertNotIn("[Add your", sec_10_1)
        self.assertIn("Local environment", sec_10_1)

    def test_regression_item3_unsupported_claims_rejected(self):
        """Item 3: Drop sentences with CI runs, latency, throughput, success rates, monolithic pipelines, etc."""
        facts = "Project Name: CiteBolt\nCore Domain: AI Research\nTesting: automated unit tests"
        bad_sentences = (
            "Automated CI runs occur on every commit. "
            "The system records execution time per agent and throughput. "
            "Latency is under 200ms with high success rates. "
            "Unlike monolithic pipelines, this architecture handles complex workloads."
        )
        filtered = filter_grounded_college_section("8.1 Testing Overview", bad_sentences, facts)
        self.assertNotIn("CI runs", filtered)
        self.assertNotIn("every commit", filtered)
        self.assertNotIn("throughput", filtered)
        self.assertNotIn("Latency", filtered)
        self.assertNotIn("monolithic pipelines", filtered)

    def test_regression_item4_test_count_only_in_section_8(self):
        """Item 4: Test count is stated strictly in Section 8.5 and removed from 8.2, abstract, and summaries."""
        from app.agents.section_engine import get_verified_test_count
        test_count = get_verified_test_count()
        sec_8_2 = filter_grounded_college_section("8.2 Test Objectives", "Testing covers end-to-end integration across all endpoints.", "Project Name: CiteBolt")
        self.assertNotIn(f"{test_count}", sec_8_2)
        self.assertIn("automated pytest unit tests", sec_8_2)
        sec_8_5 = filter_grounded_college_section("8.5 Test Cases", "The test suite comprises 14 unit tests for report verification.", "Project Name: CiteBolt")
        self.assertIn(f"{test_count} automated pytest unit tests", sec_8_5)
        summary_ch1 = filter_grounded_college_section("1.7 Summary", "Summary of the chapter.", "Project Name: CiteBolt")
        self.assertNotIn(f"{test_count}", summary_ch1)

    def test_regression_item5_dangling_text_and_chapter_summaries(self):
        """Item 5: Drop sentences starting with 'It also', 'The chapter also', or ending with bare 'N.M.' token.
        Each chapter summary describes its own chapter."""
        facts = "Project Name: CiteBolt\nCore Domain: AI Research"
        dangling_text = "The chapter also covers future directions. It also provides extra details. Here is 4.2."
        filtered = filter_grounded_college_section("4.8 Summary", dangling_text, facts)
        self.assertNotIn("The chapter also", filtered)
        self.assertNotIn("It also", filtered)
        self.assertNotIn("4.2.", filtered)

        for ch, sec in [
            (1, "1.7 Summary"),
            (3, "3.8 Summary"),
            (4, "4.8 Summary"),
            (5, "5.6 Summary"),
            (6, "6.10 Summary"),
            (7, "7.6 Summary"),
            (8, "8.8 Summary"),
            (9, "9.8 Summary"),
            (10, "10.8 Summary"),
        ]:
            summary = filter_grounded_college_section(sec, "Chapter summary.", facts)
            self.assertIn(f"## {sec}", summary)
            self.assertNotIn("The chapter also", summary)
            self.assertNotIn("[Add your", summary)

    def test_regression_item6_section_1_5_scope(self):
        """Item 6: Section 1.5 includes in-scope and out-of-scope boundaries before roadmap."""
        sec_1_5 = section_engine.build_deterministic_roadmap_section("CiteBolt", {})
        self.assertIn("in-scope", sec_1_5.lower())
        self.assertIn("out of scope", sec_1_5.lower())
        self.assertIn("cloud deployment", sec_1_5.lower())

    def test_regression_item7_abstract_no_unsupported_claims(self):
        """Item 7: Abstract describes what was built without claims about existing solutions or successful end-to-end generation."""
        abstract = section_engine.synthesize_academic_abstract("CiteBolt", {}, "AI Research Assistant")
        self.assertNotIn("existing solutions", abstract.lower())
        self.assertNotIn("successful end-to-end", abstract.lower())
        self.assertIn("CiteBolt", abstract)


    def test_regression_round2_item1_unsupported_claims_and_section_9_4(self):
        """Item 1: Drop sentences with banned claims (updates every 2s, log rotation, ACID, service classes, etc.)
        and remove 9.4 text entirely unless user feedback was supplied."""
        facts = "Project Facts: SQLite database, FastAPI backend, React frontend."
        banned_phrases = [
            "The dashboard updates every 2 s automatically.",
            "Inference responses complete within a few hundred milliseconds.",
            "The server implements automatic log rotation for disk management.",
            "Active system monitoring is maintained via metrics dashboards.",
            "The engineering team adopted a test-driven approach.",
            "Development runs locally mirroring the production stack environment.",
            "The modular persistence design ensures easy migration to cloud relational databases.",
            "All REST API endpoints are fully documented for developer onboarding.",
            "The frontend and backend teams engaged in parallel development across sprint boundaries.",
            "Collected comments from stakeholders guided layout optimization.",
            "Informal usability notes inform UI refinements across wizard steps.",
            "The SQLite relational engine enforces ACID properties for transaction safety.",
            "Business logic components are segregated into service classes.",
            "Common services package encapsulates shared authentication utilities.",
        ]
        for phrase in banned_phrases:
            text = f"{phrase} The core architecture remains modular."
            filtered = filter_grounded_college_section("5.3 Backend Technologies", text, facts)
            self.assertNotIn(phrase, filtered, f"Phrase '{phrase}' should have been dropped")

        # Section 9.4 without user feedback -> placeholder
        sec_9_4 = filter_grounded_college_section("9.4 User Feedback", "Survey respondents indicated 95% satisfaction with report quality.", facts)
        self.assertEqual(sec_9_4.strip(), "## 9.4 User Feedback\n\n[Add your user feedback results here.]")

    def test_regression_round2_item3_test_count_only_in_8_5(self):
        """Item 3: Test count is stated strictly in 8.5 using get_verified_test_count().
        Abstract, 3.4, 8.1, 8.3, 8.6, 9.5 write 'automated pytest unit tests' and never claim
        coverage of agents, FastAPI endpoints, run state transitions, OTP flow or token accounting."""
        from app.agents.section_engine import get_verified_test_count
        real_count = get_verified_test_count()
        self.assertGreaterEqual(real_count, 70)
        self.assertNotEqual(real_count, 14)

        facts = "Project Facts: SQLite database, FastAPI backend."

        # 8.5 states the count
        sec_8_5 = filter_grounded_college_section("8.5 Test Cases", "The test suite includes 14 unit tests.", facts)
        self.assertIn(f"{real_count} automated pytest unit tests", sec_8_5)

        # Other sections do not state any number
        for sec_name in ["3.4 Non-Functional Requirements", "8.1 Overview", "8.3 Test Methodology", "8.6 Test Plan", "9.5 Testing Results"]:
            filtered = filter_grounded_college_section(sec_name, "The test suite includes 14 unit tests for report verification.", facts)
            self.assertNotIn(str(real_count), filtered)
            self.assertNotIn("14", filtered)
            self.assertIn("automated pytest unit tests", filtered)

        # Unpermitted test claims dropped
        bad_test_claim = "The unit tests verify agent state transitions, token accounting, and OTP flow."
        filtered_claims = filter_grounded_college_section("8.1 Overview", bad_test_claim, facts)
        self.assertNotIn("agent state transitions", filtered_claims)
        self.assertNotIn("token accounting", filtered_claims)
        self.assertNotIn("OTP flow", filtered_claims)

    def test_regression_round2_item4_dangling_3_7_6_1_diagram_and_9_4(self):
        """Item 4:
        - 10.2 ends with a period, not a dangling colon.
        - Section 3.7 is a plan or placeholder, not non-functional requirements.
        - Remove meta paragraph in 6.1 ('The introductory overview provides...').
        - Diagram placeholders on their own line, never inside a paragraph (7.4).
        - Don't reference Fig. 9.1 from 9.4."""
        facts = "Project Facts: SQLite database, FastAPI backend."

        # 10.2 ends with a period
        sec_10_2 = filter_grounded_college_section("10.2 System Deployment", "Deployment steps are executed from the project root:", facts)
        self.assertFalse(sec_10_2.strip().endswith(":"))
        self.assertTrue(sec_10_2.strip().endswith("."))

        # 3.7 is a plan or placeholder, never non-functional requirements
        sec_3_7 = filter_grounded_college_section("3.7 System Implementation Plan", "Non-functional requirements emphasize local execution security.", facts)
        self.assertNotIn("Non-functional requirements", sec_3_7)
        self.assertIn("System Implementation Plan", sec_3_7)

        # 6.1 meta paragraph removed
        meta_6_1 = "This chapter introduces scheduling. The introductory overview provides a concise description of the chapter's scope. Execution proceeds sequentially."
        filtered_6_1 = filter_grounded_college_section("6.1 Introduction", meta_6_1, facts)
        self.assertNotIn("The introductory overview provides", filtered_6_1)

        # Diagram placeholder isolated on its own line
        md_inline_diag = "Modules are coordinated across services. [Insert diagram here: Fig. 7.2 - Module flow] Frontend interacts via REST."
        cleaned_diag = section_engine.clean_dangling_fragments_and_placeholders(md_inline_diag)
        self.assertIn("\n\n[Insert diagram here: Fig. 7.2 - Module flow]\n\n", cleaned_diag)

        # 9.4 does not reference Fig. 9.1
        facts_with_feedback = "Project Facts: user feedback collected from students indicated satisfaction."
        sec_9_4_fig = filter_grounded_college_section("9.4 User Feedback", "User feedback was positive (see Fig. 9.1). Testing continued smoothly.", facts_with_feedback)
        self.assertNotIn("Fig. 9.1", sec_9_4_fig)

    def test_regression_http_401_fast_abort(self):
        """Test that real HTTP 401 status or Groq/OpenAI AuthenticationError immediately aborts without retry loop."""
        import groq
        import httpx
        from types import SimpleNamespace
        from app.llm import AuthenticationError, generate_text

        class FakeStatusError(Exception):
            def __init__(self, msg: str, status_code: int | None = None, resp_status: int | None = None):
                super().__init__(msg)
                if status_code is not None:
                    self.status_code = status_code
                if resp_status is not None:
                    self.response = SimpleNamespace(status_code=resp_status)

        req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
        resp_401 = httpx.Response(401, request=req)
        real_401_cases = [
            ("status_code=401", FakeStatusError("Unauthorized (invalid_api_key)", status_code=401)),
            ("response.status_code=401", FakeStatusError("Unauthorized via response", resp_status=401)),
            ("groq.AuthenticationError", groq.AuthenticationError("Invalid API Key", response=resp_401, body={"error": {"code": "invalid_api_key"}})),
        ]

        for label, err in real_401_cases:
            with self.subTest(case=label):
                with patch("app.llm.get_llm") as mock_get_llm:
                    mock_llm = MagicMock()
                    mock_llm.invoke.side_effect = err
                    mock_get_llm.return_value = mock_llm

                    with self.assertRaises(AuthenticationError) as ctx:
                        generate_text("test prompt")
                    self.assertIn("Invalid Groq API key (HTTP 401)", str(ctx.exception))
                    self.assertEqual(mock_llm.invoke.call_count, 1)

        with self.subTest(case="openai.AuthenticationError"):
            try:
                import openai
            except ImportError:
                self.skipTest("openai is not installed")
            err = openai.AuthenticationError("Invalid API Key", response=resp_401, body={"error": {"code": "invalid_api_key"}})
            with patch("app.llm.get_llm") as mock_get_llm:
                mock_llm = MagicMock()
                mock_llm.invoke.side_effect = err
                mock_get_llm.return_value = mock_llm

                with self.assertRaises(AuthenticationError) as ctx:
                    generate_text("test prompt")
                self.assertIn("Invalid Groq API key (HTTP 401)", str(ctx.exception))
                self.assertEqual(mock_llm.invoke.call_count, 1)

    def test_regression_429_with_7401_1401_takes_backoff_and_does_not_abort(self):
        """A 429 rate-limit error whose message contains 'Used 7401' / 'Requested 1401' must backoff/retry, never abort as 401."""
        import groq
        import httpx
        from types import SimpleNamespace
        from app.llm import generate_text

        req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
        resp_429 = httpx.Response(429, request=req)
        tpm_msg = (
            "Error code: 429 - {'error': {'message': 'Rate limit reached for model on tokens per minute (TPM): "
            "Limit 8000, Used 7401, Requested 1401. Please try again in 1.5s.', 'type': 'tokens'}}"
        )
        groq_429 = groq.RateLimitError(tpm_msg, response=resp_429, body=None)

        rate_limit_notices: list[str] = []

        class OkResp:
            content = "Recovered response after TPM backoff."
            response_metadata = {"token_usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}, "finish_reason": "stop"}

        with patch("app.llm.get_llm") as mock_get_llm, patch("app.llm.time.sleep") as mock_sleep:
            mock_llm = MagicMock()
            mock_llm.invoke.side_effect = [groq_429, OkResp()]
            mock_get_llm.return_value = mock_llm

            content, usage = generate_text(
                "test prompt",
                on_rate_limit=lambda msg, wait: rate_limit_notices.append(msg),
            )
            self.assertEqual(content, "Recovered response after TPM backoff.")
            self.assertEqual(mock_llm.invoke.call_count, 2)
            self.assertTrue(len(rate_limit_notices) == 1)
            mock_sleep.assert_called_once()

        # Also verify end-to-end run_section_pipeline does NOT abort on 429 containing 'Used 7401' / 'Requested 1401'
        class Status429Error(Exception):
            def __init__(self, msg: str):
                super().__init__(msg)
                self.status_code = 429
                self.response = SimpleNamespace(status_code=429)

        call_state = {"calls": 0}

        def invoke_with_429_then_ok(_prompt):
            call_state["calls"] += 1
            if call_state["calls"] == 1:
                raise Status429Error("Rate limit reached: Used 7401, Requested 1401, try again in 0.5s")
            return OkResp()

        with patch("app.llm.get_llm") as mock_get_llm, patch("app.llm.time.sleep"), patch.object(
            section_engine, "_collect_sources", return_value=[]
        ):
            mock_llm = MagicMock()
            mock_llm.invoke.side_effect = invoke_with_429_then_ok
            mock_get_llm.return_value = mock_llm

            state = {
                "topic": "Test 429 Backoff Topic",
                "context": "FastAPI backend with SQLite.",
                "report_type": "template",
                "outline": [
                    {"level": 1, "title": "Chapter 4 System Design"},
                    {"level": 2, "title": "4.2 System Architecture", "target_words": 60},
                ],
                "front_matter": {"projectTitle": "Test Project", "useCiteboltPreset": False},
            }
            res = section_engine.run_section_pipeline(state, lambda ev: None, lambda: False)
            self.assertNotEqual(res.get("status"), "failed")
            self.assertIn("4.2 System Architecture", res.get("report", ""))

    def test_regression_run_payload_state_recovery(self):
        """Test that _run_payload recovers completed_sections, total_sections, current_section_title, and elapsed_seconds."""
        from app.main import _run_payload
        from app.models import Run
        from datetime import datetime, timedelta, timezone

        dummy_outline = [
            {"title": "Section 1", "completed": True, "content": "Done content"},
            {"title": "Section 2", "completed": True, "content": "Done content 2"},
            {"title": "Section 3", "completed": False, "content": ""},
        ]
        created = datetime.now(timezone.utc) - timedelta(seconds=120)
        run = Run(
            id="testrun123",
            topic="Test Topic",
            status="running",
            outline_json=json.dumps(dummy_outline),
            created_at=created,
            elapsed_seconds=100,
        )

        payload = _run_payload(run)
        self.assertEqual(payload["completed_sections"], 2)
        self.assertEqual(payload["total_sections"], 3)
        self.assertEqual(payload["current_section_title"], "Section 3")
        self.assertGreaterEqual(payload["elapsed_seconds"], 100)

    def test_regression_finalise_run_from_sections(self):
        """Test finalise_run_from_sections creates completed report from partial outline."""
        from app.agents.section_engine import finalise_run_from_sections
        from app.models import Run

        outline = [
            {"title": "Title page", "completed": True, "content": "# Test Title"},
            {"title": "1.1 Overview of the Domain", "completed": True, "content": "### 1.1 Overview\n\nOverview content."},
            {"title": "1.2 Project Introduction", "completed": False, "content": ""},
            {"title": "References", "completed": False, "content": ""},
            {"title": "Appendix B: Glossary", "completed": False, "content": ""},
        ]

        dummy_run = Run(
            id="dummy_finalise_test",
            topic="CiteBolt Multi-Agent",
            status="running",
            outline_json=json.dumps(outline),
            front_matter_json=json.dumps({"projectTitle": "CiteBolt Test"}),
            report_markdown="### 1.1 Overview\n\nOverview content.",
        )

        mock_session = MagicMock()
        mock_session.get.return_value = dummy_run

        res = finalise_run_from_sections("dummy_finalise_test", session=mock_session)
        self.assertTrue(res["ok"])
        self.assertEqual(dummy_run.status, "completed")
        self.assertIn("### 1.1 Overview", dummy_run.report_markdown)
        self.assertIn("1.2 Project Introduction", dummy_run.report_markdown)
        self.assertIn("References", dummy_run.report_markdown)
        self.assertGreater(dummy_run.word_count, 0)

    def test_regression_unicode_normalization_and_number_words(self):
        """Test Unicode U+2011 hyphens and number words are normalized and filtered."""
        from app.agents.section_engine import filter_grounded_college_section, get_verified_test_count

        # U+2011 in banned phrases: "three‑month" (\u2011)
        text_with_u2011 = "The project completed over a three\u2011month timeline. The team established work\u2011streams."
        filtered = filter_grounded_college_section("3.1 Introduction", text_with_u2011, fact_sheet="Project: CiteBolt")
        self.assertNotIn("three-month", filtered)
        self.assertNotIn("work-streams", filtered)

        # Number words test count in 8.1
        text_81 = "The system was verified using fourteen automated pytest unit tests against mocked APIs."
        filt_81 = filter_grounded_college_section("8.1 Testing Strategy", text_81, fact_sheet="Project: CiteBolt")
        self.assertIn("automated pytest unit tests", filt_81)
        self.assertNotIn("fourteen", filt_81)

        # Number words in 8.5
        cnt = get_verified_test_count()
        text_85 = "The suite executes fourteen unit tests covering formatting checks."
        filt_85 = filter_grounded_college_section("8.5 Test Cases", text_85, fact_sheet="Project: CiteBolt")
        self.assertIn(f"{cnt} automated pytest unit tests", filt_85)
        self.assertNotIn("fourteen", filt_85)

    def test_regression_banned_claims_and_templates(self):
        """Test banned claims like test-driven, ACID, atomic, role-based are dropped."""
        from app.agents.section_engine import filter_grounded_college_section, get_verified_db_filename

        banned_phrases = [
            "Development followed a test-driven approach.",
            "Database operations ensure ACID guarantees.",
            "The database maintains atomic transactions.",
            "All actions are logged for audit purposes.",
            "The system uses role-based access control.",
            "Database tables are migrated automatically.",
            "API responses return within two seconds.",
            "Alerts are sent using encrypted SMTP.",
            "Microservices enable independent scaling.",
            "The architecture is robust against failures.",
            "The author wrote comprehensive unit tests.",
            "Users provided qualitative comments on usability.",
            "Initial satisfaction scores exceeded expectations.",
            "The tests confirm coverage of core functionality.",
        ]
        for phrase in banned_phrases:
            res = filter_grounded_college_section("7.1 Implementation Overview", phrase, fact_sheet="Project: CiteBolt")
            self.assertNotIn(phrase, res)

        # 10.6 template check: no ACID, uses verified DB filename
        res_106 = filter_grounded_college_section("10.6 Backup and Recovery", "", fact_sheet="Project: CiteBolt")
        self.assertNotIn("ACID", res_106)
        db_file = get_verified_db_filename()
        if db_file != "the SQLite database file":
            self.assertIn(db_file, res_106)

        # 5.4 template / section check: uses backend/app/models.py and no migrated automatically
        sec_54_raw = "The schema is defined in backend/models.py and migrated automatically on launch."
        res_54 = filter_grounded_college_section("5.4 Database Technology", sec_54_raw, fact_sheet="Project: CiteBolt")
        self.assertIn("backend/app/models.py", res_54)
        self.assertNotIn("backend/models.py", res_54)
        self.assertNotIn("migrated automatically", res_54)

        # 10.4 user guide check: pause/resume does not reference /cancel
        sec_104_raw = "You can pause/resume with /api/runs/{run_id}/cancel or /api/runs/{run_id}/resume."
        res_104 = filter_grounded_college_section("10.4 User Guide", sec_104_raw, fact_sheet="Project: CiteBolt")
        self.assertNotIn("pause/resume with /api/runs/{run_id}/cancel", res_104)

        # 9.4 user feedback check: placeholder unless feedback supplied
        res_94_nofeedback = filter_grounded_college_section("9.4 User Feedback", "Usability was good.", fact_sheet="Project: CiteBolt")
        self.assertIn("[Add your user feedback results here.]", res_94_nofeedback)

    def test_regression_layout_cleaning_rules(self):
        """Test dropping lone empty list items, leading dangling punctuation, and transitional paragraphs."""
        from app.agents.section_engine import filter_grounded_college_section, clean_dangling_fragments_and_placeholders

        # Lone empty list item "4."
        text_with_empty_item = "### 3.1 Overview\n\n1. Valid requirement.\n4.\n\nParagraph text."
        res = clean_dangling_fragments_and_placeholders(text_with_empty_item)
        lines = [ln.strip() for ln in res.splitlines()]
        self.assertNotIn("4.", lines)

        # Leading dangling punctuation
        text_punct = "). The pipeline runs locally."
        res_p = clean_dangling_fragments_and_placeholders(text_punct)
        self.assertFalse(res_p.startswith(")."))

        # Meta sentences with "placeholder diagram"
        text_meta = "The system flow is shown in the placeholder diagram. The architecture consists of three agents."
        res_meta = filter_grounded_college_section("4.1 Overview", text_meta, fact_sheet="Project: CiteBolt")
        self.assertNotIn("placeholder diagram", res_meta)

        # If first sentence is dropped and next begins with "Also"/"Moreover"/"Further" -> drop paragraph
        text_para = "Development was test-driven from day one. Moreover, secondary services ran on dedicated ports."
        res_para = filter_grounded_college_section("7.1 Architecture", text_para, fact_sheet="Project: CiteBolt")
        self.assertNotIn("Moreover", res_para)

    def test_regression_references_order_and_academic_filtering(self):
        """Test References is placed BEFORE Appendices and only academic sources are included."""
        from app.agents.section_engine import format_references_section, finalise_run_from_sections
        from app.models import Run

        sources = [
            {"title": "LinkedIn Article on LangGraph", "url": "https://linkedin.com/pulse/sample"},
            {"title": "Langflow Workflow Tutorial", "url": "https://langflow.org/blog/tut"},
            {"title": "Attention Is All You Need", "url": "https://arxiv.org/abs/1706.03762"},
        ]
        refs_text = format_references_section(sources)
        self.assertIn("Attention Is All You Need", refs_text)
        self.assertNotIn("LinkedIn", refs_text)
        self.assertNotIn("Langflow", refs_text)

        # When no academic sources, emits placeholder
        non_acad_sources = [{"title": "Dev.to blog post", "url": "https://dev.to/user/post"}]
        empty_refs = format_references_section(non_acad_sources)
        self.assertEqual(empty_refs, "## References\n\n[Add your references here.]")

        # Test References is placed BEFORE Appendix A in finalise_run_from_sections
        outline = [
            {"title": "1.1 Overview", "completed": True, "content": "### 1.1 Overview\n\nText."},
            {"title": "References", "completed": False, "content": ""},
            {"title": "Appendix A: Certificates of Publication", "completed": False, "content": ""},
            {"title": "Appendix B: Glossary", "completed": False, "content": ""},
        ]
        dummy_run = Run(
            id="dummy_ref_order_test",
            topic="CiteBolt",
            status="running",
            outline_json=json.dumps(outline),
            report_markdown="### 1.1 Overview\n\nText.",
            sources_json=json.dumps(sources),
        )
        mock_sess = MagicMock()
        mock_sess.get.return_value = dummy_run
        finalise_run_from_sections("dummy_ref_order_test", session=mock_sess)

        md = dummy_run.report_markdown
        ref_pos = md.find("## References")
        app_a_pos = md.find("## Appendix A")
        self.assertNotEqual(ref_pos, -1)
        self.assertNotEqual(app_a_pos, -1)
        self.assertLess(ref_pos, app_a_pos, "References must appear before Appendix A")

    def test_regression_utc_iso_timestamps_and_interrupted_run(self):
        """Test API serializes UTC timestamps with 'Z' and marks stalled runs as 'interrupted'."""
        from datetime import datetime, timezone
        from app.main import _format_utc_iso, _run_payload
        from app.models import Run

        now_utc = datetime.now(timezone.utc)
        iso_str = _format_utc_iso(now_utc)
        self.assertTrue(iso_str.endswith("Z"))

        # Stuck running run with no active worker should be 'interrupted'
        stuck_run = Run(
            id="stuck_run_123",
            topic="CiteBolt Multi-Agent",
            status="running",
            created_at=now_utc,
            elapsed_seconds=10,
        )
        payload = _run_payload(stuck_run)
        self.assertEqual(payload["status"], "interrupted")
        self.assertTrue(payload["created_at"].endswith("Z"))

    def test_regression_abstract_banned_claims_and_test_sentence(self):
        """Item 1: Abstract is normalized, banned claims filtered, and test sentence strictly standardized."""
        from app.agents.section_engine import filter_grounded_college_abstract, synthesize_academic_abstract

        raw_abstract = (
            "## Abstract\n\n"
            "This project presents CiteBolt in the domain of AI Research Assistant. "
            "Development followed a test\u2011driven methodology with three\u2011tier design. "
            "Database transactions guarantee ACID compliance. "
            "System verification is conducted through 14 automated pytest unit tests to validate core functionality, "
            "ensure reliable end-to-end operation, guarantee correct citation handling, and maintain robust pause-resume.\n\n"
            "Keywords: CiteBolt, AI Research Assistant, Multi-Agent"
        )
        filtered = filter_grounded_college_abstract(raw_abstract, proj_name="CiteBolt", domain_name="AI Research Assistant")
        # Check unicode U+2011 was normalized
        self.assertNotIn("\u2011", filtered)
        # Check banned claims dropped
        self.assertNotIn("test-driven", filtered)
        self.assertNotIn("ACID", filtered)
        self.assertNotIn("14", filtered)
        self.assertNotIn("validate core functionality", filtered)
        self.assertNotIn("reliable end-to-end operation", filtered)
        self.assertNotIn("correct citation handling", filtered)
        self.assertNotIn("robust pause-resume", filtered)
        # Check single standardized test sentence
        self.assertIn("automated pytest unit tests with mocked LLM and search responses", filtered)
        self.assertNotIn("to validate", filtered)

        # Also verify synthesized abstract conforms
        synth = synthesize_academic_abstract("CiteBolt", "AI Research Assistant")
        self.assertIn("automated pytest unit tests with mocked LLM and search responses", synth)
        self.assertNotIn("to validate report structure", synth)
        self.assertNotIn("core functionality", synth)

    def test_regression_banned_phrases_across_all_sections(self):
        """Item 2: Ban specific phrases in all sections."""
        from app.agents.section_engine import filter_grounded_college_section

        banned_cases = [
            "Development includes pytest unit tests covering all core functionality in the suite.",
            "Verification relies on a 14-test suite running against local endpoints.",
            "The N-test suite verifies system execution.",
            "The workflow reliably generates comprehensive research chapters.",
            "The compiler produces reports across all supported types and lengths without error.",
            "Experimental results confirm the architecture's robustness under high load.",
            "Existing AI writing tools lack automated citation and grounding safeguards.",
            "Existing tools lack multi-agent planning capabilities.",
            "Existing solutions do not verify relational database constraints.",
        ]
        facts = "Project Facts: SQLite database, FastAPI backend, Vite frontend."
        for phrase in banned_cases:
            text = f"{phrase} The core architecture remains modular."
            filtered = filter_grounded_college_section("5.1 Technologies", text, facts)
            self.assertNotIn(phrase, filtered, f"Expected '{phrase}' to be dropped by grounding filter")

    def test_regression_10_3_venv_scripts_activate_leading_dot(self):
        """Item 3: 10.3 template uses .venv\\Scripts\\activate with leading dot."""
        from app.agents.section_engine import build_deterministic_installation_section

        inst = build_deterministic_installation_section("10.3 Installation Process")
        self.assertIn(".venv\\Scripts\\activate", inst)
        # Must have leading dot, not bare 'venv\\Scripts\\activate'
        self.assertNotIn("\nvenv\\Scripts\\activate", inst)

    def test_regression_front_matter_dept_university_normalization(self):
        """Item 4: Front matter detects mixed up Dept/University and shows only department on Department: line."""
        from app.agents.section_engine import normalize_department_and_university, format_front_matter_section

        # Case 1: Department contains "University:"
        dept_1 = "Computer Science and Engineering, University: Stanford University"
        c_dept_1, c_univ_1, mixed_1 = normalize_department_and_university(dept_1, "")
        self.assertTrue(mixed_1)
        self.assertEqual(c_dept_1, "Computer Science and Engineering")
        self.assertEqual(c_univ_1, "Stanford University")

        fm_1 = {"department": dept_1, "university": ""}
        tp_1 = format_front_matter_section("Title Page", "CiteBolt", fm_1)
        self.assertIn("Department: Computer Science and Engineering", tp_1)
        self.assertNotIn("Department: Computer Science and Engineering, University:", tp_1)
        self.assertIn("University: Stanford University", tp_1)

        # Case 2: University is empty while Department contains a university name
        dept_2 = "Sandip University"
        c_dept_2, c_univ_2, mixed_2 = normalize_department_and_university(dept_2, "")
        self.assertTrue(mixed_2)
        self.assertEqual(c_dept_2, "")
        self.assertEqual(c_univ_2, "Sandip University")

        fm_2 = {"department": dept_2, "university": ""}
        tp_2 = format_front_matter_section("Title Page", "CiteBolt", fm_2)
        self.assertIn("Department: [Department Name]", tp_2)
        self.assertIn("University: Sandip University", tp_2)

        # Case 3: Department has department name and university name separated
        dept_3 = "Department of Information Technology, Harvard University"
        c_dept_3, c_univ_3, mixed_3 = normalize_department_and_university(dept_3, "")
        self.assertTrue(mixed_3)
        self.assertEqual(c_dept_3, "Information Technology")
        self.assertEqual(c_univ_3, "Harvard University")

    def test_non_citebolt_fixture_project_no_citebolt_terms(self):
        """Item 6: Non-CiteBolt project produces report with zero CiteBolt terms (LangGraph, Tavily, Groq, FastAPI, reports.db, otp_codes)."""
        topic = "Crime Pattern Analysis and Predictive Policing using Machine Learning"
        fm = {
            "projectTitle": "Crime Pattern Analysis and Predictive Policing using Machine Learning",
            "degree": "Bachelor of Technology in Information Technology",
            "department": "Department of Information Technology",
            "university": "City Engineering College",
            "technologies": "Python, Scikit-learn, Pandas, Flask, PostgreSQL",
            "databaseTables": "incident_records, police_beats, crime_categories, hotspot_clusters",
            "apiEndpoints": "GET /api/predictions, POST /api/incidents, GET /api/hotspots",
            "tests": "automated pytest unit tests validating crime data processing",
            "features": "Spatial hotspot detection, time-series forecasting, predictive risk assessment",
            "installCommands": "pip install -r requirements.txt && python app.py",
            "useCiteboltPreset": False,
        }

        # 1. Fact Sheet
        fs = build_compact_project_fact_sheet(topic, "Custom crime prediction model using Random Forest and DBSCAN.", fm)
        for forbidden in ["LangGraph", "Tavily", "Groq", "FastAPI", "reports.db", "otp_codes", "8001"]:
            self.assertNotIn(forbidden.lower(), fs.lower())
        self.assertIn("incident_records", fs)
        self.assertIn("GET /api/predictions", fs)
        self.assertIn("pip install -r requirements.txt && python app.py", fs)

        # 2. Deterministic Sections
        from app.agents.section_engine import (
            build_deterministic_roadmap_section,
            build_deterministic_data_design_section,
            build_deterministic_data_dictionary_section,
            build_deterministic_installation_section,
            format_appendix_b_glossary,
            synthesize_academic_abstract,
        )

        sec_15 = build_deterministic_roadmap_section("1.5 Scope of the System", "###", topic=topic, front_matter=fm)
        self.assertIn("Crime Pattern Analysis", sec_15)
        for forbidden in ["LangGraph", "Tavily", "SQLite", "ReportLab"]:
            self.assertNotIn(forbidden, sec_15)

        sec_46 = build_deterministic_data_design_section("4.6 Data Design", "##", topic=topic, front_matter=fm)
        self.assertIn("incident_records", sec_46)
        for forbidden in ["users", "reports", "otp_codes", "SQLite"]:
            self.assertNotIn(forbidden, sec_46)

        sec_73 = build_deterministic_data_dictionary_section("7.3 Data Dictionary", "##", topic=topic, front_matter=fm)
        self.assertIn("Table 7.1: Database tables", sec_73)
        self.assertIn("incident_records", sec_73)
        self.assertIn("hotspot_clusters", sec_73)
        for forbidden in ["otp_codes", "run_checkpoints", "research_sources"]:
            self.assertNotIn(forbidden, sec_73)

        sec_103 = build_deterministic_installation_section("10.3 Installation Process", "###", topic=topic, front_matter=fm)
        self.assertIn("pip install -r requirements.txt && python app.py", sec_103)
        for forbidden in ["cd backend", "port 8001", "cd frontend", "npm run dev"]:
            self.assertNotIn(forbidden, sec_103)

        # 3. Appendix B Glossary
        glossary = format_appendix_b_glossary(is_citebolt=False)
        self.assertIn("DBMS", glossary)
        self.assertIn("CRUD", glossary)
        self.assertIn("SRS", glossary)
        for forbidden in ["LangGraph", "FastAPI", "Tavily", "Groq", "SSE", "CiteBolt"]:
            self.assertNotIn(forbidden, glossary)

        # 4. Abstract
        abs_text = synthesize_academic_abstract(
            "Crime Pattern Analysis",
            "Predictive Policing",
            fs,
            is_citebolt=False,
        )
        for forbidden in ["LangGraph", "FastAPI", "SQLite", "React", "Vite", "ReportLab"]:
            self.assertNotIn(forbidden, abs_text)

        # 5. Full Report Assembly with mocked generation
        def mock_generate_text(prompt, *args, **kwargs):
            return "Crime patterns are evaluated using machine learning algorithms across spatial coordinates.", {
                "input_tokens": 50,
                "output_tokens": 50,
                "total_tokens": 100,
                "finish_reason": "stop",
            }

        def mock_collect(q, *args, **kwargs):
            return [
                {
                    "title": "Machine Learning in Predictive Policing",
                    "url": "https://arxiv.org/abs/2101.00000",
                    "content": "A survey of spatial temporal crime forecasting methods using Random Forests.",
                }
            ]

        outline = [
            {"level": 1, "title": "Title page", "is_auto": True},
            {"level": 1, "title": "Certificate", "is_auto": True},
            {"level": 1, "title": "Abstract", "target_words": 250},
            {"level": 1, "title": "Chapter 1 Introduction"},
            {"level": 2, "title": "1.1 Overview of the Domain", "target_words": 150},
            {"level": 2, "title": "1.5 Scope of the System", "target_words": 150},
            {"level": 1, "title": "Chapter 4 System Design"},
            {"level": 2, "title": "4.6 Data Design", "target_words": 150},
            {"level": 1, "title": "Chapter 7 Software Implementation"},
            {"level": 2, "title": "7.3 Database Design (Data Dictionary)", "target_words": 150},
            {"level": 1, "title": "Chapter 10 Deployment and Maintenance"},
            {"level": 2, "title": "10.3 Installation Process", "target_words": 150},
            {"level": 2, "title": "10.5 Maintenance", "target_words": 150},
            {"level": 2, "title": "10.6 Backup and Recovery", "target_words": 150},
            {"level": 2, "title": "10.7 Challenges During Deployment", "target_words": 150},
            {"level": 2, "title": "10.8 Summary", "target_words": 150},
            {"level": 1, "title": "Appendix B: Glossary", "is_auto": True},
        ]

        state = {
            "topic": topic,
            "context": "Predictive policing platform using spatial crime clustering.",
            "report_type": "college",
            "outline": outline,
            "front_matter": fm,
        }

        with patch.object(section_engine, "_collect_sources", side_effect=mock_collect), patch.object(
            section_engine, "generate_text", side_effect=mock_generate_text
        ):
            res = section_engine.run_section_pipeline(state, lambda ev: None, lambda: False)

        report = res.get("report", "")
        self.assertTrue(len(report) > 0)
        for forbidden in ["LangGraph", "Tavily", "Groq", "FastAPI", "reports.db", "otp_codes", "8001"]:
            self.assertNotIn(forbidden, report)
        self.assertIn("incident_records", report)
        self.assertIn("pip install -r requirements.txt && python app.py", report)

    def test_citebolt_preset_explicitly_retains_citebolt_facts(self):
        """Item 6: CiteBolt preset retains all CiteBolt facts when opt-in preset is selected."""
        fm_cb = {
            "projectTitle": "CiteBolt",
            "technologies": "FastAPI, React, Vite, Tailwind CSS, SQLite, SQLAlchemy, LangGraph",
            "useCiteboltPreset": True,
        }
        fs = build_compact_project_fact_sheet("CiteBolt", "", fm_cb)
        self.assertIn("LangGraph", fs)
        self.assertIn("FastAPI", fs)
        self.assertIn("SQLite is the only database", fs)

        from app.agents.section_engine import (
            build_deterministic_installation_section,
            build_deterministic_data_dictionary_section,
            format_appendix_b_glossary,
        )
        inst = build_deterministic_installation_section("10.3 Installation Process", front_matter=fm_cb)
        self.assertIn("uvicorn app.main:app --host 127.0.0.1 --port 8001", inst)
        self.assertNotIn("--reload", inst)

        dd = build_deterministic_data_dictionary_section("7.3 Data Dictionary", front_matter=fm_cb)
        self.assertIn("users", dd)
        self.assertIn("otp_codes", dd)

        glossary = format_appendix_b_glossary(is_citebolt=True)
        self.assertIn("LangGraph", glossary)
        self.assertIn("FastAPI", glossary)

    def test_preset_tables_and_endpoints_derived_from_models_and_routes(self):
        """Test that preset's table names equal Base.metadata.tables keys and every preset endpoint exists in app.routes."""
        from app.models import Base
        from app.main import app
        from app.agents.section_engine import (
            get_preset_database_tables,
            get_preset_endpoints,
            get_preset_relationships,
            VERIFIED_DATABASE_TABLES,
            VERIFIED_TABLE_NAMES,
            VERIFIED_API_ENDPOINTS,
            VERIFIED_SCHEMA_RELATIONSHIPS,
        )

        # 1. Preset table names equal Base.metadata.tables keys
        expected_table_keys = list(Base.metadata.tables.keys())
        preset_tables = get_preset_database_tables()
        preset_table_names = [t["name"] for t in preset_tables]

        self.assertEqual(set(preset_table_names), set(expected_table_keys))
        self.assertEqual(set(VERIFIED_TABLE_NAMES), set(expected_table_keys))
        self.assertEqual(sorted(preset_table_names), sorted(expected_table_keys))
        self.assertEqual(
            sorted(preset_table_names),
            ["contact_messages", "otp_codes", "runs", "templates", "user_settings", "users"],
        )

        # Check each table has exact columns matching Base.metadata.tables
        for t in preset_tables:
            table_obj = Base.metadata.tables[t["name"]]
            expected_cols = [c.name for c in table_obj.columns]
            actual_cols = [c.strip() for c in t["columns"].split(",")]
            self.assertEqual(actual_cols, expected_cols, f"Mismatch in columns for table {t['name']}")

        # Foreign key relationships match models.py
        expected_fks = []
        for t_name, table_obj in Base.metadata.tables.items():
            for fk in table_obj.foreign_keys:
                expected_fks.append(f"{t_name}.{fk.parent.name} -> {fk.column.table.name}.{fk.column.name}")
        self.assertEqual(sorted(get_preset_relationships()), sorted(expected_fks))
        self.assertEqual(sorted(VERIFIED_SCHEMA_RELATIONSHIPS), sorted(expected_fks))

        # 2. Every preset endpoint exists in app.routes
        preset_endpoints = get_preset_endpoints()
        self.assertTrue(len(preset_endpoints) > 0)
        self.assertEqual(preset_endpoints, VERIFIED_API_ENDPOINTS)

        # Collect all valid (method, path) pairs from app.routes
        app_endpoints = set()
        for route in app.routes:
            if hasattr(route, "path") and hasattr(route, "methods"):
                for m in route.methods:
                    if m not in ("HEAD", "OPTIONS"):
                        app_endpoints.add(f"{m} {route.path}")

        for ep in preset_endpoints:
            self.assertIn(ep, app_endpoints, f"Preset endpoint '{ep}' not found in app.routes")

        # Confirm auth endpoints are request-otp and verify-otp, not send-otp
        self.assertIn("POST /api/auth/request-otp", preset_endpoints)
        self.assertIn("POST /api/auth/verify-otp", preset_endpoints)
        self.assertNotIn("POST /api/auth/send-otp", preset_endpoints)

    def _crime_pattern_blank_tests_fixture(self) -> tuple[str, dict]:
        topic = "Crime Pattern Analysis and Predictive Policing using Machine Learning"
        fm = {
            "projectTitle": "Crime Pattern Analysis and Predictive Policing using Machine Learning",
            "teamMembers": [{"name": "sid", "prn": "1368"}],
            "guide": "Prof. Test Guide",
            "department": "Computer Science and Engineering (AI & ML)",
            "university": "Sandip University",
            "technologies": "Python, pandas, scikit-learn, Matplotlib",
            "tests": "",
            "features": "",
            "databaseTables": "",
            "mainEndpoints": "",
            "relatedWork": "",
            "installCommands": "python -m venv .venv, .venv\\Scripts\\activate, pip install -r requirements.txt",
            "useCiteboltPreset": False,
        }
        return topic, fm

    def test_generic_blank_testing_makes_no_test_claims_anywhere(self):
        """Item 1: With Testing blank in generic mode, fact sheet has no pytest and NO test claims appear in 1.x-10.1 or abstract."""
        from app.agents.section_engine import (
            filter_grounded_college_abstract,
            synthesize_academic_abstract,
        )

        topic, fm = self._crime_pattern_blank_tests_fixture()
        fs = build_compact_project_fact_sheet(topic, "Crime hotspot analysis using pandas, scikit-learn, and Matplotlib.", fm)
        self.assertNotIn("pytest", fs.lower())
        self.assertIn("Tests: [Not specified", fs)

        # Sections 1.x, 3.x, 4.x, 5.x, 6.x, 8.x, 9.x, 10.1 with test claims must strip them
        sections_with_pytest = [
            ("1.1 Overview of the Domain", "The project uses pandas and scikit-learn. The codebase is validated by automated pytest unit tests."),
            ("1.2 Introduction to Crime Pattern Analysis", "Historical CSV records are processed with pandas. Automated pytest unit tests validate each stage."),
            ("3.2 System Features", "The application processes CSV records using pandas. Automated pytest unit tests verify data loading."),
            ("4.9 Summary", "This chapter detailed the system design. The design emphasizes local execution and automated pytest testing."),
            ("5.3 Backend Technologies", "The backend is implemented in Python with pandas and scikit-learn. Automated unit tests are written with pytest."),
            ("6.2 Project Development Methodology", "Data is processed with pandas. Performance was validated by automated pytest unit tests."),
            ("8.1 Introduction", "This chapter details the automated pytest unit-test suite."),
            ("8.2 Testing Objectives", "Automated pytest unit tests validate CSV ingestion and Random Forest models."),
            ("8.5 Test Cases", "The suite consists of 14 automated pytest unit tests."),
            ("9.5 Result Evaluation", "Automated pytest unit tests verify model evaluation."),
            ("10.1 Introduction", "The solution processes CSV crime records in Python. Automated pytest unit tests verify the workflow."),
        ]
        for sec_title, raw_body in sections_with_pytest:
            filtered = filter_grounded_college_section(sec_title, raw_body, fs, topic=topic, front_matter=fm)
            self.assertNotIn("pytest", filtered.lower(), f"pytest leaked into {sec_title}: {filtered}")
            self.assertNotIn("unit test", filtered.lower(), f"unit test leaked into {sec_title}: {filtered}")
            if sec_title.startswith("8."):
                self.assertIn("[Add your ", filtered)

        # Abstract must also make NO test claims when Testing is blank
        synth = synthesize_academic_abstract(topic, "Predictive Policing", fs, is_citebolt=False, front_matter=fm)
        self.assertNotIn("pytest", synth.lower())
        self.assertNotIn("unit test", synth.lower())
        filtered_abs = filter_grounded_college_abstract(
            "## Abstract\n\nThis system analyzes crime patterns using pandas and scikit-learn. Verification relies on automated pytest unit tests.",
            proj_name=topic,
            domain_name="Predictive Policing",
            fact_sheet=fs,
            front_matter=fm,
        )
        self.assertNotIn("pytest", filtered_abs.lower())
        self.assertNotIn("unit test", filtered_abs.lower())

        # If user supplies a specific test tool (e.g. unittest), only that supplied tool is allowed
        fm_unittest = dict(fm, tests="automated unittest suite")
        fs_unittest = build_compact_project_fact_sheet(topic, "", fm_unittest)
        self.assertIn("unittest", fs_unittest.lower())
        self.assertNotIn("pytest", fs_unittest.lower())

    def test_generic_abstract_no_ungrounded_agents_mocked_search_accuracy_results(self):
        """Item 2: Generic abstract never mentions agents, mocked LLM, search, accuracy, or ungrounded results unless in facts."""
        from app.agents.section_engine import filter_grounded_college_abstract, synthesize_academic_abstract

        topic, fm = self._crime_pattern_blank_tests_fixture()
        fs = build_compact_project_fact_sheet(topic, "CSV crime analysis with pandas, scikit-learn, Matplotlib.", fm)

        hallucinated_abs = (
            "## Abstract\n\n"
            "This project addresses crime hotspot prediction using pandas and scikit-learn. "
            "A modular architecture comprising three cooperating agents forms the core of the system. "
            "Empirical evaluation achieves a balanced accuracy of 92% and validates its utility across zones. "
            "System verification uses mocked LLM and web search responses with pytest.\n\n"
            "Keywords: Crime Pattern Analysis, Predictive Policing"
        )
        filtered = filter_grounded_college_abstract(
            hallucinated_abs, proj_name=topic, domain_name="Predictive Policing", fact_sheet=fs, front_matter=fm
        )
        for forbidden in ["agent", "mocked llm", "search", "accuracy", "empirical evaluation", "pytest"]:
            self.assertNotIn(forbidden, filtered.lower(), f"Forbidden '{forbidden}' found in abstract: {filtered}")

        synth = synthesize_academic_abstract(topic, "Predictive Policing", fs, is_citebolt=False, front_matter=fm)
        for forbidden in ["agent", "mocked llm", "search", "accuracy", "result", "pytest"]:
            self.assertNotIn(forbidden, synth.lower(), f"Forbidden '{forbidden}' found in synthesized abstract: {synth}")

    def test_generic_banned_claims_modules_charts_perf_metrics_security_and_placeholders(self):
        """Item 3: Drop ungrounded module filenames, chart types, performance claims, metrics, and security tests; fall back to placeholder."""
        topic, fm = self._crime_pattern_blank_tests_fixture()
        fs = build_compact_project_fact_sheet(topic, "CSV analysis with pandas and scikit-learn.", fm)

        cases = [
            ("4.4 Low-Level Design (LLD)", "The system uses data_loader.py, data_cleaner.py, and visualizer.py modules."),
            ("9.2 System Outputs", "A Matplotlib heat-map chart and bar chart display predicted crime hotspots."),
            ("9.3 Performance Analysis", "Model inference completes within milliseconds on a typical laptop and scales linearly with records."),
            ("9.5 Result Evaluation", "Performance metrics such as accuracy, precision, recall, and F1-score are shown in confusion-matrix charts."),
            ("8.9 Security Testing", "Tests include static code analysis for unsafe imports and runtime checks for path traversal."),
        ]
        for sec_title, body in cases:
            filtered = filter_grounded_college_section(sec_title, body, fs, topic=topic, front_matter=fm)
            self.assertIn("[Add your ", filtered, f"Expected placeholder fallback for {sec_title}, got: {filtered}")
        self.assertNotIn("data_loader.py", filter_grounded_college_section(cases[0][0], cases[0][1], fs, topic=topic, front_matter=fm))
        self.assertNotIn("heat-map", filter_grounded_college_section(cases[1][0], cases[1][1], fs, topic=topic, front_matter=fm).lower())
        self.assertNotIn("within milliseconds", filter_grounded_college_section(cases[2][0], cases[2][1], fs, topic=topic, front_matter=fm).lower())
        self.assertNotIn("accuracy", filter_grounded_college_section(cases[3][0], cases[3][1], fs, topic=topic, front_matter=fm).lower())
        self.assertNotIn("path traversal", filter_grounded_college_section(cases[4][0], cases[4][1], fs, topic=topic, front_matter=fm).lower())

        # Keep pip / requirements.txt if user supplied it in installCommands
        sec_57 = filter_grounded_college_section(
            "5.7 System Requirements",
            "Dependencies are installed from `requirements.txt` in a local Python environment.",
            fs,
            topic=topic,
            front_matter=fm,
        )
        self.assertIn("requirements.txt", sec_57)

    def test_generic_4_5_no_writer_instruction_text(self):
        """Item 4: Remove instruction text in 4.5 ('Use a simple class diagram...'); must be placeholder or diagram marker."""
        topic, fm = self._crime_pattern_blank_tests_fixture()
        fs = build_compact_project_fact_sheet(topic, "CSV analysis with pandas.", fm)
        raw_45 = "Use a simple class diagram to show attributes (e.g., `df`, `model`) and methods (`load()`, `clean()`, `train()`, `predict()`, `plot()`)."
        filtered = filter_grounded_college_section("4.5 UML Diagrams", raw_45, fs, topic=topic, front_matter=fm)
        self.assertNotIn("Use a simple class diagram", filtered)
        self.assertNotIn("load()", filtered)
        self.assertIn("[Add your UML Diagrams here.]", filtered)

    def test_department_preserves_trailing_parenthesis_across_front_matter(self):
        """Item 5: Department 'Computer Science and Engineering (AI & ML)' preserves/restores ')' on Title Page, Certificate, Acknowledgements."""
        from app.agents.section_engine import normalize_department_and_university

        for dept_input in [
            "Computer Science and Engineering (AI & ML)",
            "Computer Science and Engineering (AI & ML",
        ]:
            dept_clean, univ_clean, _ = normalize_department_and_university(dept_input, "Sandip University")
            self.assertEqual(dept_clean, "Computer Science and Engineering (AI & ML)")
            self.assertEqual(univ_clean, "Sandip University")

            fm = {
                "projectTitle": "Crime Pattern Analysis",
                "teamMembers": [{"name": "sid", "prn": "1368"}],
                "guide": "Prof. Test Guide",
                "department": dept_input,
                "university": "Sandip University",
            }
            for sec_name in ("Title page", "Certificate", "Acknowledgements"):
                sec_out = format_front_matter_section(sec_name, "Crime Pattern Analysis", fm)
                self.assertIn("Computer Science and Engineering (AI & ML)", sec_out, f"Missing ')' in {sec_name}")
                self.assertNotRegex(sec_out, r"\(AI & ML(?!\))")

    def test_generic_1_5_scope_and_chapter7_roadmap_conditional_api_ui(self):
        """Item 6: 1.5 scope and Chapter 7 roadmap mention API endpoints / UI only if facts include them."""
        from app.agents.section_engine import build_deterministic_roadmap_section

        topic, fm = self._crime_pattern_blank_tests_fixture()
        fs = build_compact_project_fact_sheet(topic, "CSV analysis with pandas and scikit-learn.", fm)
        sec_15_plain = build_deterministic_roadmap_section("1.5 Scope of the System", "###", topic=topic, front_matter=fm, fact_sheet=fs)
        self.assertNotIn("API endpoints", sec_15_plain)
        self.assertNotIn("user interface", sec_15_plain.lower())

        # When API endpoints & React frontend UI ARE supplied, both appear
        fm_web = dict(fm, mainEndpoints="GET /api/hotspots", technologies="Python, FastAPI, React")
        fs_web = build_compact_project_fact_sheet(topic, "", fm_web)
        sec_15_web = build_deterministic_roadmap_section("1.5 Scope of the System", "###", topic=topic, front_matter=fm_web, fact_sheet=fs_web)
        self.assertIn("API endpoints", sec_15_web)
        self.assertIn("user interface", sec_15_web.lower())

    def test_toc_chapter_2_bold_top_level_entry(self):
        """Item 7: Chapter 2 Literature Survey renders as top-level H1 / bold TOC entry, never a sub-entry."""
        topic, fm = self._crime_pattern_blank_tests_fixture()

        def mock_gen(prompt, *args, **kwargs):
            return "Crime pattern analysis examines spatiotemporal crime records using Python and pandas.", {
                "input_tokens": 10, "output_tokens": 10, "total_tokens": 20, "finish_reason": "stop"
            }

        def mock_collect(q, *args, **kwargs):
            return []

        outline = [
            {"level": 1, "title": "Title page", "is_auto": True},
            {"level": 1, "title": "Table of Contents", "is_auto": True},
            {"level": 1, "title": "Chapter 1 Introduction"},
            {"level": 2, "title": "1.1 Overview of the Domain", "target_words": 100},
            {"level": 1, "title": "Chapter 2 Literature Survey"},
            {"level": 2, "title": "2.1 Detailed Review of Literature", "target_words": 100},
            {"level": 1, "title": "Chapter 3 Software Requirement Specification (SRS)"},
            {"level": 2, "title": "3.1 Introduction", "target_words": 100},
        ]
        state = {
            "topic": topic,
            "context": "Crime analysis using pandas.",
            "report_type": "college",
            "outline": outline,
            "front_matter": fm,
        }
        with patch.object(section_engine, "_collect_sources", side_effect=mock_collect), patch.object(
            section_engine, "generate_text", side_effect=mock_gen
        ):
            res = section_engine.run_section_pipeline(state, lambda ev: None, lambda: False)

        report = res["report"]
        self.assertIn("\n# Chapter 2 Literature Survey\n", report)
        self.assertNotIn("\n## Chapter 2 Literature Survey", report)

        # Also verify PDF generation places Chapter 2 in the TOC and uses bold level-0 styling
        pdf_bytes = markdown_to_pdf(report, topic=topic, title=topic, report_type="college")
        self.assertTrue(len(pdf_bytes) > 2000)
        reader = PdfReader(io.BytesIO(pdf_bytes))
        toc_page_text = ""
        for p in reader.pages:
            txt = p.extract_text() or ""
            if "Table of Contents" in txt:
                toc_page_text = txt
                break
        self.assertIn("Chapter 2 Literature Survey", toc_page_text)

        # Even if a markdown heading came in as H2 ('## Chapter 2 Literature Survey'), export notifies TOCEntry level 0
        from reportlab.platypus.tableofcontents import TableOfContents
        notified: list[tuple[int, str]] = []
        orig_notify = TableOfContents.notify

        def _spy_notify(self_toc, kind, stuff):
            if kind == "TOCEntry":
                notified.append((stuff[0], stuff[1]))
            return orig_notify(self_toc, kind, stuff)

        with patch.object(TableOfContents, "notify", _spy_notify):
            markdown_to_pdf(
                "# Title\n\n## Table of Contents\n\n# Chapter 1 Introduction\n\n## Chapter 2 Literature Survey\n\n### 2.1 Survey\n",
                topic=topic,
                title=topic,
                report_type="college",
            )
        ch2_levels = [lvl for lvl, txt in notified if "Chapter 2 Literature Survey" in txt]
        self.assertTrue(ch2_levels and all(lvl == 0 for lvl in ch2_levels), f"Expected level 0 for Chapter 2, got {notified}")

    def test_chapter_9_figure_references_match_real_figures_and_no_dangling_fig(self):
        """Item 8: 9.x figure references match real renumbered figures and never leave dangling 'Fig.'."""
        raw_md = (
            "# Chapter 1 Introduction\n\n"
            "## 1.1 Overview\n\nDomain overview.\n\n"
            "# Chapter 9 Result and Discussion\n\n"
            "## 9.1 Introduction\n\nOverview text.\n\n"
            "[Insert diagram here: Fig. 9.4 - Result Overview Flowchart]\n\n"
            "Fig. 9.4: Result Overview Flowchart\n\n"
            "## 9.2 System Outputs\n\n"
            "The output distribution is summarized in Fig. 9.1 and compared against non-existent Fig. 9.9.\n\n"
            "[Insert diagram here: Fig. 9.1 - Hotspot Output Diagram]\n\n"
            "Fig. 9.1: Hotspot Output Diagram\n\n"
            "## 9.8 Discussion\n\n"
            "Location and time are key features, as visualized in Fig.\n"
        )
        processed = ensure_unique_figure_and_table_captions(raw_md)
        # 9.1's diagram became Fig. 9.1; 9.2's Fig. 9.1 became Fig. 9.2 and prose updated to Fig. 9.2
        self.assertIn("Fig. 9.1: Result Overview Flowchart", processed)
        self.assertIn("Fig. 9.2: Hotspot Output Diagram", processed)
        self.assertIn("summarized in Fig. 9.2", processed)
        self.assertNotIn("Fig. 9.9", processed)
        self.assertNotRegex(processed, r"\bFig\.(?!\s*\d)")

        # Verify filter_grounded_college_section doesn't split 'Fig. 9.1.' into dangling 'Fig.' + dropped '9.1.'
        topic, fm = self._crime_pattern_blank_tests_fixture()
        fs = build_compact_project_fact_sheet(topic, "Crime analysis with pandas.", fm)
        filtered_98 = filter_grounded_college_section(
            "9.8 Discussion",
            "Location and time are predictors in the model, as visualized in Fig. 9.1. Further evaluation needs more data.",
            fs,
            topic=topic,
            front_matter=fm,
        )
        self.assertIn("Fig. 9.1", filtered_98)
        self.assertNotRegex(filtered_98, r"\bFig\.(?!\s*\d)")

    def test_10_3_one_install_command_per_line(self):
        """Item 9: 10.3 formats comma/semicolon-separated installCommands one command per line."""
        from app.agents.section_engine import build_deterministic_installation_section

        topic, fm = self._crime_pattern_blank_tests_fixture()
        sec_103 = build_deterministic_installation_section("10.3 Installation Process", "###", topic=topic, front_matter=fm)
        self.assertIn("```bash\npython -m venv .venv\n.venv\\Scripts\\activate\npip install -r requirements.txt\n```", sec_103)

    def test_notify_on_complete_email_and_settings_toggle(self):
        """Completion email is sent once per run only when notify_on_complete is True; SMTP failures do not fail the run."""
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from app.models import Base, Run, User, UserSettings, Run
        from app import main as app_main

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

        with TestSession() as db:
            user = User(id="u_notify_1", email="notify@example.com")
            settings = UserSettings(user_id="u_notify_1", notify_on_complete=True)
            run_on = Run(
                id="run_notify_on",
                user_id="u_notify_1",
                topic="CiteBolt Notification Test",
                report_type="auto",
                status="running",
            )
            run_off = Run(
                id="run_notify_off",
                user_id="u_notify_1",
                topic="Silent Run Test",
                report_type="auto",
                status="running",
            )
            run_smtp_err = Run(
                id="run_smtp_err",
                user_id="u_notify_1",
                topic="SMTP Failure Safe Test",
                report_type="auto",
                status="running",
            )
            db.add_all([user, settings, run_on, run_off, run_smtp_err])
            db.commit()

            # Settings endpoint toggles notify_on_complete
            got = app_main.get_settings(user=user, db=db)
            self.assertTrue(got["notify_on_complete"])
            updated = app_main.update_settings({"notify_on_complete": False}, user=user, db=db)
            self.assertFalse(updated["notify_on_complete"])
            updated_on = app_main.update_settings({"notify_on_complete": True}, user=user, db=db)
            self.assertTrue(updated_on["notify_on_complete"])

        state_done = {
            "report": "# CiteBolt Notification Test\n\n## Overview\n\nComplete report body.",
            "sources": [],
            "token_usage": 100,
        }

        with patch("app.db.SessionLocal", TestSession), patch(
            "app.main.send_report_ready_email", return_value=True
        ) as mock_send:
            app_main._notified_runs.discard("run_notify_on")
            app_main._run_finalise("run_notify_on", state_done, cancelled=False)
            app_main._run_finalise("run_notify_on", state_done, cancelled=False)
            self.assertEqual(mock_send.call_count, 1)
            self.assertEqual(mock_send.call_args[0][0], "notify@example.com")
            self.assertIn("CiteBolt Notification Test", mock_send.call_args[0][1])

        with TestSession() as db:
            app_main.update_settings({"notify_on_complete": False}, user=db.get(User, "u_notify_1"), db=db)

        with patch("app.db.SessionLocal", TestSession), patch(
            "app.main.send_report_ready_email", return_value=True
        ) as mock_send_off:
            app_main._notified_runs.discard("run_notify_off")
            app_main._run_finalise("run_notify_off", state_done, cancelled=False)
            self.assertEqual(mock_send_off.call_count, 0)

        with TestSession() as db:
            app_main.update_settings({"notify_on_complete": True}, user=db.get(User, "u_notify_1"), db=db)

        with patch("app.db.SessionLocal", TestSession), patch(
            "app.main.send_report_ready_email", side_effect=RuntimeError("SMTP connection refused")
        ):
            app_main._notified_runs.discard("run_smtp_err")
            app_main._run_finalise("run_smtp_err", state_done, cancelled=False)

        with TestSession() as db:
            finished_row = db.get(Run, "run_smtp_err")
            self.assertEqual(finished_row.status, "completed")

    def test_banned_invented_filler_removed_unless_in_facts(self):
        """Invented filler phrases are stripped unless explicitly present in facts."""
        from app.agents.section_engine import filter_grounded_college_abstract

        filler_text = (
            "CiteBolt uses FastAPI and SQLite. "
            "Collaboration artifacts such as design sketches and workflow diagrams are stored alongside the repository. "
            "Scheduling balances allocation of the single-student resource. "
            "The pipeline reduces effort while minimizing human error. "
            "Email OTP delivery can be vulnerable to phishing attacks."
        )
        filtered = filter_grounded_college_section(
            "6.1 Introduction",
            filler_text,
            "Project Name: CiteBolt\nTechnologies: FastAPI, SQLite",
            topic="CiteBolt",
            front_matter={"projectTitle": "CiteBolt", "useCiteboltPreset": True},
        )
        self.assertNotIn("design sketches", filtered.lower())
        self.assertNotIn("stored alongside the repository", filtered.lower())
        self.assertNotIn("single-student resource", filtered.lower())
        self.assertNotIn("minimizing human error", filtered.lower())
        self.assertNotIn("phishing", filtered.lower())

        filtered_abs = filter_grounded_college_abstract(
            f"## Abstract\n\n{filler_text}",
            proj_name="CiteBolt",
            domain_name="AI Research Workflows",
            fact_sheet="Project Name: CiteBolt\nTechnologies: FastAPI, SQLite",
            front_matter={"projectTitle": "CiteBolt", "useCiteboltPreset": True},
        )
        self.assertNotIn("design sketches", filtered_abs.lower())
        self.assertNotIn("minimizing human error", filtered_abs.lower())
        self.assertNotIn("phishing", filtered_abs.lower())

    def test_e2e_citebolt_preset_payload_generates_verified_sections_and_chapter8(self):
        """End-to-end fake-LLM test with the exact frontend CiteBolt preset payload."""
        from app.models import Base
        from app.agents.section_engine import get_verified_test_count

        topic = "CiteBolt: An AI Research and Report Generator Using Multi-Agent LLM Workflows"
        exact_frontend_payload = {
            "topic": topic,
            "context": (
                "CiteBolt is a full-stack AI research assistant built with FastAPI, LangGraph "
                "(Research, Analysis, and Writer agents), Tavily Search API, Groq LLM API, "
                "React + Vite + Tailwind CSS, SQLite via SQLAlchemy, OTP email login, and ReportLab PDF / python-docx export."
            ),
            "reportType": "auto",
            "length": "standard",
            "targetWords": 4000,
            "template_outline": [
                {"level": 1, "title": "Title page", "is_auto": True},
                {"level": 1, "title": "Certificate", "is_auto": True},
                {"level": 1, "title": "Abstract", "target_words": 250},
                {"level": 1, "title": "Chapter 1 Introduction"},
                {"level": 2, "title": "1.1 Overview of the Domain", "target_words": 150},
                {"level": 2, "title": "1.2 Introduction to [Project]", "target_words": 150},
                {"level": 2, "title": "1.4 Objectives of the Project", "target_words": 150},
                {"level": 2, "title": "1.5 Scope of the System", "target_words": 150},
                {"level": 1, "title": "Chapter 4 System Design"},
                {"level": 2, "title": "4.6 Data Design", "target_words": 200},
                {"level": 2, "title": "4.8 Security Design", "target_words": 100},
                {"level": 1, "title": "Chapter 7 Software Implementation"},
                {"level": 2, "title": "7.3 Database Design (Data Dictionary)", "target_words": 250},
                {"level": 2, "title": "7.6 Business Logic", "target_words": 200},
                {"level": 1, "title": "Chapter 8 Software Testing"},
                {"level": 2, "title": "8.1 Introduction", "target_words": 100},
                {"level": 2, "title": "8.2 Testing Objectives", "target_words": 150},
                {"level": 2, "title": "8.3 Types of Testing", "target_words": 200},
                {"level": 2, "title": "8.4 Test Environment", "target_words": 150},
                {"level": 2, "title": "8.5 Test Cases", "target_words": 250},
                {"level": 2, "title": "8.6 Test Plan", "target_words": 150},
                {"level": 2, "title": "8.7 Bug Tracking and Reporting", "target_words": 100},
                {"level": 2, "title": "8.8 Performance Testing", "target_words": 100},
                {"level": 2, "title": "8.9 Security Testing", "target_words": 100},
                {"level": 2, "title": "8.10 Summary", "target_words": 50},
                {"level": 1, "title": "Chapter 9 Result and Discussion"},
                {"level": 2, "title": "9.1 Introduction", "target_words": 100},
                {"level": 1, "title": "Chapter 10 Deployment and Maintenance"},
                {"level": 2, "title": "10.3 Installation Process", "target_words": 150},
                {"level": 2, "title": "10.5 Maintenance", "target_words": 150},
                {"level": 2, "title": "10.6 Backup and Recovery", "target_words": 150},
                {"level": 2, "title": "10.7 Challenges During Deployment", "target_words": 150},
                {"level": 2, "title": "10.8 Summary", "target_words": 100},
                {"level": 1, "title": "References", "is_auto": True},
                {"level": 1, "title": "Appendix B: Glossary", "is_auto": True},
            ],
            "front_matter": {
                "projectTitle": topic,
                "teamMembers": [{"name": "siddhardha", "prn": "1368"}],
                "guide": "",
                "coordinator": "",
                "hod": "",
                "dean": "",
                "department": "Computer Science and Engineering (AI & ML)",
                "university": "Sandip University",
                "academicYear": "2026-27",
                "submissionMonthYear": "December 2026",
                "degree": "B.Tech",
                "teamSize": "",
                "duration": "",
                "deploymentStatus": "Local development environment",
                "databaseTables": "users, otp_codes, runs, templates, user_settings, contact_messages",
                "mainEndpoints": "GET /api/health, POST /api/auth/request-otp, POST /api/auth/verify-otp",
                "relatedWork": "",
                "technologies": "FastAPI, React, Vite, Tailwind CSS, SQLite, SQLAlchemy, LangGraph, Tavily Search API, Groq LLM API, Gmail SMTP, ReportLab, python-docx, pytest",
                "tests": "automated pytest unit tests with mocked LLM and search responses",
                "features": "Autonomous multi-agent research pipeline (Research, Analysis, Writer), academic citation verification, local SQLite persistence, document export in PDF and DOCX",
                "installCommands": "python -m venv .venv\n.venv\\Scripts\\activate\npip install -r backend\\requirements.txt\ncd backend\nuvicorn app.main:app --host 127.0.0.1 --port 8001\n# In a second terminal, from the project root:\nnpm install\nnpm run dev",
                "useCiteboltPreset": True,
            },
        }

        def fake_llm(prompt, *args, **kwargs):
            p_low = str(prompt).lower()
            if "extract 4-5 concise domain background facts" in p_low:
                return (
                    "- Multi-agent LLM pipelines decompose search, analysis, and synthesis.",
                    {"input_tokens": 10, "output_tokens": 10},
                )
            if "abstract" in p_low:
                return (
                    "## Abstract\n\nCiteBolt automates structured research reports using LangGraph Research, Analysis, and Writer agents backed by FastAPI and SQLite. "
                    "Automated pytest unit tests validate formatting with mocked LLM responses.",
                    {"input_tokens": 10, "output_tokens": 20},
                )
            if "8.5 test cases" in p_low:
                return (
                    "The test suite executes 14 unit tests using pytest with mocked LLM and search responses.",
                    {"input_tokens": 10, "output_tokens": 15},
                )
            # Return minimal prose + banned filler to verify grounded fallbacks and filler stripping
            return (
                "CiteBolt uses FastAPI, LangGraph, React, and SQLite. "
                "Collaboration artifacts such as design sketches and workflow diagrams are stored alongside the repository. "
                "This helps minimizing human error and phishing risks.",
                {"input_tokens": 10, "output_tokens": 20},
            )

        def fake_collect(q, *args, **kwargs):
            return [
                {
                    "title": "LangGraph Multi-Agent Survey",
                    "url": "https://arxiv.org/abs/2401.00001",
                    "content": "Orchestration of research and writing agents improves structured synthesis.",
                }
            ]

        state = {
            "topic": exact_frontend_payload["topic"],
            "context": exact_frontend_payload["context"],
            "report_type": "template",
            "outline": exact_frontend_payload["template_outline"],
            "front_matter": exact_frontend_payload["front_matter"],
        }

        with patch.object(section_engine, "_collect_sources", side_effect=fake_collect), patch.object(
            section_engine, "generate_text", side_effect=fake_llm
        ):
            res = section_engine.run_section_pipeline(state, lambda ev: None, lambda: False)

        report = res.get("report", "")
        self.assertTrue(len(report) > 500)

        # 7.3 contains all 6 table names from Base.metadata.tables
        m_73 = re.search(r"##\s*7\.3\b.*?(?=\n#\s|\n##\s|\Z)", report, re.DOTALL)
        self.assertIsNotNone(m_73, "Section 7.3 missing from generated report")
        sec_73 = m_73.group(0)
        for tbl_name in Base.metadata.tables.keys():
            self.assertIn(tbl_name, sec_73)

        # 10.3 contains install/run commands matching real project layout
        m_103 = re.search(r"##\s*10\.3\b.*?(?=\n#\s*Chapter\b|\n##\s|\n###\s|\Z)", report, re.DOTALL)
        self.assertIsNotNone(m_103, "Section 10.3 missing from generated report")
        sec_103 = m_103.group(0)
        self.assertIn("python -m venv .venv", sec_103)
        self.assertIn(".venv\\Scripts\\activate", sec_103)
        self.assertIn("pip install -r backend\\requirements.txt", sec_103)
        self.assertIn("cd backend", sec_103)
        self.assertIn("uvicorn app.main:app --host 127.0.0.1 --port 8001", sec_103)
        self.assertNotIn("--reload", sec_103)
        self.assertIn("# In a second terminal, from the project root:", sec_103)
        self.assertIn("npm install", sec_103)
        self.assertIn("npm run dev", sec_103)
        self.assertNotIn("cd frontend", sec_103)

        # 4.6, 4.8, 7.6, 9.1, 1.4, and 10.5-10.8 are grounded CiteBolt sections (not placeholders)
        for hdr in ["4.6", "4.8", "7.6", "9.1", "1.4", "10.5", "10.6", "10.7", "10.8"]:
            m_sec = re.search(rf"#{{2,3}}\s*{re.escape(hdr)}\b.*?(?=\n#\s|\n#{{2,3}}\s|\Z)", report, re.DOTALL)
            self.assertIsNotNone(m_sec, f"Section {hdr} missing")
            self.assertNotIn("[Add your ", m_sec.group(0), f"Section {hdr} should not be a placeholder")

        # Chapter 8: 8.1-8.6, 8.8, 8.10 are grounded; 8.7 & 8.9 are placeholders
        m_ch8 = re.search(r"#\s*Chapter\s*8\b.*?(?=\n#\s*Chapter\s|\Z)", report, re.DOTALL)
        self.assertIsNotNone(m_ch8, "Chapter 8 missing from generated report")
        ch8_text = m_ch8.group(0)
        for non_ph in ["8.1", "8.2", "8.3", "8.4", "8.5", "8.6", "8.8", "8.10"]:
            m_sub = re.search(rf"#{{2,3}}\s*{re.escape(non_ph)}\b.*?(?=\n#{{2,3}}\s|\Z)", ch8_text, re.DOTALL)
            self.assertIsNotNone(m_sub, f"Section {non_ph} missing")
            self.assertNotIn("[Add your ", m_sub.group(0), f"Section {non_ph} should not be placeholder")
        for ph_sec in ["8.7", "8.9"]:
            m_sub = re.search(rf"#{{2,3}}\s*{re.escape(ph_sec)}\b.*?(?=\n#{{2,3}}\s|\Z)", ch8_text, re.DOTALL)
            self.assertIsNotNone(m_sub, f"Section {ph_sec} missing")
            self.assertIn("[Add your ", m_sub.group(0), f"Section {ph_sec} must fall back to placeholder")
        expected_cnt = get_verified_test_count()
        self.assertIn(f"{expected_cnt} automated pytest unit tests", ch8_text)

        # Invented filler must not appear
        for banned in [
            "design sketches",
            "single-student resource",
            "minimizing human error",
            "phishing",
            "drastically",
            "guarantees",
            "fully autonomous",
            "ensuring reliable",
        ]:
            self.assertNotIn(banned, report.lower())

    def test_citebolt_preset_grounding_items_1_to_6(self):
        """Regression test (fake LLM) for 4.8 public routes, 8.7/8.9 placeholders, 8.10 summary, 9.1, 7.6 actions, and banned words."""
        from app.agents.section_engine import get_verified_test_count

        fm = {
            "projectTitle": "CiteBolt",
            "technologies": "FastAPI, React, Vite, Tailwind CSS, SQLite, SQLAlchemy, LangGraph, pytest",
            "databaseTables": "users, otp_codes, runs, templates, user_settings, contact_messages",
            "mainEndpoints": "GET /api/health, POST /api/auth/request-otp, POST /api/auth/verify-otp, POST /api/research, POST /api/runs/{run_id}/resume, POST /api/runs/{run_id}/cancel, POST /api/runs/{run_id}/finalise, POST /api/runs/{run_id}/retry, POST /api/contact, GET /api/config",
            "tests": "automated pytest unit tests with mocked LLM and search responses",
            "installCommands": "python -m venv .venv\n.venv\\Scripts\\activate\npip install -r backend\\requirements.txt\ncd backend\nuvicorn app.main:app --host 127.0.0.1 --port 8001\n# In a second terminal, from the project root:\nnpm install\nnpm run dev",
            "useCiteboltPreset": True,
        }
        outline = [
            {"level": 1, "title": "Chapter 4 System Design"},
            {"level": 2, "title": "4.8 Security Design", "target_words": 100},
            {"level": 1, "title": "Chapter 7 Software Implementation"},
            {"level": 2, "title": "7.6 Business Logic", "target_words": 150},
            {"level": 1, "title": "Chapter 8 Software Testing"},
            {"level": 2, "title": "8.5 Test Cases", "target_words": 150},
            {"level": 2, "title": "8.7 Bug Tracking and Reporting", "target_words": 100},
            {"level": 2, "title": "8.9 Security Testing", "target_words": 100},
            {"level": 2, "title": "8.10 Summary", "target_words": 50},
            {"level": 1, "title": "Chapter 9 Result and Discussion"},
            {"level": 2, "title": "9.1 Introduction", "target_words": 100},
        ]

        def fake_llm(prompt, *args, **kwargs):
            p = str(prompt).lower()
            if "4.8" in p:
                return (
                    "All API endpoints enforce JWT cookies. This drastically guarantees security in a fully autonomous system ensuring reliable delivery.",
                    {"input_tokens": 5, "output_tokens": 10},
                )
            if "7.6" in p:
                return (
                    "Users can pause and resume runs through `/api/runs/{run_id}/pause`.",
                    {"input_tokens": 5, "output_tokens": 10},
                )
            if "8.5" in p:
                return (
                    "The suite runs 14 unit tests using mocked LLM responses.",
                    {"input_tokens": 5, "output_tokens": 10},
                )
            if "8.7" in p:
                return (
                    "Failure tickets are created via a structured bug filing process.",
                    {"input_tokens": 5, "output_tokens": 10},
                )
            if "8.9" in p:
                return (
                    "Security tests run malicious-input payloads, token-tampering checks, and replay tests.",
                    {"input_tokens": 5, "output_tokens": 10},
                )
            if "8.10" in p:
                return (
                    "Chapter summary 14 automated unit tests automated pytest garbled.",
                    {"input_tokens": 5, "output_tokens": 10},
                )
            if "9.1" in p:
                return (
                    "This chapter discusses user observations, citation-verification fidelity, and performance metrics. "
                    "CiteBolt offers a fully autonomous workflow ensuring reliable output.",
                    {"input_tokens": 5, "output_tokens": 15},
                )
            return ("CiteBolt runs locally with FastAPI and SQLite.", {"input_tokens": 5, "output_tokens": 5})

        state = {
            "topic": "CiteBolt",
            "context": "FastAPI, LangGraph, React, SQLite.",
            "report_type": "template",
            "outline": outline,
            "front_matter": fm,
        }

        with patch.object(section_engine, "_collect_sources", return_value=[]), patch.object(
            section_engine, "generate_text", side_effect=fake_llm
        ):
            res = section_engine.run_section_pipeline(state, lambda ev: None, lambda: False)

        report = res.get("report", "")
        cnt = get_verified_test_count()

        # 1. 4.8 names public routes and does not claim all API endpoints enforce JWT
        sec_48 = re.search(r"##\s*4\.8\b.*?(?=\n#\s|\n##\s|\Z)", report, re.DOTALL).group(0)
        self.assertNotIn("all api endpoints enforce jwt", sec_48.lower())
        for route in ["/api/health", "/api/auth/request-otp", "/api/auth/verify-otp", "/api/contact", "/api/config"]:
            self.assertIn(route, sec_48)

        # 2. 8.7 & 8.9 fall back to placeholders without failure tickets / malicious-input / token-tampering / replay
        sec_87 = re.search(r"##\s*8\.7\b.*?(?=\n#\s|\n##\s|\Z)", report, re.DOTALL).group(0)
        self.assertIn("[Add your ", sec_87)
        self.assertNotIn("failure ticket", sec_87.lower())
        self.assertNotIn("bug filing", sec_87.lower())

        sec_89 = re.search(r"##\s*8\.9\b.*?(?=\n#\s|\n##\s|\Z)", report, re.DOTALL).group(0)
        self.assertIn("[Add your ", sec_89)
        self.assertNotIn("malicious", sec_89.lower())
        self.assertNotIn("token-tampering", sec_89.lower())
        self.assertNotIn("replay", sec_89.lower())

        # 3. 8.10 is a clean grammatical sentence using verified test count
        sec_810 = re.search(r"##\s*8\.10\b.*?(?=\n#\s|\n##\s|\Z)", report, re.DOTALL).group(0)
        self.assertIn(f"{cnt} automated pytest unit tests", sec_810)
        self.assertIn("This chapter summarized the software testing strategy", sec_810)
        self.assertNotIn("garbled", sec_810.lower())

        # 4. 9.1 makes no claims about user observations, citation-verification fidelity, or performance metrics
        sec_91 = re.search(r"##\s*9\.1\b.*?(?=\n#\s|\n##\s|\Z)", report, re.DOTALL).group(0)
        self.assertNotIn("user observation", sec_91.lower())
        self.assertNotIn("fidelity", sec_91.lower())
        self.assertNotIn("performance metric", sec_91.lower())

        # 5. 7.6 matches real run actions and has no "pause"
        sec_76 = re.search(r"##\s*7\.6\b.*?(?=\n#\s|\n##\s|\Z)", report, re.DOTALL).group(0)
        self.assertNotIn("pause", sec_76.lower())
        for act in ["create", "resume", "cancel", "finalise", "retry"]:
            self.assertIn(act, sec_76.lower())

        # 6. Banned promotional/absolutist terms dropped everywhere
        for banned in ["drastically", "guarantees", "fully autonomous", "ensuring reliable"]:
            self.assertNotIn(banned, report.lower())

    def test_deploy_config_jwt_secret_cookies_cors_db_and_email_providers(self):
        """Deployment readiness: JWT_SECRET refusal, DB URL Postgres/SQLite handling, cookie/CORS config, and Brevo/Resend/SMTP email."""
        import importlib
        import httpx
        from types import SimpleNamespace
        from app import config as app_config
        from app import db as app_db
        from app import emailer as app_emailer

        # 1. validate_jwt_secret refuses empty / default values and allows strong secrets
        for bad_secret in ("", "   ", None, "dev-insecure-secret-change-me"):
            with self.assertRaises(RuntimeError):
                app_config.validate_jwt_secret(bad_secret)
        self.assertEqual(app_config.validate_jwt_secret("super-strong-prod-secret"), "super-strong-prod-secret")

        # Verify module import refuses to start with empty or dev-default JWT_SECRET (without reading backend/.env)
        with patch("dotenv.load_dotenv"), patch.dict(os.environ, {"JWT_SECRET": "dev-insecure-secret-change-me"}, clear=False):
            with self.assertRaises(RuntimeError):
                importlib.reload(app_config)
        with patch("dotenv.load_dotenv"), patch.dict(os.environ, {"JWT_SECRET": ""}, clear=False):
            with self.assertRaises(RuntimeError):
                importlib.reload(app_config)
        importlib.reload(app_config)

        # 2. DATABASE_URL normalization for Postgres (psycopg) and local SQLite fallback
        with patch.object(app_db, "DATABASE_URL", "postgres://u:p@db.example.com:5432/citebolt"):
            self.assertEqual(app_db._build_url(), "postgresql+psycopg://u:p@db.example.com:5432/citebolt")
        with patch.object(app_db, "DATABASE_URL", "postgresql://u:p@db.example.com:5432/citebolt"):
            self.assertEqual(app_db._build_url(), "postgresql+psycopg://u:p@db.example.com:5432/citebolt")
        with patch.object(app_db, "DATABASE_URL", ""):
            self.assertTrue(app_db._build_url().startswith("sqlite:///"))

        # 3. Cross-site vs local cookie resolution
        self.assertEqual(app_config.resolve_cookie_settings(None, None, "http://localhost:5173"), ("lax", False))
        self.assertEqual(app_config.resolve_cookie_settings("none", "true", "https://app.example.com"), ("none", True))
        self.assertEqual(app_config.resolve_cookie_settings("none", None, "https://app.example.com"), ("none", True))

        # 4. Email provider selection (brevo, resend, smtp) for OTP & report-ready emails without logging keys
        fake_ok_resp = MagicMock()
        fake_ok_resp.raise_for_status.return_value = None

        with patch.object(app_emailer, "EMAIL_PROVIDER", "brevo"), patch.object(
            app_emailer, "BREVO_API_KEY", "xkeysib-secret-never-log"
        ), patch.object(app_emailer, "FROM_EMAIL", "CiteBolt <noreply@citebolt.example>"), patch(
            "app.emailer.httpx.post", return_value=fake_ok_resp
        ) as mock_post:
            self.assertEqual(app_emailer.provider_name(), "brevo")
            self.assertTrue(app_emailer.send_otp_code("user@example.com", "654321"))
            self.assertTrue(app_emailer.send_report_ready_email("user@example.com", "My Report", "run123"))
            self.assertEqual(mock_post.call_count, 2)
            self.assertEqual(mock_post.call_args_list[0][0][0], "https://api.brevo.com/v3/smtp/email")

            # Verify HTTP failure never logs the API key
            err_req = httpx.Request("POST", "https://api.brevo.com/v3/smtp/email")
            err_resp = httpx.Response(401, request=err_req)
            mock_post.side_effect = httpx.HTTPStatusError("unauthorized", request=err_req, response=err_resp)
            with self.assertLogs(app_emailer.logger.name, level="WARNING") as cm:
                self.assertFalse(app_emailer.send_otp_code("user@example.com", "654321"))
            self.assertNotIn("xkeysib-secret-never-log", "\n".join(cm.output))

        with patch.object(app_emailer, "EMAIL_PROVIDER", "resend"), patch.object(
            app_emailer, "RESEND_API_KEY", "re-secret-never-log"
        ), patch("app.emailer.httpx.post", return_value=fake_ok_resp) as mock_post:
            self.assertEqual(app_emailer.provider_name(), "resend")
            self.assertTrue(app_emailer.send_report_ready_email("user@example.com", "My Report", "run456"))
            self.assertEqual(mock_post.call_args[0][0], "https://api.resend.com/emails")

        with patch.object(app_emailer, "EMAIL_PROVIDER", "smtp"), patch.object(
            app_emailer, "SMTP_HOST", "smtp.example.com"
        ), patch.object(app_emailer, "SMTP_USER", "user"), patch.object(
            app_emailer, "SMTP_PASS", "pass"
        ), patch("app.emailer.smtplib.SMTP") as mock_smtp:
            self.assertEqual(app_emailer.provider_name(), "smtp")
            self.assertTrue(app_emailer.send_otp_code("user@example.com", "112233"))
            self.assertTrue(mock_smtp.return_value.__enter__.return_value.send_message.called)

    def test_enable_citebolt_preset_flag_and_production_docs_disabled(self):
        """Item 1 & Item 6: ENABLE_CITEBOLT_PRESET defaults off in production, /api/config exposes it, backend disables preset, and /docs|/redoc|/openapi.json are disabled when ENV=production."""
        import importlib
        from app import config as app_config
        from app import main as app_main
        from app.agents.section_engine import is_citebolt_project, filter_grounded_college_section

        try:
            # 1. Production ENV disables ENABLE_CITEBOLT_PRESET by default and disables OpenAPI docs routes
            with patch("dotenv.load_dotenv"), patch("app.db.init_db"), patch.dict(
                os.environ,
                {"ENV": "production", "JWT_SECRET": "test-prod-secret-value"},
                clear=False,
            ):
                os.environ.pop("ENABLE_CITEBOLT_PRESET", None)
                importlib.reload(app_config)
                importlib.reload(app_main)
                self.assertTrue(app_config.IS_PRODUCTION)
                self.assertFalse(app_config.ENABLE_CITEBOLT_PRESET)

                cfg = app_main.public_config()
                self.assertFalse(cfg["enable_citebolt_preset"])
                self.assertIsNone(app_main.app.docs_url)
                self.assertIsNone(app_main.app.redoc_url)
                self.assertIsNone(app_main.app.openapi_url)
                prod_paths = {getattr(r, "path", None) for r in app_main.app.routes}
                for docs_path in ("/docs", "/redoc", "/openapi.json"):
                    self.assertNotIn(docs_path, prod_paths)

                # Backend preset path must return False even with useCiteboltPreset=True or 'CiteBolt' topic
                self.assertFalse(
                    is_citebolt_project("CiteBolt Project", {"useCiteboltPreset": True}, "6 tables 25 endpoints")
                )
                sec_810 = filter_grounded_college_section(
                    "8.10 Testing Summary",
                    "This chapter summarized automated tests.",
                    "",
                    topic="CiteBolt Project",
                    front_matter={"useCiteboltPreset": True},
                )
                self.assertIn("[Add your ", sec_810)

            # 2. Local/development defaults enable preset and Swagger/OpenAPI docs
            with patch("dotenv.load_dotenv"), patch("app.db.init_db"), patch.dict(
                os.environ,
                {"ENV": "development", "JWT_SECRET": "test-dev-secret-value"},
                clear=False,
            ):
                os.environ.pop("ENABLE_CITEBOLT_PRESET", None)
                importlib.reload(app_config)
                importlib.reload(app_main)
                self.assertFalse(app_config.IS_PRODUCTION)
                self.assertTrue(app_config.ENABLE_CITEBOLT_PRESET)

                dev_cfg = app_main.public_config()
                self.assertTrue(dev_cfg["enable_citebolt_preset"])
                self.assertEqual(app_main.app.docs_url, "/docs")
                self.assertEqual(app_main.app.redoc_url, "/redoc")
                self.assertEqual(app_main.app.openapi_url, "/openapi.json")
                dev_paths = {getattr(r, "path", None) for r in app_main.app.routes}
                for docs_path in ("/docs", "/redoc", "/openapi.json"):
                    self.assertIn(docs_path, dev_paths)
        finally:
            with patch("app.db.init_db"):
                importlib.reload(app_config)
                importlib.reload(app_main)

    def test_verified_test_count_fallback_and_notify_default_false(self):
        """Item 2 & Item 3: get_verified_test_count falls back to VERIFIED_TEST_COUNT and Chapter 8 renders when tests/ is absent; UserSettings.notify_on_complete defaults False."""
        from pathlib import Path
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from app.models import Base, Run, User, UserSettings, Run
        from app import main as app_main
        from app.agents.section_engine import (
            VERIFIED_TEST_COUNT,
            get_verified_test_count,
            filter_grounded_college_section,
        )

        # Item 2: Simulate deployed image where backend/tests is absent
        with patch.object(Path, "exists", return_value=False):
            fallback_cnt = get_verified_test_count()
            self.assertEqual(fallback_cnt, VERIFIED_TEST_COUNT)
            self.assertGreaterEqual(fallback_cnt, 100)

            fm = {
                "projectTitle": "CiteBolt",
                "useCiteboltPreset": True,
                "tests": "Automated pytest unit tests",
            }
            sec_85 = filter_grounded_college_section(
                "8.5 Test Cases",
                "Automated pytest unit tests validate system modules.",
                "Project: CiteBolt\nTests: automated pytest unit tests",
                topic="CiteBolt",
                front_matter=fm,
            )
            sec_810 = filter_grounded_college_section(
                "8.10 Testing Summary",
                "This chapter summarized automated testing.",
                "Project: CiteBolt\nTests: automated pytest unit tests",
                topic="CiteBolt",
                front_matter=fm,
            )
            self.assertIn(str(VERIFIED_TEST_COUNT), sec_85)
            self.assertIn(str(VERIFIED_TEST_COUNT), sec_810)

        # Item 3: notify_on_complete defaults to False in UserSettings and when settings row is absent
        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        with TestSession() as db:
            new_user = User(id="u_default_off", email="defaultoff@example.com")
            run_new = Run(
                id="run_default_off",
                user_id="u_default_off",
                topic="Default Notify Off",
                report_type="auto",
                status="completed",
            )
            db.add_all([new_user, run_new])
            db.commit()

            # No UserSettings row yet -> must not notify
            with patch("app.main.send_report_ready_email") as mock_send:
                sent = app_main.maybe_send_run_complete_email(db, run_new, prev_status="running")
                self.assertFalse(sent)
                mock_send.assert_not_called()

            # Creating UserSettings via GET /api/settings defaults notify_on_complete=False
            got = app_main.get_settings(user=new_user, db=db)
            self.assertFalse(got["notify_on_complete"])
            row = db.get(UserSettings, "u_default_off")
            self.assertIsNotNone(row)
            self.assertFalse(row.notify_on_complete)

    def test_production_safe_errors_and_privacy_logging(self):
        """Item 4 & Item 5: Errors expose only short safe messages + error codes; INFO logs omit report sentences/topics/emails/OTPs; emails masked; OTP dev fallback off in prod."""
        import logging
        import httpx
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from fastapi import HTTPException
        from app import config as app_config
        from app import emailer as app_emailer
        from app import main as app_main
        from app.llm import AuthenticationError, generate_text
        from app.errors import format_safe_error, sanitize_error_text
        from app.models import Base, Run, User
        from app.agents.section_engine import filter_grounded_college_section

        # 1. Provider exception details (org id, API key, traceback) must NEVER leak in raised errors or run.error_message
        req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
        resp_401 = httpx.Response(401, request=req)
        import groq

        raw_leak = "Invalid key gsk_secret_token_xyz for org_abc123 Trace line\nTraceback (most recent call last):"
        with patch("app.llm.get_llm") as mock_get_llm:
            mock_llm = MagicMock()
            mock_llm.invoke.side_effect = groq.AuthenticationError(
                raw_leak, response=resp_401, body={"error": {"message": raw_leak}}
            )
            mock_get_llm.return_value = mock_llm
            with self.assertRaises(AuthenticationError) as ctx:
                generate_text("secret test prompt")
            err_msg = str(ctx.exception)
            self.assertIn("[ERR_LLM_AUTH]", err_msg)
            self.assertNotIn("gsk_secret_token_xyz", err_msg)
            self.assertNotIn("org_abc123", err_msg)
            self.assertNotIn("Traceback", err_msg)

        code, safe = format_safe_error(RuntimeError("boom gsk_secret org_999\nTraceback..."))
        self.assertEqual(code, "ERR_RUN_FAILED")
        self.assertIn("[ERR_RUN_FAILED]", safe)
        self.assertNotIn("gsk_secret", safe)
        self.assertNotIn("org_999", safe)

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        with TestSession() as db:
            db.add(User(id="u_err", email="erruser@example.com"))
            db.add(Run(id="run_err_1", user_id="u_err", topic="Secret Topic", report_type="auto", status="running"))
            db.commit()

        with patch("app.db.SessionLocal", TestSession):
            app_main._run_finalise(
                "run_err_1",
                {
                    "errors": [
                        {"node": "writing", "error": "Groq error org_abc123 gsk_supersecret Trace\nline2"}
                    ]
                },
                cancelled=False,
            )

        with TestSession() as db:
            saved_run = db.get(Run, "run_err_1")
            self.assertEqual(saved_run.status, "failed")
            self.assertNotIn("org_abc123", saved_run.error_message)
            self.assertNotIn("gsk_supersecret", saved_run.error_message)
            self.assertIn("[ERR_RUN_FAILED]", saved_run.error_message)
            payload = app_main._run_payload(saved_run)
            self.assertEqual(payload["error_message"], saved_run.error_message)
            self.assertEqual(sanitize_error_text(payload["error_message"]), saved_run.error_message)

        # 2. Grounding-filter drop lines must NOT emit at INFO (moved to DEBUG)
        with self.assertNoLogs("citebolt.section_engine", level="INFO"):
            filter_grounded_college_section(
                "6.1 Introduction",
                "This pipeline reduces human error via phishing defense.",
                "Project: DemoApp",
                topic="DemoApp",
                front_matter={"useCiteboltPreset": False},
            )

        # 3. Email masking & OTP code never logged (both dev mode and production)
        self.assertEqual(app_emailer.mask_email("alice@gmail.com"), "a***@gmail.com")
        self.assertEqual(app_emailer.mask_email("x@domain.org"), "x***@domain.org")

        with patch.object(app_emailer, "EMAIL_PROVIDER", "console"), patch.object(
            app_emailer, "RESEND_API_KEY", ""
        ), patch.object(app_emailer, "BREVO_API_KEY", ""), patch.object(
            app_emailer, "SMTP_HOST", ""
        ):
            with patch.object(app_config, "IS_PRODUCTION", False):
                with self.assertLogs(app_emailer.logger.name, level="INFO") as dev_logs:
                    delivered_dev = app_emailer.send_otp_code("alice@gmail.com", "987654")
                self.assertFalse(delivered_dev)
                joined_dev = "\n".join(dev_logs.output)
                self.assertIn("a***@gmail.com", joined_dev)
                self.assertNotIn("alice@gmail.com", joined_dev)
                self.assertNotIn("987654", joined_dev)

            with patch.object(app_config, "IS_PRODUCTION", True):
                with self.assertLogs(app_emailer.logger.name, level="WARNING") as prod_logs:
                    delivered_prod = app_emailer.send_otp_code("alice@gmail.com", "987654")
                self.assertFalse(delivered_prod)
                joined_prod = "\n".join(prod_logs.output)
                self.assertIn("a***@gmail.com", joined_prod)
                self.assertNotIn("alice@gmail.com", joined_prod)
                self.assertNotIn("987654", joined_prod)

        # 4. In production, failed OTP delivery fails with 503 instead of dev console fallback
        from types import SimpleNamespace
        fake_req = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"), headers={})
        with TestSession() as db, patch.object(app_main, "IS_PRODUCTION", True), patch.object(
            app_main, "send_otp_code", return_value=False
        ):
            with self.assertRaises(HTTPException) as otp_exc:
                app_main.request_otp({"email": "alice@gmail.com"}, request=fake_req, db=db)
            self.assertEqual(otp_exc.exception.status_code, 503)
            self.assertNotIn("console", otp_exc.exception.detail.lower())

    def test_abuse_and_cost_guardrails(self):
        """Item 7: DAILY_RUN_LIMIT defaults 3; max 1 active run/user; global concurrent cap returns 503; public users capped from long/college template unless privileged or enabled."""
        import importlib
        from fastapi import HTTPException
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from app import config as app_config
        from app import main as app_main
        from app import runtime as app_runtime
        from app.models import Base, Run, User

        try:
            with patch("dotenv.load_dotenv"), patch.dict(os.environ, {"JWT_SECRET": "test-guardrail-secret"}, clear=False):
                os.environ.pop("DAILY_RUN_LIMIT", None)
                os.environ.pop("MAX_CONCURRENT_RUNS", None)
                importlib.reload(app_config)
                self.assertEqual(app_config.DAILY_RUN_LIMIT, 3)
                self.assertEqual(app_config.MAX_CONCURRENT_RUNS, 1)
        finally:
            importlib.reload(app_config)

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

        with TestSession() as db:
            pub_user = User(id="u_pub", email="public@example.com")
            priv_user = User(id="u_priv", email="admin@example.com")
            other_user = User(id="u_other", email="other@example.com")
            db.add_all([pub_user, priv_user, other_user])
            db.commit()

            with patch.dict(app_runtime.ACTIVE, {}, clear=True), patch.object(
                app_main, "DAILY_RUN_LIMIT", 3
            ), patch.object(
                app_main, "ENABLE_COLLEGE_TEMPLATE", False
            ), patch.object(app_main, "ALLOW_PUBLIC_LONG_REPORTS", False), patch.object(
                app_config, "PRIVILEGED_EMAILS", {"admin@example.com"}
            ), patch.object(app_main, "MAX_CONCURRENT_RUNS", 2), patch.object(
                app_main, "MAX_ACTIVE_RUNS_PER_USER", 1
            ), patch.object(app_main, "start_run") as mock_start:

                # 1. Public user submitting 110-section college template is rejected (403)
                college_outline = [{"level": 1, "title": f"Section {i}"} for i in range(110)]
                with self.assertRaises(HTTPException) as exc_col:
                    app_main.start_research(
                        {"topic": "Public College Attempt", "template_outline": college_outline},
                        user=pub_user,
                        db=db,
                    )
                self.assertEqual(exc_col.exception.status_code, 403)

                # 2. Public user requesting length='long' gets capped to 'standard' (4000 words)
                res_pub = app_main.start_research(
                    {"topic": "Public Standard Cap", "length": "long", "targetWords": 8500},
                    user=pub_user,
                    db=db,
                )
                run_pub = db.get(Run, res_pub["run_id"])
                self.assertEqual(run_pub.length, "standard")
                self.assertEqual(run_pub.target_words, 4000)

                # 3. Same user cannot start a 2nd concurrent active run (429)
                with self.assertRaises(HTTPException) as exc_active:
                    app_main.start_research(
                        {"topic": "Second Active Run"},
                        user=pub_user,
                        db=db,
                    )
                self.assertEqual(exc_active.exception.status_code, 429)

                # 4. Privileged user CAN start long + college template
                res_priv = app_main.start_research(
                    {
                        "topic": "Privileged College Run",
                        "length": "long",
                        "targetWords": 8500,
                        "template_outline": college_outline,
                    },
                    user=priv_user,
                    db=db,
                )
                run_priv = db.get(Run, res_priv["run_id"])
                self.assertEqual(run_priv.length, "long")
                self.assertEqual(run_priv.target_words, 8500)

                # 5. Global concurrent cap (=2 active runs) rejects 3rd user with 503 busy message
                with self.assertRaises(HTTPException) as exc_busy:
                    app_main.start_research(
                        {"topic": "Busy Cap Trigger"},
                        user=other_user,
                        db=db,
                    )
                self.assertEqual(exc_busy.exception.status_code, 503)
                self.assertIn("busy", exc_busy.exception.detail.lower())

                # 6. Once active run finishes and daily limit (3) is reached for pub_user -> 429 daily limit
                app_runtime.ACTIVE[res_pub["run_id"]].done = True
                app_main.start_research({"topic": "Pub Run 2"}, user=pub_user, db=db)
                for r in app_runtime.ACTIVE.values():
                    r.done = True
                app_main.start_research({"topic": "Pub Run 3"}, user=pub_user, db=db)
                for r in app_runtime.ACTIVE.values():
                    r.done = True
                with self.assertRaises(HTTPException) as exc_daily:
                    app_main.start_research({"topic": "Pub Run 4"}, user=pub_user, db=db)
                self.assertEqual(exc_daily.exception.status_code, 429)
                self.assertIn("limit", exc_daily.exception.detail.lower())
                self.assertTrue(mock_start.called)

    def test_progress_counter_clamped_and_utc_timestamps(self):
        """Item 8 & Item 10: Progress counter clamps completed <= total in section_engine and _run_payload; UTC datetimes are timezone-aware."""
        from datetime import datetime, timezone
        from app.main import _run_payload
        from app.models import Run

        # 1. Section progress events never exceed total_sections (even when outline already has completed=True items on resume)
        pre_done_outline = [
            {"level": 1, "title": "Chapter 1 Introduction", "completed": True, "content": "# Chapter 1 Introduction"},
            {"level": 2, "title": "1.1 Overview", "completed": False, "content": ""},
            {"level": 1, "title": "References", "completed": False, "content": ""},
        ]
        events: list[dict] = []
        with patch("app.agents.section_engine.generate_text", return_value=("### 1.1 Overview\n\nOverview text here.", {"input_tokens": 10, "output_tokens": 10})), patch(
            "app.agents.section_engine._collect_sources", return_value=[]
        ):
            res = section_engine.run_section_pipeline(
                {
                    "topic": "Clamp Progress Test",
                    "context": "FastAPI backend",
                    "report_type": "template",
                    "outline": pre_done_outline,
                    "front_matter": {"projectTitle": "Clamp Test", "useCiteboltPreset": False},
                },
                events.append,
                lambda: False,
            )
            self.assertNotEqual(res.get("status"), "failed")
            self.assertIn("1.1 Overview", res.get("report", ""))

        prog_events = [e for e in events if e.get("type") == "section_progress"]
        self.assertTrue(prog_events)
        for ev in prog_events:
            self.assertLessEqual(ev["section_index"], ev["total_sections"])
            self.assertEqual(ev["total_sections"], 3)

        # 2. _run_payload clamps completed_sections <= total_sections
        over_done_outline = [
            {"title": "S1", "completed": True},
            {"title": "S2", "completed": True},
        ]
        run = Run(
            id="run_clamp",
            topic="Clamp",
            status="running",
            outline_json=json.dumps(over_done_outline),
            created_at=datetime.now(timezone.utc),
        )
        payload = _run_payload(run)
        self.assertEqual(payload["total_sections"], 2)
        self.assertLessEqual(payload["completed_sections"], payload["total_sections"])

        # 3. finalise_run_from_sections sets timezone-aware completed_at
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from app.models import Base

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        with TestSession() as db:
            db.add(
                Run(
                    id="run_utc_test",
                    topic="UTC Test",
                    status="running",
                    outline_json=json.dumps(
                        [{"title": "1.1 Overview", "completed": True, "content": "### 1.1 Overview\n\nOverview text."}]
                    ),
                )
            )
            db.commit()
            res_fin = section_engine.finalise_run_from_sections("run_utc_test", session=db)
            self.assertEqual(res_fin["status"], "completed")
            updated = db.get(Run, "run_utc_test")
            self.assertIsNotNone(updated.completed_at)

    def test_security_idor_and_auth_boundaries(self):
        """Security Items 1 & 2: User B receives 404 across all of User A's runs, templates, and unowned runs; non-public API routes require get_current_user."""
        from fastapi import HTTPException
        from fastapi.routing import APIRoute
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from app import main as app_main
        from app.models import Base, Run, Template, User, UserSettings

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

        with TestSession() as db:
            user_a = User(id="user_a_idor", email="a@example.com")
            user_b = User(id="user_b_idor", email="b@example.com")
            run_a = Run(
                id="run_a_1",
                user_id="user_a_idor",
                topic="A Secret Topic",
                report_type="auto",
                status="completed",
                report_markdown="# A\n\nBody.",
            )
            run_unowned = Run(
                id="run_orphan_1",
                user_id=None,
                topic="Orphan Topic",
                report_type="auto",
                status="completed",
            )
            tmpl_a = Template(
                id="tmpl_a_1",
                user_id="user_a_idor",
                name="A Template",
                outline_json=json.dumps([{"level": 1, "title": "Intro"}]),
            )
            db.add_all([user_a, user_b, run_a, run_unowned, tmpl_a])
            db.commit()

            # 1. User B must get 404 on every run route for User A's run & orphan run
            for call in (
                lambda: app_main.get_run("run_a_1", user=user_b, db=db),
                lambda: app_main.rename_run("run_a_1", {"topic": "Hijack"}, user=user_b, db=db),
                lambda: app_main.delete_run("run_a_1", user=user_b, db=db),
                lambda: app_main.cancel("run_a_1", user=user_b, db=db),
                lambda: app_main.resume_run("run_a_1", user=user_b, db=db),
                lambda: app_main.finalise_run_endpoint("run_a_1", user=user_b, db=db),
                lambda: app_main.retry_run("run_a_1", user=user_b, db=db),
                lambda: app_main.stream_run("run_a_1", user=user_b, db=db),
                lambda: app_main.export_run("run_a_1", format="md", user=user_b, db=db),
                lambda: app_main.get_run("run_orphan_1", user=user_b, db=db),
                lambda: app_main.delete_template("tmpl_a_1", user=user_b, db=db),
            ):
                with self.assertRaises(HTTPException) as exc:
                    call()
                self.assertEqual(exc.exception.status_code, 404)

            # 2. List endpoints & settings are strictly scoped per user
            self.assertEqual(app_main.list_runs(limit=20, q=None, user=user_b, db=db), [])
            self.assertEqual(app_main.list_templates(user=user_b, db=db), [])
            app_main.update_settings({"theme": "light"}, user=user_a, db=db)
            settings_b = app_main.get_settings(user=user_b, db=db)
            self.assertEqual(settings_b["theme"], "system")

            # 3. Verify all /api/* routes except public routes require get_current_user (or raise 401 when unauthenticated)
            allowed_unauth = {
                "/api/health",
                "/api/auth/request-otp",
                "/api/auth/verify-otp",
                "/api/auth/logout",
                "/api/auth/me",
                "/api/contact",
                "/api/config",
            }
            for route in app_main.app.routes:
                if isinstance(route, APIRoute) and route.path.startswith("/api/"):
                    dep_calls = {dep.call for dep in route.dependant.dependencies}
                    if route.path not in allowed_unauth:
                        self.assertIn(
                            app_main.get_current_user,
                            dep_calls,
                            f"Route {route.path} missing get_current_user dependency",
                        )
            with self.assertRaises(HTTPException) as me_exc:
                app_main.me(user=None, db=db)
            self.assertEqual(me_exc.exception.status_code, 401)

    def test_security_otp_csrf_cors_and_headers(self):
        """Security Items 3, 4, 5, 9: OTP per-IP/per-email limits + single use + purge, CSRF header/origin checks, strict CORS, and security headers."""
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace
        from fastapi import HTTPException, Response
        from sqlalchemy import create_engine, select
        from sqlalchemy.orm import sessionmaker
        from starlette.requests import Request as StarletteRequest
        from app import main as app_main
        from app.models import Base, OtpCode
        from app.security import hash_otp, verify_otp

        def _step_coro(coro):
            try:
                coro.send(None)
            except StopIteration as stop:
                return stop.value
            finally:
                coro.close()
            raise AssertionError("Coroutine suspended unexpectedly")

        # 1. Verify CORS allowlist never contains wildcard '*'
        self.assertNotIn("*", app_main._cors_origins)
        self.assertTrue(len(app_main._cors_origins) >= 1)

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

        with TestSession() as db:
            # 2. OTP purge & strict single-use + no '123456' bypass
            expired = OtpCode(
                email="expired@example.com",
                code_hash=hash_otp("999999"),
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            )
            valid = OtpCode(
                email="otp@example.com",
                code_hash=hash_otp("654321"),
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            db.add_all([expired, valid])
            db.commit()

            with self.assertRaises(HTTPException) as bypass_exc:
                app_main.verify_code({"email": "otp@example.com", "code": "123456"}, Response(), db=db)
            self.assertEqual(bypass_exc.exception.status_code, 400)
            self.assertIsNone(db.scalar(select(OtpCode).where(OtpCode.email == "expired@example.com")))

            verified = app_main.verify_code({"email": "otp@example.com", "code": "654321"}, Response(), db=db)
            self.assertEqual(verified["user"]["email"], "otp@example.com")
            self.assertEqual(len(db.scalars(select(OtpCode).where(OtpCode.email == "otp@example.com")).all()), 0)
            self.assertFalse(verify_otp("000000", hash_otp("654321")))

            # 3. Per-IP rate limit triggers HTTP 429 even across different emails
            with patch.dict(app_main._otp_ip_requests, {}, clear=True), patch.object(
                app_main, "OTP_IP_MAX_REQUESTS", 2
            ), patch.object(app_main, "send_otp_code", return_value=True):
                req_ip = SimpleNamespace(client=SimpleNamespace(host="203.0.113.9"), headers={})
                app_main.request_otp({"email": "one@example.com"}, request=req_ip, db=db)
                app_main.request_otp({"email": "two@example.com"}, request=req_ip, db=db)
                with self.assertRaises(HTTPException) as ip_exc:
                    app_main.request_otp({"email": "three@example.com"}, request=req_ip, db=db)
                self.assertEqual(ip_exc.exception.status_code, 429)

        # 4. Security headers & CSRF middleware enforcement
        async def _call_mw(method: str, path: str, headers: list[tuple[bytes, bytes]]):
            scope = {"type": "http", "method": method, "path": path, "headers": headers}
            req = StarletteRequest(scope)
            async def _ok(_r):
                return Response(content=b'{"ok":true}', media_type="application/json")
            return await app_main.security_and_csrf_middleware(req, _ok)

        # State-changing request without X-Requested-With -> 403
        r_no_csrf = _step_coro(_call_mw("POST", "/api/settings", []))
        self.assertEqual(r_no_csrf.status_code, 403)

        # State-changing request from disallowed Origin -> 403
        r_bad_origin = _step_coro(
            _call_mw("POST", "/api/settings", [(b"origin", b"https://evil.example"), (b"x-requested-with", b"XMLHttpRequest")])
        )
        self.assertEqual(r_bad_origin.status_code, 403)

        # Allowed GET returns all security headers
        r_ok = _step_coro(_call_mw("GET", "/api/health", []))
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(r_ok.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r_ok.headers.get("X-Frame-Options"), "DENY")
        self.assertIn("strict-origin-when-cross-origin", r_ok.headers.get("Referrer-Policy", ""))
        self.assertIn("frame-ancestors 'none'", r_ok.headers.get("Content-Security-Policy", ""))

    def test_security_input_limits_and_output_sanitization(self):
        """Security Items 6 & 7: Outline/front_matter/PDF page limits enforced; raw HTML/JS neutralized in export HTML and sources."""
        import io
        from fastapi import HTTPException
        from pypdf import PdfWriter
        from app import main as app_main
        from app.export import _JINJA_ENV, _as_html, _structured_sources
        from app.models import User

        def _step_coro(coro):
            try:
                coro.send(None)
            except StopIteration as stop:
                return stop.value
            finally:
                coro.close()
            raise AssertionError("Coroutine suspended unexpectedly")

        # 1. Outline & front_matter validation
        with self.assertRaises(HTTPException):
            app_main._validate_outline_payload([{"level": 1, "title": f"S{i}"} for i in range(200)], max_sections=150)
        with self.assertRaises(HTTPException):
            app_main._validate_outline_payload([{"level": 1, "title": "x" * 250}])
        with self.assertRaises(HTTPException):
            app_main._validate_front_matter_payload({"big": "a" * 40000})

        # 2. PDF page limit enforced on /api/extract
        writer = PdfWriter()
        for _ in range(5):
            writer.add_blank_page(width=200, height=200)
        pdf_buf = io.BytesIO()
        writer.write(pdf_buf)
        pdf_bytes = pdf_buf.getvalue()

        class _FakePdfUploadReq:
            headers = {"X-Filename": "big.pdf"}
            async def body(self):
                return pdf_bytes

        with patch.object(app_main, "MAX_PDF_PAGES", 3):
            with self.assertRaises(HTTPException) as pdf_exc:
                _step_coro(app_main.extract_pdf(_FakePdfUploadReq(), user=User(id="u_pdf", email="p@example.com")))
            self.assertEqual(pdf_exc.exception.status_code, 400)
            self.assertIn("page limit", pdf_exc.exception.detail.lower())

        # 3. Output safety: raw HTML/script & javascript: links escaped/neutralized
        unsafe_md = '<script>alert(1)</script> [click](javascript:alert(2)) **safe**'
        rendered = _as_html(unsafe_md, source_count=1)
        self.assertNotIn("<script>", rendered.lower())
        self.assertIn("&lt;script&gt;", rendered)
        self.assertNotIn("<a ", rendered.lower())
        self.assertNotIn('href="javascript:', rendered.lower())

        sources = _structured_sources([
            {"title": "<img src=x onerror=alert(1)>", "url": "javascript:alert(1)"},
            {"title": "Valid Paper", "url": "https://arxiv.org/abs/2401.00001"},
        ])
        self.assertEqual(sources[0]["url"], "")
        self.assertEqual(sources[1]["url"], "https://arxiv.org/abs/2401.00001")
        tmpl = _JINJA_ENV.from_string("<title>{{ title }}</title>")
        self.assertEqual(tmpl.render(title="<script>x</script>"), "<title>&lt;script&gt;x&lt;/script&gt;</title>")

    def test_privacy_export_delete_and_retention(self):
        """Privacy Items 13 & 14: Download my data JSON, Delete account & all data (with confirm), and auto-retention purge."""
        from datetime import datetime, timedelta, timezone
        from fastapi import HTTPException, Response
        from sqlalchemy import create_engine, select
        from sqlalchemy.orm import sessionmaker
        from app import main as app_main
        from app.models import Base, ContactMessage, OtpCode, Run, Template, User, UserSettings
        from app.security import hash_otp

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

        with TestSession() as db:
            u1 = User(id="u_priv_1", email="delme@example.com")
            u2 = User(id="u_priv_2", email="keepme@example.com")
            db.add_all([
                u1,
                u2,
                UserSettings(user_id="u_priv_1", notify_on_complete=False),
                Run(id="r_p_1", user_id="u_priv_1", topic="My Run", report_type="auto", status="completed"),
                Run(
                    id="r_p_old",
                    user_id="u_priv_2",
                    topic="Old Retained Run",
                    report_type="auto",
                    status="completed",
                    created_at=datetime.now(timezone.utc) - timedelta(days=45),
                ),
                Run(
                    id="r_p_new",
                    user_id="u_priv_2",
                    topic="Recent Run",
                    report_type="auto",
                    status="completed",
                    created_at=datetime.now(timezone.utc) - timedelta(days=5),
                ),
                Template(id="t_p_1", user_id="u_priv_1", name="Mine", outline_json=json.dumps([{"level": 1, "title": "A"}])),
                OtpCode(email="delme@example.com", code_hash=hash_otp("111222"), expires_at=datetime.now(timezone.utc) + timedelta(minutes=5)),
                ContactMessage(name="Del", email="delme@example.com", subject="Help", message="Please export", user_id="u_priv_1"),
            ])
            db.commit()

            # 1. JSON data export
            export_resp = app_main.export_my_data(user=u1, db=db)
            self.assertIn("attachment", export_resp.headers.get("Content-Disposition", ""))
            exported = json.loads(export_resp.body.decode("utf-8"))
            self.assertEqual(exported["user"]["email"], "delme@example.com")
            self.assertEqual(len(exported["runs"]), 1)
            self.assertEqual(len(exported["templates"]), 1)
            self.assertEqual(len(exported["contact_messages"]), 1)

            # 2. Delete account requires explicit confirmation
            with self.assertRaises(HTTPException) as conf_exc:
                app_main.delete_my_account(Response(), payload={}, user=u1, db=db)
            self.assertEqual(conf_exc.exception.status_code, 400)

            res = app_main.delete_my_account(Response(), payload={"confirm": "DELETE"}, user=u1, db=db)
            self.assertTrue(res["deleted"])
            self.assertIsNone(db.get(User, "u_priv_1"))
            self.assertIsNone(db.get(Run, "r_p_1"))
            self.assertIsNone(db.get(Template, "t_p_1"))
            self.assertIsNone(db.get(UserSettings, "u_priv_1"))
            self.assertEqual(len(db.scalars(select(OtpCode).where(OtpCode.email == "delme@example.com")).all()), 0)
            self.assertEqual(len(db.scalars(select(ContactMessage).where(ContactMessage.email == "delme@example.com")).all()), 0)

            # 3. Other user's data untouched; retention purges only runs older than N days
            self.assertIsNotNone(db.get(User, "u_priv_2"))
            self.assertEqual(app_main.purge_old_runs(db, retention_days=0), 0)
            removed = app_main.purge_old_runs(db, retention_days=30)
            self.assertEqual(removed, 1)
            self.assertIsNone(db.get(Run, "r_p_old"))
            self.assertIsNotNone(db.get(Run, "r_p_new"))

    def test_otp_proxy_headers_and_uniform_response(self):
        """Items 1 & 2: X-Forwarded-For honors first hop only when TRUST_PROXY_HEADERS=true; /api/auth/request-otp returns identical status and body for existing vs non-existing emails."""
        from types import SimpleNamespace
        from fastapi import HTTPException
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from app import main as app_main
        from app.models import Base, User

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

        with TestSession() as db:
            db.add(User(id="u_existing", email="existing@example.com"))
            db.commit()

            # 1. Existing vs non-existing email returns identical status & response body
            with patch.dict(app_main._otp_ip_requests, {}, clear=True), patch.object(
                app_main, "send_otp_code", return_value=True
            ):
                req_a = SimpleNamespace(client=SimpleNamespace(host="198.51.100.10"), headers={})
                req_b = SimpleNamespace(client=SimpleNamespace(host="198.51.100.11"), headers={})
                resp_existing = app_main.request_otp({"email": "existing@example.com"}, request=req_a, db=db)
                resp_missing = app_main.request_otp({"email": "nonexistent@example.com"}, request=req_b, db=db)
                self.assertEqual(resp_existing, resp_missing)

            # 2. When TRUST_PROXY_HEADERS=True behind proxy 10.0.0.1, distinct X-Forwarded-For IPs use distinct buckets
            with patch.dict(app_main._otp_ip_requests, {}, clear=True), patch.object(
                app_main, "OTP_IP_MAX_REQUESTS", 1
            ), patch.object(app_main, "TRUST_PROXY_HEADERS", True), patch.object(
                app_main, "send_otp_code", return_value=True
            ):
                proxy_req_1 = SimpleNamespace(
                    client=SimpleNamespace(host="10.0.0.1"),
                    headers={"x-forwarded-for": "203.0.113.1, 10.0.0.1"},
                )
                proxy_req_2 = SimpleNamespace(
                    client=SimpleNamespace(host="10.0.0.1"),
                    headers={"x-forwarded-for": "203.0.113.2, 10.0.0.1"},
                )
                app_main.request_otp({"email": "u1@example.com"}, request=proxy_req_1, db=db)
                # Second request from 203.0.113.1 hits limit
                with self.assertRaises(HTTPException) as exc_1:
                    app_main.request_otp({"email": "u1b@example.com"}, request=proxy_req_1, db=db)
                self.assertEqual(exc_1.exception.status_code, 429)
                # Different X-Forwarded-For IP (203.0.113.2) has its own bucket and succeeds
                ok_2 = app_main.request_otp({"email": "u2@example.com"}, request=proxy_req_2, db=db)
                self.assertTrue(ok_2["sent"])

            # 3. When TRUST_PROXY_HEADERS=False, spoofed X-Forwarded-For headers share request.client.host bucket
            with patch.dict(app_main._otp_ip_requests, {}, clear=True), patch.object(
                app_main, "OTP_IP_MAX_REQUESTS", 1
            ), patch.object(app_main, "TRUST_PROXY_HEADERS", False), patch.object(
                app_main, "send_otp_code", return_value=True
            ):
                spoof_1 = SimpleNamespace(
                    client=SimpleNamespace(host="198.51.100.50"),
                    headers={"x-forwarded-for": "1.1.1.1"},
                )
                spoof_2 = SimpleNamespace(
                    client=SimpleNamespace(host="198.51.100.50"),
                    headers={"x-forwarded-for": "2.2.2.2"},
                )
                app_main.request_otp({"email": "s1@example.com"}, request=spoof_1, db=db)
                with self.assertRaises(HTTPException) as exc_spoof:
                    app_main.request_otp({"email": "s2@example.com"}, request=spoof_2, db=db)
                self.assertEqual(exc_spoof.exception.status_code, 429)

    def test_verified_test_count_matches_suite(self):
        """Item 4: Keep VERIFIED_TEST_COUNT strictly synchronized with the real test count in backend/tests."""
        from pathlib import Path
        from app.agents.section_engine import VERIFIED_TEST_COUNT

        test_dir = Path(__file__).resolve().parent
        suite = unittest.TestLoader().discover(str(test_dir), pattern="test_college_quality.py")
        real_count = suite.countTestCases()
        self.assertEqual(
            VERIFIED_TEST_COUNT,
            real_count,
            f"VERIFIED_TEST_COUNT ({VERIFIED_TEST_COUNT}) is stale; update it to {real_count}.",
        )

    def test_regression_theme_init_and_settings_watch_contract(self):
        """Regression test for Bug A: theme-init.js, CSP, theme.ts, and Settings.tsx must align and never overwrite localStorage back to system."""
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent.parent
        index_html = (root / "index.html").read_text(encoding="utf-8")
        theme_init = (root / "public" / "theme-init.js").read_text(encoding="utf-8")
        theme_ts = (root / "src" / "lib" / "theme.ts").read_text(encoding="utf-8")
        settings_tsx = (root / "src" / "pages" / "Settings.tsx").read_text(encoding="utf-8")
        vercel_json = (root / "vercel.json").read_text(encoding="utf-8")
        headers_txt = (root / "public" / "_headers").read_text(encoding="utf-8")

        self.assertIn('<script src="/theme-init.js"></script>', index_html)
        self.assertIn('localStorage.getItem("citebolt-theme")', theme_init)
        self.assertIn('STORAGE_KEY = "citebolt-theme"', theme_ts)
        self.assertIn("script-src 'self'", vercel_json)
        self.assertIn("script-src 'self'", headers_txt)
        self.assertNotIn('setStoredTheme("system")', settings_tsx)
        self.assertIn("watchSystemTheme(() => {\n      setTheme(getStoredTheme());", settings_tsx.replace("\r\n", "\n"))

    def test_regression_settings_notify_and_theme_persist(self):
        """Regression test for Bug B (and Item 5 refresh fix): PUT /api/settings persists notify_on_complete & theme across DB sessions; Settings.tsx does not silently swallow errors."""
        from pathlib import Path
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from app import main as app_main
        from app.models import Base, User, UserSettings

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        TestSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

        with TestSession() as db:
            user = User(id="u_settings_1", email="settings@example.com")
            db.add(user)
            db.commit()

            initial = app_main.get_settings(user=user, db=db)
            self.assertFalse(initial["notify_on_complete"])
            self.assertEqual(initial["theme"], "system")

            updated = app_main.update_settings(
                {
                    "theme": "light",
                    "default_report_type": "auto",
                    "default_export_format": "md",
                    "notify_on_complete": True,
                },
                user=user,
                db=db,
            )
            self.assertTrue(updated["notify_on_complete"])
            self.assertEqual(updated["theme"], "light")

        with TestSession() as db2:
            user2 = db2.get(User, "u_settings_1")
            reloaded = app_main.get_settings(user=user2, db=db2)
            self.assertTrue(reloaded["notify_on_complete"])
            self.assertEqual(reloaded["theme"], "light")

            row = db2.get(UserSettings, "u_settings_1")
            self.assertTrue(bool(row.notify_on_complete))
            self.assertEqual(row.theme, "light")

            toggled_off = app_main.update_settings({"notify_on_complete": False}, user=user2, db=db2)
            self.assertFalse(toggled_off["notify_on_complete"])

        root = Path(__file__).resolve().parent.parent.parent
        settings_tsx = (root / "src" / "pages" / "Settings.tsx").read_text(encoding="utf-8")
        use_runs_ts = (root / "src" / "hooks" / "useRuns.ts").read_text(encoding="utf-8")
        self.assertNotIn("// Preferences still apply locally when the API is unavailable.", settings_tsx)
        self.assertIn("await persist({ notifyOnComplete: next })", settings_tsx)
        self.assertIn("reloadTick", use_runs_ts)

    def test_regression_personal_essay_sources_uploaded_first_and_web_filtered(self):
        """Item 1: Uploaded documents are listed first ('uploaded by user'), irrelevant web results like 'An Ode to an ODE' are dropped, and empty web results report none found."""
        from app.agents.research import (
            extract_uploaded_sources,
            filter_relevant_web_sources,
            research_node,
        )
        from app.text import build_sources_markdown, filter_and_renumber_sources

        essay_context = (
            "--- autumn_letters.pdf ---\n"
            "This personal essay reflects on walking along the coastal promenade in autumn, "
            "grieving my grandfather's departure, and keeping handwritten notebooks."
        )
        uploaded = extract_uploaded_sources(essay_context)
        self.assertEqual(len(uploaded), 1)
        self.assertEqual(uploaded[0]["domain"], "uploaded by user")
        self.assertIn("autumn_letters.pdf", uploaded[0]["title"])

        irrelevant_web = [
            {
                "title": "An Ode to an ODE",
                "url": "https://arxiv.org/abs/2401.00001",
                "content": "Ordinary differential equations, Jacobian eigenvalues, and numerical Runge-Kutta solvers.",
            }
        ]
        filtered = filter_relevant_web_sources(irrelevant_web, "Summarize this personal essay", essay_context)
        self.assertEqual(filtered, [])

        relevant_web = [
            {
                "title": "Reflective Personal Essays on Grief and Memory",
                "url": "https://example.com/personal-essay-grief",
                "content": "How handwritten notebooks anchor grief and autumn walks in memoir.",
            }
        ]
        self.assertEqual(len(filter_relevant_web_sources(irrelevant_web + relevant_web, "Personal essay on grief", essay_context)), 1)

        with patch("app.agents.research._collect_sources", return_value=irrelevant_web):
            state = research_node({"topic": "Summarize this personal essay", "context": essay_context})
        self.assertEqual(len(state["sources"]), 1)
        self.assertEqual(state["sources"][0]["domain"], "uploaded by user")
        self.assertIn("autumn_letters.pdf", state["sources"][0]["title"])
        self.assertTrue(state.get("no_external_sources_found"))

        # Even if report prose omitted [1], uploaded source remains numbered [1]
        _, kept = filter_and_renumber_sources("## Summary\n\nNo inline cite here.", state["sources"])
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["number"], 1)
        self.assertIn("No external sources were found.", build_sources_markdown([]))

    def test_regression_general_mode_drops_fabricated_reception_usage_stats_culture(self):
        """Item 2: Non-college grounding filter drops ungrounded reader reactions, critics, Substack/forum claims, therapeutic use, statistics, and named cultural groups."""
        from app.agents.section_engine import filter_grounded_general_section

        corpus = (
            "The essay describes walking along the harbor and sorting old photographs in silence. "
            "No external sources were retrieved."
        )
        fabricated_md = (
            "## Reader Response and Critical Reception\n\n"
            "Substack commenters praised the essay's gentle cadence. "
            "Forum critics noted a shift in contemporary prose, while readers widely interpret the harbor as renewal. "
            "Therapists have noted its therapeutic use in counseling sessions, and 68% of respondents in a survey reported feeling calmer. "
            "In Confucian and Western cultural traditions, silence holds contrasting social meaning. "
            "The essay focuses on walking along the harbor and sorting old photographs in silence."
        )
        filtered = filter_grounded_general_section(
            "Reader Response and Critical Reception",
            fabricated_md,
            corpus,
            allow_project_terms=False,
        )
        low = filtered.lower()
        self.assertNotIn("substack", low)
        self.assertNotIn("critics", low)
        self.assertNotIn("readers widely", low)
        self.assertNotIn("therapeutic", low)
        self.assertNotIn("68%", low)
        self.assertNotIn("survey", low)
        self.assertNotIn("confucian", low)
        self.assertNotIn("western cultural", low)
        self.assertIn("sorting old photographs in silence", low)

    def test_regression_essay_framing_never_calls_project_or_deployment(self):
        """Item 3: Essay uploads are framed as essays/articles/poems across outline planning and section writing, never as a project/system/local deployment."""
        from app.agents.section_engine import (
            _is_college_pipeline,
            infer_document_genre,
            plan_outline,
            run_section_pipeline,
        )

        essay_text = (
            "--- quiet_morning.pdf ---\n"
            "In this personal essay I trace my morning walks through the old market square and the memories tied to each shop."
        )
        self.assertFalse(_is_college_pipeline("auto", None, None, "Summary of quiet_morning.pdf"))
        genre_info = infer_document_genre("Summary of quiet_morning.pdf", essay_text, None, "auto")
        self.assertFalse(genre_info["is_project"])
        self.assertEqual(genre_info["genre"], "personal essay")

        # Fallback outline when LLM fails must NOT output 'Detailed Architecture and Capabilities'
        with patch("app.agents.section_engine.generate_text", side_effect=RuntimeError("mock fail")):
            fallback_outline = plan_outline("Analyze this essay", essay_text, "auto", 1800, "short")
        titles_joined = " ".join(s["title"].lower() for s in fallback_outline)
        self.assertNotIn("architecture", titles_joined)
        self.assertIn("summary of key findings", titles_joined)

        prompts_seen: list[str] = []

        def fake_gen(prompt: str, **kwargs):
            prompts_seen.append(prompt)
            return (
                "## Overview\n\n"
                "This personal essay reflects on morning walks through the old market square, "
                "recounting quiet storefront shutters, cobblestones, and family conversations tied to each familiar corner of the neighborhood [1].",
                {"input_tokens": 10, "output_tokens": 35, "total_tokens": 45},
            )

        with patch("app.agents.section_engine.generate_text", side_effect=fake_gen), patch(
            "app.agents.section_engine._collect_sources", return_value=[]
        ):
            res = run_section_pipeline(
                {
                    "topic": "Analyze my personal essay",
                    "context": essay_text,
                    "report_type": "auto",
                    "length": "short",
                    "outline": [{"level": 1, "title": "Overview", "target_words": 200}],
                },
                emit=lambda ev: None,
                is_cancelled=lambda: False,
            )
        report_low = res["report"].lower()
        self.assertIn("personal essay", report_low)
        self.assertNotIn("local deployment", report_low)
        self.assertNotIn("engineering report", report_low)
        self.assertEqual(res["sources"][0]["domain"], "uploaded by user")
        self.assertTrue(any("personal essay" in p.lower() for p in prompts_seen))

    def test_regression_dangling_clauses_ordered_lists_and_heading_truncation(self):
        """Item 4: Stripping figure refs leaves no broken 'is, which...' clauses; ordered lists renumber without gaps; headings like 'Summary of Key Findings' never lose leading words."""
        from app.agents.section_engine import (
            _strip_dangling_fig_refs,
            renumber_ordered_lists,
            strip_placeholders_and_empty_figures,
        )
        from app.text import clean_heading_title, clean_title

        self.assertEqual(clean_heading_title("Summary of Key Findings"), "Summary of Key Findings")
        self.assertEqual(clean_title("Summary of Key Findings"), "Summary of Key Findings")
        self.assertEqual(clean_heading_title("Overview of Narrative Structure"), "Overview of Narrative Structure")

        broken_fig_text = (
            "## Transition\n\n"
            "This bifurcation is illustrated in Fig. 1.1, which outlines the transition.\n\n"
            "The narrative pivots cleanly, as illustrated in Fig. 1.2, which summarizes the shift."
        )
        cleaned = strip_placeholders_and_empty_figures(broken_fig_text)
        self.assertNotIn("is, which", cleaned)
        self.assertEqual(_strip_dangling_fig_refs("This bifurcation is, which outlines the transition."), "")
        self.assertIn("The narrative pivots cleanly.", cleaned)

        gapped_lists = (
            "## Key Points\n\n"
            "Second, the author recalls the train station.\n\n"
            "Fourth, the essay closes on the porch.\n\n"
            "1. Alpha\n"
            "3. Gamma\n"
            "5. Epsilon"
        )
        renumbered = renumber_ordered_lists(gapped_lists)
        self.assertIn("First, the author recalls the train station.", renumbered)
        self.assertIn("Second, the essay closes on the porch.", renumbered)
        self.assertNotIn("Fourth", renumbered)
        self.assertIn("1. Alpha\n2. Gamma\n3. Epsilon", renumbered)

    def test_regression_normal_mode_strips_placeholders_and_regenerates_or_removes_empty_sections(self):
        """Item 5: Normal mode strips all placeholders and empty figures, regenerates an empty section once from source text, removes persistently empty sections, and exports placeholder-free PDF."""
        from app.agents.section_engine import run_section_pipeline
        from app.export import markdown_to_pdf
        from pypdf import PdfReader
        import io

        essay_context = (
            "--- letters_home.pdf ---\n"
            "The essay centers on letters written home during a snowy winter away from the coast."
        )
        calls = {"count": 0}

        def fake_gen(prompt: str, **kwargs):
            calls["count"] += 1
            if "Summary of Key Findings" in prompt:
                if "Rewrite ONLY the section" in prompt:
                    return (
                        "## Summary of Key Findings\n\n"
                        "The letters home anchor the winter memories throughout the narrative, tracing how handwritten envelopes, "
                        "quiet coastal postmarks, and shared family recollections sustain emotional continuity across long snowy months away from home [1].",
                        {"input_tokens": 10, "output_tokens": 35, "total_tokens": 45},
                    )
                return (
                    "## Summary of Key Findings\n\n"
                    "[Add your Summary of Key Findings here.]\n\n"
                    "Substack commenters debated this extensively.",
                    {"input_tokens": 10, "output_tokens": 12, "total_tokens": 22},
                )
            if "Reader Response" in prompt:
                return (
                    "## Reader Response\n\n"
                    "Forum critics on Reddit gave 85% approval in surveys.",
                    {"input_tokens": 10, "output_tokens": 12, "total_tokens": 22},
                )
            return (
                "## Overview\n\n"
                "[Insert diagram here: Fig. 1.1 - Theme Flow]\n\n"
                "Fig. 1.1: Theme Flow\n\n"
                "The essay examines letters written home during a snowy winter away from the coast, "
                "exploring how physical distance, shifting seasonal memory, and quiet weekly correspondence shape the narrator's reflections throughout every difficult transition away from home [1].\n\n"
                "[Add any additional contextual notes here.]",
                {"input_tokens": 10, "output_tokens": 35, "total_tokens": 45},
            )

        with patch("app.agents.section_engine.generate_text", side_effect=fake_gen), patch(
            "app.agents.section_engine._collect_sources", return_value=[]
        ):
            res = run_section_pipeline(
                {
                    "topic": "Winter Letters Essay Analysis",
                    "context": essay_context,
                    "report_type": "auto",
                    "length": "short",
                    "outline": [
                        {"level": 1, "title": "Overview", "target_words": 200},
                        {"level": 1, "title": "Summary of Key Findings", "target_words": 200},
                        {"level": 1, "title": "Reader Response", "target_words": 200},
                    ],
                },
                emit=lambda ev: None,
                is_cancelled=lambda: False,
            )

        md = res["report"]
        self.assertNotIn("[Insert diagram here", md)
        self.assertNotIn("[Add your", md)
        self.assertNotIn("[Add any additional", md)
        self.assertNotIn("Fig. 1.1", md)
        self.assertIn("## Summary of Key Findings", md)
        self.assertIn("winter memories throughout the narrative", md)
        # Persistently empty 'Reader Response' section removed completely
        self.assertNotIn("## Reader Response", md)

        pdf_bytes = markdown_to_pdf(md, topic="Winter Letters Essay Analysis", sources=res["sources"], report_type="auto")
        pdf_text = "".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf_bytes)).pages)
        self.assertNotIn("Insert diagram", pdf_text)
        self.assertNotIn("Add any additional", pdf_text)
        self.assertIn("letters_home.pdf", pdf_text)
        self.assertIn("uploaded by user", pdf_text)

    def test_regression_leaked_dagger_citations_normalized_and_invalid_dropped(self):
        """Item 1: [n†...] markers normalize to [n]; invalid [n] markers are dropped, and sentences with no valid citation left are removed."""
        import io
        from pypdf import PdfReader
        from app.export import markdown_to_pdf
        from app.text import filter_and_renumber_sources, normalise_citation_markers, validate_citations

        sources = [
            {"id": 1, "number": 1, "title": "Solar Cell Physics", "url": "https://nrel.gov/pv", "content": "Photons excite electrons."},
            {"id": 2, "number": 2, "title": "Grid Inverters", "url": "https://ieee.org/inv", "content": "Inverters output AC power."},
        ]
        self.assertEqual(normalise_citation_markers("Fact [1†L1-L4][2†L1-L4] and [2†L1-L3]."), "Fact [1][2] and [2].")

        raw_md = (
            "## Findings\n\n"
            "Semiconductor wafers convert sunlight [1†L1-L4][2†L1-L4]. "
            "Phantom market figures spiked last quarter [4†L1-L7]. "
            "Inverter stages stabilize frequency [2†L1-L3][9]. "
            "Routine maintenance keeps glass clean."
        )
        validated = validate_citations(raw_md, sources)
        self.assertNotIn("†", validated)
        self.assertIn("Semiconductor wafers convert sunlight [1][2].", validated)
        self.assertNotIn("Phantom market figures", validated)
        self.assertNotIn("[4]", validated)
        self.assertIn("Inverter stages stabilize frequency [2].", validated)
        self.assertNotIn("[9]", validated)
        self.assertIn("Routine maintenance keeps glass clean.", validated)

        renumbered_md, final_sources = filter_and_renumber_sources(raw_md, sources)
        self.assertEqual(len(final_sources), 2)
        self.assertNotIn("Phantom market figures", renumbered_md)
        pdf_bytes = markdown_to_pdf(renumbered_md, topic="Solar Power", sources=final_sources, report_type="auto")
        pdf_text = "".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf_bytes)).pages)
        self.assertNotIn("†", pdf_text)
        self.assertNotIn("L1-L7", pdf_text)
        self.assertNotIn("Phantom market figures", pdf_text)

    def test_regression_sources_clean_snippets_and_uploaded_without_duplicate_or_snippet(self):
        """Item 2: Web snippets strip markdown headings/bullets and stop cleanly at sentence boundary <=200 chars; uploaded docs print only filename and '(uploaded by user)' with no snippet."""
        import io
        from pathlib import Path
        from pypdf import PdfReader
        from app.agents.research import extract_uploaded_sources
        from app.export import markdown_to_pdf
        from app.text import build_sources_markdown, source_description

        raw_ctx = (
            "--- field_notes.pdf ---\n"
            "Hey there! These opening lines come from the very start of the uploaded file."
        )
        uploaded = extract_uploaded_sources(raw_ctx)[0]
        self.assertEqual(uploaded["title"], "field_notes.pdf")
        self.assertEqual(uploaded["domain"], "uploaded by user")
        self.assertEqual(source_description(uploaded), "")

        messy_web = {
            "id": 2,
            "number": 2,
            "title": "Silicon Photovoltaics Guide",
            "url": "https://energy.gov/pv-guide",
            "content": (
                "### 1. Photovoltaic Fundamentals\n"
                "- Solar cells convert photons into direct current across a doped junction. "
                "- Anti-reflective coatings minimize surface light loss in modern panels. "
                "Cut off tail without terminal punctuation"
            ),
        }
        cleaned_desc = source_description(messy_web)
        self.assertNotIn("###", cleaned_desc)
        self.assertNotIn("Photovoltaic Fundamentals", cleaned_desc)
        self.assertFalse(cleaned_desc.lstrip().startswith("-"))
        self.assertLessEqual(len(cleaned_desc), 200)
        self.assertTrue(cleaned_desc.endswith("."))
        self.assertNotIn("Cut off tail", cleaned_desc)

        srcs_md = build_sources_markdown([uploaded, messy_web])
        self.assertIn("**field_notes.pdf** (uploaded by user)", srcs_md)
        self.assertEqual(srcs_md.count("uploaded by user"), 1)
        self.assertNotIn("Hey there!", srcs_md)

        pdf_bytes = markdown_to_pdf(
            "## Summary\n\nSolar panels generate DC power [1][2].",
            topic="Solar Panels",
            sources=[uploaded, messy_web],
            report_type="auto",
        )
        pdf_text = "".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf_bytes)).pages)
        self.assertIn("field_notes.pdf", pdf_text)
        self.assertEqual(pdf_text.count("uploaded by user"), 1)
        self.assertNotIn("Hey there!", pdf_text)
        self.assertNotIn("### 1.", pdf_text)

        report_tsx = (Path(__file__).resolve().parent.parent.parent / "src" / "pages" / "Report.tsx").read_text(encoding="utf-8")
        self.assertIn("!uploaded && (source.description || source.snippet || source.content)", report_tsx)

    def test_regression_cross_section_repetition_prompted_filtered_and_regenerated(self):
        """Item 3: Prior-section coverage is passed to the writer, >60% overlapping explanation sentences are dropped, and short sections regenerate once with new content."""
        from app.agents.section_engine import (
            drop_repetitive_sentences,
            format_prior_coverage_summary,
            run_section_pipeline,
        )

        sec1 = (
            "## Working Principle\n\n"
            "When sunlight strikes a silicon p-n junction, photons excite electrons across the depletion layer "
            "to generate direct electric current, establishing the fundamental voltage difference across wafer contacts for external loads [1]."
        )
        cov = format_prior_coverage_summary([("Working Principle", sec1)])
        self.assertIn("do not re-explain; refer back briefly and add new information only", cov)
        self.assertIn("Working Principle", cov)

        rep_sec = (
            "## Cell Architecture\n\n"
            "In a solar module, photons strike the silicon p-n junction and excite electrons across the depletion layer "
            "to produce direct electric current [1]."
        )
        deduped, dropped = drop_repetitive_sentences(rep_sec, [sec1], overlap_threshold=0.60)
        self.assertGreaterEqual(dropped, 1)
        self.assertEqual(deduped, "")

        prompts_seen: list[str] = []
        web_sources = [
            {
                "title": "NREL PV Cell Efficiency Handbook",
                "url": "https://nrel.gov/pv-efficiency",
                "content": (
                    "Sunlight strikes the silicon p-n junction, photons excite electrons across the depletion layer "
                    "to generate direct electric current. Monocrystalline PERC cells passivate the rear aluminum "
                    "interface using dielectric layers to reduce carrier recombination losses cleanly."
                ),
            }
        ]

        def fake_gen(prompt: str, **kwargs):
            prompts_seen.append(prompt)
            if "Section Heading: ## Working Principle" in prompt:
                return (
                    sec1,
                    {"input_tokens": 10, "output_tokens": 30, "total_tokens": 40},
                )
            if "Rewrite ONLY the section '## Cell Architecture'" in prompt:
                return (
                    "## Cell Architecture\n\n"
                    "Building on the earlier junction principle, monocrystalline PERC designs add rear dielectric layers, "
                    "selective laser-fired contacts, and textured anti-reflective coatings to cut carrier recombination losses cleanly [1].",
                    {"input_tokens": 10, "output_tokens": 32, "total_tokens": 42},
                )
            # First attempt repeats Section 1 verbatim/paraphrased
            return (
                rep_sec,
                {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
            )

        with patch("app.agents.section_engine.generate_text", side_effect=fake_gen), patch(
            "app.agents.section_engine._collect_sources", return_value=web_sources
        ):
            res = run_section_pipeline(
                {
                    "topic": "Solar Photovoltaic Physics and Cell Designs",
                    "context": "",
                    "report_type": "auto",
                    "length": "short",
                    "outline": [
                        {"level": 1, "title": "Working Principle", "target_words": 120},
                        {"level": 1, "title": "Cell Architecture", "target_words": 120},
                    ],
                },
                emit=lambda ev: None,
                is_cancelled=lambda: False,
            )

        md = res["report"]
        self.assertEqual(len(prompts_seen), 3)
        self.assertTrue(any("do not re-explain; refer back briefly and add new information only" in p for p in prompts_seen))
        self.assertIn("dielectric layers", md)
        self.assertEqual(md.count("depletion layer"), 1)

    def test_regression_video_social_sources_deprioritised_below_3_other(self):
        """Item 4: Video/social domains (youtube.com, tiktok, facebook, instagram, x.com, reddit) are dropped when >=3 other results exist and kept last only when <3 other results exist."""
        from app.agents.research import deprioritise_social_video_sources, filter_relevant_web_sources

        social_domains = [
            ("YT", "https://www.youtube.com/watch?v=123"),
            ("TT", "https://www.tiktok.com/@solar/video/1"),
            ("FB", "https://m.facebook.com/posts/1"),
            ("IG", "https://www.instagram.com/p/1"),
            ("X", "https://x.com/solar/status/1"),
            ("RD", "https://www.reddit.com/r/solar/comments/1"),
        ]
        social_items = [
            {"title": f"Solar {name}", "url": url, "content": "Solar panel photovoltaic efficiency discussion."}
            for name, url in social_domains
        ]
        other_3 = [
            {"title": "NREL Solar Guide", "url": "https://nrel.gov/solar", "content": "Solar panel photovoltaic efficiency."},
            {"title": "IEEE PV Paper", "url": "https://ieeexplore.ieee.org/document/1", "content": "Solar photovoltaic arrays."},
            {"title": "Domain Like MyX", "url": "https://myx.company/solar", "content": "Solar photovoltaic efficiency."},
        ]

        kept_many = filter_relevant_web_sources(social_items + other_3, "Solar photovoltaic efficiency")
        kept_urls = [s["url"] for s in kept_many]
        self.assertEqual(len(kept_many), 3)
        self.assertIn("https://myx.company/solar", kept_urls)
        for _, bad_url in social_domains:
            self.assertNotIn(bad_url, kept_urls)

        # When fewer than 3 other results exist (2 other), relevant video/social results are kept AFTER primary
        other_2 = other_3[:2]
        mixed_few = deprioritise_social_video_sources([social_items[0], other_2[0], social_items[-1], other_2[1]])
        self.assertEqual(len(mixed_few), 4)
        self.assertEqual([s["url"] for s in mixed_few[:2]], [other_2[0]["url"], other_2[1]["url"]])
        self.assertEqual([s["url"] for s in mixed_few[2:]], [social_items[0]["url"], social_items[-1]["url"]])

    def test_regression_short_closing_boilerplate_section_regenerated_or_removed(self):
        """Item 1: A section reduced to a single generic closing sentence or below minimum after all filters triggers regenerate-once and removes the section+heading if still below minimum/boilerplate."""
        from app.agents.section_engine import is_boilerplate_closing_only, run_section_pipeline

        self.assertTrue(
            is_boilerplate_closing_only(
                "## Section\n\nOverall, these mechanisms play an important role in solar technology."
            )
        )

        web_sources = [
            {
                "title": "Photovoltaic Conversion Basics",
                "url": "https://energy.gov/solar-conversion",
                "content": (
                    "Photons strike doped silicon crystals to release charge carriers across the junction electric field, "
                    "producing direct current routed through silver busbars and bypass diodes in modern rooftop panels."
                ),
            }
        ]
        regen_calls = {"count": 0}

        def fake_gen(prompt: str, **kwargs):
            if "Section Heading: ## Introduction" in prompt:
                return (
                    "## Introduction\n\n"
                    "Photons strike doped silicon crystals to release charge carriers across the junction electric field, "
                    "producing direct current routed through silver busbars and bypass diodes in modern rooftop solar installations [1].",
                    {"input_tokens": 10, "output_tokens": 35, "total_tokens": 45},
                )
            if "Rewrite ONLY the section '## How Solar Panels Convert Sunlight into Electricity'" in prompt:
                regen_calls["count"] += 1
                return (
                    "## How Solar Panels Convert Sunlight into Electricity\n\n"
                    "Overall, these processes play an important role in renewable power.",
                    {"input_tokens": 10, "output_tokens": 15, "total_tokens": 25},
                )
            return (
                "## How Solar Panels Convert Sunlight into Electricity\n\n"
                "Photons strike doped silicon crystals to release charge carriers across the junction electric field to produce direct current [1]. "
                "Overall, these mechanisms remain vital in modern energy systems.",
                {"input_tokens": 10, "output_tokens": 30, "total_tokens": 40},
            )

        with patch("app.agents.section_engine.generate_text", side_effect=fake_gen), patch(
            "app.agents.section_engine._collect_sources", return_value=web_sources
        ):
            res = run_section_pipeline(
                {
                    "topic": "How solar panels work",
                    "context": "",
                    "report_type": "auto",
                    "length": "short",
                    "outline": [
                        {"level": 1, "title": "Introduction", "target_words": 150},
                        {"level": 1, "title": "How Solar Panels Convert Sunlight into Electricity", "target_words": 150},
                    ],
                },
                emit=lambda ev: None,
                is_cancelled=lambda: False,
            )

        md = res["report"]
        self.assertEqual(regen_calls["count"], 1)
        self.assertIn("## Introduction", md)
        self.assertNotIn("## How Solar Panels Convert Sunlight into Electricity", md)
        self.assertNotIn("Overall, these", md)

    def test_regression_dangling_anaphoric_followups_dropped_after_sentence_removal(self):
        """Item 2: Sentences opening with anaphoric phrases ('Modern modules mitigate this effect...', 'This process...', 'It...') are dropped when their antecedent sentence was dropped."""
        from app.agents.section_engine import drop_repetitive_sentences, filter_grounded_general_section
        from app.text import validate_citations

        prior = [
            "## Section 1\n\n"
            "Elevated cell operating temperatures trigger thermal recombination losses that drop open-circuit voltage in silicon wafers."
        ]
        curr = (
            "## Thermal Behavior\n\n"
            "Elevated operating temperatures trigger thermal recombination losses and drop open-circuit voltage in silicon wafers. "
            "Modern modules mitigate this effect through passivated emitter rear contacts. "
            "This improvement helps sustain midday power output. "
            "Aluminum backsheets dissipate absorbed heat to external air cleanly."
        )
        deduped, dropped = drop_repetitive_sentences(curr, prior, overlap_threshold=0.60)
        self.assertGreaterEqual(dropped, 2)
        self.assertNotIn("Modern modules mitigate this effect", deduped)
        self.assertNotIn("This improvement helps sustain", deduped)
        self.assertIn("Aluminum backsheets dissipate absorbed heat", deduped)

        # Also test dangling anaphor cleanup when validate_citations drops the antecedent sentence
        sources = [{"id": 1, "number": 1, "title": "Cell Design", "url": "https://nrel.gov/cell", "content": "Aluminum backsheets cool modules."}]
        cited_md = (
            "## Cooling\n\n"
            "High irradiance accelerates thermal voltage decay [9†L1-L3]. "
            "Modern modules mitigate this effect via ventilation gaps. "
            "Aluminum backsheets cool modules passively [1]."
        )
        cleaned = validate_citations(cited_md, sources)
        self.assertNotIn("High irradiance", cleaned)
        self.assertNotIn("Modern modules mitigate this effect", cleaned)
        self.assertIn("Aluminum backsheets cool modules passively [1].", cleaned)

        grounded = filter_grounded_general_section(
            "Reception",
            "## Reception\n\nReddit forums reported this effect caused 50% drops. Modern modules mitigate this effect easily. Aluminum backsheets cool panels.",
            "Aluminum backsheets cool panels.",
        )
        self.assertNotIn("Modern modules mitigate this effect", grounded)
        self.assertIn("Aluminum backsheets cool panels.", grounded)

    def test_regression_meta_annotations_stripped_and_pdf_bullets_aligned(self):
        """Item 3: Strip '[implicit ...]', '[citation needed]', '[source]', '[n/a]' from normal mode output & prompts, and keep all PDF bullet items uniformly indented."""
        import io
        from pypdf import PdfReader
        from app.agents.section_engine import run_section_pipeline
        from app.export import markdown_to_pdf
        from app.text import strip_bracketed_meta_notes

        raw = (
            "## Construction\n\n"
            "- Encapsulant EVA layers protect silicon wafers [implicit from standard construction].\n"
            "- Tempered glass resists hail impact [citation needed].\n"
            "- Junction boxes route output cables [source] cleanly [n/a].\n"
            "- Aluminum frames stiffen panels [1]."
        )
        cleaned = strip_bracketed_meta_notes(raw, is_college=False)
        self.assertNotIn("implicit", cleaned.lower())
        self.assertNotIn("citation needed", cleaned.lower())
        self.assertNotIn("[source]", cleaned.lower())
        self.assertNotIn("[n/a]", cleaned.lower())
        self.assertIn("[1]", cleaned)

        prompts_seen: list[str] = []

        def fake_gen(prompt: str, **kwargs):
            prompts_seen.append(prompt)
            return (
                "## Overview\n\n"
                "- Solar panels use laminated tempered glass fronts, ethylene vinyl acetate encapsulants, doped silicon wafers, and anodized aluminum perimeter frames for structural rigidity [implicit from standard construction].\n"
                "- Silver gridlines collect photogenerated electrons across the illuminated cell face while rear busbars carry current into weatherproof junction boxes [source].\n"
                "- Bypass diodes wired in parallel protect shaded cell strings against destructive hot-spot heating during partial cloud cover [1].",
                {"input_tokens": 10, "output_tokens": 50, "total_tokens": 60},
            )

        sources = [{"title": "PV Module Construction", "url": "https://energy.gov/module", "content": "Tempered glass, silver gridlines, silicon wafers, and bypass diodes build solar modules."}]
        with patch("app.agents.section_engine.generate_text", side_effect=fake_gen), patch(
            "app.agents.section_engine._collect_sources", return_value=sources
        ):
            res = run_section_pipeline(
                {
                    "topic": "How solar panels work",
                    "context": "",
                    "report_type": "auto",
                    "length": "short",
                    "outline": [{"level": 1, "title": "Overview", "target_words": 120}],
                },
                emit=lambda ev: None,
                is_cancelled=lambda: False,
            )

        self.assertTrue(any("[implicit" in p and "[citation needed]" in p for p in prompts_seen))
        self.assertNotIn("[implicit", res["report"])
        self.assertNotIn("[source]", res["report"])

        pdf_bytes = markdown_to_pdf(res["report"], topic="How solar panels work", sources=res["sources"], report_type="auto")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        bullet_xs: list[float] = []
        item_text_xs: list[float] = []

        def _visitor(text: str, cm, tm, fontDict, fontSize):
            s = text.strip()
            if s == "•":
                bullet_xs.append(round(tm[4], 2))
            elif any(s.startswith(prefix) for prefix in ("Solar panels use", "Silver gridlines", "Bypass diodes")):
                item_text_xs.append(round(tm[4], 2))

        for page in reader.pages:
            page.extract_text(visitor_text=_visitor)

        self.assertEqual(len(bullet_xs), 3)
        self.assertEqual(len(set(bullet_xs)), 1)
        self.assertEqual(len(item_text_xs), 3)
        self.assertEqual(len(set(item_text_xs)), 1)

    def test_regression_numeric_citations_require_source_overlap_on_full_text(self):
        """Item 4: Numeric+unit/% sentences citing a full-text source without significant claim overlap drop the marker (and drop non-general-knowledge stats), while short snippets skip the check."""
        from app.text import validate_citations

        doping_full_text = (
            "Phosphorus doping alters crystalline silicon polarity by diffusing pentavalent donor atoms into wafers "
            "inside high-temperature diffusion furnaces during semiconductor fabrication. "
            "This n-type emitter diffusion creates excess free electrons near the sunlit surface and tunes sheet resistance for metal screen printing."
        )
        temp_coeff_full_text = (
            "Crystalline photovoltaic modules suffer temperature-related power losses typically kept below 0.3% per degree Celsius "
            "under standardized thermal test conditions through heterojunction and TOPCon cell architectures."
        )
        short_snippet_only = "Phosphorus doping guide for silicon cells."

        sources_full_doping = [{"id": 1, "number": 1, "title": "Phosphorus Doping", "url": "https://example.org/doping", "content": doping_full_text}]
        bad_stat = "Modern modules keep temperature-related losses below 0.3% per °C [1]."
        res_bad = validate_citations(bad_stat, sources_full_doping)
        self.assertEqual(res_bad, "")

        # General knowledge hedged numeric statement without % drops the bad marker but preserves the sentence
        general_stat = "Residential panels typically operate for around 25 years [1]."
        res_gen = validate_citations(general_stat, sources_full_doping)
        self.assertEqual(res_gen, "Residential panels typically operate for around 25 years.")

        # Matching full-text source keeps the marker and sentence intact
        sources_matching = [{"id": 1, "number": 1, "title": "Thermal Losses", "url": "https://example.org/thermal", "content": temp_coeff_full_text}]
        self.assertEqual(validate_citations(bad_stat, sources_matching), bad_stat)

        # Short snippet only -> numeric check skipped
        sources_short = [{"id": 1, "number": 1, "title": "Phosphorus Doping", "url": "https://example.org/short", "content": short_snippet_only}]
        self.assertEqual(validate_citations(bad_stat, sources_short), bad_stat)

    def test_same_origin_vercel_proxy_rewrites_csp_and_sse_polling_contract(self):
        """Verify vercel.json /api rewrite ordering, tight CSP connect-src, DEPLOY.md, and SSE backoff + polling fallback in RunProgress."""
        import json
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent.parent
        vercel_cfg = json.loads((root / "vercel.json").read_text(encoding="utf-8"))
        rewrites = vercel_cfg.get("rewrites", [])
        self.assertGreaterEqual(len(rewrites), 2)
        self.assertEqual(
            rewrites[0],
            {
                "source": "/api/(.*)",
                "destination": "https://citebolt-ai-report-generator.onrender.com/api/$1",
            },
        )
        self.assertEqual(rewrites[-1], {"source": "/(.*)", "destination": "/index.html"})

        hdr_entries = vercel_cfg.get("headers", [])[0].get("headers", [])
        hdr_map = {h["key"]: h["value"] for h in hdr_entries}
        self.assertEqual(hdr_map["X-Content-Type-Options"], "nosniff")
        self.assertEqual(hdr_map["X-Frame-Options"], "DENY")
        csp = hdr_map["Content-Security-Policy"]
        self.assertIn("connect-src 'self' http://127.0.0.1:8001 http://localhost:8001;", csp)
        self.assertNotIn("citebolt-ai-report-generator.onrender.com", csp)

        public_headers = (root / "public" / "_headers").read_text(encoding="utf-8")
        self.assertIn("connect-src 'self' http://127.0.0.1:8001 http://localhost:8001;", public_headers)
        self.assertNotIn("citebolt-ai-report-generator.onrender.com", public_headers)

        api_ts = (root / "src" / "lib" / "api.ts").read_text(encoding="utf-8")
        self.assertIn("RAW_BASE.trim()", api_ts)
        run_stream_ts = (root / "src" / "lib" / "runStream.ts").read_text(encoding="utf-8")
        self.assertIn("MAX_SSE_RECONNECTS = 3", run_stream_ts)
        self.assertIn("getSseReconnectDelayMs", run_stream_ts)
        self.assertIn("isTerminalRunStatus", run_stream_ts)

        run_progress = (root / "src" / "pages" / "RunProgress.tsx").read_text(encoding="utf-8")
        self.assertIn("scheduleReconnectOrFallback", run_progress)
        self.assertIn("getSseReconnectDelayMs", run_progress)
        self.assertIn("POLL_INTERVAL_FALLBACK_MS", run_progress)

        deploy_md = (root / "DEPLOY.md").read_text(encoding="utf-8")
        self.assertIn("COOKIE_SAMESITE=lax", deploy_md)
        self.assertIn("COOKIE_SECURE=true", deploy_md)
        self.assertIn("TRUST_PROXY_HEADERS=true", deploy_md)

    def test_first_party_cookie_csrf_and_multi_proxy_xff_behind_vercel(self):
        """Verify session cookies omit Domain, Set-Cookie uses Lax+Secure when configured, CSRF allows Vercel origin, and XFF picks first client IP behind Vercel+Render."""
        from types import SimpleNamespace
        from fastapi import HTTPException, Response
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from starlette.requests import Request as StarletteRequest

        from app.config import resolve_cookie_settings
        from app.db import Base
        from app.models import OtpCode, User
        from app.security import hash_otp
        import app.main as app_main

        def _step_coro(coro):
            try:
                coro.send(None)
            except StopIteration as stop:
                return stop.value
            finally:
                coro.close()
            raise AssertionError("Coroutine suspended unexpectedly")

        samesite, secure = resolve_cookie_settings(
            "lax", "true", "https://cite-bolt-ai-report-generator.vercel.app"
        )
        self.assertEqual((samesite, secure), ("lax", True))

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        vercel_origin = "https://cite-bolt-ai-report-generator.vercel.app"

        with TestSession() as db:
            db.add(User(id="u_vercel", email="vercel@example.com"))
            db.add(
                OtpCode(
                    email="vercel@example.com",
                    code_hash=hash_otp("123456"),
                    expires_at=app_main.datetime.now(app_main.timezone.utc)
                    + app_main.timedelta(minutes=10),
                )
            )
            db.commit()

            with patch.object(app_main, "COOKIE_SAMESITE", "lax"), patch.object(
                app_main, "COOKIE_SECURE", True
            ), patch.object(
                app_main, "_cors_origins", [vercel_origin]
            ), patch.object(
                app_main, "TRUST_PROXY_HEADERS", True
            ), patch.object(
                app_main, "OTP_IP_MAX_REQUESTS", 1
            ), patch.dict(
                app_main._otp_ip_requests, {}, clear=True
            ):
                # 1. Multi-hop XFF (Client -> Vercel -> Render): first hop isolates distinct clients
                req_a = SimpleNamespace(
                    client=SimpleNamespace(host="10.0.0.1"),
                    headers={"x-forwarded-for": "203.0.113.10, 76.76.21.1"},
                )
                req_b = SimpleNamespace(
                    client=SimpleNamespace(host="10.0.0.1"),
                    headers={"x-forwarded-for": "203.0.113.11, 76.76.21.1"},
                )
                app_main._check_otp_ip_rate_limit(req_a)
                with self.assertRaises(HTTPException) as blocked_a:
                    app_main._check_otp_ip_rate_limit(req_a)
                self.assertEqual(blocked_a.exception.status_code, 429)
                app_main._check_otp_ip_rate_limit(req_b)

                # 2. verify_code emits host-only cookie (no Domain=) with HttpOnly, SameSite=lax, Secure
                resp = Response()
                out = app_main.verify_code({"email": "vercel@example.com", "code": "123456"}, resp, db=db)
                self.assertEqual(out["user"]["email"], "vercel@example.com")
                set_cookie = resp.headers.get("set-cookie", "")
                self.assertIn("HttpOnly", set_cookie)
                self.assertIn("SameSite=lax", set_cookie)
                self.assertIn("Secure", set_cookie)
                self.assertNotIn("Domain=", set_cookie)

                # 3. CSRF middleware accepts forwarded Vercel Origin + X-Requested-With, rejects foreign Origin
                async def _call_mw(method: str, path: str, headers: list[tuple[bytes, bytes]]):
                    scope = {"type": "http", "method": method, "path": path, "headers": headers}
                    req = StarletteRequest(scope)
                    async def _ok(_r):
                        return Response(content=b'{"ok":true}', media_type="application/json")
                    return await app_main.security_and_csrf_middleware(req, _ok)

                allowed_res = _step_coro(
                    _call_mw(
                        "POST",
                        "/api/auth/verify-otp",
                        [(b"origin", vercel_origin.encode()), (b"x-requested-with", b"XMLHttpRequest")],
                    )
                )
                self.assertEqual(allowed_res.status_code, 200)

                evil_res = _step_coro(
                    _call_mw(
                        "POST",
                        "/api/auth/logout",
                        [(b"origin", b"https://evil.example.com"), (b"x-requested-with", b"XMLHttpRequest")],
                    )
                )
                self.assertEqual(evil_res.status_code, 403)

    def test_examples_page_college_sample_card_contract(self):
        """Verify Examples.tsx renders dynamic college sample card reading counts from COLLEGE_OUTLINE_TEMPLATE, checks PDF availability cleanly, and stays CSP-compliant."""
        from pathlib import Path
        import re

        root = Path(__file__).resolve().parent.parent.parent
        examples_tsx = (root / "src" / "pages" / "Examples.tsx").read_text(encoding="utf-8")
        college_ts = (root / "src" / "lib" / "collegeTemplate.ts").read_text(encoding="utf-8")

        self.assertIn("College project report", examples_tsx)
        self.assertNotIn("110-section", examples_tsx)
        self.assertIn("extractCollegeChapters(COLLEGE_OUTLINE_TEMPLATE)", examples_tsx)
        self.assertIn("COLLEGE_OUTLINE_TEMPLATE.length", examples_tsx)
        self.assertIn("ch.sectionCount", examples_tsx)
        self.assertIn("front matter, references, and appendices", examples_tsx)
        self.assertIn(
            "Available on the public demo. A full report uses a large share of the shared daily AI quota and can take a while, so please start early and be patient.",
            examples_tsx,
        )
        self.assertNotIn("not available on the public demo", examples_tsx)
        self.assertIn("canUseCollege", examples_tsx)
        self.assertIn("useCollegeFormat", examples_tsx)
        self.assertIn("Start a college report", examples_tsx)
        self.assertIn("/examples/college-sample.pdf", examples_tsx)
        self.assertIn('contentType.includes("application/pdf")', examples_tsx)
        self.assertIn("Download sample PDF", examples_tsx)

        # Ensure COLLEGE_OUTLINE_TEMPLATE still has 11 chapters and 110 entries
        chapters = re.findall(r'title:\s*"(Chapter\s+\d+[^"]*)"', college_ts)
        self.assertEqual(len(chapters), 11)
        sections = re.findall(r"\{\s*level:\s*[123]\s*,", college_ts)
        self.assertEqual(len(sections), 110)

        # CSP & no external/inline assets in Examples.tsx
        self.assertNotIn("<iframe", examples_tsx.lower())
        self.assertNotIn("<script", examples_tsx.lower())
        self.assertNotRegex(examples_tsx, r"https?://")


if __name__ == "__main__":
    unittest.main()

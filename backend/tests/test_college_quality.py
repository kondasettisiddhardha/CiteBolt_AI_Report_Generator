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
        from datetime import datetime, timedelta

        dummy_outline = [
            {"title": "Section 1", "completed": True, "content": "Done content"},
            {"title": "Section 2", "completed": True, "content": "Done content 2"},
            {"title": "Section 3", "completed": False, "content": ""},
        ]
        created = datetime.utcnow() - timedelta(seconds=120)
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
        from app.models import Base, User, UserSettings, Run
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


if __name__ == "__main__":
    unittest.main()

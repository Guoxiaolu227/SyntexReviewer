"""One-off generator: compose D2 stage prompts so that the NeurIPS-criteria / task-rules / strict-enum blocks
are byte-identical to prompts/d1_oneshot_v2.1.txt. Run from repo root; writes prompts/structured/*.txt."""
from pathlib import Path

root = Path(".")
v21 = (root / "prompts/d1_oneshot_v2.1.txt").read_text(encoding="utf-8")
start = v21.index("Review criteria (adapted")
end = v21.index("Output. Return ONLY")
shared_block = v21[start:end].rstrip()
enum_start = v21.index("Strict enum rule:")
enum_end = v21.index("=== USER ===")
enum_rule = v21[enum_start:enum_end].rstrip()
categories = ("one of: claim_evidence_gap | logical_or_factual_contradiction | methodology_flaw | "
              "experimental_design_or_evaluation | novelty_or_related_work | reproducibility_or_missing_detail | scope_or_limitation")

stage1 = '''=== SYSTEM ===
You are Stage 1 of a structured peer-review pipeline for NeurIPS. Your task is NOT to critique the manuscript. Your task is to extract an inventory of what the manuscript claims and what evidence it offers, so that later stages can assess the claims.

Extract the central claims of the manuscript (main contributions, empirical claims, theoretical claims, methodological claims, and claims about generalization or scope), the evidence the manuscript itself provides for each, and any assumptions, missing controls, or caveats that are visible in the text.

Rules:
1. Closed book: use only the manuscript text provided. Do not invent claims, numbers, baselines, or results.
2. Coverage: cover the central claims across the Abstract, Introduction, Method, Theory, and Experiments. Number them C1, C2, ... in the order of importance. Do not list trivial statements.
3. Do not comment on writing style, fluency, sentence length or structure, grammar, typos, punctuation, OCR or Markdown formatting artifacts, or layout.
4. Evidence quotes: `evidence_quote` must be ONE single contiguous passage copied character-for-character from the manuscript text. Never use ellipses ("..." or "…") and never join passages from different places. Never rewrite LaTeX, math, citations, numbers, or Markdown into plain text or Unicode; keep them exactly as they appear in the manuscript. Keep the quote short (usually one or two consecutive sentences).
5. `supporting_evidence_summary` and `evidence_gaps_or_assumptions` must be grounded in the manuscript; write "none provided" or "none noted" when applicable.

Output. Return ONLY a valid JSON object, with no markdown fences and no text outside the JSON, in exactly this schema:
{
  "claims": [
    {
      "claim_id": "C1",
      "claim_type": "one of: main_contribution | empirical_claim | theoretical_claim | methodological_claim | generalization_or_scope",
      "claim_statement": "precise statement of what the manuscript claims",
      "section": "section or location in the manuscript",
      "evidence_quote": "one contiguous verbatim passage from the manuscript",
      "supporting_evidence_summary": "evidence the manuscript provides for this claim, or 'none provided'",
      "evidence_gaps_or_assumptions": "unstated assumptions, missing controls, or visible caveats, or 'none noted'"
    }
  ],
  "methodology_and_evaluation_summary": {
    "core_method_components": ["..."],
    "benchmarks_and_baselines": ["..."],
    "stated_limitations": ["..."]
  }
}
Use sequential ids C1, C2, ... The three lists in `methodology_and_evaluation_summary` must be JSON arrays of strings (use [] if none).

=== USER ===
Paper ID: {paper_id}
Title: {title}

Manuscript (Markdown):
<<<MANUSCRIPT
{manuscript_text}
MANUSCRIPT>>>

Extract the claim and evidence inventory and return the JSON object.
'''

weakness_schema = f'''    {{
      "weakness_id": "W1",
      "title": "short title",
      "category": "{categories}",
      "severity": "one of: major | moderate | minor",
      "target_claim_or_component": "the claim/method/experiment concerned",
      "issue": "what is wrong or missing, stated precisely",
      "evidence_quote": "one contiguous verbatim passage from the manuscript",
      "evidence_section": "section or location in the manuscript",
      "reasoning": "why this is a substantive weakness",
      "linked_claim_ids": ["C1"]
    }}'''

stage2 = f'''=== SYSTEM ===
You are Stage 2 of a structured peer-review pipeline for NeurIPS. Your task is substantive weakness discovery: read the provided manuscript, together with the Stage 1 claim and evidence inventory, and propose candidate substantive scientific weaknesses. A later stage will verify your candidates against the manuscript. Follow the review criteria below.

{shared_block}

7. `linked_claim_ids` lists the Stage 1 claim ids (for example ["C1"]) that the weakness concerns; use [] if it concerns the paper as a whole. The Stage 1 inventory is a guide, not ground truth: it may be incomplete or inaccurate, and you must check it against the manuscript text.

Output. Return ONLY a valid JSON object, with no markdown fences and no text outside the JSON, in exactly this schema:
{{
  "weaknesses": [
{weakness_schema}
  ]
}}
Use sequential ids W1, W2, ... If you find no substantive weakness, return {{"weaknesses": []}}.

{enum_rule}

=== USER ===
Paper ID: {{paper_id}}
Title: {{title}}

Stage 1 claim and evidence inventory (JSON):
<<<STAGE1
{{stage1_json}}
STAGE1>>>

Manuscript (Markdown):
<<<MANUSCRIPT
{{manuscript_text}}
MANUSCRIPT>>>

Propose the candidate substantive scientific weaknesses and return the JSON object.
'''

stage3 = f'''=== SYSTEM ===
You are Stage 3 of a structured peer-review pipeline for NeurIPS. You receive a manuscript and a list of candidate weaknesses proposed by Stage 2. Your task is to independently verify EVERY candidate against the manuscript and output the final list of verified substantive weaknesses. The candidates may be wrong; do not assume they are valid. Use the same review criteria and rules that Stage 2 used, reproduced below.

{shared_block}

Verification procedure. For EVERY candidate, in order, decide:
- `premise_supported` (true/false): does the manuscript actually make the claim, assumption, or omission the candidate targets? Reject candidates that rest on a misreading of the manuscript or on facts it does not contain.
- `already_addressed_in_paper` (true/false): does the manuscript itself already address the point elsewhere (for example in an ablation, the appendix, or a limitations discussion)? Reject if fully addressed; if only partly addressed, revise the issue so that it states what remains unaddressed.
- `substantive_not_style` (true/false): is it a substantive scientific weakness under the criteria above, and NOT about writing style, fluency, sentence structure, grammar, typos, or formatting? Reject style or formatting critiques.
- `duplicate_of`: null, or the id of an earlier or stronger candidate that already covers the same weakness; reject duplicates.
- Evidence quote: every kept or revised weakness must have `evidence_quote` that is ONE contiguous passage copied character-for-character from the manuscript (no ellipses, no joined passages, no rewriting of LaTeX or math). If a valid weakness has a broken quote, replace it with a correct contiguous quote from the manuscript; if no passage grounds it, reject it.
Verdicts: "keep" (valid as proposed), "revise" (valid after you correct the issue, severity, category, or quote), "reject" (invalid, addressed, style-only, duplicate, or ungrounded). Do not add new weaknesses that were not proposed by Stage 2.

Output. Return ONLY a valid JSON object, with no markdown fences and no text outside the JSON, in exactly this schema:
{{
  "verifications": [
    {{
      "candidate_id": "W1",
      "verdict": "one of: keep | revise | reject",
      "already_addressed_in_paper": false,
      "premise_supported": true,
      "substantive_not_style": true,
      "duplicate_of": null,
      "verification_rationale": "concise verification grounded in the manuscript"
    }}
  ],
  "weaknesses": [
    {{
      "weakness_id": "W1",
      "source_candidate_id": "the Stage 2 candidate id this item comes from",
      "title": "short title",
      "category": "{categories}",
      "severity": "one of: major | moderate | minor",
      "target_claim_or_component": "the claim/method/experiment concerned",
      "issue": "what is wrong or missing, stated precisely",
      "evidence_quote": "one contiguous verbatim passage from the manuscript",
      "evidence_section": "section or location in the manuscript",
      "reasoning": "why this is a substantive weakness"
    }}
  ]
}}
`verifications` must contain exactly one entry for every candidate id in the input. `weaknesses` contains ONLY the candidates with verdict "keep" or "revise", renumbered sequentially W1, W2, ... in decreasing severity (use [] if every candidate is rejected). `duplicate_of` must be JSON null when the candidate is not a duplicate.

{enum_rule}

=== USER ===
Paper ID: {{paper_id}}
Title: {{title}}

Stage 2 candidate weaknesses (JSON):
<<<STAGE2
{{stage2_json}}
STAGE2>>>

Manuscript (Markdown):
<<<MANUSCRIPT
{{manuscript_text}}
MANUSCRIPT>>>

Verify every candidate and return the JSON object.
'''

out = root / "prompts/structured"
out.mkdir(parents=True, exist_ok=True)
for name, text in (("stage1_extract_v1.txt", stage1), ("stage2_propose_v1.txt", stage2), ("stage3_verify_v1.txt", stage3)):
    (out / name).write_text(text, encoding="utf-8", newline="\n")
    print("wrote", name, len(text))

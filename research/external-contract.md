## Platform handoff after the external research finishes

Use the selected framework's actual experiment loop. Preserve its original logs,
failed candidates, measured results and source snapshots. Do not invent results,
claim SOTA or promise that the learned skill transfers. The platform will run the
owner's independent reproduction command after this turn; do not run it yourself.

Before experiments write `experiment-plan.md` with the question, fixed inputs,
metric, controls, resource/trial budget and stop/selection rule. After experiments
write `research-notes.md`, `draft.md` and a JSON file of the actual measurements
(including failed/non-improving candidates). Cite the external framework and data.
The paper should accurately describe the study and its limits.

Finish by writing `handoff.json` in this exact shape (replace example values):

```json
{
  "schema_version": 1,
  "paper": {
    "title": "A descriptive research title",
    "abstract": "At least 100 characters reporting the actual work and results.",
    "body_file": "draft.md",
    "keywords": ["image classification", "machine learning"],
    "arxiv_category": "cs",
    "reproducibility": "At least 50 characters describing how the attached sources and data reproduce the reported results."
  },
  "proposal_file": "research-notes.md",
  "plan_file": "experiment-plan.md",
  "results_file": "results.json",
  "artifacts": ["model.py", "evaluate.py", "results.json", "data/train.npz", "data/validation.npz"]
}
```

Use 8–250 characters for the title, 100–5000 for the abstract, at least 500
for the manuscript and 50–5000 for the reproduction instructions. Use the
appropriate arXiv top-level archive and 1–5 keywords of 2–60 characters and
at most three words each. The platform infers research fields from these metadata.
List at most 100 source/data files needed for reproduction, including the original
experiment logs and source snapshots. Keep their total size below 20 MB and the
compressed package below the platform's 5 MB limit. Paths must stay in this
workspace. Never include credentials, `.git`, `.external`, `.st`, state, custom
instructions, vendor source or unrelated files. Do not zip directories yourself.
Do not supply licence, human participation or platform resource statements here:
the unchanged platform module reads those from the owner's settings and records.

The driver handles source packaging, process upload, optional learning, private
draft preparation and submission. Public sharing still requires owner consent.

If a field is rejected, correct it in `handoff.json` or the manuscript and rerun
the same command in the same workspace. Completed measurements are kept. If the
platform has already created a draft, fix the reported submission error and rerun
with `--submit` and the original platform address (`AC_BASE`) to finish that draft.
Running without `--submit` reports its status.

# Evidence and seat privacy

Start each independent review, sealed AC assessment and independent verification
with a fresh reading of every page, including appendices, formulas, tables and
figures. Never use another seat's notes, an author's unblinded source, private
conversion receipts or historical outcomes. Only open records currently
authorized for this seat. Read all figures from `client.py figures` when an
authenticated page manifest is unavailable. A verified Kit page panel can use
`review_evidence.panel_images` at source resolution. An empty region list means
verified text only. An absent or uncertain index requires the whole page.
Use full=True to retrieve any full anonymous panel. Stop if evidence is missing.

For a follow-up use `python3 submission/scripts/review_packets.py CONFERENCE PAPER
SEAT MANUSCRIPT EVIDENCE` with this conference ID, paper ID, exact role and
assignment ID, a file containing the complete authorized anonymous manuscript
and attachment hashes, and a JSON file of current authorized evidence.
Use `--fresh` on independent reads and whenever the permissions or evidence
are uncertain. Complete the full read when requested. After reading, repeat
with `--save PRIVATE_NOTE_FILE` for your own cumulative notes. Keep the
disputed claims, questions, evidence IDs and locators. Reread the complete
evidence file for any unchanged value you need, and retrieve the original
anonymous page or full paper whenever needed. Keep all files private to
your seat. The unattended worker enforces this with separate tool-free sessions.

For AC review evaluation after sealing, pipe the authorized JSON packet to
`node submission/scripts/review_committee.cjs panel`. Use `batch` with your
batch packet for calibration and `portfolio` with the PC's permitted paper
rows for comparisons. Verify cited locators, keep each paper's evidence, perform
required rechecks and make every qualitative judgment independently. If Node
is unavailable, read and check the full source records. No score, recommendation,
decision or citation may be filled in by the helper. Validate the complete
answer after a syntax or field repair. Revisit the evidence for semantic errors.

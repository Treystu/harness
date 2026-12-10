import sys
from pathlib import Path

path = Path(r"C:\Users\SCM\.codex\worktrees\pr141-civicscope-contract\Harness\docs\jev-roadmap.md")
content = path.read_text(encoding="utf-8")

head_marker = "<<<<<<< HEAD\n"
mid_marker = "\n=======\n"
end_marker = "\n>>>>>>> b2bbb9e (wip(hv-5): thread the Jev fallback reason through policy, agent and envelopes)\n"

p1 = content.find(head_marker)
p2 = content.find(mid_marker, p1)
p3 = content.find(end_marker, p2)

if p1 != -1 and p2 != -1 and p3 != -1:
    head_part = content[p1 + len(head_marker):p2]
    # Replace the sentence in head_part
    old_sentence = (
        "#130 carries the `DF-AUDIT-5` finding that the *local* audit verdict "
        "is a live Jev judgment and can therefore flip on an unchanged tree, "
        "which is the same class of hazard one layer down and is left as a "
        "BLOCKER for an operator ruling rather than silently redefined."
    )
    new_sentence = (
        "#130 carries the `DF-AUDIT-5` finding that the *local* audit verdict "
        "is a live Jev judgment and can therefore flip on an unchanged tree. "
        "The operator ruled 2026-09-29 to retain live judging and revise "
        "reproducibility claims; the row remains open while default iteration, "
        "fallback provenance, and completion authority are implemented."
    )
    if old_sentence in head_part:
        head_part = head_part.replace(old_sentence, new_sentence)
    else:
        print("Warning: old_sentence not found in head_part")

    new_content = content[:p1] + head_part + content[p3 + len(end_marker):]
    path.write_text(new_content, encoding="utf-8")
    print("RESOLVED SUCCESSFULLY")
else:
    print(f"Markers not found: p1={p1}, p2={p2}, p3={p3}")

from pathlib import Path
p = Path("tmp/pr953-body.md")
t = p.read_text(encoding="utf-8")
OLD, NEW, BASE_OLD, BASE_NEW = (
    "7873b06d8b5dff7158a38bd25706e567ab5c4eb4",
    "765e636b55fc36d25cc0d428be4b00e2a49f3f7f",
    "38a5e129",
    "08ff63aa",
)
a = ("Head SHA: `%s` (supersedes the pre-merge-forward head; base `main` `%s`)"
     % (OLD, BASE_OLD))
b = ("Head SHA: `%s` (merge-forwarded; base `main` `%s`)" % (NEW, BASE_NEW))
assert a in t, "head line 1 not found"
t = t.replace(a, b)
c = "Head SHA: **`%s`** (base `main` `%s`)." % (OLD, BASE_OLD)
d = "Head SHA: **`%s`** (base `main` `%s`)." % (NEW, BASE_NEW)
assert c in t, "head line 2 not found"
t = t.replace(c, d)
e = "**Verification at the merged head `7873b06d`:**"
f = "**Verification at head `765e636b` (merge-forwarded onto #957's landing `08ff63aa`):**"
assert e in t, "verification header not found"
t = t.replace(e, f)
old_block = """- `python -m unittest tests.test_freebuff_navigation` — **207 tests, OK**.
- `ruff check` on both changed files — All checks passed; `compileall` clean.
- CircleCI: **17/17 contexts success**, read individually per context on that exact commit."""
new_block = """- `python -m unittest tests.test_freebuff_navigation` — **OK at `765e636b`** (re-run on the merge-forwarded head, not carried over).
- Merge-forward needed **zero conflict resolution**: its tree is byte-identical to the tree `git merge-tree 08ff63aa bd6af243` produced before the merge, so the delta in this body is exactly the delta under review.
- `ruff check` on both changed files — All checks passed; `compileall` clean.
- CircleCI: 17/17 contexts success was read per context at `7873b06d`; the rail at `765e636b` is running (9 success / 8 pending / 0 failures at the time of this refresh) and the merge decision waits on its completed read."""
assert old_block in t, "verification block not found"
t = t.replace(old_block, new_block)
t += """
## Update — merge-forwarded onto `main` `08ff63aa` (#957's landing)

Head is now **`765e636b55fc36d25cc0d428be4b00e2a49f3f7f`**; parents `bd6af243` (the head the gate authorized) and `08ff63aa`. The merge was mechanical: result tree `f26e99fd` equals the tree a pre-computed `git merge-tree 08ff63aa bd6af243` produced beforehand, so this needed no reconcile and no line of this PR's delta changed. Only #957's already-landed content arrived with it.

Landing order for the remaining queue is binding (`#965` then `#967`); #953 goes first.
"""
p.write_text(t, encoding="utf-8")
print("rewritten; old head refs left:", t.count(OLD))

from pathlib import Path

p = Path("tmp/953-body.md")
text = p.read_text(encoding="utf-8")
old_head = "Head SHA: `093c7c4ea99fb8d26943edc9e1ccc14d9f6a7a36`"
new_head = "Head SHA: `7873b06d8b5dff7158a38bd25706e567ab5c4eb4` (supersedes the pre-merge-forward head; base `main` `38a5e129`)"
if old_head not in text:
    raise SystemExit("original head line not found")
text = text.replace(old_head, new_head)

marker_start = "Head SHA: **`7873b06d8b5dff7158a37b06`** is wrong"
if marker_start not in text:
    raise SystemExit("placeholder line not found")
start = text.index(marker_start)
end = text.index("\n", start)
text = text[:start] + "Head SHA: **`7873b06d8b5dff7158a38bd25706e567ab5c4eb4`** (base `main` `38a5e129`)." + text[end:]
p.write_text(text, encoding="utf-8")
print("head lines fixed")

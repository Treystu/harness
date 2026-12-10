import subprocess
b = subprocess.run(["gh","pr","view","967","--json","body","--jq",".body"],
                   capture_output=True, text=True, encoding="utf-8", check=True).stdout
i = b.find("test_commission_identity`")
print("CR count:", b.count("\r"), "LF count:", b.count("\n"))
print("repr of evidence lines:")
print(repr(b[i-40:i+260]))

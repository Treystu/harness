import ast
import sys

src = open(sys.argv[1] if len(sys.argv) > 1 else "target.py", encoding="utf-8").read()
tree = ast.parse(src)
# Fail until add() returns a + b
if "return a - b" in src:
    print("FAIL: add still subtracts")
    sys.exit(1)
print("PASS")
sys.exit(0)

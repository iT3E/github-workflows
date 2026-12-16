"""A stand-in for a caller's state compare script, for the self-test: exit
0 if the 2 state files are equal but for the serial, else 1. Prints no value."""
import json
import sys

a, b = (json.load(open(p, encoding="utf-8")) for p in sys.argv[1:3])
a.pop("serial", None)
b.pop("serial", None)
print("compare: equal" if a == b else "compare: differ")
sys.exit(0 if a == b else 1)

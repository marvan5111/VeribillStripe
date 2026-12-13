import importlib.util
import json
import os
import sys

sys.path.insert(0, os.getcwd())
spec = importlib.util.spec_from_file_location("tests_file", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(mod)
except BaseException:
    print(json.dumps({"passed": 0}))
    sys.exit(0)
passed = 0
for name in sorted(dir(mod)):
    if name.startswith("test_"):
        try:
            getattr(mod, name)()
            passed += 1
        except BaseException:
            pass
print(json.dumps({"passed": passed}))
